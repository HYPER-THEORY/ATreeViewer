# v4 ground truth, measured from `.atree` bytes

Produced by `docs/review/gen_v4_truth.py`. Reproduce with

```
py docs/review/gen_v4_truth.py "assets\yoshino_cherry_01" > docs/review/v4_truth.md
py docs/review/gen_v4_truth.py "assets\yoshino_cherry_01" --csv nodes.csv   # full per-node rows
```

The run is roughly three minutes on these four assets: the cost is the exhaustive per-vertex passes behind sections 8 and 9, not the structural decode. Everything except those two passes is fast enough to run on every commit.

Run on Python 3.13.11 (`C:\Users\hyper\AppData\Local\Programs\Python\Python313\python.exe`). Inputs: the four `*.atree` files in that directory plus the builder layout constants. Nothing was read from `atreeviewer/` - no `model.py`, `resource.py`, `decode.py`, `container.py`, renderer, UI or controller - because that code is being rewritten in parallel and this baseline must be able to say the viewer is wrong.

Where this document and the viewer disagree, one of them is wrong and this document is the byte-level witness. Claims that are *policy* (what a node should show) are marked as such; everything else is a measurement.

## 0. Guards against the round-1 probe defects

* `rev32` matches a 32-character string reversal on 10 probes, preserves popcount, and is involutive.
* the guard is load-bearing: the round-1 unmasked expression popcounts 0xDEADBEEF's reversal to 35 bits where the true value is 24, which is how brick `num_voxels` stopped matching.
* `rev32(0) == 0` and `rev32(1) == 0x80000000`, so the mask words are bit-reversed wholesale, not byte-reversed.
* `sigma_max` (closed-form eigenvalues of the Gram matrix) reproduces 5 hand-checked singular values, including a shear and a rotation, to 1e-9, so the non-uniform-scale measurements below are not an artefact of the eigensolver.
* Two defects were found in **this** script while writing it and are recorded here so the numbers are not read as if they had always been right. (a) The mesh-cluster fields at `PackedCluster` +20 are `num_verts, pos_off, num_tris, idx_off`, and an earlier draft unpacked three ints from +24, silently using `num_tris` as the vertex count; per part the sums then exceeded `counts[mesh_positions]` (asset D: 213076 against 151558) and the scans ran past their own arrays, inventing 'leaf box clips the geometry 1181/1181'. `part_verts` now reads all four words and asserts `pos_off + num_verts <= counts[mesh_positions]`. (b) 'unreferenced clusters' was computed against mesh reps and internal singletons only, ignoring the leaf ladders, and reported a phantom 76 per asset; the definition now walks every span of every node.
* Records are keyed by `str(Path.resolve())`, not `Path.name`: the same four file names exist under `2026.6.5/`, and a name-keyed dict mixed the v3 payload into the v4 pass without raising anything. `load` additionally asserts `format == 4`, so a v3 file cannot be decoded with v4 offsets at all.
* `NormalBytes` is the constant 4; `normal_bits // 8` is 1 for these assets and would shift every attribute offset.
* Slicing returns `(offset, count, byte_length)`; the round-1 probe divided a count by 12 twice and reported phantom out-of-range errors.
* Each asset is re-read here and independently asserted: `magic == ATRE`, `container == 2`, `format == 4`, LZ4 frame magic at `168`, and `sum(counts * element_size) == payload_size == len(decompressed)`. A run that prints this document passed all of those.
* Vertex/bounds checks are interval-filtered (section 9): an instance is 'clean' only when the exact affine image of its part's bounding box is inside the header box, otherwise every one of its vertices is tested. So a zero is a proof, not a sample. The same filtering is applied to the LOD-sphere check, and `sigma_max` is validated against a direct grid maximisation before any asset is opened.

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

| asset | cont | fmt | flags | file bytes | payload_size | names | instances | nodes | vci | clusters | mat_rng | decode | bricks | nmat | mask | nrm_bits/prec | uv/tex | tan/col | rays/ndf/op |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 2 | 4 | 1 | 66397859 | 88156944 | 108B | 1181 | 2361 | 13549 | 1263 | 2526 | 1263 | 442037 | 2 | 0x3 | 8/-1 | 16/1 | 0/0 | 64/1/0 |
| Tree_Yoshino_Cherry_01_B.atree | 2 | 4 | 1 | 64016143 | 85016768 | 108B | 787 | 1573 | 8803 | 869 | 1738 | 869 | 395080 | 2 | 0x3 | 8/-1 | 16/1 | 0/0 | 64/1/0 |
| Tree_Yoshino_Cherry_01_C.atree | 2 | 4 | 1 | 11518886 | 15121656 | 108B | 618 | 1235 | 6511 | 649 | 1298 | 649 | 105922 | 2 | 0x3 | 8/-1 | 16/1 | 0/0 | 64/1/0 |
| Tree_Yoshino_Cherry_01_D.atree | 2 | 4 | 1 | 7663326 | 10138608 | 108B | 146 | 291 | 1504 | 177 | 354 | 177 | 51149 | 2 | 0x3 | 8/-1 | 16/1 | 0/0 | 64/1/0 |

The assets differ in their material name table, 2 entries: `/Tree_Yoshino_Cherry_01_A/Materials/TwoSided_Material`, `/Tree_Yoshino_Cherry_01_A/Materials/Tileable_Material`. `ray_backup = 0`, `separable = 0`, `num_materials = 2`, `voxel_materials_mask = 0x3` for all four. The name blob is 108 bytes (NUL-separated, zero-padded to a multiple of 4). Header box and sphere:

| asset | mesh_bounds_min | mesh_bounds_max | mesh_sphere (cx,cy,cz,r) |
|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | (-6.57183, 1.39748, -5.59387) | (6.10355, 8.4512, 6.94749) | (-0.23414, 4.92434, 0.67681, 7.97517) |
| Tree_Yoshino_Cherry_01_B.atree | (-3.72619, 1.89849, -3.44867) | (4.92026, 7.22335, 4.48348) | (0.59703, 4.56092, 0.5174, 5.59158) |
| Tree_Yoshino_Cherry_01_C.atree | (-2.08154, 0.79313, -1.82768) | (1.73482, 3.80376, 2.22903) | (-0.17336, 2.29844, 0.20068, 3.04162) |
| Tree_Yoshino_Cherry_01_D.atree | (-1.02999, 0.89538, -1.18725) | (1.3854, 2.50002, 1.28199) | (0.1777, 1.6977, 0.04737, 1.8286) |

## 3. Voxel span storage order (the LOD0 question)

**Verdict: fine -> coarse. `span[0]` is LOD0 and is the finest level (`lod_error` is the voxel size, so smaller = finer). Zero exceptions on any of the four assets.** The v3 assets in `2026.6.5/` are the opposite, so an order inferred at runtime, rather than gated on `format_version`, is the failure mode to avoid.

| asset | nodes | spans >= 2 levels | adjacent pairs that *decrease* (expected 0) |
|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 2361 | 1181 | **0** |
| Tree_Yoshino_Cherry_01_B.atree | 1573 | 787 | **0** |
| Tree_Yoshino_Cherry_01_C.atree | 1235 | 618 | **0** |
| Tree_Yoshino_Cherry_01_D.atree | 291 | 146 | **0** |

## 4. Level counts and `MAX_MIPS`

| asset | leaves | internal | span-length census (all nodes) | max | internal-node census |
|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 1181 | 1180 | {1: 1180, 9: 251, 10: 572, 12: 264, 13: 94} | 13 | {1: 1180} |
| Tree_Yoshino_Cherry_01_B.atree | 787 | 786 | {1: 786, 9: 200, 10: 414, 12: 172, 13: 1} | 13 | {1: 786} |
| Tree_Yoshino_Cherry_01_C.atree | 618 | 617 | {1: 617, 9: 286, 10: 332} | 10 | {1: 617} |
| Tree_Yoshino_Cherry_01_D.atree | 146 | 145 | {1: 145, 9: 101, 10: 45} | 10 | {1: 145} |

**Maximum number of voxel levels any node carries, across all four assets: 13.** `MAX_MIPS` must be at least 13; per-asset maxima are A=13, B=13, C=10, D=10. The format itself promises no bound: `voxel_index_count` is a `u32`.

Two structural facts fall out of the census, both needed by the model layer:

* **Every internal node, the root included, carries exactly one voxel level.** The v3 assets give the root three. Any root special-case, or any code that finds "the multi-level nodes" by testing `count > 1`, now selects only leaves - and silently mis-ranks the root if it was written around v3.
* **Every leaf carries its part's whole ladder.** Leaves are the only multi-level nodes, and all leaves of one part store the identical span (section 6), so a leaf's level count is a property of the part.

## 5. Value rule vs positional rule

Value rule: `coarsest = index of the first entry equal to max(span)`, `finest = index of the first entry equal to min(span)` - ties resolved to the smallest LOD index. Positional rule: `finest = 0`, `coarsest = len(span) - 1`.

| asset | nodes with a duplicate coarse-end value | duplicate fine-end | duplicates elsewhere | coarsest index disagrees | finest index disagrees |
|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 416 | 0 | 0 | **416** | 0 |
| Tree_Yoshino_Cherry_01_B.atree | 318 | 0 | 0 | **318** | 0 |
| Tree_Yoshino_Cherry_01_C.atree | 264 | 0 | 0 | **264** | 0 |
| Tree_Yoshino_Cherry_01_D.atree | 27 | 0 | 0 | **27** | 0 |

**The positional rule names the wrong LOD index on 1025 of 5460 nodes (18.8%), across all four assets.** Measured shape of the ties: the trailing equal-value run has length {2: 1025} (a run of exactly 2 on 1025 spans; never longer). Redundant entries - span length minus distinct values, summed over every node - total 1025, and every one of them (1025) is the second element of a trailing coarse pair; 0 spans hold a duplicate that is not part of a trailing run; 0 spans duplicate something other than the maximum. The fine end is unique on every node (0 ties out of 5460), so `span[0]` is unambiguous and the coarse end is the only place the two rules diverge.

The two tied entries are **not the same representation** - they are two different clusters that happen to carry the same error. Over all 1025 tied spans the later cluster has strictly fewer voxels in 1025 cases, the same count in 0, more in 0; the earlier cluster of a tied pair holds 532-732 voxels and the later one 449-568, so the positional pick is always the cheaper of the two. Example, the same ladder on all four assets:

| node | LOD index | cluster | lod_error | num_voxels | num_bricks |
|---|---|---|---|---|---|
| A node 13 | 8 | 71 | 0.008521 | 732 | 139 |
| A node 13 | 9 | 72 | 0.008521 | 568 | 117 |
| B node 12 | 8 | 71 | 0.008521 | 732 | 139 |
| B node 12 | 9 | 72 | 0.008521 | 568 | 117 |
| C node 15 | 8 | 20 | 0.008521 | 732 | 139 |
| C node 15 | 9 | 21 | 0.008521 | 568 | 117 |
| D node 4 | 8 | 20 | 0.008521 | 732 | 139 |
| D node 4 | 9 | 21 | 0.008521 | 568 | 117 |

Consequences for the wave: an error value is **not** a key. Anything that maps `lod_error -> level` (a dict, a bisect, a rank derived from the value, a cache key, a label) collapses the two levels into one on those nodes. Rank must be the position in the stored span, and any sort keyed on the error must be stable. `span[-1]` happens to be the cheapest tied level, while the value rule asks for the first, so the two rules differ in identity and memory cost even though the displayed error is the same number.

* Tree_Yoshino_Cherry_01_A.atree: 416 nodes, first ones: 13, 17, 50, 54, 57, 61, 69, 74, 95, 106 ... (315 ranges total)
* Tree_Yoshino_Cherry_01_B.atree: 318 nodes, first ones: 12, 16, 26, 32, 43, 51, 57-58, 67, 75, 85 ... (261 ranges total)
* Tree_Yoshino_Cherry_01_C.atree: 264 nodes, first ones: 15-16, 26-27, 29, 35, 42, 48, 50, 60-62, 65, 67 ... (214 ranges total)
* Tree_Yoshino_Cherry_01_D.atree: 27 nodes, first ones: 4, 6-7, 20, 30, 32, 39, 62, 64-65, 67-68, 75 ... (20 ranges total)

## 6. Per-node span table (lossless)

A node's span and error tuple determine its length, both tie classes, and both rule outcomes, so grouping nodes by `(span, errors)` is a lossless rendering of sections 3-5. Spans of one level are folded into the last row: with a single entry the two rules cannot differ. The complete per-node rows, including the single-level ones, are in the `--csv` dump and are covered by the digests in section 11.

### Tree_Yoshino_Cherry_01_A.atree

| mesh rep | span (cluster indices) | level count | lod_error tuple (fine -> coarse) | nodes | coarsest value/pos | finest value/pos |
|---|---|---|---|---|---|---|
| 51 | 52..61 (10) | 10 | (0.001741, 0.002010, 0.002321, 0.002680, 0.003094, 0.003573, 0.004126, 0.005765, 0.008440, 0.010213) | 260 | 9/9 | 0/0 |
| 73 | 74..82 (9) | 9 | (0.001627, 0.001879, 0.002170, 0.002505, 0.002893, 0.003341, 0.003858, 0.005391, 0.006523) | 251 | 8/8 | 0/0 |
| 62 | 63..72 (10) | 10 | (0.001757, 0.002029, 0.002343, 0.002705, 0.003124, 0.003607, 0.004165, 0.005820, 0.008521, 0.008521) | 249 | 8/9 | 0/0 |
| 27 | 28..39 (12) | 12 | (0.001786, 0.002062, 0.002381, 0.002750, 0.003175, 0.003666, 0.004234, 0.005915, 0.008661, 0.012680, 0.018565, 0.018565) | 167 | 10/11 | 0/0 |
| 14 | 15..26 (12) | 12 | (0.001766, 0.002040, 0.002355, 0.002720, 0.003140, 0.003626, 0.004187, 0.005850, 0.008565, 0.012540, 0.016691, 0.022216) | 97 | 11/11 | 0/0 |
| 0 | 1..13 (13) | 13 | (0.001795, 0.002073, 0.002394, 0.002764, 0.003192, 0.003685, 0.004256, 0.005946, 0.008705, 0.012745, 0.016964, 0.022579, 0.027321) | 94 | 12/12 | 0/0 |
| 40 | 41..50 (10) | 10 | (0.001835, 0.002119, 0.002447, 0.002825, 0.003263, 0.003767, 0.004350, 0.006078, 0.008899, 0.013029) | 63 | 9/9 | 0/0 |
| (one-level spans: internal nodes, incl. the root) | 83..1262 (1180) | 1 | one value per node | 1180 | 0/0 | 0/0 |

Single-level error values, ascending: 0.015456, 0.026919, 0.012608, 0.010227, 0.008636, 0.013166 ... (1180 values, max 0.353970)

### Tree_Yoshino_Cherry_01_B.atree

| mesh rep | span (cluster indices) | level count | lod_error tuple (fine -> coarse) | nodes | coarsest value/pos | finest value/pos |
|---|---|---|---|---|---|---|
| 51 | 52..61 (10) | 10 | (0.001741, 0.002010, 0.002321, 0.002680, 0.003094, 0.003573, 0.004126, 0.005765, 0.008440, 0.010213) | 209 | 9/9 | 0/0 |
| 62 | 63..72 (10) | 10 | (0.001757, 0.002029, 0.002343, 0.002705, 0.003124, 0.003607, 0.004165, 0.005820, 0.008521, 0.008521) | 204 | 8/9 | 0/0 |
| 73 | 74..82 (9) | 9 | (0.001627, 0.001879, 0.002170, 0.002505, 0.002893, 0.003341, 0.003858, 0.005391, 0.006523) | 200 | 8/8 | 0/0 |
| 27 | 28..39 (12) | 12 | (0.001786, 0.002062, 0.002381, 0.002750, 0.003175, 0.003666, 0.004234, 0.005915, 0.008661, 0.012680, 0.018565, 0.018565) | 114 | 10/11 | 0/0 |
| 14 | 15..26 (12) | 12 | (0.001766, 0.002040, 0.002355, 0.002720, 0.003140, 0.003626, 0.004187, 0.005850, 0.008565, 0.012540, 0.016691, 0.022216) | 58 | 11/11 | 0/0 |
| 0 | 1..13 (13) | 13 | (0.001795, 0.002073, 0.002394, 0.002764, 0.003192, 0.003685, 0.004256, 0.005946, 0.008705, 0.012745, 0.016964, 0.022579, 0.027321) | 1 | 12/12 | 0/0 |
| 40 | 41..50 (10) | 10 | (0.001835, 0.002119, 0.002447, 0.002825, 0.003263, 0.003767, 0.004350, 0.006078, 0.008899, 0.013029) | 1 | 9/9 | 0/0 |
| (one-level spans: internal nodes, incl. the root) | 83..868 (786) | 1 | one value per node | 786 | 0/0 | 0/0 |

Single-level error values, ascending: 0.008586, 0.010300, 0.012165, 0.008848, 0.010357, 0.008953 ... (786 values, max 0.230020)

### Tree_Yoshino_Cherry_01_C.atree

| mesh rep | span (cluster indices) | level count | lod_error tuple (fine -> coarse) | nodes | coarsest value/pos | finest value/pos |
|---|---|---|---|---|---|---|
| 22 | 23..31 (9) | 9 | (0.001627, 0.001879, 0.002170, 0.002505, 0.002893, 0.003341, 0.003858, 0.005391, 0.006523) | 286 | 8/8 | 0/0 |
| 11 | 12..21 (10) | 10 | (0.001757, 0.002029, 0.002343, 0.002705, 0.003124, 0.003607, 0.004165, 0.005820, 0.008521, 0.008521) | 264 | 8/9 | 0/0 |
| 0 | 1..10 (10) | 10 | (0.001741, 0.002010, 0.002321, 0.002680, 0.003094, 0.003573, 0.004126, 0.005765, 0.008440, 0.010213) | 68 | 9/9 | 0/0 |
| (one-level spans: internal nodes, incl. the root) | 32..648 (617) | 1 | one value per node | 617 | 0/0 | 0/0 |

Single-level error values, ascending: 0.008169, 0.008443, 0.009496, 0.008919, 0.008910, 0.009134 ... (617 values, max 0.132162)

### Tree_Yoshino_Cherry_01_D.atree

| mesh rep | span (cluster indices) | level count | lod_error tuple (fine -> coarse) | nodes | coarsest value/pos | finest value/pos |
|---|---|---|---|---|---|---|
| 22 | 23..31 (9) | 9 | (0.001627, 0.001879, 0.002170, 0.002505, 0.002893, 0.003341, 0.003858, 0.005391, 0.006523) | 101 | 8/8 | 0/0 |
| 11 | 12..21 (10) | 10 | (0.001757, 0.002029, 0.002343, 0.002705, 0.003124, 0.003607, 0.004165, 0.005820, 0.008521, 0.008521) | 27 | 8/9 | 0/0 |
| 0 | 1..10 (10) | 10 | (0.001741, 0.002010, 0.002321, 0.002680, 0.003094, 0.003573, 0.004126, 0.005765, 0.008440, 0.010213) | 18 | 9/9 | 0/0 |
| (one-level spans: internal nodes, incl. the root) | 32..176 (145) | 1 | one value per node | 145 | 0/0 | 0/0 |

Single-level error values, ascending: 0.012661, 0.012724, 0.008964, 0.008795, 0.009505, 0.008525 ... (145 values, max 0.072558)

## 7. Tree shape

| asset | nodes | roots | leaves | internal | internal with fewer than 2 children | nodes unreachable from root | child index smaller than parent | max depth | distinct mip_level values | mip_level on leaves |
|---|---|---|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 2361 | 1 ([0]) | 1181 | 1180 | 0 | 0 | 0 | 15 | [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15] | [0] |
| Tree_Yoshino_Cherry_01_B.atree | 1573 | 1 ([0]) | 787 | 786 | 0 | 0 | 0 | 17 | [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17] | [0] |
| Tree_Yoshino_Cherry_01_C.atree | 1235 | 1 ([0]) | 618 | 617 | 0 | 0 | 0 | 15 | [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15] | [0] |
| Tree_Yoshino_Cherry_01_D.atree | 291 | 1 ([0]) | 146 | 145 | 0 | 0 | 0 | 10 | [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10] | [0] |

