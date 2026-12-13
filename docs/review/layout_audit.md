# Independent audit of the v4 layout conclusions

Status: **final** (round 1). Auditor: reviewer 1. Date: 2026-12-13. Audit performed
against repository baseline `c04c55f`; finalized against `4d19774`. Reference
implementation: `C:\Users\hyper\Desktop\Github\ARP\Source\AssemblyTree\Builder`
(working tree, plus the git history of that repository; builder HEAD is
`b5a40087` and the layout claims under audit live in its uncommitted working
tree).

This document audits the *format conclusions* that were handed to dev3-dev8 as
implementation premises. It does not review their code. Nothing here was derived
by reading `atreeviewer/`; every offset below was re-derived from the builder
sources and then tested against the shipped assets with standalone scripts that
do not import the viewer.

## Method

1. Re-derived `FileHeader` field by field from
   `Builder/AssemblyTreeResources.cpp:76-108` and the struct definitions in
   `Builder/AssemblyTreeResources.h:32-138`, taking the declared C++ types and
   natural alignment (the largest member is `uint64_t`, so header alignment is 8
   and `sizeof(FileHeader)` must be a multiple of 8).
2. Re-derived the old header from the same file at git commit `c213d3b9`
   ("ARP Update 2026.6.5"), which is the revision that produced the assets now
   under `assets/yoshino_cherry_01/2026.6.5/`.
3. Wrote standalone byte readers (`struct.unpack_from`, no numpy, no viewer
   code) and ran them over all four new assets and all four old assets: header
   decode, `payload_size == sum(counts[i] * element_size[i])`, LZ4 frame
   decompress to the exact promised byte count, per-array slicing, and the
   structural invariants that the arrays must satisfy.
4. Diffed the builder repository to separate "what changed with format version
   4" from "what changed in the builder around the same time".

## Verdict on the five conclusions

| # | Conclusion | Verdict |
|---|------------|---------|
| 1 | new = container 2 + format 4, old = container 2 + format 3 | **Agree** |
| 2 | header 240 -> 168, field offsets as listed | **Agree on the bytes; disagree on the attribution** (see A) |
| 3 | element sizes (1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1), `PackedInstance` 52 with no `part_index` | **Agree** |
| 4 | `PackedNode` still 76 bytes, voxel interval reversed to fine -> coarse, LOD0 finest | **Agree, confirmed on bytes** |
| 5 | `payload_size` equals the array table for all four new assets | **Agree** |

Details:

* Header table. Every offset in the list matches the struct exactly:
  `payload_size u64@16`, `voxel_materials_mask u64@24`, `num_rays u32@32`,
  `ray_backup f32@36`, `separable u32@40`, `voxel_ndf u32@44`,
  `voxel_opacity u32@48`, `normal_precision i32@52`,
  `normal_bits u32@56`, `uv_bits u32@60`, `num_tex_coords u32@64`,
  `has_tangents u32@68`, `has_vertex_colors u32@72`, `mesh_bounds_min f32[3]@76`,
  `mesh_bounds_max f32[3]@88`, `mesh_sphere f32[4]@100`, `num_materials u32@116`,
  `counts u32[12]@120`, total 168, no implicit padding, no trailing pad.
  Signedness is correct: `normal_precision` is the only signed field and it reads
  -1 in all four assets (as `u32` it would read 4294967295, so the sign is
  observable and must be kept). Magic is `char[4]` = `ATRE`, little-endian, and
  the four 32-bit fields before the first `uint64_t` mean there is no hole at 12.
* Old header, for contrast: `builder_version char[64]@32`, then `num_rays@96`,
  `max_cluster_bricks@116` (= 128 in all four old assets), `counts@188`, and a
  genuine 4-byte zero pad at 236 that brings the struct to 240. `builder_version`
  reads `ARP AssemblyTree Builder 2.0.0`. All confirmed from the bytes.
* Element sizes come from `kElementSizes` at `AssemblyTreeResources.cpp:59-72`
  and the `static_assert`s; `float3` is 12 (`static_assert` at line 57) and the
  three byte arrays are element size 1. Confirmed.
* Order reversal: see the evidence section below; it is real, and it is
  observable in the file, not just in the comments.

## The two conclusions the leader was least sure about

Both hold. Evidence:

**`PackedInstance` = `transform f32[3][4] @0` + `max_scale f32 @48`, row-major
with the translation in the 4th column.** All 2732 instances of the four new
assets were decoded at a 52-byte stride. For every one of them,
`max_scale == max(length(row0), length(row1), length(row2))` to within float
rounding (worst relative error 2.1e-7), no instance had a negative `max_scale`,
no instance had a degenerate (all-zero) rotation row, and every translation
column lay inside the header `mesh_bounds` box. A concrete sample from asset A,
instance 0:

```
rows = [-0.9010  0.4675 -0.4891 | t=1.1427]
       [ 0.0000  0.8149  0.7786 | t=2.6801]
       [ 0.6766  0.6226 -0.6513 | t=4.7424]   max_scale = 1.12704 = max row length
```

Two further independent confirmations of the same layout: the same logical
instance in the old asset shows the identical twelve floats shifted by exactly
one 4-byte word (the removed `part_index`), and `PackedNode.lod_error ==
max(interval lod_error) * instance.max_scale` holds for 100% of leaves
(1181/1181, 787/787, 618/618, 146/146), which can only happen if `max_scale` is
at +48 of a 52-byte record.

**Voxel interval order is fine -> coarse.** Decoded the cluster referenced by
every node and compared the `lod_error` sequence (`PackedCluster.lod_error` is
the voxel size, so a smaller error is a finer level):

| asset | nodes | intervals with >= 2 levels | non-decreasing (fine first) | decreasing (coarse first) | mixed |
|-------|-------|----------------------------|-----------------------------|---------------------------|-------|
| new A | 2361 | 1181 | 1181 | 0 | 0 |
| new B | 1573 |  787 |  787 | 0 | 0 |
| new C | 1235 |  618 |  618 | 0 | 0 |
| new D |  291 |  146 |  146 | 0 | 0 |
| old A | 2361 | 1182 |    0 | 1182 | 0 |
| old B | 1573 |  788 |    0 |  788 | 0 |
| old C | 1235 |  619 |    0 |  619 | 0 |
| old D |  291 |  147 |    0 |  147 | 0 |

`element[0]` is the finest in the new assets and the coarsest in the old ones.
The reversal is a property of the bytes, not only of the header comment. The
ordering is *non-decreasing*, not strict: adjacent equal `lod_error` values are
common (see finding D), so the test must be `lods == sorted(lods)` rather than a
strict comparison, and any consumer must not assume uniqueness.

## Things the conclusions got wrong or left out

Ordered by the risk they pose to the wave that is now being implemented.

### A. The 168-byte header is *not* introduced by format version 4

Evidence, with citations:

* Builder HEAD is `b5a40087` ("ARP Update 2026.6.6"). There,
  `AssemblyTreeDefinitions.h:78` reads `constexpr uint32_t FormatVersion = 3;`
  while `AssemblyTreeResources.cpp:107` reads
  `static_assert(sizeof(FileHeader) == 168, ...)`, and `git diff b5a40087 -- <the
  FileHeader block>` against the working tree is **empty** - the 168-byte layout
  was already final at format 3.
* The 240 -> 168 shrink therefore belongs to `c213d3b9` -> `b5a40087`: at
  `c213d3b9` the same file has `static_assert(sizeof(FileHeader) == 240)` plus
  `char builderVersion[64]` and `uint32_t maxClusterBricks`, and
  `kFormatVersion = 3`.