Measured properties, all four assets, zero exceptions:

* The node array is a **strictly binary tree in topological order**: exactly one root (node 0), every internal node has two children, no node is a child twice, every child has a larger index than its parent, and every node is reachable from the root. `nodes == 2 * leaves - 1` holds throughout. A viewer may therefore build the tree in a single forward pass without a visited set.
* **`mip_level` is the height of the node's own subtree, not its depth from the root, and not a voxel LOD rank.** Every leaf reads [0]; `mip_level == subtree height` fails on 0 of 5460 nodes, while the competing reading `tree_height - depth` fails on 5289 of 5460. The root's value is the depth of the whole tree: A=15, B=17, C=15, D=10. So the field is a per-node recursion bound. It is unrelated to the number of voxel levels: max tree depth is A=15, B=17, C=15, D=10 but the longest voxel ladder is 13, so a `MAX_MIPS` sized from one and used for the other will be wrong in both directions.
* Tree depth is uneven (a spatial split, not a complete tree). Nodes per depth, first asset: {0: 1, 1: 2, 2: 4, 3: 8, 4: 16, 5: 32, 6: 64, 7: 128, 8: 240, 9: 348, 10: 428, 11: 424, 12: 372, 13: 212, 14: 64, 15: 18}.

## 8. Ownership: instance -> owner node -> representation

Rebuilt from `PackedNode.instance_index` (60) and `PackedNode.mesh_index` (64) only. `part_index` does not exist in v4.

| asset | instances | leaves | leaves without an instance | instances with no owner | with > 1 owner | distinct mesh reps | mesh clusters by `flags` bit 0 |
|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 1181 | 1181 | 0 | 0 | 0 | 7 | 7 |
| Tree_Yoshino_Cherry_01_B.atree | 787 | 787 | 0 | 0 | 0 | 7 | 7 |
| Tree_Yoshino_Cherry_01_C.atree | 618 | 618 | 0 | 0 | 0 | 3 | 3 |
| Tree_Yoshino_Cherry_01_D.atree | 146 | 146 | 0 | 0 | 0 | 3 | 3 |

`instances == leaves` and the owner map is a bijection on all four assets, so *instance i is identified with leaf i's record* - there is exactly one leaf per instance and it carries both the part index and the level ladder.

### Cluster array layout, per part

| asset | mesh rep | its voxel span | levels | leaves | instance index block | block contiguous |
|---|---|---|---|---|---|---|
| A | 0 | 1..13 (13) | 13 | 94 | 0-93 | yes |
| A | 14 | 15..26 (12) | 12 | 97 | 94-190 | yes |
| A | 27 | 28..39 (12) | 12 | 167 | 191-357 | yes |
| A | 40 | 41..50 (10) | 10 | 63 | 358-420 | yes |
| A | 51 | 52..61 (10) | 10 | 260 | 421-680 | yes |
| A | 62 | 63..72 (10) | 10 | 249 | 681-929 | yes |
| A | 73 | 74..82 (9) | 9 | 251 | 930-1180 | yes |
| B | 0 | 1..13 (13) | 13 | 1 | 0-0 | yes |
| B | 14 | 15..26 (12) | 12 | 58 | 1-58 | yes |
| B | 27 | 28..39 (12) | 12 | 114 | 59-172 | yes |
| B | 40 | 41..50 (10) | 10 | 1 | 173-173 | yes |
| B | 51 | 52..61 (10) | 10 | 209 | 174-382 | yes |
| B | 62 | 63..72 (10) | 10 | 204 | 383-586 | yes |
| B | 73 | 74..82 (9) | 9 | 200 | 587-786 | yes |
| C | 0 | 1..10 (10) | 10 | 68 | 0-67 | yes |
| C | 11 | 12..21 (10) | 10 | 264 | 68-331 | yes |
| C | 22 | 23..31 (9) | 9 | 286 | 332-617 | yes |
| D | 0 | 1..10 (10) | 10 | 18 | 0-17 | yes |
| D | 11 | 12..21 (10) | 10 | 27 | 18-44 | yes |
| D | 22 | 23..31 (9) | 9 | 101 | 45-145 | yes |

Laws that hold for every leaf of every asset, measured:

* `mesh_index == span[0] - 1`: a part's mesh cluster sits immediately before its voxel ladder, so the cluster array is laid out part by part (`mesh, level0 .. levelL-1, next mesh, ...`). Violations: 0.
* Spans are contiguous ascending runs: non-contiguous spans = 0. Internal nodes' single clusters come after all part ladders (see the last row of each table in section 6).
* Instance indices are grouped by part and the groups appear in mesh-index order: contiguous = True, monotone = True. **This is a build artifact, not a format guarantee** - the boundaries are only visible by walking the nodes, so `part_index` still cannot be recovered from the instance array alone, which is the point of removing it.

### Full instance -> owner -> representation tables

One row per instance; `levels` is the length of the owner leaf's span and `LOD0` is `span[0]` (the finest cluster).

<details><summary>Tree_Yoshino_Cherry_01_A.atree - 1181 instances</summary>

```
instance owner_node depth mesh_rep levels LOD0 last_cluster coarsest_value_rule
       0       2088    10        0     13      1           13               12
       1         68     9        0     13      1           13               12
       2        703     8        0     13      1           13               12
       3       2090     8        0     13      1           13               12
       4       1861     9        0     13      1           13               12
       5        537     9        0     13      1           13               12
       6       1581     9        0     13      1           13               12
       7        673     9        0     13      1           13               12
       8       2239     9        0     13      1           13               12
       9        648    11        0     13      1           13               12
      10        786    10        0     13      1           13               12
      11       1270     8        0     13      1           13               12
      12         34     8        0     13      1           13               12
      13        437    10        0     13      1           13               12
      14        896    11        0     13      1           13               12
      15       1733    10        0     13      1           13               12
      16        468     8        0     13      1           13               12
      17        929     9        0     13      1           13               12
      18        198     9        0     13      1           13               12
      19        156     9        0     13      1           13               12
      20       1480     8        0     13      1           13               12
      21        783    10        0     13      1           13               12
      22       1777     8        0     13      1           13               12
      23       2303    10        0     13      1           13               12
      24        385     7        0     13      1           13               12
      25        158     9        0     13      1           13               12
      26       1506     8        0     13      1           13               12
      27       1817     8        0     13      1           13               12
      28       1719     8        0     13      1           13               12
      29         66     9        0     13      1           13               12
      30       2256     9        0     13      1           13               12
      31        609    10        0     13      1           13               12
      32        881    10        0     13      1           13               12
      33       1723     8        0     13      1           13               12
      34        347     9        0     13      1           13               12
      35       2248     9        0     13      1           13               12
      36       1242     9        0     13      1           13               12
      37       1184     8        0     13      1           13               12
      38        358     7        0     13      1           13               12
      39       2302    11        0     13      1           13               12
      40       1247     8        0     13      1           13               12
      41       1614    10        0     13      1           13               12
      42        336    10        0     13      1           13               12
      43        908    10        0     13      1           13               12
      44        195     9        0     13      1           13               12
      45       1507     8        0     13      1           13               12
      46       1224    11        0     13      1           13               12
      47        999     9        0     13      1           13               12
      48       1727    10        0     13      1           13               12
      49       1262     8        0     13      1           13               12
      50       2327     8        0     13      1           13               12
      51       1971     8        0     13      1           13               12
      52       1905    10        0     13      1           13               12
      53       1798     9        0     13      1           13               12
      54       1503     7        0     13      1           13               12
      55       2255     9        0     13      1           13               12
      56       2357     8        0     13      1           13               12
      57        857     9        0     13      1           13               12
      58       2078     8        0     13      1           13               12
      59        486     8        0     13      1           13               12
      60       1286    10        0     13      1           13               12
      61        597    10        0     13      1           13               12
      62       2312     8        0     13      1           13               12
      63        680    10        0     13      1           13               12
      64        346     9        0     13      1           13               12
      65       1786    10        0     13      1           13               12
      66       1185     8        0     13      1           13               12
      67       1752     9        0     13      1           13               12
      68       1189    10        0     13      1           13               12
      69        126    11        0     13      1           13               12
      70       1122     8        0     13      1           13               12
      71       1912     8        0     13      1           13               12
      72       1734     8        0     13      1           13               12
      73        120     9        0     13      1           13               12
      74       1613    10        0     13      1           13               12
      75       1883     9        0     13      1           13               12
      76       2350     9        0     13      1           13               12
      77        883     9        0     13      1           13               12
      78       2085     9        0     13      1           13               12
      79       2360     8        0     13      1           13               12
      80        472     9        0     13      1           13               12
      81        980     9        0     13      1           13               12
      82       1732    10        0     13      1           13               12
      83       2013     8        0     13      1           13               12
      84        791    11        0     13      1           13               12
      85        901     7        0     13      1           13               12
      86       1825     9        0     13      1           13               12
      87        867    11        0     13      1           13               12
      88       2022    10        0     13      1           13               12
      89        469     8        0     13      1           13               12
      90        274     8        0     13      1           13               12
      91       1642     9        0     13      1           13               12
      92        452     8        0     13      1           13               12
      93       2093     9        0     13      1           13               12
      94        887    12       14     12     15           26               11
      95        618    12       14     12     15           26               11
      96        517    10       14     12     15           26               11
      97       1827     7       14     12     15           26               11
      98       1019     9       14     12     15           26               11
      99       1179     9       14     12     15           26               11
     100        475     9       14     12     15           26               11
     101       2175    10       14     12     15           26               11
     102       1367    10       14     12     15           26               11
     103       1917    10       14     12     15           26               11
     104       1653    11       14     12     15           26               11
     105       1435    10       14     12     15           26               11
     106        855    11       14     12     15           26               11
     107       2000    10       14     12     15           26               11
     108        473     9       14     12     15           26               11
     109        795     9       14     12     15           26               11
     110        275     8       14     12     15           26               11
     111        982     9       14     12     15           26               11
     112        563     9       14     12     15           26               11
     113       1463     9       14     12     15           26               11
     114        598    10       14     12     15           26               11
     115       1824     9       14     12     15           26               11
     116        979     9       14     12     15           26               11
     117        682    11       14     12     15           26               11
     118        362    10       14     12     15           26               11
     119        127    10       14     12     15           26               11
     120       2087    10       14     12     15           26               11
     121        814    10       14     12     15           26               11
     122       1069    11       14     12     15           26               11
     123        792     8       14     12     15           26               11
     124       1391    11       14     12     15           26               11
     125       1348    11       14     12     15           26               11
     126       1215    12       14     12     15           26               11
     127       1819     9       14     12     15           26               11
     128       1261     9       14     12     15           26               11
     129       1228    11       14     12     15           26               11
     130       2308     9       14     12     15           26               11
     131         65     9       14     12     15           26               11
     132        489     9       14     12     15           26               11
     133       2092     9       14     12     15           26               11
     134       1445    10       14     12     15           26               11
     135       1914     9       14     12     15           26               11
     136        144    10       14     12     15           26               11
     137       1862     9       14     12     15           26               11
     138        983     9       14     12     15           26               11
     139        973    11       14     12     15           26               11
     140       1916    10       14     12     15           26               11
     141        376     9       14     12     15           26               11
     142         33     8       14     12     15           26               11
     143       1618     9       14     12     15           26               11
     144       1100     8       14     12     15           26               11
     145       1882    10       14     12     15           26               11
     146        222     7       14     12     15           26               11
     147       2311    10       14     12     15           26               11
     148        760     9       14     12     15           26               11
     149       1820     9       14     12     15           26               11
     150       2082     9       14     12     15           26               11
     151        485     8       14     12     15           26               11
     152        388     9       14     12     15           26               11
     153       1356    12       14     12     15           26               11
     154       2083     9       14     12     15           26               11
     155        969     9       14     12     15           26               11
     156        449     8       14     12     15           26               11
     157       1180     8       14     12     15           26               11
     158       2234     9       14     12     15           26               11
     159       1404    11       14     12     15           26               11
     160       1267     9       14     12     15           26               11
     161       1954     8       14     12     15           26               11
     162       1722     8       14     12     15           26               11
     163       1837     8       14     12     15           26               11
     164       1875     9       14     12     15           26               11
     165       1273     9       14     12     15           26               11
     166        809     8       14     12     15           26               11
     167        129    10       14     12     15           26               11
     168        615    10       14     12     15           26               11
     169       2301    11       14     12     15           26               11
     170        610     8       14     12     15           26               11
     171       1751     9       14     12     15           26               11
     172        784    10       14     12     15           26               11
     173       2289    10       14     12     15           26               11
     174       2172     9       14     12     15           26               11
     175        303    10       14     12     15           26               11
     176       1644     8       14     12     15           26               11
     177       2326    10       14     12     15           26               11
     178       1264     8       14     12     15           26               11
     179        683    11       14     12     15           26               11
     180        399    10       14     12     15           26               11
     181       2297     9       14     12     15           26               11
     182       2336     8       14     12     15           26               11
     183       1938     7       14     12     15           26               11
     184       1246     9       14     12     15           26               11
     185        515    11       14     12     15           26               11
     186       1776     8       14     12     15           26               11
     187       2304     9       14     12     15           26               11
     188        971    10       14     12     15           26               11
     189        856    11       14     12     15           26               11
     190        379    10       14     12     15           26               11
     191       1648    10       27     12     28           39               10
     192        975    12       27     12     28           39               10
     193       1657     8       27     12     28           39               10
     194        211    10       27     12     28           39               10
     195        477    10       27     12     28           39               10
     196        427    10       27     12     28           39               10
     197       1027     9       27     12     28           39               10
     198        356    10       27     12     28           39               10
     199       1801    11       27     12     28           39               10
     200       1650    10       27     12     28           39               10
     201       1380    11       27     12     28           39               10
     202        516    11       27     12     28           39               10
     203       2339     9       27     12     28           39               10
     204        380    10       27     12     28           39               10
     205        351    11       27     12     28           39               10
     206       1436    10       27     12     28           39               10
     207         69     9       27     12     28           39               10
     208       1099    10       27     12     28           39               10
     209        172     9       27     12     28           39               10
     210        933    11       27     12     28           39               10
     211        512     9       27     12     28           39               10
     212       2077    10       27     12     28           39               10
     213       1341    12       27     12     28           39               10
     214       1764    10       27     12     28           39               10
     215       1266     9       27     12     28           39               10
     216       1399    10       27     12     28           39               10
     217       1796     9       27     12     28           39               10
     218       1024    10       27     12     28           39               10
     219       2241     9       27     12     28           39               10
     220       2213    12       27     12     28           39               10
     221       1392    11       27     12     28           39               10
     222        967     9       27     12     28           39               10
     223       1779     8       27     12     28           39               10
     224       1461    10       27     12     28           39               10
     225        436    10       27     12     28           39               10
     226       1278    11       27     12     28           39               10
     227       1826     8       27     12     28           39               10
     228        209    10       27     12     28           39               10
     229       1729    11       27     12     28           39               10
     230        880    10       27     12     28           39               10
     231       1119     8       27     12     28           39               10
     232       1338    12       27     12     28           39               10
     233       1403    11       27     12     28           39               10
     234       1190    10       27     12     28           39               10
     235       1239    11       27     12     28           39               10
     236       1519    11       27     12     28           39               10
     237       1502    10       27     12     28           39               10
     238        852    11       27     12     28           39               10
     239       2335     9       27     12     28           39               10
     240       1063    11       27     12     28           39               10
     241        355    10       27     12     28           39               10
     242       1060    10       27     12     28           39               10
     243        381     9       27     12     28           39               10
     244       1064    11       27     12     28           39               10
     245        163     9       27     12     28           39               10
     246       2238     9       27     12     28           39               10
     247       2321    10       27     12     28           39               10
     248       1522    10       27     12     28           39               10
     249       2246    10       27     12     28           39               10
     250        581    11       27     12     28           39               10
     251       1462    10       27     12     28           39               10
     252       2174    10       27     12     28           39               10
     253       1272     9       27     12     28           39               10
     254       1045    10       27     12     28           39               10
     255       1245     9       27     12     28           39               10
     256       1204    11       27     12     28           39               10
     257         95    11       27     12     28           39               10
     258       1260    10       27     12     28           39               10
     259       1202    12       27     12     28           39               10
     260        166    10       27     12     28           39               10
     261       1158    11       27     12     28           39               10
     262        442    10       27     12     28           39               10
     263        906    10       27     12     28           39               10
     264       1394    10       27     12     28           39               10
     265       1630    11       27     12     28           39               10
     266       2187     9       27     12     28           39               10
     267       1748     8       27     12     28           39               10
     268       1136    10       27     12     28           39               10
     269       1207     9       27     12     28           39               10
     270        934    10       27     12     28           39               10
     271       2324    11       27     12     28           39               10
     272       1652    11       27     12     28           39               10
     273       1023    11       27     12     28           39               10
     274       2189    10       27     12     28           39               10
     275       2180    11       27     12     28           39               10
     276       2185    10       27     12     28           39               10
     277       1329    11       27     12     28           39               10
     278        888    12       27     12     28           39               10
     279       1081    10       27     12     28           39               10
     280       2334    10       27     12     28           39               10
     281       1026     9       27     12     28           39               10
     282        895    11       27     12     28           39               10
     283       1548    10       27     12     28           39               10
     284       1333    11       27     12     28           39               10
     285        352    11       27     12     28           39               10
     286       2190    10       27     12     28           39               10
     287       2356     9       27     12     28           39               10
     288       1340    12       27     12     28           39               10
     289        162     9       27     12     28           39               10
     290       2355     9       27     12     28           39               10
     291        675    10       27     12     28           39               10
     292        395    10       27     12     28           39               10
     293       2181    11       27     12     28           39               10
     294       1193    11       27     12     28           39               10
     295       2182    10       27     12     28           39               10
     296       2194     8       27     12     28           39               10
     297       1227    11       27     12     28           39               10
     298       1520    11       27     12     28           39               10
     299       1780     8       27     12     28           39               10
     300       1448    10       27     12     28           39               10
     301       1437     9       27     12     28           39               10
     302        976    12       27     12     28           39               10
     303       1547    10       27     12     28           39               10
     304       1409    10       27     12     28           39               10
     305        998    10       27     12     28           39               10
     306       2220    10       27     12     28           39               10
     307       2163    10       27     12     28           39               10
     308        410    12       27     12     28           39               10
     309        208    10       27     12     28           39               10
     310       1006    11       27     12     28           39               10
     311        932    11       27     12     28           39               10
     312       1458     9       27     12     28           39               10
     313       1178    10       27     12     28           39               10
     314        353    10       27     12     28           39               10
     315       1007    10       27     12     28           39               10
     316       1330    11       27     12     28           39               10
     317        628    12       27     12     28           39               10
     318       2351     9       27     12     28           39               10
     319       1523    10       27     12     28           39               10
     320       1219    11       27     12     28           39               10
     321       1641    11       27     12     28           39               10
     322        848    11       27     12     28           39               10
     323        438     9       27     12     28           39               10
     324       1015    11       27     12     28           39               10
     325       2325    11       27     12     28           39               10
     326       1059    10       27     12     28           39               10
     327       1395    10       27     12     28           39               10
     328       1757    11       27     12     28           39               10
     329        225     9       27     12     28           39               10
     330       1489     8       27     12     28           39               10
     331       1052    11       27     12     28           39               10
     332       1332    11       27     12     28           39               10
     333       1205    11       27     12     28           39               10
     334       1638    10       27     12     28           39               10
     335       2242     9       27     12     28           39               10
     336        678     9       27     12     28           39               10
     337       2249     8       27     12     28           39               10
     338       1022    11       27     12     28           39               10
     339       2359     8       27     12     28           39               10
     340       1858     8       27     12     28           39               10
     341       1405    10       27     12     28           39               10
     342       1177    10       27     12     28           39               10
     343        227    10       27     12     28           39               10
     344       1046    10       27     12     28           39               10
     345        478    10       27     12     28           39               10
     346       2184    10       27     12     28           39               10
     347        151    10       27     12     28           39               10
     348       2221     9       27     12     28           39               10
     349       2310    10       27     12     28           39               10
     350       1082    10       27     12     28           39               10
     351       1241     9       27     12     28           39               10
     352        159     9       27     12     28           39               10
     353       1016    10       27     12     28           39               10
     354       1447    10       27     12     28           39               10
     355        155     9       27     12     28           39               10
     356       2247    10       27     12     28           39               10
     357       1208     9       27     12     28           39               10
     358        759     9       40     10     41           50                9
     359         37     9       40     10     41           50                9
     360        285     9       40     10     41           50                9
     361        492    11       40     10     41           50                9
     362        582    11       40     10     41           50                9
     363        790    12       40     10     41           50                9
     364       1089    10       40     10     41           50                9
     365        253     9       40     10     41           50                9
     366       1910    11       40     10     41           50                9
     367        696    11       40     10     41           50                9
     368         45    13       40     10     41           50                9
     369        789    12       40     10     41           50                9
     370       2067     9       40     10     41           50                9
     371        278     9       40     10     41           50                9
     372        750    11       40     10     41           50                9
     373       2017    11       40     10     41           50                9
     374         85    10       40     10     41           50                9
     375        296    10       40     10     41           50                9
     376         18     7       40     10     41           50                9
     377        125    11       40     10     41           50                9
     378         25     9       40     10     41           50                9
     379       2019    10       40     10     41           50                9
     380       1921     9       40     10     41           50                9
     381         89    12       40     10     41           50                9
     382        601    11       40     10     41           50                9
     383       2288    10       40     10     41           50                9
     384       1577    11       40     10     41           50                9
     385        729    11       40     10     41           50                9
     386       2021    10       40     10     41           50                9
     387       1953    10       40     10     41           50                9
     388        905    10       40     10     41           50                9
     389        458    10       40     10     41           50                9
     390       1647    10       40     10     41           50                9
     391        305    11       40     10     41           50                9
     392        535    10       40     10     41           50                9
     393        676    10       40     10     41           50                9
     394        450     8       40     10     41           50                9
     395       1667    10       40     10     41           50                9
     396       1570    11       40     10     41           50                9
     397         38     9       40     10     41           50                9
     398        702    11       40     10     41           50                9
     399       2296    10       40     10     41           50                9
     400       1672    12       40     10     41           50                9
     401         47    12       40     10     41           50                9
     402        261    11       40     10     41           50                9
     403       1555     9       40     10     41           50                9
     404        241     8       40     10     41           50                9
     405        770    11       40     10     41           50                9
     406         78     9       40     10     41           50                9
     407        522    10       40     10     41           50                9
     408       1608    11       40     10     41           50                9
     409        254     9       40     10     41           50                9
     410       1874    11       40     10     41           50                9
     411        571    10       40     10     41           50                9
     412       1848     9       40     10     41           50                9
     413       1596    12       40     10     41           50                9
     414        527    10       40     10     41           50                9
     415       1586    10       40     10     41           50                9
     416         21     8       40     10     41           50                9
     417        715    10       40     10     41           50                9
     418        262    11       40     10     41           50                9
     419         41    10       40     10     41           50                9
     420        697    11       40     10     41           50                9
     421       2039    13       51     10     52           61                9
     422       2043    13       51     10     52           61                9
     423        186    12       51     10     52           61                9
     424        185    12       51     10     52           61                9
     425        866    13       51     10     52           61                9
     426        766    12       51     10     52           61                9
     427        626    14       51     10     52           61                9
     428       1815    13       51     10     52           61                9
     429       2055    12       51     10     52           61                9
     430       1144    14       51     10     52           61                9
     431       1985    13       51     10     52           61                9
     432        589    13       51     10     52           61                9
     433        830    13       51     10     52           61                9
     434       1675    12       51     10     52           61                9
     435       1093    12       51     10     52           61                9
     436         75    10       51     10     52           61                9
     437        652    13       51     10     52           61                9
     438       1373    11       51     10     52           61                9
     439        509    13       51     10     52           61                9
     440       1908    12       51     10     52           61                9
     441       1634    13       51     10     52           61                9
     442        754    13       51     10     52           61                9
     443        371    13       51     10     52           61                9
     444        368    13       51     10     52           61                9
     445        457    11       51     10     52           61                9
     446         53    13       51     10     52           61                9
     447        746    10       51     10     52           61                9
     448       1730    11       51     10     52           61                9
     449        636    13       51     10     52           61                9
     450        921    14       51     10     52           61                9
     451        720    11       51     10     52           61                9
     452       2071    10       51     10     52           61                9
     453       1321    13       51     10     52           61                9
     454       1970    10       51     10     52           61                9
     455       1098    11       51     10     52           61                9
     456       1704    13       51     10     52           61                9
     457       1389    12       51     10     52           61                9
     458        119    11       51     10     52           61                9
     459        949    14       51     10     52           61                9
     460       1408    10       51     10     52           61                9
     461       1808    13       51     10     52           61                9
     462       1810    12       51     10     52           61                9
     463         87    11       51     10     52           61                9
     464        300    12       51     10     52           61                9
     465         29     9       51     10     52           61                9
     466        143    11       51     10     52           61                9
     467       1759    11       51     10     52           61                9
     468       1965    11       51     10     52           61                9
     469        135    12       51     10     52           61                9
     470       2036    12       51     10     52           61                9
     471       2040    13       51     10     52           61                9
     472        244    10       51     10     52           61                9
     473       1149    15       51     10     52           61                9
     474        187    11       51     10     52           61                9
     475        107    11       51     10     52           61                9
     476        826    13       51     10     52           61                9
     477       1534    13       51     10     52           61                9
     478       1627    13       51     10     52           61                9
     479       1773    12       51     10     52           61                9
     480       1931    10       51     10     52           61                9
     481       1150    14       51     10     52           61                9
     482        592    12       51     10     52           61                9
     483       1693    12       51     10     52           61                9
     484       1950    11       51     10     52           61                9
     485        839    13       51     10     52           61                9
     486       1891    13       51     10     52           61                9
     487       1579    12       51     10     52           61                9
     488       2219    13       51     10     52           61                9
     489        728    11       51     10     52           61                9
     490        372    13       51     10     52           61                9
     491        113    12       51     10     52           61                9
     492       1952    10       51     10     52           61                9
     493        911    12       51     10     52           61                9
     494       1599    11       51     10     52           61                9
     495       1603    11       51     10     52           61                9
     496        578    12       51     10     52           61                9
     497        342    12       51     10     52           61                9
     498       1978    12       51     10     52           61                9
     499        327    11       51     10     52           61                9
     500       2108    11       51     10     52           61                9
     501        398    10       51     10     52           61                9
     502       1363    12       51     10     52           61                9
     503        668    12       51     10     52           61                9
     504        669    12       51     10     52           61                9
     505       1169    15       51     10     52           61                9
     506       1132    12       51     10     52           61                9
     507       1984    13       51     10     52           61                9
     508        180     9       51     10     52           61                9
     509         77     9       51     10     52           61                9
     510        409    12       51     10     52           61                9
     511        334    13       51     10     52           61                9
     512        414    13       51     10     52           61                9
     513       1173    15       51     10     52           61                9
     514       1153    12       51     10     52           61                9
     515        281    11       51     10     52           61                9
     516        283    10       51     10     52           61                9
     517        102    13       51     10     52           61                9
     518        700    12       51     10     52           61                9
     519        420    11       51     10     52           61                9
     520       1115    11       51     10     52           61                9
     521       1843    10       51     10     52           61                9
     522       1881    10       51     10     52           61                9
     523       2138     9       51     10     52           61                9
     524       2320    12       51     10     52           61                9
     525        712    10       51     10     52           61                9
     526       1130    13       51     10     52           61                9
     527       1714    13       51     10     52           61                9
     528       2345    11       51     10     52           61                9
     529       1814    13       51     10     52           61                9
     530        832    12       51     10     52           61                9
     531        927    14       51     10     52           61                9
     532          9     9       51     10     52           61                9
     533        510    12       51     10     52           61                9
     534       1303    13       51     10     52           61                9
     535        996    12       51     10     52           61                9
     536       2151    12       51     10     52           61                9
     537       2160    12       51     10     52           61                9
     538       2228    11       51     10     52           61                9
     539        271    11       51     10     52           61                9
     540       1285    13       51     10     52           61                9
     541       1281    13       51     10     52           61                9
     542        660    12       51     10     52           61                9
     543        643    12       51     10     52           61                9
     544       2060    11       51     10     52           61                9
     545        508    13       51     10     52           61                9
     546        891    13       51     10     52           61                9
     547       1079    12       51     10     52           61                9
     548       1559    12       51     10     52           61                9
     549       1011    12       51     10     52           61                9
     550        429     9       51     10     52           61                9
     551        258    10       51     10     52           61                9
     552        739    10       51     10     52           61                9
     553       2061    11       51     10     52           61                9
     554       1542    13       51     10     52           61                9
     555       1068    12       51     10     52           61                9
     556       1151    13       51     10     52           61                9
     557       1148    15       51     10     52           61                9
     558       2271    15       51     10     52           61                9
     559        536    10       51     10     52           61                9
     560        393    12       51     10     52           61                9
     561       1162    13       51     10     52           61                9
     562       2127    10       51     10     52           61                9
     563       2201    12       51     10     52           61                9
     564       1517    12       51     10     52           61                9
     565       1762    12       51     10     52           61                9
     566       1444    11       51     10     52           61                9
     567       1039    12       51     10     52           61                9
     568        958    13       51     10     52           61                9
     569       1166    14       51     10     52           61                9
     570        992    13       51     10     52           61                9
     571        231    10       51     10     52           61                9
     572       1872    12       51     10     52           61                9
     573       1936    11       51     10     52           61                9
     574       1716    14       51     10     52           61                9
     575       1710    13       51     10     52           61                9
     576        150    11       51     10     52           61                9
     577       2073    11       51     10     52           61                9
     578       1701    12       51     10     52           61                9
     579       2102    11       51     10     52           61                9
     580       2104    10       51     10     52           61                9
     581        575    12       51     10     52           61                9
     582       1842    10       51     10     52           61                9
     583       2119    10       51     10     52           61                9
     584        193    12       51     10     52           61                9
     585       1847    10       51     10     52           61                9
     586       1836     9       51     10     52           61                9
     587       1909    12       51     10     52           61                9
     588        922    14       51     10     52           61                9
     589        919    14       51     10     52           61                9
     590         16     9       51     10     52           61                9
     591        743    10       51     10     52           61                9
     592        656    10       51     10     52           61                9
     593        548    11       51     10     52           61                9
     594        556    11       51     10     52           61                9
     595       2268    14       51     10     52           61                9
     596         28     9       51     10     52           61                9
     597       1296    13       51     10     52           61                9
     598       1282    13       51     10     52           61                9
     599        722    11       51     10     52           61                9
     600       1705    11       51     10     52           61                9
     601       1898    13       51     10     52           61                9
     602       1901    13       51     10     52           61                9
     603       1097    11       51     10     52           61                9
     604       1091    11       51     10     52           61                9
     605       1129    13       51     10     52           61                9
     606        844    14       51     10     52           61                9
     607        711    11       51     10     52           61                9
     608        425    12       51     10     52           61                9
     609       1674    12       51     10     52           61                9
     610       1678    11       51     10     52           61                9
     611        266    13       51     10     52           61                9
     612        772    10       51     10     52           61                9
     613       1050    12       51     10     52           61                9
     614       2143    10       51     10     52           61                9
     615       1041    10       51     10     52           61                9
     616       1376    12       51     10     52           61                9
     617       1424    13       51     10     52           61                9
     618       1756    11       51     10     52           61                9
     619        752    12       51     10     52           61                9
     620       1868    12       51     10     52           61                9
     621       1873    12       51     10     52           61                9
     622       2103    11       51     10     52           61                9
     623       1485    10       51     10     52           61                9
     624       1487    10       51     10     52           61                9
     625        307    12       51     10     52           61                9
     626       1315    13       51     10     52           61                9
     627       1317    13       51     10     52           61                9
     628       1217    13       51     10     52           61                9
     629       1628    13       51     10     52           61                9
     630       2131    11       51     10     52           61                9
     631        606    14       51     10     52           61                9
     632        608    12       51     10     52           61                9
     633        653    13       51     10     52           61                9
     634       2203    12       51     10     52           61                9
     635        993    13       51     10     52           61                9
     636         51    13       51     10     52           61                9
     637         46    13       51     10     52           61                9
     638        872    13       51     10     52           61                9
     639       2170    12       51     10     52           61                9
     640       2005    11       51     10     52           61                9
     641       1991    12       51     10     52           61                9
     642       1575    12       51     10     52           61                9
     643        465    10       51     10     52           61                9
     644        204    11       51     10     52           61                9
     645       1388    12       51     10     52           61                9
     646       2154    12       51     10     52           61                9
     647        290    11       51     10     52           61                9
     648       1804    12       51     10     52           61                9
     649       1073    11       51     10     52           61                9
     650       1540    12       51     10     52           61                9
     651       1867    12       51     10     52           61                9
     652       2117    10       51     10     52           61                9
     653       2285    11       51     10     52           61                9
     654       2295    11       51     10     52           61                9
     655        693    10       51     10     52           61                9
     656        105    12       51     10     52           61                9
     657        112    12       51     10     52           61                9
     658       1928    12       51     10     52           61                9
     659       1923    10       51     10     52           61                9
     660       1054    11       51     10     52           61                9
     661       1055    11       51     10     52           61                9
     662       1743    11       51     10     52           61                9
     663       1767    12       51     10     52           61                9
     664       1854    10       51     10     52           61                9
     665       2115    11       51     10     52           61                9
     666       2116    11       51     10     52           61                9
     667        665    11       51     10     52           61                9
     668       1036    11       51     10     52           61                9
     669        951    14       51     10     52           61                9
     670       1469     8       51     10     52           61                9
     671       1471     8       51     10     52           61                9
     672       1300    15       51     10     52           61                9
     673       1344    12       51     10     52           61                9
     674        827    13       51     10     52           61                9
     675        134    13       51     10     52           61                9
     676       2053    11       51     10     52           61                9
     677       2216    12       51     10     52           61                9
     678        301    12       51     10     52           61                9
     679        374    13       51     10     52           61                9
     680       1155    13       51     10     52           61                9
     681        553    11       62     10     63           72                8
     682         50    13       62     10     63           72                8
     683        714    10       62     10     63           72                8
     684        963    14       62     10     63           72                8
     685       1566    11       62     10     63           72                8
     686        194    11       62     10     63           72                8
     687       1595    12       62     10     63           72                8
     688       1235    13       62     10     63           72                8
     689       1014    13       62     10     63           72                8
     690       1803    12       62     10     63           72                8
     691       1689    12       62     10     63           72                8
     692       1684    12       62     10     63           72                8
     693       2233    11       62     10     63           72                8
     694        590    12       62     10     63           72                8
     695        504    13       62     10     63           72                8
     696       1902    13       62     10     63           72                8
     697       1366    13       62     10     63           72                8
     698        853    11       62     10     63           72                8
     699       1996    12       62     10     63           72                8
     700        777    11       62     10     63           72                8
     701       1372    12       62     10     63           72                8
     702        106    12       62     10     63           72                8
     703        415    13       62     10     63           72                8
     704       1106    11       62     10     63           72                8
     705       1110    12       62     10     63           72                8
     706       1111    12       62     10     63           72                8
     707        309    13       62     10     63           72                8
     708        740    10       62     10     63           72                8
     709        169    12       62     10     63           72                8
     710        574    12       62     10     63           72                8
     711        918    14       62     10     63           72                8
     712        444    10       62     10     63           72                8
     713        502    12       62     10     63           72                8
     714       1969    11       62     10     63           72                8
     715        217    13       62     10     63           72                8
     716        994    12       62     10     63           72                8
     717        201    11       62     10     63           72                8
     718       2133    12       62     10     63           72                8
     719       2207    11       62     10     63           72                8
     720        118    11       62     10     63           72                8
     721        926    14       62     10     63           72                8
     722        635    14       62     10     63           72                8
     723        322    13       62     10     63           72                8
     724        142    11       62     10     63           72                8
     725       1325    12       62     10     63           72                8
     726       1457    10       62     10     63           72                8
     727        441    10       62     10     63           72                8
     728        817    12       62     10     63           72                8
     729        133    13       62     10     63           72                8
     730        331    13       62     10     63           72                8
     731        249    10       62     10     63           72                8
     732        250    10       62     10     63           72                8
     733       1718    12       62     10     63           72                8
     734        865    13       62     10     63           72                8
     735        820    12       62     10     63           72                8
     736       1318    13       62     10     63           72                8
     737       1771    13       62     10     63           72                8
     738       1161    13       62     10     63           72                8
     739        607    13       62     10     63           72                8
     740        873    13       62     10     63           72                8
     741       1790    12       62     10     63           72                8
     742        840    13       62     10     63           72                8
     743       2278    13       62     10     63           72                8
     744        658    11       62     10     63           72                8
     745       1078    12       62     10     63           72                8
     746        343    12       62     10     63           72                8
     747        877    13       62     10     63           72                8
     748       1661    11       62     10     63           72                8
     749       1218    13       62     10     63           72                8
     750        375    13       62     10     63           72                8
     751       1987    13       62     10     63           72                8
     752       1135    13       62     10     63           72                8
     753        367    13       62     10     63           72                8
     754        365    12       62     10     63           72                8
     755       1067    12       62     10     63           72                8
     756       2273    14       62     10     63           72                8
     757       2126    11       62     10     63           72                8
     758       1795    12       62     10     63           72                8
     759       1516    12       62     10     63           72                8
     760       1580    12       62     10     63           72                8
     761       2218    13       62     10     63           72                8
     762       1488    10       62     10     63           72                8
     763        547    11       62     10     63           72                8
     764        552    12       62     10     63           72                8
     765        551    12       62     10     63           72                8
     766       2161    12       62     10     63           72                8
     767        627    14       62     10     63           72                8
     768        621    13       62     10     63           72                8
     769        432    10       62     10     63           72                8
     770       1365    13       62     10     63           72                8
     771        202    11       62     10     63           72                8
     772       2157    12       62     10     63           72                8
     773         17     9       62     10     63           72                8
     774        234    11       62     10     63           72                8
     775       1671    12       62     10     63           72                8
     776       1677    11       62     10     63           72                8
     777       1574    13       62     10     63           72                8
     778       1105    11       62     10     63           72                8
     779       1108    11       62     10     63           72                8
     780       1934    10       62     10     63           72                8
     781       1717    14       62     10     63           72                8
     782       1711    12       62     10     63           72                8
     783       1200    15       62     10     63           72                8
     784       2294    11       62     10     63           72                8
     785         54    13       62     10     63           72                8
     786         61    10       62     10     63           72                8
     787         57    11       62     10     63           72                8
     788       2007    11       62     10     63           72                8
     789       1499    12       62     10     63           72                8
     790        914    13       62     10     63           72                8
     791        913    13       62     10     63           72                8
     792       1114    11       62     10     63           72                8
     793       1422    13       62     10     63           72                8
     794        756    10       62     10     63           72                8
     795       2167    12       62     10     63           72                8
     796       2166    12       62     10     63           72                8
     797       1493     8       62     10     63           72                8
     798       1946    11       62     10     63           72                8
     799       2348    12       62     10     63           72                8
     800       1156    13       62     10     63           72                8
     801       1812    12       62     10     63           72                8
     802        834    13       62     10     63           72                8
     803         13    11       62     10     63           72                8
     804       2150    12       62     10     63           72                8
     805       2265    13       62     10     63           72                8
     806        661    12       62     10     63           72                8
     807       1964    11       62     10     63           72                8
     808       2064    12       62     10     63           72                8
     809        498    13       62     10     63           72                8
     810        499    13       62     10     63           72                8
     811        799    11       62     10     63           72                8
     812        315    12       62     10     63           72                8
     813        316    12       62     10     63           72                8
     814        320    13       62     10     63           72                8
     815        319    13       62     10     63           72                8
     816       1042    10       62     10     63           72                8
     817       1076    11       62     10     63           72                8
     818       1430    11       62     10     63           72                8
     819       1887    11       62     10     63           72                8
     820       1892    13       62     10     63           72                8
     821        339    12       62     10     63           72                8
     822        340    12       62     10     63           72                8
     823       1013    13       62     10     63           72                8
     824        431    10       62     10     63           72                8
     825        767    12       62     10     63           72                8
     826        893    12       62     10     63           72                8
     827       2047    12       62     10     63           72                8
     828       1527    11       62     10     63           72                8
     829       1347    13       62     10     63           72                8
     830       1742    11       62     10     63           72                8
     831       1074    11       62     10     63           72                8
     832       2158    12       62     10     63           72                8
     833       2129    10       62     10     63           72                8
     834        171    11       62     10     63           72                8
     835        170    12       62     10     63           72                8
     836       2106    10       62     10     63           72                8
     837       2110    12       62     10     63           72                8
     838        568    11       62     10     63           72                8
     839        650    12       62     10     63           72                8
     840        391    11       62     10     63           72                8
     841        524    11       62     10     63           72                8
     842       1170    15       62     10     63           72                8
     843       2125    11       62     10     63           72                8
     844       2196     9       62     10     63           72                8
     845       1514    12       62     10     63           72                8
     846       1768    12       62     10     63           72                8
     847       1611    12       62     10     63           72                8
     848        235     9       62     10     63           72                8
     849        137    12       62     10     63           72                8
     850        846    14       62     10     63           72                8
     851       1666    12       62     10     63           72                8
     852       2214    12       62     10     63           72                8
     853       1690    12       62     10     63           72                8
     854        577    12       62     10     63           72                8
     855       1835     9       62     10     63           72                8
     856       1479     9       62     10     63           72                8
     857       1314    13       62     10     63           72                8
     858       1598    11       62     10     63           72                8
     859       2010    10       62     10     63           72                8
     860       2011    10       62     10     63           72                8
     861       1306    15       62     10     63           72                8
     862       1298    14       62     10     63           72                8
     863        802    12       62     10     63           72                8
     864        804    13       62     10     63           72                8
     865        924    13       62     10     63           72                8
     866       1400    10       62     10     63           72                8
     867       1143    14       62     10     63           72                8
     868        330    13       62     10     63           72                8
     869       2030    12       62     10     63           72                8
     870       2031    12       62     10     63           72                8
     871        543    10       62     10     63           72                8
     872        540     9       62     10     63           72                8
     873       1307    15       62     10     63           72                8
     874        734    11       62     10     63           72                8
     875       2342    11       62     10     63           72                8
     876       1358    13       62     10     63           72                8
     877       1903    12       62     10     63           72                8
     878       1094    12       62     10     63           72                8
     879       1538    13       62     10     63           72                8
     880       1501    11       62     10     63           72                8
     881        847    14       62     10     63           72                8
     882        419    12       62     10     63           72                8
     883        776    12       62     10     63           72                8
     884        233    11       62     10     63           72                8
     885       1290    12       62     10     63           72                8
     886       1995    12       62     10     63           72                8
     887       1998    12       62     10     63           72                8
     888       1999    12       62     10     63           72                8
     889       1425    13       62     10     63           72                8
     890        942    12       62     10     63           72                8
     891         74    10       62     10     63           72                8
     892       1005    12       62     10     63           72                8
     893       1337    12       62     10     63           72                8
     894       1746    10       62     10     63           72                8
     895       2231    12       62     10     63           72                8
     896        997    12       62     10     63           72                8
     897       1960    12       62     10     63           72                8
     898       2076    10       62     10     63           72                8
     899       2169    12       62     10     63           72                8
     900       1852     9       62     10     63           72                8
     901       2018    11       62     10     63           72                8
     902       1418    14       62     10     63           72                8
     903       1117    11       62     10     63           72                8
     904       1118    11       62     10     63           72                8
     905       1606    12       62     10     63           72                8
     906       1361    14       62     10     63           72                8
     907       2317    11       62     10     63           72                8
     908       2319    12       62     10     63           72                8
     909        219    12       62     10     63           72                8
     910        214    12       62     10     63           72                8
     911        670    11       62     10     63           72                8
     912        639    14       62     10     63           72                8
     913        640    14       62     10     63           72                8
     914       1495     9       62     10     63           72                8
     915        402    10       62     10     63           72                8
     916       2200    12       62     10     63           72                8
     917       2206    11       62     10     63           72                8
     918       1794    13       62     10     63           72                8
     919       1635    13       62     10     63           72                8
     920       1223    12       62     10     63           72                8
     921        505    13       62     10     63           72                8
     922       1856    11       62     10     63           72                8
     923       2280    13       62     10     63           72                8
     924       2283    14       62     10     63           72                8
     925       2286    11       62     10     63           72                8
     926       1033    11       62     10     63           72                8
     927       1292    13       62     10     63           72                8
     928       1443    12       62     10     63           72                8
     929       1201    14       62     10     63           72                8
     930        769    11       73      9     74           82                8
     931       1592    13       73      9     74           82                8
     932       1004    12       73      9     74           82                8
     933        282    11       73      9     74           82                8
     934        496    13       73      9     74           82                8
     935       1560    12       73      9     74           82                8
     936        567    11       73      9     74           82                8
     937       1385    12       73      9     74           82                8
     938        464    11       73      9     74           82                8
     939        423    11       73      9     74           82                8
     940       1259    11       73      9     74           82                8
     941       1925    11       73      9     74           82                8
     942        605    14       73      9     74           82                8
     943       1897    13       73      9     74           82                8
     944       1979    12       73      9     74           82                8
     945        445    10       73      9     74           82                8
     946         59    12       73      9     74           82                8
     947        289    11       73      9     74           82                8
     948        691    11       73      9     74           82                8
     949        835    13       73      9     74           82                8
     950       2066    11       73      9     74           82                8
     951        892    13       73      9     74           82                8
     952        310    13       73      9     74           82                8
     953        641    13       73      9     74           82                8
     954       1323    14       73      9     74           82                8
     955       1744    10       73      9     74           82                8
     956       1413    12       73      9     74           82                8
     957       1961    12       73      9     74           82                8
     958       2032    11       73      9     74           82                8
     959       2141    11       73      9     74           82                8
     960       1703    13       73      9     74           82                8
     961         98    13       73      9     74           82                8
     962        943    12       73      9     74           82                8
     963       1429    12       73      9     74           82                8
     964        645    13       73      9     74           82                8
     965        646    13       73      9     74           82                8
     966        298    11       73      9     74           82                8
     967        775    12       73      9     74           82                8
     968        394    12       73      9     74           82                8
     969       1761    12       73      9     74           82                8
     970       2042    13       73      9     74           82                8
     971       1284    13       73      9     74           82                8
     972        818    12       73      9     74           82                8
     973         11    10       73      9     74           82                8
     974        542    10       73      9     74           82                8
     975         26     9       73      9     74           82                8
     976       2035    12       73      9     74           82                8
     977        805    13       73      9     74           82                8
     978        863    12       73      9     74           82                8
     979       1686    13       73      9     74           82                8
     980        821    12       73      9     74           82                8
     981       1415    13       73      9     74           82                8
     982       1442    12       73      9     74           82                8
     983       1165    14       73      9     74           82                8
     984       1747    10       73      9     74           82                8
     985       1772    13       73      9     74           82                8
     986        101    13       73      9     74           82                8
     987        220    12       73      9     74           82                8
     988        593    12       73      9     74           82                8
     989       1530    12       73      9     74           82                8
     990       1513    12       73      9     74           82                8
     991       1696    12       73      9     74           82                8
     992       1697    12       73      9     74           82                8
     993        179    10       73      9     74           82                8
     994        178    10       73      9     74           82                8
     995        333    13       73      9     74           82                8
     996       1561    11       73      9     74           82                8
     997        878    12       73      9     74           82                8
     998       1664    13       73      9     74           82                8
     999        191    13       73      9     74           82                8
    1000        724    12       73      9     74           82                8
    1001        965    13       73      9     74           82                8
    1002       1988    13       73      9     74           82                8
    1003       1990    12       73      9     74           82                8
    1004        115    12       73      9     74           82                8
    1005        530    12       73      9     74           82                8
    1006        495    13       73      9     74           82                8
    1007       2050    12       73      9     74           82                8
    1008       2051    12       73      9     74           82                8
    1009       1238    14       73      9     74           82                8
    1010        462    12       73      9     74           82                8
    1011       1610    12       73      9     74           82                8
    1012       1310    15       73      9     74           82                8
    1013       1301    15       73      9     74           82                8
    1014        620    13       73      9     74           82                8
    1015       1034    11       73      9     74           82                8
    1016        401    10       73      9     74           82                8
    1017        456    11       73      9     74           82                8
    1018       1535    13       73      9     74           82                8
    1019       1529    12       73      9     74           82                8
    1020        148    12       73      9     74           82                8
    1021         72     9       73      9     74           82                8
    1022        961    15       73      9     74           82                8
    1023       1980    11       73      9     74           82                8
    1024        418    12       73      9     74           82                8
    1025         99    13       73      9     74           82                8
    1026        692    11       73      9     74           82                8
    1027        701    12       73      9     74           82                8
    1028       2135    13       73      9     74           82                8
    1029         60    12       73      9     74           82                8
    1030       2008    11       73      9     74           82                8
    1031        426    12       73      9     74           82                8
    1032       1625    12       73      9     74           82                8
    1033       1421    13       73      9     74           82                8
    1034       1895    12       73      9     74           82                8
    1035       2204    12       73      9     74           82                8
    1036       1622    12       73      9     74           82                8
    1037       1428    12       73      9     74           82                8
    1038        710    12       73      9     74           82                8
    1039       1947    11       73      9     74           82                8
    1040       1196    13       73      9     74           82                8
    1041       1789    12       73      9     74           82                8
    1042       1809    13       73      9     74           82                8
    1043       1962    11       73      9     74           82                8
    1044        955    13       73      9     74           82                8
    1045        557    11       73      9     74           82                8
    1046       2264    14       73      9     74           82                8
    1047       1591    13       73      9     74           82                8
    1048       1593    12       73      9     74           82                8
    1049        719    11       73      9     74           82                8
    1050       1232    13       73      9     74           82                8
    1051       1233    13       73      9     74           82                8
    1052       2282    14       73      9     74           82                8
    1053       2277    13       73      9     74           82                8
    1054        270    12       73      9     74           82                8
    1055        268    14       73      9     74           82                8
    1056       2065    12       73      9     74           82                8
    1057       2333    10       73      9     74           82                8
    1058        798    11       73      9     74           82                8
    1059       1565    12       73      9     74           82                8
    1060       1564    12       73      9     74           82                8
    1061        257    10       73      9     74           82                8
    1062        764    11       73      9     74           82                8
    1063        808    12       73      9     74           82                8
    1064        807    12       73      9     74           82                8
    1065       2048    12       73      9     74           82                8
    1066        952    14       73      9     74           82                8
    1067        948    14       73      9     74           82                8
    1068       1127    12       73      9     74           82                8
    1069       1134    13       73      9     74           82                8
    1070        246    11       73      9     74           82                8
    1071        247    11       73      9     74           82                8
    1072       1258    11       73      9     74           82                8
    1073       2274    14       73      9     74           82                8
    1074       1324    14       73      9     74           82                8
    1075        116    12       73      9     74           82                8
    1076        588    14       73      9     74           82                8
    1077        587    14       73      9     74           82                8
    1078        565    10       73      9     74           82                8
    1079        531    12       73      9     74           82                8
    1080        525    11       73      9     74           82                8
    1081       1545    14       73      9     74           82                8
    1082       1544    14       73      9     74           82                8
    1083       1172    15       73      9     74           82                8
    1084        876    13       73      9     74           82                8
    1085       1454    12       73      9     74           82                8
    1086       1455    12       73      9     74           82                8
    1087       1371    12       73      9     74           82                8
    1088       1386    12       73      9     74           82                8
    1089        966    13       73      9     74           82                8
    1090       1500    12       73      9     74           82                8
    1091        138    12       73      9     74           82                8
    1092        870    12       73      9     74           82                8
    1093       1937    11       73      9     74           82                8
    1094       1709    13       73      9     74           82                8
    1095       1665    13       73      9     74           82                8
    1096       1949    11       73      9     74           82                8
    1097       2074    11       73      9     74           82                8
    1098       2226    12       73      9     74           82                8
    1099       1694    12       73      9     74           82                8
    1100       1840     9       73      9     74           82                8
    1101       1869    11       73      9     74           82                8
    1102        412    12       73      9     74           82                8
    1103        192    13       73      9     74           82                8
    1104       1846    10       73      9     74           82                8
    1105       1484    10       73      9     74           82                8
    1106       1141    13       73      9     74           82                8
    1107         14    11       73      9     74           82                8
    1108        742    10       73      9     74           82                8
    1109        324    14       73      9     74           82                8
    1110        325    14       73      9     74           82                8
    1111        558    10       73      9     74           82                8
    1112       1477    10       73      9     74           82                8
    1113       1478    10       73      9     74           82                8
    1114       1585    10       73      9     74           82                8
    1115       2263    14       73      9     74           82                8
    1116         22     8       73      9     74           82                8
    1117        725    12       73      9     74           82                8
    1118        733    12       73      9     74           82                8
    1119        732    12       73      9     74           82                8
    1120       2343    11       73      9     74           82                8
    1121        463    12       73      9     74           82                8
    1122        624    13       73      9     74           82                8
    1123       1537    13       73      9     74           82                8
    1124       1632    12       73      9     74           82                8
    1125       1640    11       73      9     74           82                8
    1126        843    14       73      9     74           82                8
    1127        709    12       73      9     74           82                8
    1128        269    14       73      9     74           82                8
    1129       2142    11       73      9     74           82                8
    1130       1378    13       73      9     74           82                8
    1131       1379    13       73      9     74           82                8
    1132        205    11       73      9     74           82                8
    1133        747    10       73      9     74           82                8
    1134        755    13       73      9     74           82                8
    1135       2153    12       73      9     74           82                8
    1136        940    11       73      9     74           82                8
    1137       1051    12       73      9     74           82                8
    1138       1199    15       73      9     74           82                8
    1139       2136    13       73      9     74           82                8
    1140       2232    12       73      9     74           82                8
    1141       1968    11       73      9     74           82                8
    1142       2111    12       73      9     74           82                8
    1143       2004    11       73      9     74           82                8
    1144       1417    14       73      9     74           82                8
    1145       1573    13       73      9     74           82                8
    1146       1605    12       73      9     74           82                8
    1147        664    11       73      9     74           82                8
    1148        228    10       73      9     74           82                8
    1149       1360    14       73      9     74           82                8
    1150        216    13       73      9     74           82                8
    1151        634    14       73      9     74           82                8
    1152       1687    13       73      9     74           82                8
    1153        149    12       73      9     74           82                8
    1154        287    10       73      9     74           82                8
    1155       1793    13       73      9     74           82                8
    1156       1623    12       73      9     74           82                8
    1157       1222    12       73      9     74           82                8
    1158       2120    10       73      9     74           82                8
    1159       2347    12       73      9     74           82                8
    1160       1889    12       73      9     74           82                8
    1161       1932    10       73      9     74           82                8
    1162       1927    12       73      9     74           82                8
    1163       1237    14       73      9     74           82                8
    1164        532    11       73      9     74           82                8
    1165       1857    11       73      9     74           82                8
    1166       2270    15       73      9     74           82                8
    1167       1038    12       73      9     74           82                8
    1168        962    15       73      9     74           82                8
    1169        954    13       73      9     74           82                8
    1170       1468     8       73      9     74           82                8
    1171       1472     8       73      9     74           82                8
    1172       1293    13       73      9     74           82                8
    1173       1309    15       73      9     74           82                8
    1174       1456    11       73      9     74           82                8
    1175       1346    13       73      9     74           82                8
    1176        829    13       73      9     74           82                8
    1177         92    13       73      9     74           82                8
    1178         91    13       73      9     74           82                8
    1179       2056    12       73      9     74           82                8
    1180       2227    12       73      9     74           82                8
```