* The three changes that *are* format-4 are in the working tree diff of
  `b5a40087`: `AssemblyTreeDefinitions.h:78` (`FormatVersion = 3` -> `4`),
  `AssemblyTreeResources.h:32-37` (`part_index` removed, `static_assert` 56 ->
  52), and `AssemblyTreeResources.h:65` plus the `Resources` doc block
  (`voxelIndexCount` "ordered coarse to fine" -> "ordered fine to coarse: LOD0
  is the finest", and the cluster write order line).

So the true history is two revisions, not one:

| builder revision | format | header | instance | node order |
|---|---|---|---|---|
| `c213d3b9` (2026.6.5, = the archived assets) | 3 | 240 | 56 | coarse -> fine |
| `b5a40087` (2026.6.6) | 3 | **168** | 56 | coarse -> fine |
| working tree | **4** | 168 | 52 | **fine -> coarse** |

Practical consequences, in order of importance:

1. Do not write "format 3 implies a 240-byte header" anywhere. A format-3 file
   with a 168-byte header exists for anybody who baked with the 2026.6.6
   builder. It is rejected correctly by a version gate (`format_version` is at
   offset 8 in both layouts, so the gate reads the right number either way), but
   any error text, fixture or test that claims 240 as a property of v3 is
   describing one specific asset generation, not the format.
2. The rejection rule that must be stated is "accept only container 2 + format
   4"; the header length follows from the version, not the other way round.
3. The premise of dev3/dev6's acceptance item "an old asset must now throw and
   the message must contain format 3" is sound: all four archived assets do
   report `format_version = 3` at offset 8, which is a stable position across
   both v3 and v4 headers. This audits the data premise only - their reader code
   was not run and is not reviewed here.

### B. Internal nodes lost their extra levels (root included) - not in the list

`PackedNode`'s docstring changed from "An internal node names two children and
its own voxel levels: one, or for the root its proxy plus the extra levels above
it" to "An internal node names two children and its own voxel level". Measured,
this is a real data change:

| asset | v4 internal-node level counts | v3 internal-node level counts |
|-------|------------------------------|------------------------------|
| A | `{1: 1180}` | `{1: 1179, 3: 1}` |
| B | `{1: 786}`  | `{1: 785, 3: 1}` |
| C | `{1: 617}`  | `{1: 616, 3: 1}` |
| D | `{1: 145}`  | `{1: 144, 3: 1}` |

In v4 every internal node, the root included, carries exactly one voxel level;
only leaves carry a multi-level interval. In v3 the root carried three. Impact:
any code that special-cases the root's level list, that computes a per-node
"coarsest available LOD" by scanning `>1` entries, or that assumes the root is
the only multi-level internal node, is now wrong in a way that does not crash -
it silently picks the wrong representation. `default_representation` for
internal nodes and the root is directly affected.

### C. `parentMinError` and `lodError` now coincide for internal nodes - do not merge them

`child.parentMinError == parent.lodError` holds for 2360/2360, 1572/1572,
1234/1234, 290/290 children in the new assets, and fails exactly twice per old
asset (the two children of the 3-level root). This is a consequence of B: with a
single level, `getMaxError == getMinError`. The two fields are still *defined*
differently in the builder (`getMaxError` vs `getMinError`) and the equality is
conditional on internal nodes keeping exactly one level. Any simplification that
drops `parentMinError` and reads the parent's `lodError` instead would be a
latent bug, not a cleanup.

### D. `lod_error` is not strictly increasing inside an interval

Duplicate adjacent values are common: 416 of 1181 multi-level intervals in A,
318/787 in B, 264/618 in C, 27/146 in D. Asset D node 4 is an example:
`[0.001757, 0.002029, 0.002343, 0.002705, 0.003124, 0.003607, 0.004165, 0.00582,
0.008521, 0.008521]`. So "increasing" is non-decreasing. Anything that keys a
rank, a level number, a dictionary, or a binary search on the error value being
unique within a node will misbehave. Position within the interval is the only
safe ordering; if the error is used as a sort key the sort must be stable.

### E. Node bounds and LOD sphere gained the node's own representations

Also from `PackedNode`'s docstring: v3 said "the union of the children's boxes,
or the box of a leaf instance's points"; v4 says "the union of its children's
and of every representation the node carries itself". Any viewer assertion of
the form "a leaf's box equals the transformed point box of its instance", or
"the root sphere is derived from children only", is now a different invariant.
Frustum culling and the bounds readouts in the outliner need to be re-checked
against this; it is a silent-error class, since a too-tight box drops geometry
rather than raising.

### F. Ownership without `part_index` still works, but only through nodes

Verified on all four new assets: every instance is named by exactly one leaf
(`unreferenced = 0`, `referenced_more_than_once = 0`), every leaf names exactly
one mesh cluster, and the number of distinct mesh clusters equals the part count
(7 for A/B, 3 for C/D). The interval of a leaf is exactly its part's level list,
reused verbatim (A has 1181 multi-level intervals but only 7 distinct index
tuples, e.g. `(52..61)` repeated 260 times). So "which mesh does this instance
use" is still recoverable, but only by way of the leaf node. Nothing in the file
gives it from the instance alone. This is the concrete API consequence dev1/dev2
should price into the `representation` rename, and it also means the intervals
are contiguous ascending runs today - a fact the viewer must not depend on,
since the builder only promises "in node order".

## Other things checked and found unchanged

These were explicitly in scope for "did anything else move".

* **Attribute stream strides.** `getMeshAttributeStride()` and
  `getVoxelAttributeStride()` are formula-identical to v3 (only the constant
  names lost their `k` prefix). All 1263/869/649/177 clusters of the four new
  assets satisfy them: mesh stride 8 and voxel stride 12, from `normalBits=8`,
  `numTexCoords=1`, `hasTangents=0`, `hasVertexColors=0`. Note the normal term
  is the constant `NormalBytes = 4` (two 8-bit coordinates plus two padding
  bytes), *not* `normal_bits / 8`; reading it as `normal_bits / 8` gives 1 and
  silently breaks every downstream offset.
* **Brick bit layout.** `reverseBits32` in the old `BuildMath.h` and
  `reverseBits` in the new `Utils/MonteCarlo.h` are the same full 32-bit
  reversal; the rename is cosmetic. Per brick, the sum of the two mask-word
  popcounts equals `PackedCluster.num_voxels` for every voxel cluster of all
  eight assets, `vertex_offset` is strictly increasing and forms an exact chain
  (next = previous + popcount(previous)), the first brick's `vertex_offset`
  times the voxel stride equals the cluster's `voxel_attribute_offset`, and the
  `positionAndMax` decode gives sane signed 19-bit positions. The documented
  "A is the NDF anisotropy, B the coverage when opacity is on" comment is *not*
  new in v4: it is present verbatim at `c213d3b9`
  (`AssemblyTreeResources.h:220-221`, and for the color constant at
  `AssemblyTreeDefinitions.h:47-49`), so dev8 must not list it as a v4 change in
  FORMAT.md.
* **Container framing.** Magic `ATRE`, container 2, `flags == 1` (bit 0 only) on
  all eight assets, standard LZ4 frame (`04 22 4D 18`) immediately after the
  header, no trailing bytes, and the decompressed length equals `payload_size`
  exactly.
* **Array set and order.** Still 12 arrays in the same write order; only the
  instance element size moved.
* **Misc header values** (all four new assets): `num_rays = 64`, `ray_backup = 0`,
  `separable = 0`, `voxel_ndf = 1`, `voxel_opacity = 0`, `normal_precision = -1`,
  `normal_bits = 8`, `uv_bits = 16`, `num_tex_coords = 1`, `num_materials = 2`,
  `voxel_materials_mask = 0x3`, material name blob 108 bytes (NUL-terminated,
  zero-padded to a multiple of 4).

No violations were found of: node voxel intervals in bounds, cluster position /
index / attribute ranges in bounds, material index within the table, material
ranges covering a cluster's elements, unreferenced clusters, mesh clusters
appearing inside a voxel interval, or non-positive voxel `lod_error`. Every
rejection rule that was handed to dev6 as "still true in v4" is in fact still
true in v4 on these assets.

## Unverified - do not treat as audited

* **Tangent byte meaning (`TangentX` two coordinates + `TangentY` sign byte + 1
  pad).** All four new assets have `has_tangents = 0`, so the stream is absent
  and the byte layout cannot be observed. The builder comment says this, and the
  old assets also have it off. **Not proven by data.** Any viewer tangent decode
  must be treated as unvalidated until an asset with tangents exists.
* **Vertex colors.** Same situation: `has_vertex_colors = 0` everywhere, so the
  "white default" fallback for parts that lacked colors is untested by these
  assets.
* **Opacity / coverage in the B channel.** `voxel_opacity = 0` in all four
  assets, so the "B carries coverage" behaviour cannot be exercised. (The claim
  is also not new in v4, see above.)
* **Single-instance assets.** `PackedNode` now says "A single instance has no
  internal nodes: its leaf is the root." No shipped asset exercises this (all
  have > 100 instances), so the one-node case is a documented promise only.