</details>

<details><summary>Tree_Yoshino_Cherry_01_B.atree - 787 instances</summary>

```
instance owner_node depth mesh_rep levels LOD0 last_cluster coarsest_value_rule
       0        464     7        0     13      1           13               12
       1        159     7       14     12     15           26               11
       2        121     7       14     12     15           26               11
       3        857     7       14     12     15           26               11
       4       1439     6       14     12     15           26               11
       5        740     8       14     12     15           26               11
       6       1137     8       14     12     15           26               11
       7       1102    10       14     12     15           26               11
       8       1112    10       14     12     15           26               11
       9        241     9       14     12     15           26               11
      10         64     8       14     12     15           26               11
      11        951     8       14     12     15           26               11
      12       1461     8       14     12     15           26               11
      13       1310     6       14     12     15           26               11
      14        860     7       14     12     15           26               11
      15       1437     8       14     12     15           26               11
      16       1462     7       14     12     15           26               11
      17        683    10       14     12     15           26               11
      18        523     9       14     12     15           26               11
      19        736     8       14     12     15           26               11
      20        818    10       14     12     15           26               11
      21        234    10       14     12     15           26               11
      22        675     9       14     12     15           26               11
      23        491     7       14     12     15           26               11
      24        733     9       14     12     15           26               11
      25        118     8       14     12     15           26               11
      26       1132     7       14     12     15           26               11
      27       1210     8       14     12     15           26               11
      28       1497     8       14     12     15           26               11
      29        794    10       14     12     15           26               11
      30        575    11       14     12     15           26               11
      31        350    10       14     12     15           26               11
      32        485     9       14     12     15           26               11
      33       1212     7       14     12     15           26               11
      34        730    10       14     12     15           26               11
      35       1383     6       14     12     15           26               11
      36        144     9       14     12     15           26               11
      37       1129    10       14     12     15           26               11
      38          6     6       14     12     15           26               11
      39        116    10       14     12     15           26               11
      40       1046     8       14     12     15           26               11
      41        833    11       14     12     15           26               11
      42         61     6       14     12     15           26               11
      43       1045     9       14     12     15           26               11
      44        484     9       14     12     15           26               11
      45       1035     8       14     12     15           26               11
      46         27     7       14     12     15           26               11
      47        490     7       14     12     15           26               11
      48         76     7       14     12     15           26               11
      49        747     9       14     12     15           26               11
      50       1185     6       14     12     15           26               11
      51        737     8       14     12     15           26               11
      52        316     8       14     12     15           26               11
      53       1349     6       14     12     15           26               11
      54       1177     7       14     12     15           26               11
      55       1330     6       14     12     15           26               11
      56        120     7       14     12     15           26               11
      57        487     8       14     12     15           26               11
      58       1143     6       14     12     15           26               11
      59       1568     9       27     12     28           39               10
      60        974    10       27     12     28           39               10
      61        173     9       27     12     28           39               10
      62       1569     9       27     12     28           39               10
      63        957    11       27     12     28           39               10
      64       1034    10       27     12     28           39               10
      65       1062    12       27     12     28           39               10
      66       1113     9       27     12     28           39               10
      67       1424     9       27     12     28           39               10
      68       1043    10       27     12     28           39               10
      69       1534     8       27     12     28           39               10
      70        355    10       27     12     28           39               10
      71        830    11       27     12     28           39               10
      72       1438     8       27     12     28           39               10
      73        960    10       27     12     28           39               10
      74        854     9       27     12     28           39               10
      75        155     7       27     12     28           39               10
      76        863     9       27     12     28           39               10
      77       1125     9       27     12     28           39               10
      78       1194     9       27     12     28           39               10
      79       1052    10       27     12     28           39               10
      80       1544     7       27     12     28           39               10
      81        959    10       27     12     28           39               10
      82       1549     8       27     12     28           39               10
      83        821    10       27     12     28           39               10
      84        375     9       27     12     28           39               10
      85       1406     9       27     12     28           39               10
      86       1422     8       27     12     28           39               10
      87       1374     8       27     12     28           39               10
      88        176     9       27     12     28           39               10
      89        488     8       27     12     28           39               10
      90        308     9       27     12     28           39               10
      91        880    10       27     12     28           39               10
      92       1566     8       27     12     28           39               10
      93        867    11       27     12     28           39               10
      94       1535     8       27     12     28           39               10
      95        945    10       27     12     28           39               10
      96        835    10       27     12     28           39               10
      97        572    10       27     12     28           39               10
      98       1124    10       27     12     28           39               10
      99        235    10       27     12     28           39               10
     100       1468    10       27     12     28           39               10
     101       1118    11       27     12     28           39               10
     102        817    11       27     12     28           39               10
     103        954    10       27     12     28           39               10
     104        128     8       27     12     28           39               10
     105        258     8       27     12     28           39               10
     106       1457     7       27     12     28           39               10
     107        376     9       27     12     28           39               10
     108        215     9       27     12     28           39               10
     109        805    10       27     12     28           39               10
     110       1355     7       27     12     28           39               10
     111       1542     7       27     12     28           39               10
     112        352     9       27     12     28           39               10
     113        240     9       27     12     28           39               10
     114       1127     9       27     12     28           39               10
     115       1078    11       27     12     28           39               10
     116        797    11       27     12     28           39               10
     117       1484    10       27     12     28           39               10
     118        650     8       27     12     28           39               10
     119       1571     7       27     12     28           39               10
     120         58     8       27     12     28           39               10
     121       1033    10       27     12     28           39               10
     122        682    10       27     12     28           39               10
     123       1135     9       27     12     28           39               10
     124        933    11       27     12     28           39               10
     125        589    11       27     12     28           39               10
     126        688     9       27     12     28           39               10
     127        318     9       27     12     28           39               10
     128       1039     8       27     12     28           39               10
     129       1486     9       27     12     28           39               10
     130        237    10       27     12     28           39               10
     131       1426     7       27     12     28           39               10
     132        579    12       27     12     28           39               10
     133        175     9       27     12     28           39               10
     134       1572     7       27     12     28           39               10
     135        314     8       27     12     28           39               10
     136       1190     8       27     12     28           39               10
     137        832    11       27     12     28           39               10
     138       1044    10       27     12     28           39               10
     139        286     9       27     12     28           39               10
     140        127     8       27     12     28           39               10
     141        975     9       27     12     28           39               10
     142       1213     7       27     12     28           39               10
     143       1498     8       27     12     28           39               10
     144       1130    10       27     12     28           39               10
     145       1540     8       27     12     28           39               10
     146        354    10       27     12     28           39               10
     147        949     9       27     12     28           39               10
     148       1217     8       27     12     28           39               10
     149         57     9       27     12     28           39               10
     150       1532     9       27     12     28           39               10
     151       1136     9       27     12     28           39               10
     152        238    10       27     12     28           39               10
     153       1541     8       27     12     28           39               10
     154        855     9       27     12     28           39               10
     155        739     8       27     12     28           39               10
     156       1460     8       27     12     28           39               10
     157       1545     7       27     12     28           39               10
     158        956    11       27     12     28           39               10
     159       1031     9       27     12     28           39               10
     160        856     8       27     12     28           39               10
     161       1228     8       27     12     28           39               10
     162       1435     8       27     12     28           39               10
     163       1090    13       27     12     28           39               10
     164       1402     8       27     12     28           39               10
     165        881     9       27     12     28           39               10
     166        865    10       27     12     28           39               10
     167         51    10       27     12     28           39               10
     168        156     7       27     12     28           39               10
     169        218    11       27     12     28           39               10
     170       1191     8       27     12     28           39               10
     171        820    10       27     12     28           39               10
     172       1531     9       27     12     28           39               10
     173        110    11       40     10     41           50                9
     174       1557    11       51     10     52           61                9
     175        117     9       51     10     52           61                9
     176       1478    11       51     10     52           61                9
     177        674    11       51     10     52           61                9
     178       1006    13       51     10     52           61                9
     179       1108    12       51     10     52           61                9
     180       1525    11       51     10     52           61                9
     181       1106    11       51     10     52           61                9
     182        150    13       51     10     52           61                9
     183       1070    15       51     10     52           61                9
     184       1200    13       51     10     52           61                9
     185         36    11       51     10     52           61                9
     186        895    14       51     10     52           61                9
     187        889    12       51     10     52           61                9
     188        608    11       51     10     52           61                9
     189        655    12       51     10     52           61                9
     190        417    12       51     10     52           61                9
     191        407    11       51     10     52           61                9
     192        948    11       51     10     52           61                9
     193       1494    12       51     10     52           61                9
     194       1495    10       51     10     52           61                9
     195       1553    11       51     10     52           61                9
     196        816    13       51     10     52           61                9
     197        901    12       51     10     52           61                9
     198       1416    11       51     10     52           61                9
     199       1405     9       51     10     52           61                9
     200       1418    10       51     10     52           61                9
     201        505    11       51     10     52           61                9
     202       1369    11       51     10     52           61                9
     203        166    12       51     10     52           61                9
     204        222    13       51     10     52           61                9
     205        687    10       51     10     52           61                9
     206        721    14       51     10     52           61                9
     207         91    10       51     10     52           61                9
     208         92    10       51     10     52           61                9
     209        658    13       51     10     52           61                9
     210        615    12       51     10     52           61                9
     211        401    10       51     10     52           61                9
     212        339    13       51     10     52           61                9
     213        348    14       51     10     52           61                9
     214        761    13       51     10     52           61                9
     215        711    12       51     10     52           61                9
     216        725    13       51     10     52           61                9
     217        726    13       51     10     52           61                9
     218        102    10       51     10     52           61                9
     219        970    12       51     10     52           61                9
     220        918    16       51     10     52           61                9
     221        183    11       51     10     52           61                9
     222       1508    12       51     10     52           61                9
     223       1522    12       51     10     52           61                9
     224        275    12       51     10     52           61                9
     225        276    11       51     10     52           61                9
     226        547    13       51     10     52           61                9
     227        545    13       51     10     52           61                9
     228        226    14       51     10     52           61                9
     229        224    13       51     10     52           61                9
     230        459    11       51     10     52           61                9
     231        479    10       51     10     52           61                9
     232       1101    13       51     10     52           61                9
     233        988    15       51     10     52           61                9
     234        755    13       51     10     52           61                9
     235        704    12       51     10     52           61                9
     236        611    12       51     10     52           61                9
     237       1245    10       51     10     52           61                9
     238       1378    10       51     10     52           61                9
     239       1554    11       51     10     52           61                9
     240        693    11       51     10     52           61                9
     241        699    13       51     10     52           61                9
     242         31     9       51     10     52           61                9
     243       1016    13       51     10     52           61                9
     244       1387     9       51     10     52           61                9
     245        847    13       51     10     52           61                9
     246        849    13       51     10     52           61                9
     247        132    10       51     10     52           61                9
     248        997    13       51     10     52           61                9
     249        567    13       51     10     52           61                9
     250        441    12       51     10     52           61                9
     251        293    10       51     10     52           61                9
     252        295    10       51     10     52           61                9
     253        319     9       51     10     52           61                9
     254        521    13       51     10     52           61                9
     255        604    11       51     10     52           61                9
     256        587    12       51     10     52           61                9
     257       1506    12       51     10     52           61                9
     258        333    11       51     10     52           61                9
     259       1223    11       51     10     52           61                9
     260       1027    11       51     10     52           61                9
     261       1024    12       51     10     52           61                9
     262        512    12       51     10     52           61                9
     263        520    13       51     10     52           61                9
     264        399    11       51     10     52           61                9
     265        765    12       51     10     52           61                9
     266        769    14       51     10     52           61                9
     267        182    11       51     10     52           61                9
     268        213    11       51     10     52           61                9
     269        324    10       51     10     52           61                9
     270        327    12       51     10     52           61                9
     271        312    11       51     10     52           61                9
     272        313    10       51     10     52           61                9
     273       1181     9       51     10     52           61                9
     274       1179     8       51     10     52           61                9
     275        455    10       51     10     52           61                9
     276         46    10       51     10     52           61                9
     277         68    10       51     10     52           61                9
     278         74    11       51     10     52           61                9
     279        400    11       51     10     52           61                9
     280        846    13       51     10     52           61                9
     281        623    12       51     10     52           61                9
     282        666    13       51     10     52           61                9
     283        270    11       51     10     52           61                9
     284        253    10       51     10     52           61                9
     285        138    11       51     10     52           61                9
     286        141    12       51     10     52           61                9
     287        142    10       51     10     52           61                9
     288        868    11       51     10     52           61                9
     289       1246    10       51     10     52           61                9
     290       1521    12       51     10     52           61                9
     291       1517    14       51     10     52           61                9
     292       1489    11       51     10     52           61                9
     293       1038     8       51     10     52           61                9
     294        422    10       51     10     52           61                9
     295       1001    15       51     10     52           61                9
     296       1446     9       51     10     52           61                9
     297        229    11       51     10     52           61                9
     298        248     9       51     10     52           61                9
     299         14     8       51     10     52           61                9
     300         22     9       51     10     52           61                9
     301        897    13       51     10     52           61                9
     302        905    11       51     10     52           61                9
     303        924    15       51     10     52           61                9
     304        941    13       51     10     52           61                9
     305       1259    11       51     10     52           61                9
     306        443    10       51     10     52           61                9
     307        686    10       51     10     52           61                9
     308         56    11       51     10     52           61                9
     309        386    10       51     10     52           61                9
     310        630    12       51     10     52           61                9
     311       1505    12       51     10     52           61                9
     312       1170    10       51     10     52           61                9
     313       1174     9       51     10     52           61                9
     314       1058    14       51     10     52           61                9
     315       1066    14       51     10     52           61                9
     316        210    12       51     10     52           61                9
     317       1514    13       51     10     52           61                9
     318        894    14       51     10     52           61                9
     319        888    12       51     10     52           61                9
     320        898    13       51     10     52           61                9
     321        661    13       51     10     52           61                9
     322        670    15       51     10     52           61                9
     323        657    13       51     10     52           61                9
     324        703    12       51     10     52           61                9
     325        728    13       51     10     52           61                9
     326       1254    12       51     10     52           61                9
     327       1278    11       51     10     52           61                9
     328        302    10       51     10     52           61                9
     329        365    11       51     10     52           61                9
     330        370    13       51     10     52           61                9
     331        648    12       51     10     52           61                9
     332       1335     8       51     10     52           61                9
     333       1334     8       51     10     52           61                9
     334       1342    10       51     10     52           61                9
     335       1344    10       51     10     52           61                9
     336       1348     8       51     10     52           61                9
     337        989    15       51     10     52           61                9
     338        926    13       51     10     52           61                9
     339        942    13       51     10     52           61                9
     340        930    13       51     10     52           61                9
     341       1166     9       51     10     52           61                9
     342       1155    10       51     10     52           61                9
     343       1162    10       51     10     52           61                9
     344       1160    11       51     10     52           61                9
     345       1158    12       51     10     52           61                9
     346       1163    10       51     10     52           61                9
     347       1007    13       51     10     52           61                9
     348        992    14       51     10     52           61                9
     349        804    13       51     10     52           61                9
     350       1316     8       51     10     52           61                9
     351       1321    10       51     10     52           61                9
     352       1328    10       51     10     52           61                9
     353       1326    10       51     10     52           61                9
     354       1329    10       51     10     52           61                9
     355        267    11       51     10     52           61                9
     356         89    11       51     10     52           61                9
     357         86    11       51     10     52           61                9
     358        115    12       51     10     52           61                9
     359        114    13       51     10     52           61                9
     360        113    13       51     10     52           61                9
     361       1297     8       51     10     52           61                9
     362       1396    10       51     10     52           61                9
     363       1412    12       51     10     52           61                9
     364       1419    10       51     10     52           61                9
     365       1434     9       51     10     52           61                9
     366       1425     9       51     10     52           61                9
     367        460    11       51     10     52           61                9
     368        477    10       51     10     52           61                9
     369       1002    14       51     10     52           61                9
     370       1361     8       51     10     52           61                9
     371        969    12       51     10     52           61                9
     372       1152     9       51     10     52           61                9
     373        555    12       51     10     52           61                9
     374         40    13       51     10     52           61                9
     375        344    14       51     10     52           61                9
     376        153    11       51     10     52           61                9
     377       1377    10       51     10     52           61                9
     378       1242    10       51     10     52           61                9
     379       1208    13       51     10     52           61                9
     380       1197    11       51     10     52           61                9
     381       1202    12       51     10     52           61                9
     382       1526    11       51     10     52           61                9
     383        202    13       62     10     63           72                8
     384        171    12       62     10     63           72                8
     385       1120    12       62     10     63           72                8
     386        841    14       62     10     63           72                8
     387       1432    10       62     10     63           72                8
     388        594    13       62     10     63           72                8
     389        828    13       62     10     63           72                8
     390       1067    14       62     10     63           72                8
     391        208    14       62     10     63           72                8
     392       1308     8       62     10     63           72                8
     393       1393     9       62     10     63           72                8
     394        668    14       62     10     63           72                8
     395        633    13       62     10     63           72                8
     396        481    11       62     10     63           72                8
     397        717    13       62     10     63           72                8
     398        879    12       62     10     63           72                8
     399       1472    12       62     10     63           72                8
     400        664    14       62     10     63           72                8
     401       1529    11       62     10     63           72                8
     402        196    12       62     10     63           72                8
     403        916    15       62     10     63           72                8
     404        914    14       62     10     63           72                8
     405        614    12       62     10     63           72                8
     406        303     9       62     10     63           72                8
     407        471    11       62     10     63           72                8
     408        710    13       62     10     63           72                8
     409        729    13       62     10     63           72                8
     410        105    11       62     10     63           72                8
     411        931    12       62     10     63           72                8
     412        843    12       62     10     63           72                8
     413       1410    11       62     10     63           72                8
     414       1219     9       62     10     63           72                8
     415       1518    14       62     10     63           72                8
     416        781    12       62     10     63           72                8
     417       1389     8       62     10     63           72                8
     418       1447     9       62     10     63           72                8
     419        574    11       62     10     63           72                8
     420        535    12       62     10     63           72                8
     421        792    13       62     10     63           72                8
     422        793    13       62     10     63           72                8
     423        790    14       62     10     63           72                8
     424       1380    10       62     10     63           72                8
     425        462    11       62     10     63           72                8
     426       1099    15       62     10     63           72                8
     427        990    14       62     10     63           72                8
     428       1454    11       62     10     63           72                8
     429        612    12       62     10     63           72                8
     430       1209    13       62     10     63           72                8
     431        221    13       62     10     63           72                8
     432         43    11       62     10     63           72                8
     433        500    11       62     10     63           72                8
     434        680     9       62     10     63           72                8
     435       1057    14       62     10     63           72                8
     436       1061    14       62     10     63           72                8
     437        569    12       62     10     63           72                8
     438        440    12       62     10     63           72                8
     439        291    11       62     10     63           72                8
     440        292    11       62     10     63           72                8
     441        298    11       62     10     63           72                8
     442        373     9       62     10     63           72                8
     443        522    12       62     10     63           72                8
     444       1013    14       62     10     63           72                8
     445       1111    13       62     10     63           72                8
     446       1089    15       62     10     63           72                8
     447         12     8       62     10     63           72                8
     448        340    13       62     10     63           72                8
     449        349    12       62     10     63           72                8
     450       1221    10       62     10     63           72                8
     451       1225    12       62     10     63           72                8
     452       1226    12       62     10     63           72                8
     453        266    12       62     10     63           72                8
     454        100    11       62     10     63           72                8
     455       1028    11       62     10     63           72                8
     456        564    12       62     10     63           72                8
     457        829    13       62     10     63           72                8
     458        194    13       62     10     63           72                8
     459        164    11       62     10     63           72                8
     460        538    12       62     10     63           72                8
     461       1483    12       62     10     63           72                8
     462       1559    10       62     10     63           72                8
     463       1184    10       62     10     63           72                8
     464        437    12       62     10     63           72                8
     465        456    10       62     10     63           72                8
     466         67    10       62     10     63           72                8
     467         75    10       62     10     63           72                8
     468        826    12       62     10     63           72                8
     469        643    12       62     10     63           72                8
     470        647    12       62     10     63           72                8
     471        269    11       62     10     63           72                8
     472        252    10       62     10     63           72                8
     473        134    11       62     10     63           72                8
     474        146    10       62     10     63           72                8
     475       1022    12       62     10     63           72                8
     476        972    12       62     10     63           72                8
     477       1247     9       62     10     63           72                8
     478       1233     9       62     10     63           72                8
     479        599    10       62     10     63           72                8
     480        602    12       62     10     63           72                8
     481        637    12       62     10     63           72                8
     482        642    12       62     10     63           72                8
     483        425    11       62     10     63           72                8
     484        426    11       62     10     63           72                8
     485        427    10       62     10     63           72                8
     486        463    11       62     10     63           72                8
     487        421    10       62     10     63           72                8
     488        418    12       62     10     63           72                8
     489       1012    14       62     10     63           72                8
     490       1123    13       62     10     63           72                8
     491        540    13       62     10     63           72                8
     492       1470    11       62     10     63           72                8
     493        368    12       62     10     63           72                8
     494         32     9       62     10     63           72                8
     495         26     8       62     10     63           72                8
     496        982    13       62     10     63           72                8
     497        936    13       62     10     63           72                8
     498       1239    10       62     10     63           72                8
     499        446    12       62     10     63           72                8
     500        447    12       62     10     63           72                8
     501        450    13       62     10     63           72                8
     502        452    12       62     10     63           72                8
     503        247     9       62     10     63           72                8
     504        256     9       62     10     63           72                8
     505        384     9       62     10     63           72                8
     506        620    12       62     10     63           72                8
     507        628    12       62     10     63           72                8
     508       1292     7       62     10     63           72                8
     509       1167     9       62     10     63           72                8
     510        415    12       62     10     63           72                8
     511       1074    13       62     10     63           72                8
     512       1071    15       62     10     63           72                8
     513       1072    14       62     10     63           72                8
     514        530    12       62     10     63           72                8
     515        190    13       62     10     63           72                8
     516        200    12       62     10     63           72                8
     517        206    13       62     10     63           72                8
     518        203    13       62     10     63           72                8
     519       1475    13       62     10     63           72                8
     520       1493    13       62     10     63           72                8
     521        391    10       62     10     63           72                8
     522        394    10       62     10     63           72                8
     523        892    13       62     10     63           72                8
     524        673    11       62     10     63           72                8
     525        719    13       62     10     63           72                8
     526        722    14       62     10     63           72                8
     527       1272    11       62     10     63           72                8
     528       1277    11       62     10     63           72                8
     529       1275    10       62     10     63           72                8
     530        301    10       62     10     63           72                8
     531        364    12       62     10     63           72                8
     532        517    12       62     10     63           72                8
     533        645    11       62     10     63           72                8
     534        591    12       62     10     63           72                8
     535        593    13       62     10     63           72                8
     536       1301     8       62     10     63           72                8
     537       1340    11       62     10     63           72                8
     538        405    12       62     10     63           72                8
     539        922    14       62     10     63           72                8
     540       1159    12       62     10     63           72                8
     541        983    12       62     10     63           72                8
     542       1008    12       62     10     63           72                8
     543        995    15       62     10     63           72                8
     544        787    13       62     10     63           72                8
     545        803    13       62     10     63           72                8
     546        801    13       62     10     63           72                8
     547       1290     8       62     10     63           72                8
     548       1319     9       62     10     63           72                8
     549       1325    10       62     10     63           72                8
     550        265    12       62     10     63           72                8
     551        278    11       62     10     63           72                8
     552         95    10       62     10     63           72                8
     553         88    11       62     10     63           72                8
     554         85    12       62     10     63           72                8
     555       1261    12       62     10     63           72                8
     556       1267    10       62     10     63           72                8
     557       1433    10       62     10     63           72                8
     558        438    12       62     10     63           72                8
     559        473    12       62     10     63           72                8
     560        482    11       62     10     63           72                8
     561       1014    13       62     10     63           72                8
     562       1365    10       62     10     63           72                8
     563       1364    10       62     10     63           72                8
     564       1391     8       62     10     63           72                8
     565       1368    11       62     10     63           72                8
     566       1401     8       62     10     63           72                8
     567        873    12       62     10     63           72                8
     568        947    11       62     10     63           72                8
     569        877    13       62     10     63           72                8
     570       1284     8       62     10     63           72                8
     571       1285     8       62     10     63           72                8
     572       1149    11       62     10     63           72                8
     573        557    12       62     10     63           72                8
     574         16     9       62     10     63           72                8
     575        329    13       62     10     63           72                8
     576        151    13       62     10     63           72                8
     577        548    13       62     10     63           72                8
     578       1381    10       62     10     63           72                8
     579       1206    12       62     10     63           72                8
     580       1204    11       62     10     63           72                8
     581       1201    13       62     10     63           72                8
     582        815    13       62     10     63           72                8
     583        621    12       62     10     63           72                8
     584        624    12       62     10     63           72                8
     585        671    15       62     10     63           72                8
     586       1528    11       62     10     63           72                8
     587        994    15       73      9     74           82                8
     588       1563    12       73      9     74           82                8
     589        553    13       73      9     74           82                8
     590        544    13       73      9     74           82                8
     591        775    14       73      9     74           82                8
     592       1413    12       73      9     74           82                8
     593        800    13       73      9     74           82                8
     594        585    13       73      9     74           82                8
     595        586    13       73      9     74           82                8
     596        581    13       73      9     74           82                8
     597        607    11       73      9     74           82                8
     598         84    12       73      9     74           82                8
     599        929    13       73      9     74           82                8
     600       1482    13       73      9     74           82                8
     601       1451    10       73      9     74           82                8
     602        506    11       73      9     74           82                8
     603        874    12       73      9     74           82                8
     604        789    14       73      9     74           82                8
     605        756    13       73      9     74           82                8
     606        568    13       73      9     74           82                8
     607        560    13       73      9     74           82                8
     608        559    13       73      9     74           82                8
     609        191    13       73      9     74           82                8
     610        939    14       73      9     74           82                8
     611       1122    13       73      9     74           82                8
     612       1095    16       73      9     74           82                8
     613        752    13       73      9     74           82                8
     614        912    14       73      9     74           82                8
     615        187    13       73      9     74           82                8
     616       1266    10       73      9     74           82                8
     617        274    12       73      9     74           82                8
     618        513    12       73      9     74           82                8
     619        529    12       73      9     74           82                8
     620        510    11       73      9     74           82                8
     621        534    13       73      9     74           82                8
     622        533    13       73      9     74           82                8
     623       1357     8       73      9     74           82                8
     624       1358     8       73      9     74           82                8
     625        230    11       73      9     74           82                8
     626        227    14       73      9     74           82                8
     627        332    14       73      9     74           82                8
     628       1086    15       73      9     74           82                8
     629        167    12       73      9     74           82                8
     630        172    12       73      9     74           82                8
     631        169    11       73      9     74           82                8
     632       1556    11       73      9     74           82                8
     633        696    13       73      9     74           82                8
     634        700    13       73      9     74           82                8
     635         38    12       73      9     74           82                8
     636       1000    15       73      9     74           82                8
     637        498    10       73      9     74           82                8
     638        501    11       73      9     74           82                8
     639        764    12       73      9     74           82                8
     640        776    13       73      9     74           82                8
     641        850    13       73      9     74           82                8
     642        135    11       73      9     74           82                8
     643        451    13       73      9     74           82                8
     644        297    11       73      9     74           82                8
     645        640    13       73      9     74           82                8
     646       1110    13       73      9     74           82                8
     647       1075    13       73      9     74           82                8
     648       1088    15       73      9     74           82                8
     649         11     9       73      9     74           82                8
     650         10     9       73      9     74           82                8
     651        347    14       73      9     74           82                8
     652        345    14       73      9     74           82                8
     653         98    12       73      9     74           82                8
     654         99    12       73      9     74           82                8
     655        104    11       73      9     74           82                8
     656       1025    12       73      9     74           82                8
     657        516    12       73      9     74           82                8
     658        774    14       73      9     74           82                8
     659        771    13       73      9     74           82                8
     660       1371    11       73      9     74           82                8
     661        195    13       73      9     74           82                8
     662        212    11       73      9     74           82                8
     663       1372    11       73      9     74           82                8
     664       1450    10       73      9     74           82                8
     665       1481    13       73      9     74           82                8
     666       1561    11       73      9     74           82                8
     667       1564    12       73      9     74           82                8
     668        311    11       73      9     74           82                8
     669       1241    10       73      9     74           82                8
     670       1183    10       73      9     74           82                8
     671        434    11       73      9     74           82                8
     672         47    10       73      9     74           82                8
     673         72    12       73      9     74           82                8
     674         73    12       73      9     74           82                8
     675        770    14       73      9     74           82                8
     676        839    13       73      9     74           82                8
     677        842    14       73      9     74           82                8
     678        140    12       73      9     74           82                8
     679       1021    12       73      9     74           82                8
     680        582    13       73      9     74           82                8
     681        973    12       73      9     74           82                8
     682       1270    10       73      9     74           82                8
     683       1231    10       73      9     74           82                8
     684       1232    10       73      9     74           82                8
     685        627    12       73      9     74           82                8
     686       1519    13       73      9     74           82                8
     687        503    10       73      9     74           82                8
     688        603    12       73      9     74           82                8
     689        639    13       73      9     74           82                8
     690        433    11       73      9     74           82                8
     691       1084    16       73      9     74           82                8
     692       1085    16       73      9     74           82                8
     693       1098    17       73      9     74           82                8
     694       1100    14       73      9     74           82                8
     695       1097    17       73      9     74           82                8
     696        541    13       73      9     74           82                8
     697       1456    10       73      9     74           82                8
     698       1513    13       73      9     74           82                8
     699        371    13       73      9     74           82                8
     700        331    14       73      9     74           82                8
     701        372    11       73      9     74           82                8
     702         24    10       73      9     74           82                8
     703         25    10       73      9     74           82                8
     704        904    13       73      9     74           82                8
     705        938    14       73      9     74           82                8
     706       1238    10       73      9     74           82                8
     707        732     9       73      9     74           82                8
     708        284    10       73      9     74           82                8
     709        257     9       73      9     74           82                8
     710         17     9       73      9     74           82                8
     711        250     9       73      9     74           82                8
     712         44    11       73      9     74           82                8
     713         55    12       73      9     74           82                8
     714         54    12       73      9     74           82                8
     715       1509    12       73      9     74           82                8
     716       1173    11       73      9     74           82                8
     717       1172    11       73      9     74           82                8
     718        412    14       73      9     74           82                8
     719        414    13       73      9     74           82                8
     720       1060    14       73      9     74           82                8
     721        188    13       73      9     74           82                8
     722        209    14       73      9     74           82                8
     723       1455    11       73      9     74           82                8
     724       1474    13       73      9     74           82                8
     725       1492    13       73      9     74           82                8
     726        390    10       73      9     74           82                8
     727        903    13       73      9     74           82                8
     728        663    14       73      9     74           82                8
     729       1309     8       73      9     74           82                8
     730        697    13       73      9     74           82                8
     731        708    14       73      9     74           82                8
     732        709    14       73      9     74           82                8
     733        716    13       73      9     74           82                8
     734       1295     9       73      9     74           82                8
     735       1273    11       73      9     74           82                8
     736        285    10       73      9     74           82                8
     737        363    13       73      9     74           82                8
     738        362    13       73      9     74           82                8
     739       1304    10       73      9     74           82                8
     740       1305    10       73      9     74           82                8
     741       1306     9       73      9     74           82                8
     742       1341    11       73      9     74           82                8
     743       1347    11       73      9     74           82                8
     744       1346    11       73      9     74           82                8
     745        406    12       73      9     74           82                8
     746        981    13       73      9     74           82                8
     747        925    15       73      9     74           82                8
     748        919    16       73      9     74           82                8
     749        393    10       73      9     74           82                8
     750        784    13       73      9     74           82                8
     751        783    13       73      9     74           82                8
     752       1288     9       73      9     74           82                8
     753       1289     9       73      9     74           82                8
     754       1315     8       73      9     74           82                8
     755       1322    10       73      9     74           82                8
     756        280    12       73      9     74           82                8
     757        281    12       73      9     74           82                8
     758       1296     9       73      9     74           82                8
     759       1253    12       73      9     74           82                8
     760       1257    12       73      9     74           82                8
     761       1256    12       73      9     74           82                8
     762       1264    13       73      9     74           82                8
     763       1263    13       73      9     74           82                8
     764       1388     9       73      9     74           82                8
     765       1395    10       73      9     74           82                8
     766       1415    11       73      9     74           82                8
     767        475    13       73      9     74           82                8
     768        476    13       73      9     74           82                8
     769        413    14       73      9     74           82                8
     770       1017    13       73      9     74           82                8
     771        911    14       73      9     74           82                8
     772        878    13       73      9     74           82                8
     773       1150    11       73      9     74           82                8
     774       1151    10       73      9     74           82                8
     775        563    12       73      9     74           82                8
     776        554    13       73      9     74           82                8
     777         41    13       73      9     74           82                8
     778        337    12       73      9     74           82                8
     779        152    12       73      9     74           82                8
     780        387    10       73      9     74           82                8
     781        753    13       73      9     74           82                8
     782        760    13       73      9     74           82                8
     783        758    12       73      9     74           82                8
     784        813    13       73      9     74           82                8
     785        812    13       73      9     74           82                8
     786        632    13       73      9     74           82                8
```

</details>

<details><summary>Tree_Yoshino_Cherry_01_C.atree - 618 instances</summary>

```
instance owner_node depth mesh_rep levels LOD0 last_cluster coarsest_value_rule
       0        926    11        0     10      1           10                9
       1        237     9        0     10      1           10                9
       2        817    11        0     10      1           10                9
       3        968    12        0     10      1           10                9
       4        192     8        0     10      1           10                9
       5        997    10        0     10      1           10                9
       6       1088     9        0     10      1           10                9
       7        287     9        0     10      1           10                9
       8       1181    11        0     10      1           10                9
       9        201     7        0     10      1           10                9
      10        574     9        0     10      1           10                9
      11        694    11        0     10      1           10                9
      12        559    10        0     10      1           10                9
      13         88     8        0     10      1           10                9
      14        213     8        0     10      1           10                9
      15        319     8        0     10      1           10                9
      16        935    11        0     10      1           10                9
      17        440    10        0     10      1           10                9
      18        145     7        0     10      1           10                9
      19        535    10        0     10      1           10                9
      20        780    10        0     10      1           10                9
      21        619    11        0     10      1           10                9
      22       1075     9        0     10      1           10                9
      23         75     7        0     10      1           10                9
      24        280    10        0     10      1           10                9
      25        338     8        0     10      1           10                9
      26        724     9        0     10      1           10                9
      27        770    12        0     10      1           10                9
      28        405     8        0     10      1           10                9
      29       1142    10        0     10      1           10                9
      30        881    10        0     10      1           10                9
      31       1055     9        0     10      1           10                9
      32        680    10        0     10      1           10                9
      33        691    10        0     10      1           10                9
      34        529    12        0     10      1           10                9
      35        246     8        0     10      1           10                9
      36        376     8        0     10      1           10                9
      37       1234     9        0     10      1           10                9
      38        472    10        0     10      1           10                9
      39         83     8        0     10      1           10                9
      40       1024     9        0     10      1           10                9
      41        666    11        0     10      1           10                9
      42       1143    10        0     10      1           10                9
      43         17     7        0     10      1           10                9
      44        894    12        0     10      1           10                9
      45        138     7        0     10      1           10                9
      46        837    11        0     10      1           10                9
      47        911     9        0     10      1           10                9
      48       1007    10        0     10      1           10                9
      49        627    10        0     10      1           10                9
      50       1099    10        0     10      1           10                9
      51        834    11        0     10      1           10                9
      52        478     8        0     10      1           10                9
      53        977    10        0     10      1           10                9
      54        715    10        0     10      1           10                9
      55        560    10        0     10      1           10                9
      56        149     7        0     10      1           10                9
      57          7     7        0     10      1           10                9
      58        448    10        0     10      1           10                9
      59        827    10        0     10      1           10                9
      60       1083     9        0     10      1           10                9
      61         64     8        0     10      1           10                9
      62       1168     8        0     10      1           10                9
      63        355     8        0     10      1           10                9
      64       1130     9        0     10      1           10                9
      65        437     9        0     10      1           10                9
      66        231     7        0     10      1           10                9
      67        776    11        0     10      1           10                9
      68        917    11       11     10     12           21                8
      69        916    11       11     10     12           21                8
      70        922    13       11     10     12           21                8
      71        236    10       11     10     12           21                8
      72        238     8       11     10     12           21                8
      73        823    12       11     10     12           21                8
      74        824    11       11     10     12           21                8
      75        816    11       11     10     12           21                8
      76        998    10       11     10     12           21                8
      77        188     9       11     10     12           21                8
      78        193     8       11     10     12           21                8
      79        990    11       11     10     12           21                8
      80       1087    10       11     10     12           21                8
      81        294     9       11     10     12           21                8
      82        285    10       11     10     12           21                8
      83        203     7       11     10     12           21                8
      84        901     9       11     10     12           21                8
      85        626    12       11     10     12           21                8
      86        704    12       11     10     12           21                8
      87        688    11       11     10     12           21                8
      88        689    10       11     10     12           21                8
      89        693    11       11     10     12           21                8
      90        687    11       11     10     12           21                8
      91        524    11       11     10     12           21                8
      92        103     8       11     10     12           21                8
      93         94     8       11     10     12           21                8
      94         89     8       11     10     12           21                8
      95        218     8       11     10     12           21                8
      96        212     8       11     10     12           21                8
      97        224     9       11     10     12           21                8
      98        323     8       11     10     12           21                8
      99        325     7       11     10     12           21                8
     100        320     8       11     10     12           21                8
     101        938    10       11     10     12           21                8
     102        439    10       11     10     12           21                8
     103        199     9       11     10     12           21                8
     104        146     7       11     10     12           21                8
     105        198     9       11     10     12           21                8
     106        545    11       11     10     12           21                8
     107        538    11       11     10     12           21                8
     108        531    10       11     10     12           21                8
     109        573     9       11     10     12           21                8
     110        697    10       11     10     12           21                8
     111        698    10       11     10     12           21                8
     112        580    12       11     10     12           21                8
     113        617    10       11     10     12           21                8
     114        623    11       11     10     12           21                8
     115       1068    10       11     10     12           21                8
     116       1071    10       11     10     12           21                8
     117        108     9       11     10     12           21                8
     118         78     8       11     10     12           21                8
     119         71     9       11     10     12           21                8
     120         80     7       11     10     12           21                8
     121         69     8       11     10     12           21                8
     122        281    10       11     10     12           21                8
     123        286    10       11     10     12           21                8
     124        336     9       11     10     12           21                8
     125        649    11       11     10     12           21                8
     126       1212     9       11     10     12           21                8
     127       1217    11       11     10     12           21                8
     128        758    13       11     10     12           21                8
     129        773    12       11     10     12           21                8
     130        769    12       11     10     12           21                8
     131        342     8       11     10     12           21                8
     132        408     9       11     10     12           21                8
     133        343     7       11     10     12           21                8
     134        414     9       11     10     12           21                8
     135       1140    11       11     10     12           21                8
     136       1119    11       11     10     12           21                8
     137        892    11       11     10     12           21                8
     138        896    10       11     10     12           21                8
     139        889    10       11     10     12           21                8
     140        880    10       11     10     12           21                8
     141       1053    11       11     10     12           21                8
     142       1047    11       11     10     12           21                8
     143       1051    10       11     10     12           21                8
     144       1048    11       11     10     12           21                8
     145        542    11       11     10     12           21                8
     146        675    11       11     10     12           21                8
     147        672    13       11     10     12           21                8
     148        681    10       11     10     12           21                8
     149        636    10       11     10     12           21                8
     150        639    11       11     10     12           21                8
     151        132     8       11     10     12           21                8
     152        518    10       11     10     12           21                8
     153        527    11       11     10     12           21                8
     154        511     9       11     10     12           21                8
     155        269    11       11     10     12           21                8
     156        379     8       11     10     12           21                8
     157        377     8       11     10     12           21                8
     158       1224    10       11     10     12           21                8
     159       1210    10       11     10     12           21                8
     160       1231    11       11     10     12           21                8
     161       1233    10       11     10     12           21                8
     162        392    10       11     10     12           21                8
     163        393     9       11     10     12           21                8
     164        428    10       11     10     12           21                8
     165        463     9       11     10     12           21                8
     166        466     9       11     10     12           21                8
     167        469     9       11     10     12           21                8
     168        467     9       11     10     12           21                8
     169        471    10       11     10     12           21                8
     170        112     8       11     10     12           21                8
     171        116     9       11     10     12           21                8
     172        115     9       11     10     12           21                8
     173       1194     8       11     10     12           21                8
     174       1190     9       11     10     12           21                8
     175       1014     9       11     10     12           21                8
     176       1021    11       11     10     12           21                8
     177       1016    10       11     10     12           21                8
     178       1022    11       11     10     12           21                8
     179       1039    11       11     10     12           21                8
     180       1023    10       11     10     12           21                8
     181        547     9       11     10     12           21                8
     182        654    10       11     10     12           21                8
     183        660    11       11     10     12           21                8
     184        541    11       11     10     12           21                8
     185        661    11       11     10     12           21                8
     186        544    11       11     10     12           21                8
     187        662    10       11     10     12           21                8
     188       1199     8       11     10     12           21                8
     189       1122     9       11     10     12           21                8
     190       1134    11       11     10     12           21                8
     191         26     9       11     10     12           21                8
     192         27     7       11     10     12           21                8
     193         29     7       11     10     12           21                8
     194        872    11       11     10     12           21                8
     195        878    11       11     10     12           21                8
     196        887    12       11     10     12           21                8
     197        895    12       11     10     12           21                8
     198        885    11       11     10     12           21                8
     199        262    11       11     10     12           21                8
     200        732    11       11     10     12           21                8
     201        255     9       11     10     12           21                8
     202        757    13       11     10     12           21                8
     203        813    13       11     10     12           21                8
     204        841    10       11     10     12           21                8
     205        833    12       11     10     12           21                8
     206        851    10       11     10     12           21                8
     207        862    10       11     10     12           21                8
     208        867    10       11     10     12           21                8
     209        934    11       11     10     12           21                8
     210        910    10       11     10     12           21                8
     211        904    10       11     10     12           21                8
     212        908    11       11     10     12           21                8
     213        903    10       11     10     12           21                8
     214        853    11       11     10     12           21                8
     215       1221    10       11     10     12           21                8
     216        991    11       11     10     12           21                8
     217       1002    12       11     10     12           21                8
     218        993    11       11     10     12           21                8
     219       1006    11       11     10     12           21                8
     220        994    11       11     10     12           21                8
     221        748    11       11     10     12           21                8
     222        603    12       11     10     12           21                8
     223        606    11       11     10     12           21                8
     224        614    11       11     10     12           21                8
     225        620    11       11     10     12           21                8
     226       1109    10       11     10     12           21                8
     227       1094     9       11     10     12           21                8
     228       1110    10       11     10     12           21                8
     229       1101     8       11     10     12           21                8
     230       1098    10       11     10     12           21                8
     231       1103     9       11     10     12           21                8
     232       1096     9       11     10     12           21                8
     233        305     9       11     10     12           21                8
     234        302     9       11     10     12           21                8
     235        303     9       11     10     12           21                8
     236        306     9       11     10     12           21                8
     237        803    13       11     10     12           21                8
     238        800    12       11     10     12           21                8
     239        502     8       11     10     12           21                8
     240        503     8       11     10     12           21                8
     241        494     8       11     10     12           21                8
     242        484     9       11     10     12           21                8
     243        476     7       11     10     12           21                8
     244        479     8       11     10     12           21                8
     245        865    11       11     10     12           21                8
     246        950    10       11     10     12           21                8
     247        964    11       11     10     12           21                8
     248        957    11       11     10     12           21                8
     249        955    10       11     10     12           21                8
     250        967    12       11     10     12           21                8
     251        973    11       11     10     12           21                8
     252        969    11       11     10     12           21                8
     253        975    10       11     10     12           21                8
     254        974    11       11     10     12           21                8
     255        978    10       11     10     12           21                8
     256        633    10       11     10     12           21                8
     257        648    11       11     10     12           21                8
     258        650    10       11     10     12           21                8
     259        700    10       11     10     12           21                8
     260        703    12       11     10     12           21                8
     261        706    12       11     10     12           21                8
     262        712     9       11     10     12           21                8
     263        714    10       11     10     12           21                8
     264        746    11       11     10     12           21                8
     265        570    11       11     10     12           21                8
     266        521    10       11     10     12           21                8
     267        311     7       11     10     12           21                8
     268        181     9       11     10     12           21                8
     269        183     8       11     10     12           21                8
     270        174     9       11     10     12           21                8
     271        200     8       11     10     12           21                8
     272        157     8       11     10     12           21                8
     273        190     7       11     10     12           21                8
     274        151     8       11     10     12           21                8
     275        164     9       11     10     12           21                8
     276         48     7       11     10     12           21                8
     277         50     7       11     10     12           21                8
     278         42     7       11     10     12           21                8
     279         35     6       11     10     12           21                8
     280         16     8       11     10     12           21                8
     281         15     8       11     10     12           21                8
     282        657    11       11     10     12           21                8
     283        430    10       11     10     12           21                8
     284        452    10       11     10     12           21                8
     285        445    10       11     10     12           21                8
     286        447    10       11     10     12           21                8
     287        799    13       11     10     12           21                8
     288        785    11       11     10     12           21                8
     289       1034    11       11     10     12           21                8
     290       1042    11       11     10     12           21                8
     291       1079    10       11     10     12           21                8
     292       1073    11       11     10     12           21                8
     293       1086    10       11     10     12           21                8
     294       1074    11       11     10     12           21                8
     295        128     9       11     10     12           21                8
     296        100     8       11     10     12           21                8
     297        102     8       11     10     12           21                8
     298         62     8       11     10     12           21                8
     299         61     9       11     10     12           21                8
     300         67     7       11     10     12           21                8
     301         65     8       11     10     12           21                8
     302         60     9       11     10     12           21                8
     303       1161     9       11     10     12           21                8
     304       1159     9       11     10     12           21                8
     305       1214    10       11     10     12           21                8
     306       1184    12       11     10     12           21                8
     307       1176     9       11     10     12           21                8
     308       1185    10       11     10     12           21                8
     309       1178     9       11     10     12           21                8
     310        333     7       11     10     12           21                8
     311        365     7       11     10     12           21                8
     312        357     8       11     10     12           21                8
     313        364     8       11     10     12           21                8
     314        351    10       11     10     12           21                8
     315        363     8       11     10     12           21                8
     316        349     9       11     10     12           21                8
     317       1104     9       11     10     12           21                8
     318       1139    11       11     10     12           21                8
     319       1121    10       11     10     12           21                8
     320       1129    10       11     10     12           21                8
     321        388     8       11     10     12           21                8
     322        427    11       11     10     12           21                8
     323        416     9       11     10     12           21                8
     324        426    11       11     10     12           21                8
     325        263    10       11     10     12           21                8
     326        267    12       11     10     12           21                8
     327        220     7       11     10     12           21                8
     328        229     6       11     10     12           21                8
     329        847    11       11     10     12           21                8
     330        742    11       11     10     12           21                8
     331        766    12       11     10     12           21                8
     332        960    12       22      9     23           31                8
     333        963    11       22      9     23           31                8
     334        180    10       22      9     23           31                8
     335        173    10       22      9     23           31                8
     336        986    11       22      9     23           31                8
     337       1222    10       22      9     23           31                8
     338       1045    12       22      9     23           31                8
     339       1082    11       22      9     23           31                8
     340        293    10       22      9     23           31                8
     341       1173    11       22      9     23           31                8
     342       1175    10       22      9     23           31                8
     343       1174    11       22      9     23           31                8
     344        860    12       22      9     23           31                8
     345        186    10       22      9     23           31                8
     346        206     8       22      9     23           31                8
     347        205     8       22      9     23           31                8
     348        187    10       22      9     23           31                8
     349        601    13       22      9     23           31                8
     350        594    13       22      9     23           31                8
     351        598    12       22      9     23           31                8
     352        588    14       22      9     23           31                8
     353        597    12       22      9     23           31                8
     354        583    13       22      9     23           31                8
     355        625    12       22      9     23           31                8
     356        719    11       22      9     23           31                8
     357        516    12       22      9     23           31                8
     358        566    13       22      9     23           31                8
     359        563    11       22      9     23           31                8
     360         92     9       22      9     23           31                8
     361         93     9       22      9     23           31                8
     362        275    11       22      9     23           31                8
     363        329     9       22      9     23           31                8
     364        359     9       22      9     23           31                8
     365        328     9       22      9     23           31                8
     366        322     8       22      9     23           31                8
     367        946    11       22      9     23           31                8
     368        941    12       22      9     23           31                8
     369        948    12       22      9     23           31                8
     370        942    12       22      9     23           31                8
     371        943    11       22      9     23           31                8
     372        419    10       22      9     23           31                8
     373        434    12       22      9     23           31                8
     374        418    10       22      9     23           31                8
     375        179    11       22      9     23           31                8
     376        159     9       22      9     23           31                8
     377        550    11       22      9     23           31                8
     378        537    11       22      9     23           31                8
     379        634    10       22      9     23           31                8
     380        854    11       22      9     23           31                8
     381        778    12       22      9     23           31                8
     382        779    12       22      9     23           31                8
     383        745    11       22      9     23           31                8
     384        602    13       22      9     23           31                8
     385        586    13       22      9     23           31                8
     386        593    14       22      9     23           31                8
     387        582    13       22      9     23           31                8
     388       1062    11       22      9     23           31                8
     389       1060    10       22      9     23           31                8
     390       1066    11       22      9     23           31                8
     391       1067    11       22      9     23           31                8
     392        125     8       22      9     23           31                8
     393         82     8       22      9     23           31                8
     394         77     8       22      9     23           31                8
     395        278    11       22      9     23           31                8
     396        341     8       22      9     23           31                8
     397        337     9       22      9     23           31                8
     398        645    10       22      9     23           31                8
     399       1204    10       22      9     23           31                8
     400       1208    11       22      9     23           31                8
     401       1205    10       22      9     23           31                8
     402       1209    11       22      9     23           31                8
     403       1216    11       22      9     23           31                8
     404        761    13       22      9     23           31                8
     405        764    13       22      9     23           31                8
     406        765    13       22      9     23           31                8
     407        772    12       22      9     23           31                8
     408        412    10       22      9     23           31                8
     409        407     9       22      9     23           31                8
     410       1128    11       22      9     23           31                8
     411        888    12       22      9     23           31                8
     412        876    12       22      9     23           31                8
     413       1038    12       22      9     23           31                8
     414       1032    13       22      9     23           31                8
     415       1054    11       22      9     23           31                8
     416        669    13       22      9     23           31                8
     417        678    12       22      9     23           31                8
     418        673    13       22      9     23           31                8
     419        670    13       22      9     23           31                8
     420        677    12       22      9     23           31                8
     421       1148     8       22      9     23           31                8
     422       1154    10       22      9     23           31                8
     423       1151    10       22      9     23           31                8
     424       1155    10       22      9     23           31                8
     425       1152    10       22      9     23           31                8
     426        638    11       22      9     23           31                8
     427        131    10       22      9     23           31                8
     428        130    10       22      9     23           31                8
     429        514    11       22      9     23           31                8
     430        252     9       22      9     23           31                8
     431        244     9       22      9     23           31                8
     432        268    12       22      9     23           31                8
     433        372     8       22      9     23           31                8
     434        381     9       22      9     23           31                8
     435        370     8       22      9     23           31                8
     436        382     9       22      9     23           31                8
     437       1192    10       22      9     23           31                8
     438       1193    10       22      9     23           31                8
     439       1226    11       22      9     23           31                8
     440       1232    11       22      9     23           31                8
     441       1227    11       22      9     23           31                8
     442        402    10       22      9     23           31                8
     443        457     9       22      9     23           31                8
     444        462    10       22      9     23           31                8
     445        461    10       22      9     23           31                8
     446        254     9       22      9     23           31                8
     447        250    10       22      9     23           31                8
     448        251    10       22      9     23           31                8
     449        121     9       22      9     23           31                8
     450        119    10       22      9     23           31                8
     451        111    10       22      9     23           31                8
     452        120    10       22      9     23           31                8
     453        110    10       22      9     23           31                8
     454       1037    12       22      9     23           31                8
     455       1017    10       22      9     23           31                8
     456        656    11       22      9     23           31                8
     457       1198     9       22      9     23           31                8
     458       1114    11       22      9     23           31                8
     459       1115    10       22      9     23           31                8
     460       1137    12       22      9     23           31                8
     461       1120    11       22      9     23           31                8
     462       1136    12       22      9     23           31                8
     463         47     8       22      9     23           31                8
     464         32     8       22      9     23           31                8
     465         31     8       22      9     23           31                8
     466         23     9       22      9     23           31                8
     467         25     9       22      9     23           31                8
     468       1197     9       22      9     23           31                8
     469        873    11       22      9     23           31                8
     470        877    12       22      9     23           31                8
     471        143     8       22      9     23           31                8
     472        141     9       22      9     23           31                8
     473        142     9       22      9     23           31                8
     474        310     8       22      9     23           31                8
     475        788    13       22      9     23           31                8
     476        812    14       22      9     23           31                8
     477        792    13       22      9     23           31                8
     478        808    15       22      9     23           31                8
     479        791    13       22      9     23           31                8
     480        760    13       22      9     23           31                8
     481        858    11       22      9     23           31                8
     482        861    12       22      9     23           31                8
     483        931    12       22      9     23           31                8
     484        930    12       22      9     23           31                8
     485        932    11       22      9     23           31                8
     486        921    13       22      9     23           31                8
     487        924    13       22      9     23           31                8
     488        925    13       22      9     23           31                8
     489        909    11       22      9     23           31                8
     490        849    10       22      9     23           31                8
     491        643    11       22      9     23           31                8
     492        644    11       22      9     23           31                8
     493        866    11       22      9     23           31                8
     494        984    11       22      9     23           31                8
     495        987    11       22      9     23           31                8
     496        983    11       22      9     23           31                8
     497       1005    13       22      9     23           31                8
     498       1004    13       22      9     23           31                8
     499        734    12       22      9     23           31                8
     500        736    13       22      9     23           31                8
     501        751    12       22      9     23           31                8
     502        741    12       22      9     23           31                8
     503        592    14       22      9     23           31                8
     504        608    12       22      9     23           31                8
     505        612    12       22      9     23           31                8
     506        589    14       22      9     23           31                8
     507        609    12       22      9     23           31                8
     508        613    12       22      9     23           31                8
     509       1093     9       22      9     23           31                8
     510        298     8       22      9     23           31                8
     511        270    10       22      9     23           31                8
     512        797    14       22      9     23           31                8
     513        291    11       22      9     23           31                8
     514        798    14       22      9     23           31                8
     515        805    14       22      9     23           31                8
     516        292    11       22      9     23           31                8
     517        807    15       22      9     23           31                8
     518        399     9       22      9     23           31                8
     519        458     9       22      9     23           31                8
     520        496     6       22      9     23           31                8
     521        499     8       22      9     23           31                8
     522        500     8       22      9     23           31                8
     523        491    10       22      9     23           31                8
     524        487     9       22      9     23           31                8
     525        483     9       22      9     23           31                8
     526        492    10       22      9     23           31                8
     527        486     9       22      9     23           31                8
     528        493     9       22      9     23           31                8
     529        949    12       22      9     23           31                8
     530        959    12       22      9     23           31                8
     531        722    11       22      9     23           31                8
     532        708    13       22      9     23           31                8
     533        723    11       22      9     23           31                8
     534        709    13       22      9     23           31                8
     535        720    11       22      9     23           31                8
     536        553    11       22      9     23           31                8
     537        554    11       22      9     23           31                8
     538        551    11       22      9     23           31                8
     539        750    12       22      9     23           31                8
     540        530    12       22      9     23           31                8
     541        517    12       22      9     23           31                8
     542        567    13       22      9     23           31                8
     543        571    11       22      9     23           31                8
     544        523    11       22      9     23           31                8
     545        568    12       22      9     23           31                8
     546        309     8       22      9     23           31                8
     547        299     8       22      9     23           31                8
     548        178    11       22      9     23           31                8
     549        172    10       22      9     23           31                8
     550        160     9       22      9     23           31                8
     551        165     8       22      9     23           31                8
     552        154     9       22      9     23           31                8
     553        153     9       22      9     23           31                8
     554        163     9       22      9     23           31                8
     555         53     8       22      9     23           31                8
     556         52     8       22      9     23           31                8
     557         46     8       22      9     23           31                8
     558         22     9       22      9     23           31                8
     559         40     9       22      9     23           31                8
     560         41     8       22      9     23           31                8
     561         39     9       22      9     23           31                8
     562         12     9       22      9     23           31                8
     563          9     8       22      9     23           31                8
     564         11     9       22      9     23           31                8
     565        391    10       22      9     23           31                8
     566        435    11       22      9     23           31                8
     567        433    12       22      9     23           31                8
     568        453     9       22      9     23           31                8
     569        451    10       22      9     23           31                8
     570        444    10       22      9     23           31                8
     571        789    13       22      9     23           31                8
     572        811    14       22      9     23           31                8
     573        821    13       22      9     23           31                8
     574        832    13       22      9     23           31                8
     575        839    12       22      9     23           31                8
     576        822    13       22      9     23           31                8
     577        831    13       22      9     23           31                8
     578        840    12       22      9     23           31                8
     579       1030    12       22      9     23           31                8
     580       1033    13       22      9     23           31                8
     581       1063    11       22      9     23           31                8
     582       1044    12       22      9     23           31                8
     583       1081    11       22      9     23           31                8
     584        124     8       22      9     23           31                8
     585         99     9       22      9     23           31                8
     586         72     9       22      9     23           31                8
     587         98     9       22      9     23           31                8
     588       1163    10       22      9     23           31                8
     589       1164    10       22      9     23           31                8
     590       1158     9       22      9     23           31                8
     591       1183    12       22      9     23           31                8
     592       1167     8       22      9     23           31                8
     593        373     8       22      9     23           31                8
     594        369     8       22      9     23           31                8
     595        360     9       22      9     23           31                8
     596        330     8       22      9     23           31                8
     597        353    11       22      9     23           31                8
     598        354    11       22      9     23           31                8
     599       1113    11       22      9     23           31                8
     600       1127    11       22      9     23           31                8
     601        401    10       22      9     23           31                8
     602        397     9       22      9     23           31                8
     603        413    10       22      9     23           31                8
     604        396     9       22      9     23           31                8
     605        261    11       22      9     23           31                8
     606        277    11       22      9     23           31                8
     607        245     9       22      9     23           31                8
     608        274    11       22      9     23           31                8
     609        227     9       22      9     23           31                8
     610        217     9       22      9     23           31                8
     611        226     9       22      9     23           31                8
     612        223     9       22      9     23           31                8
     613        235    10       22      9     23           31                8
     614        216     9       22      9     23           31                8
     615        737    13       22      9     23           31                8
     616        848    11       22      9     23           31                8
     617        740    12       22      9     23           31                8
```