* **Uncompressed files.** `flags` bit 0 clear was never observed; the read path
  for that branch is untested by data.
* A format-3 file with the 168-byte header (the `b5a40087` builder output) was
  reasoned about from source but no such asset exists in this repository, so its
  rejection is proven by code reading only.

## Notes for the current assignments

* dev3 (`container.py`): the header table as given is correct and can be coded
  verbatim; add the `sizeof(FileHeader) == 168` cross-check by asserting the
  table's last field ends exactly at 168, and keep `normal_precision` signed.
* dev6 (`_fallback.py`): the "old asset is a 240-byte header" premise should be
  reworded to "the archived asset is a 240-byte header"; if the mirror derives
  the header length from `format_version` it will agree with `container.py` for
  the wrong reason and diverge the moment a 168-byte format-3 file appears.
* dev7 (`order_impact.md`): findings B, C and D belong in that document. B means
  the "default representation of an internal node" question has a much smaller
  search space than v3, and D means rank numbering must be positional rather
  than error-valued.
* dev8 (`FORMAT.md`): correct the causality in A; the version bump and the
  header shrink are separate builder revisions. Record B, C and E, which are
  v4 data facts and are currently only implied by docstrings.
* dev4 (`synth_atree.py`): internal nodes must be emitted with exactly one voxel
  level, leaves with a fine -> coarse list whose values may repeat; a fixture
  with strictly increasing errors would not resemble the shipped assets.