</details>

<details><summary>Tree_Yoshino_Cherry_01_D.atree - 146 instances</summary>

```
instance owner_node depth mesh_rep levels LOD0 last_cluster coarsest_value_rule
       0         11     6        0     10      1           10                9
       1         15     6        0     10      1           10                9
       2         14     6        0     10      1           10                9
       3        241     7        0     10      1           10                9
       4        242     7        0     10      1           10                9
       5         25     7        0     10      1           10                9
       6         73     7        0     10      1           10                9
       7         76     8        0     10      1           10                9
       8        229     7        0     10      1           10                9
       9        232     7        0     10      1           10                9
      10        275     6        0     10      1           10                9
      11        290     5        0     10      1           10                9
      12        238     7        0     10      1           10                9
      13        245     6        0     10      1           10                9
      14        264     7        0     10      1           10                9
      15        257     6        0     10      1           10                9
      16         19     7        0     10      1           10                9
      17         35     9        0     10      1           10                9
      18        276     6       11     10     12           21                8
      19        289     6       11     10     12           21                8
      20         39     8       11     10     12           21                8
      21         32     8       11     10     12           21                8
      22         75     8       11     10     12           21                8
      23         79     8       11     10     12           21                8
      24         20     7       11     10     12           21                8
      25         30     9       11     10     12           21                8
      26          6     5       11     10     12           21                8
      27          7     5       11     10     12           21                8
      28          4     4       11     10     12           21                8
      29        230     7       11     10     12           21                8
      30        239     7       11     10     12           21                8
      31        265     7       11     10     12           21                8
      32        261     5       11     10     12           21                8
      33        266     6       11     10     12           21                8
      34        271     5       11     10     12           21                8
      35        269     6       11     10     12           21                8
      36        270     6       11     10     12           21                8
      37         67     5       11     10     12           21                8
      38        109     6       11     10     12           21                8
      39         62     5       11     10     12           21                8
      40         68     5       11     10     12           21                8
      41         64     6       11     10     12           21                8
      42         65     6       11     10     12           21                8
      43        255     7       11     10     12           21                8
      44        256     7       11     10     12           21                8
      45        181     8       22      9     23           31                8
      46        166     9       22      9     23           31                8
      47         50    10       22      9     23           31                8
      48         51    10       22      9     23           31                8
      49        187     7       22      9     23           31                8
      50        199     8       22      9     23           31                8
      51        197     9       22      9     23           31                8
      52        154    10       22      9     23           31                8
      53        163     8       22      9     23           31                8
      54        159    10       22      9     23           31                8
      55        160    10       22      9     23           31                8
      56        211     9       22      9     23           31                8
      57        222     9       22      9     23           31                8
      58        171     9       22      9     23           31                8
      59        177     8       22      9     23           31                8
      60        178     8       22      9     23           31                8
      61        116     9       22      9     23           31                8
      62        113     8       22      9     23           31                8
      63        130     7       22      9     23           31                8
      64        134     9       22      9     23           31                8
      65        136     9       22      9     23           31                8
      66         24     8       22      9     23           31                8
      67         23     8       22      9     23           31                8
      68        155    10       22      9     23           31                8
      69        102     9       22      9     23           31                8
      70        175     9       22      9     23           31                8
      71        204     9       22      9     23           31                8
      72        217     9       22      9     23           31                8
      73        207     9       22      9     23           31                8
      74        145     8       22      9     23           31                8
      75        191     9       22      9     23           31                8
      76        192     8       22      9     23           31                8
      77        221     9       22      9     23           31                8
      78        223     8       22      9     23           31                8
      79         37    10       22      9     23           31                8
      80         58     9       22      9     23           31                8
      81         38    10       22      9     23           31                8
      82        251     8       22      9     23           31                8
      83        252     8       22      9     23           31                8
      84        248     8       22      9     23           31                8
      85        249     8       22      9     23           31                8
      86         99     9       22      9     23           31                8
      87        103     9       22      9     23           31                8
      88         84     8       22      9     23           31                8
      89        123     9       22      9     23           31                8
      90         82     9       22      9     23           31                8
      91         85     8       22      9     23           31                8
      92        205     9       22      9     23           31                8
      93        216     9       22      9     23           31                8
      94        279     7       22      9     23           31                8
      95        208     9       22      9     23           31                8
      96        280     7       22      9     23           31                8
      97         90     8       22      9     23           31                8
      98        214    10       22      9     23           31                8
      99        190     9       22      9     23           31                8
     100        148     9       22      9     23           31                8
     101        149     7       22      9     23           31                8
     102        105     9       22      9     23           31                8
     103        172     9       22      9     23           31                8
     104        182     8       22      9     23           31                8
     105        165     9       22      9     23           31                8
     106        183     7       22      9     23           31                8
     107         89     8       22      9     23           31                8
     108         57     9       22      9     23           31                8
     109         54     9       22      9     23           31                8
     110        147     9       22      9     23           31                8
     111         55     9       22      9     23           31                8
     112        282     7       22      9     23           31                8
     113        287     7       22      9     23           31                8
     114        288     7       22      9     23           31                8
     115        283     7       22      9     23           31                8
     116         96     8       22      9     23           31                8
     117         92     8       22      9     23           31                8
     118         81     9       22      9     23           31                8
     119        106     9       22      9     23           31                8
     120        174     9       22      9     23           31                8
     121        124     9       22      9     23           31                8
     122        125     8       22      9     23           31                8
     123        128     8       22      9     23           31                8
     124        194     7       22      9     23           31                8
     125        235     8       22      9     23           31                8
     126        198     9       22      9     23           31                8
     127        234     8       22      9     23           31                8
     128         98     9       22      9     23           31                8
     129        112     8       22      9     23           31                8
     130        133     9       22      9     23           31                8
     131        127     8       22      9     23           31                8
     132        117     9       22      9     23           31                8
     133        137     9       22      9     23           31                8
     134        118     8       22      9     23           31                8
     135         31     9       22      9     23           31                8
     136         48    10       22      9     23           31                8
     137         44     9       22      9     23           31                8
     138         12     6       22      9     23           31                8
     139         47    10       22      9     23           31                8
     140         43     9       22      9     23           31                8
     141         93     8       22      9     23           31                8
     142        213    10       22      9     23           31                8
     143        156     9       22      9     23           31                8
     144        161     9       22      9     23           31                8
     145        224     7       22      9     23           31                8
```

</details>

## 9. Boxes and spheres

| asset | root box == header box | root sphere == header sphere | internal box == union(children) | internal strictly wider than union | internal not containing union | child spheres escaping parent sphere | node spheres containing their own box **corners** | worst corner-distance / radius | leaf LOD sphere containing its own mesh vertices (sampled) | worst vertex outside that sphere | leaf box containing exact transformed box (sampled) | instances whose conservative box escaped the header box | of those, exhaustively scanned | vertices outside header box in the scan | largest overshoot beyond the header box |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 1 | 0 | 1122 | 58 | 0 | 0 | 57/2361 | 1.437 (median 1.155) | 36/36 | +0.000646 (worst dist/r 1.0006) | 36/36 | 9 | 9 | 4 | 3.236e-07 |
| Tree_Yoshino_Cherry_01_B.atree | 1 | 0 | 689 | 97 | 0 | 0 | 22/1573 | 1.387 (median 1.160) | 34/34 | +0.000733 (worst dist/r 1.0007) | 34/34 | 13 | 13 | 1 | 7.912e-08 |
| Tree_Yoshino_Cherry_01_C.atree | 1 | 0 | 540 | 77 | 0 | 0 | 7/1235 | 1.369 (median 1.162) | 22/22 | +0.000006 (worst dist/r 1.0000) | 22/22 | 10 | 10 | 3 | 1.090e-07 |
| Tree_Yoshino_Cherry_01_D.atree | 1 | 0 | 136 | 9 | 0 | 0 | 4/291 | 1.297 (median 1.148) | 21/21 | +0.000001 (worst dist/r 1.0000) | 21/21 | 12 | 12 | 5 | 7.062e-08 |

* Header-box coverage is proved, not sampled, wherever it can be: each part's local vertex box is computed exactly, mapped by the instance affine in interval arithmetic, and an instance whose conservative image still fits inside the header box needs no vertex scan. Per asset: A 1172/1181 proven, 9 escaping the filter (9 fully scanned), B 774/787 proven, 13 escaping the filter (13 fully scanned), C 608/618 proven, 10 escaping the filter (10 fully scanned), D 134/146 proven, 12 escaping the filter (12 fully scanned). The cap `MAX_EXACT_SCANS = 32` was not reached on any asset (max escapes = 13), so the `scanned` column equals the `escaped` column and the vertex statement below is exhaustive over every instance the filter could not already prove clean.
* Taken together the header box IS exhaustively covered by the geometry, on every instance of every asset: 2688 instances proved inside by the interval filter plus 44 escaped instances checked vertex-by-vertex = 2732 = all instances, and the scans finished (44 of 44, nothing left unscanned).
* Of the fully scanned instances, 13 vertices in total fall outside the header `meshBounds`, by at most 3.236e-07 world units, i.e. 1.688e-08 of the largest header-box diagonal (19.176). That is float32 round-off at the box face, not a broken box: the header box is written from the mesh side while node boxes grow from the voxel side, and the two are not forced equal. Consequence for the viewer: do **not** derive a frustum or an error normaliser from the header box and then assert it contains every decoded vertex; use it as a bound only with a margin. The root `PackedNode` box is exactly equal to the header box on all four assets (column 1 of the table), so it inherits the same caveat.
*   Tree_Yoshino_Cherry_01_A.atree: inst 581 / node 575: 1 pts out, overshoot 7.174e-09; inst 166 / node 809: 1 pts out, overshoot 2.102e-07; inst 93 / node 2093: 1 pts out, overshoot 3.236e-07; inst 90 / node 274: 1 pts out, overshoot 6.433e-08
*   Tree_Yoshino_Cherry_01_B.atree: inst 134 / node 1572: 1 pts out, overshoot 7.912e-08
*   Tree_Yoshino_Cherry_01_C.atree: inst 100 / node 320: 1 pts out, overshoot 1.881e-08; inst 53 / node 977: 1 pts out, overshoot 1.090e-07; inst 52 / node 478: 1 pts out, overshoot 6.980e-09
*   Tree_Yoshino_Cherry_01_D.atree: inst 46 / node 166: 1 pts out, overshoot 9.627e-09; inst 36 / node 270: 1 pts out, overshoot 4.864e-08; inst 26 / node 6: 1 pts out, overshoot 2.132e-08; inst 2 / node 14: 1 pts out, overshoot 4.303e-08; inst 0 / node 11: 1 pts out, overshoot 7.062e-08
* Internal boxes are strictly larger than the union of their children's boxes on 241 of 2728 internal nodes, by 0.000105 to 0.132733 world units. That is the byte-level proof of the `PackedNode` docstring change: a node's box now covers its children **and its own representations**. Any `box == union(children)` assertion, or any culling test written against the v3 invariant, is wrong in the safe direction here (too large, never clipped), but the reverse inference - children union is a valid node box - would clip geometry.

* **Transform convention, settled on bytes.** `float transform[3][4]` is row-major with the translation in the 4th column, and the 3x3 acts as `p' = M p + t`, not `M^T p + t`: over the sampled instances the leaf's own `bounds` box contains the exact transformed vertex box in 113 of 113 cases under `M` (worst shortfall 0.000000) but in only 0 of 113 under `M^T` (worst shortfall 2.032227). The three rows of `M` have nearly the same length, all within 1.0e-03 of `max_scale`, so a row-length test alone cannot distinguish `M` from `M^T`; the box containment can.

| asset | instances | max abs row-length deviation from `max_scale` | max relative | max off-diagonal cosine between rows | instances with `sigma_max > max_scale` | largest `sigma_max - max_scale` | largest relative |
|---|---|---|---|---|---|---|---|
| A | 1181 | 0.001047 | 8.86e-04 | 0.001246 | 1175 (99.5%) | 0.000629 | 5.83e-04 |
| B | 787 | 0.001041 | 9.12e-04 | 0.001181 | 777 (98.7%) | 0.000521 | 5.11e-04 |
| C | 618 | 0.000858 | 8.84e-04 | 0.001092 | 613 (99.2%) | 0.000498 | 4.87e-04 |
| D | 146 | 0.000813 | 8.04e-04 | 0.000918 | 145 (99.3%) | 0.000419 | 4.08e-04 |

* **The instance 3x3 is NOT an exact similarity transform, and `max_scale` is not a rigorous upper bound on it.** The three rows agree with `max_scale` to about `1e-3` in absolute terms but not to float32 noise, and they are not orthogonal to float32 noise either: the residual is real shear / per-axis scale in the imported placements, i.e. asset data rather than a format change. Note that almost every instance shows `sigma_max > max_scale`; for a near-orthogonal float32 matrix that is the expected sign of the rounding, and what matters is the size, which the table bounds at about `1e-3` relative. Three viewer consequences. (1) Any code that assumes `transform == scale * rotation` - decomposing it to a quaternion, or inverting it by transpose-over-scale-squared - is wrong at the `1e-3` level. (2) Scaling a bounding sphere by `max_scale` under-covers the transformed geometry by that amount, which is exactly the residual seen in the vertex-vs-sphere column above. (3) `node.lod_error == max(span) * max_scale` (verified on every leaf, section 11) therefore under-states the true worst-case error by up to the relative figure above; if LOD selection is meant to be conservative, add a margin rather than trusting the product, and do not treat `max_scale` as an exact uniform scale.
* Leaf boxes: the box stored on a leaf is the box of *the subtree and the node's own representations* (builder docstring), not necessarily of the triangle mesh, so containment is a measured property, not an assumption: it held in 113 of the 113 exhaustively scanned instances, worst shortfall 0.000000 world units. The scan set is the instances whose conservative box image escaped the header box plus up to 4 spread over each part; it is a sample, and a viewer that needs a proof should re-run this script, not trust the count.
* **`bounding_sphere` is a valid culling volume; it is not a box bound, and the difference is geometry, not corruption.** Two separate measurements, and the second one is the one that matters: (a) sphere-over-children-sphere is violated 0 times over 5456 parent-child edges, so the nesting the docstring promises holds; (b) a sphere that contains a point set need **not** contain the corners of that set's AABB - two points at +-x give r = 1 while the box corner (1,1,1) sits at sqrt(3) - and that is exactly what is observed: only 90 of 5460 node spheres cover their own box corners, with the worst corner distance 1.437 times the radius (median 1.158). The direct test is the decisive one: over every vertex of the sampled leaves' parts (113 instances, exhaustive per instance), the leaf's own LOD sphere contains the transformed mesh vertices in 113 of 113 cases, worst excess +0.000733 world units, worst vertex-distance / radius 1.0007. So a sphere-vs-AABB-corner test is the wrong way to validate these spheres and would report a defect that is not there, while sphere culling of the actual geometry is sound up to float32 round-off. The header `mesh_sphere` is the same kind of object and behaves the same way: its own box corners reach 1.041-1.202 times its radius, so it does not contain the header box either, and `root sphere == header sphere` is 0 for every asset because the root's LOD sphere is built bottom-up from representations, not from the mesh AABB.

## 10. LOD0, default representation and label strings

Identities pinned by the bytes, per node: `LOD0 = span[0]` (finest), `coarsest_value_rule = index of first max`, `coarsest_positional = len - 1`. **What a node should show by default is a contract decision, not a byte fact**, so this section lists the candidates with their byte values instead of choosing one.

| asset | node | kind | levels | LOD0 cluster | LOD0 error (finest) | coarsest (value rule) cluster / error | positional len-1 cluster / error |
|---|---|---|---|---|---|---|---|
| A | 0 | root | 1 | 1262 | 0.353970 | 1262 / 0.353970 | 1262 / 0.353970 |
| A | 34 | leaf, longest span | 13 | 1 | 0.001795 | 13 / 0.027321 | 13 / 0.027321 |
| A | 13 | leaf, coarse-end tie | 10 | 63 | 0.001757 | 71 / 0.008521 | 72 / 0.008521 |
| B | 0 | root | 1 | 868 | 0.230020 | 868 / 0.230020 | 868 / 0.230020 |
| B | 464 | leaf, longest span | 13 | 1 | 0.001795 | 13 / 0.027321 | 13 / 0.027321 |
| B | 12 | leaf, coarse-end tie | 10 | 63 | 0.001757 | 71 / 0.008521 | 72 / 0.008521 |
| C | 0 | root | 1 | 648 | 0.132162 | 648 / 0.132162 | 648 / 0.132162 |
| C | 7 | leaf, longest span | 10 | 1 | 0.001741 | 10 / 0.010213 | 10 / 0.010213 |
| C | 15 | leaf, coarse-end tie | 10 | 12 | 0.001757 | 20 / 0.008521 | 21 / 0.008521 |
| D | 0 | root | 1 | 176 | 0.072558 | 176 / 0.072558 | 176 / 0.072558 |
| D | 4 | leaf, longest span | 10 | 12 | 0.001757 | 20 / 0.008521 | 21 / 0.008521 |

Expected label strings, using the format named in the assignment brief (`node %d voxel LOD %d (%.4f)`); the index is the position in the stored span and the error is that position's `lod_error`, so `LOD 0` is the finest:

  - A root -> `node 0 voxel LOD 0 (0.3540)`
  - A longest-span leaf -> `node 34 voxel LOD 0 (0.0018)`
  - A longest-span leaf -> `node 34 voxel LOD 12 (0.0273)`
  - A tied leaf 13 (value rule vs positional) -> `node 13 voxel LOD 8 (0.0085)`  [cluster 71]
  - A tied leaf 13 (value rule vs positional) -> `node 13 voxel LOD 9 (0.0085)`  [cluster 72]
  - B root -> `node 0 voxel LOD 0 (0.2300)`
  - B longest-span leaf -> `node 464 voxel LOD 0 (0.0018)`
  - B longest-span leaf -> `node 464 voxel LOD 12 (0.0273)`
  - B tied leaf 12 (value rule vs positional) -> `node 12 voxel LOD 8 (0.0085)`  [cluster 71]
  - B tied leaf 12 (value rule vs positional) -> `node 12 voxel LOD 9 (0.0085)`  [cluster 72]
  - C root -> `node 0 voxel LOD 0 (0.1322)`
  - C longest-span leaf -> `node 7 voxel LOD 0 (0.0017)`
  - C longest-span leaf -> `node 7 voxel LOD 9 (0.0102)`
  - C tied leaf 15 (value rule vs positional) -> `node 15 voxel LOD 8 (0.0085)`  [cluster 20]
  - C tied leaf 15 (value rule vs positional) -> `node 15 voxel LOD 9 (0.0085)`  [cluster 21]
  - D root -> `node 0 voxel LOD 0 (0.0726)`
  - D longest-span leaf -> `node 4 voxel LOD 0 (0.0018)`
  - D longest-span leaf -> `node 4 voxel LOD 8 (0.0085)`
  - D longest-span leaf -> `node 4 voxel LOD 9 (0.0085)`
  - D tied leaf 4 (value rule vs positional) -> `node 4 voxel LOD 8 (0.0085)`  [cluster 20]
  - D tied leaf 4 (value rule vs positional) -> `node 4 voxel LOD 9 (0.0085)`  [cluster 21]

## 11. Structural invariants re-checked in this run

Counts of *violations*; 0 means the invariant holds for every object checked.

| asset | payload equation | brick popcount != num_voxels | vertex_offset chain breaks | vattr anchor break | stride mismatches | material_index out of range | mesh range violations | node vci out of range | unreferenced clusters | mesh cluster inside a voxel span | vci chain breaks | unused vci tail | max_scale != max row length | negative max_scale | leaf own_lod != max(span) * max_scale | child.parent_min_error != parent.lod_error |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | ok | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| Tree_Yoshino_Cherry_01_B.atree | ok | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| Tree_Yoshino_Cherry_01_C.atree | ok | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| Tree_Yoshino_Cherry_01_D.atree | ok | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

* `unreferenced clusters` counts cluster records that no node names, either as its `mesh_index` or as an entry of its voxel span. A previous version of this probe compared only against mesh reps and internal singletons and therefore reported a phantom 76 unreferenced clusters per asset; the definition here walks every span of every node, and the residual is 0.
* `vci chain breaks` tests whether the `voxel_cluster_indices` array is exactly the concatenation of the node spans in node order: for every node, `voxel_index_offset == sum of the previous nodes' voxel_index_count`. Per asset A 0 breaks / tail 0 of 13549 entries (13549 slots used), B 0 breaks / tail 0 of 8803 entries (8803 slots used), C 0 breaks / tail 0 of 6511 entries (6511 slots used), D 0 breaks / tail 0 of 1504 entries (1504 slots used). If this holds, the array can be walked as a stream without reading the offset field at all; it is an observation about this builder, not a documented promise, so a reader should still honour `voxel_index_offset`.

The payload equation is an `assert` in `load`, so it cannot be nonzero here. Attribute stride expectations from the header are mesh 8 and voxel 12 bytes (normal 4 + uv 4 x 1, plus a constant 4 for the colour word on voxel clusters). `child.parent_min_error == parent.lod_error` holds everywhere, but only because internal nodes carry a single level; the builder derives the two from different functions, so the field must stay (`layout_audit.md` finding C).

## 12. Digests for post-merge regression

sha256 over the per-node CSV (15 columns: file, node, voxel_index_offset, span, lods, coarsest/finest under both rules, mip, depth, instance, mesh, child0, child1). It pins every claim above to one hash per asset:

| asset | rows | digest |
|---|---|---|
| Tree_Yoshino_Cherry_01_A.atree | 2361 | `5ceba06b9a8364ad827227809d500620d4bfd7cf470f0931fae4948fc6393405` |
| Tree_Yoshino_Cherry_01_B.atree | 1573 | `dd6396dc60ef8079b52bdfdea89aa541c23cf30bf9dc7f2649f577932add5525` |
| Tree_Yoshino_Cherry_01_C.atree | 1235 | `3a888fa830053455d24d732cac317d6e7b0649184f6fcd0ece5be01d2750b653` |
| Tree_Yoshino_Cherry_01_D.atree | 291 | `8c26eb8628b3a80b4ef0884462174b3fe00cefe4170ec0b66dcfaa9e3861ab7b` |

`--csv <path>` writes the concatenated CSV; re-run it after the merge and diff, or compare digests, to prove the *data* reading did not move while the viewer code changed.

## 13. Not established by these bytes

* **Tangent decode.** `has_tangents = 0` in all four assets, so the tangent stream is absent. The claimed layout (two coordinates plus a sign byte plus padding) is a comment, not a measurement, and no viewer tangent path is validated by these files.
* **Vertex colours.** `has_vertex_colors = 0` everywhere, so the per-part colour stream and any 'white default' fallback are unexercised.
* **Opacity / coverage.** `voxel_opacity = 0` in all four, so the 'B channel carries coverage' behaviour cannot be reached. (That behaviour is also not new in v4; it is documented at builder `c213d3b9`.)
* **Single-instance assets.** The documented 'its leaf is the root' shape has no sample: the smallest asset here has 146 instances.
* **Uncompressed payload.** `flags == 1` on all four, so the bit-0-clear read path has no data behind it.
* **More than one UV set.** `num_tex_coords = 1` everywhere.
* **Format-3 rejection.** All four archived `2026.6.5` assets report `format_version = 3` at header offset 8 - a position stable across both v3 and v4 layouts - so a version gate reads the right number either way. This tool refuses them by assertion; whether the viewer's message is *correct* is a review question, not a byte question. Note that a 168-byte header exists in format 3 too (builder `b5a40087`), so header length must not be inferred from the version, and a stale 240-byte assumption in text or fixtures describes one asset generation, not the format.
* **Continuity promises.** Contiguous spans, `mesh_index == span[0] - 1`, grouped instance blocks and the internal-node level count of 1 are all observed on this build. The builder documents only 'in node order'. A viewer must treat them as unguaranteed and keep working (perhaps slower) if a future bake breaks one.

