# The `.atree` (Assembly Tree) file format

This document describes the bytes that `atreeviewer.core` reads. It is written
from, and kept in sync with, the builder sources:

    ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.h
    ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.cpp
    ARP/Source/AssemblyTree/Builder/AssemblyTreeDefinitions.h
    ARP/Source/AssemblyTree/Builder/AssemblyTreeSettings.h
    ARP/Source/AssemblyTree/Builder/ATreeBuilder.h
    ARP/Source/AssemblyTree/Builder/ATreeBuilder.cpp
    ARP/Source/AssemblyTree/Builder/AssemblyTree.cpp
    ARP/Source/AssemblyTree/Builder/Representation.cpp
    ARP/Source/AssemblyTree/Builder/Encode/AssemblyTreeEncode.cpp
    ARP/Source/AssemblyTree/Utils/SGGX.h
    ARP/Source/Samples/AssemblyTreeBaker/UnitTest/UnitTests.cpp

The bare file names below are relative to `ARP/Source/AssemblyTree/Builder`, the
unit tests excepted, and the line numbers are against the builder *working tree*
as it stood on 2026-12-13. That distinction is not pedantry: `FormatVersion = 4`
lives at `AssemblyTreeDefinitions.h:78` of that uncommitted working copy and in no
commit, so the shipped version 4 assets were baked by a tree that git cannot name.
A claim about an earlier revision is written with the commit in front of the file
(`c213d3b9:AssemblyTreeResources.h:54`), and section 2.1 explains why a byte layout
may predate the version number that first shipped it. Everything is little endian
with no
implicit padding. The builder pins each structure size with `static_assert`, and
`container.py` pins the same sizes with module level asserts, so a silent layout
change fails loudly at import time.

Two conventions hold for the whole document.

*Version.* The bytes described here are container version 2 with format version 4
(`AssemblyTreeDefinitions.h:78`). Format version 3 is retired: the viewer reads
nothing else, carries no v3 decoder, and no compatibility switch exists. Where an
older claim was v3 only, section 9 says so. The header's *shape* is older than the
version number that first shipped it: the 168 byte header arrives at builder commit
`b5a40087`, which still wrote format 3, and only the span order and the 52 byte
instance belong to the bump itself (section 2.1). Statements in this document
therefore attribute a byte layout to a builder revision, never to a format number.

*Names.* A node's drawable content is a **representation**: either one mesh
representation or one voxel LOD representation. That is the viewer's word, and it
is the word this document uses for everything the viewer sees. The records that
carry those representations in the file keep the builder's names, because that is
who wrote them: `PackedCluster` is the stored row, `voxelClusterIndices` is the
stored index array, and `part` in this document only ever means the builder's
source mesh concept, never a viewer object. `docs/NAMING.md` owns the viewer-side
identifiers, JSON keys and archived keys; the places where this document would
have to follow it are collected in appendix B.

## 1. File layout

    offset 0        header                168 bytes, never compressed
    offset 168      payload               payload_size bytes, lz4 frame or raw

The payload is the twelve arrays of section 3 concatenated in table order. There
is no index, no trailer and no second copy of anything: the header's element
counts are the only description of where each array starts.

`flags & 1` selects compression (`AssemblyTreeResources.cpp:31`, applied at
`:219` and `:288`). When set, the payload bytes form one standard LZ4 frame
(magic `04 22 4D 18`, checked on all four shipped assets), decoded whole because
the stream cannot seek (`:341-353`). When clear, the payload follows verbatim.
No other flag bit is defined, and the shipped assets write only 0 or 1.

The header is written before the compressor sees anything, so a version gate
never needs a decompression step:

    fs.write((const char*)&header, sizeof(header));      // AssemblyTreeResources.cpp:286

## 2. Header (168 bytes)

`FileHeader` is declared at `AssemblyTreeResources.cpp:76-107` and pinned by
`static_assert(sizeof(FileHeader) == 168)` at `:108`.

| Offset | Size | Type | Field | Meaning |
| --- | --- | --- | --- | --- |
| 0 | 4 | char[4] | `magic` | `ATRE` (`:23`) |
| 4 | 4 | u32 | `container_version` | layout of header plus arrays, currently 2 (`:28`) |
| 8 | 4 | u32 | `format_version` | layout of the decoded content, currently 4 (`:322-328`, `AssemblyTreeDefinitions.h:78`) |
| 12 | 4 | u32 | `flags` | bit 0: payload is an LZ4 frame (`:31`) |
| 16 | 8 | u64 | `payload_size` | uncompressed byte size of all twelve arrays (`:82`) |
| 24 | 8 | u64 | `voxel_materials_mask` | bit i set when material i owns voxels (`:83`, set at `Encode/AssemblyTreeEncode.cpp:772-773`) |
| 32 | 4 | u32 | `num_rays` | builder setting (`:86`, `AssemblyTreeSettings.h:16`) |
| 36 | 4 | f32 | `ray_backup` | builder setting (`:87`) |
| 40 | 4 | u32 | `separable` | builder setting, boolean (`:88`) |
| 44 | 4 | u32 | `voxel_ndf` | builder setting, boolean (`:89`); see section 5.1 |
| 48 | 4 | u32 | `voxel_opacity` | builder setting, boolean (`:90`); see section 5.2 |
| 52 | 4 | i32 | `normal_precision` | builder setting, signed; the default `-1` means "not asked for" (`:91`, `AssemblyTreeSettings.h:21`) |
| 56 | 4 | u32 | `normal_bits` | octahedral bits per axis; the format stores 8 (`:94`, `AssemblyTreeDefinitions.h:25`) |
| 60 | 4 | u32 | `uv_bits` | UV quantization bits; the format stores 16 (`:95`, `AssemblyTreeDefinitions.h:33`) |
| 64 | 4 | u32 | `num_tex_coords` | UV sets per vertex and per voxel, 0..4 (`:96`, `AssemblyTreeDefinitions.h:36`) |
| 68 | 4 | u32 | `has_tangents` | tangent field present in both streams (`:97`) |
| 72 | 4 | u32 | `has_vertex_colors` | color field present in the mesh stream (`:98`) |
| 76 | 12 | f32[3] | `mesh_bounds_min` | assembly space AABB (`:101`) |
| 88 | 12 | f32[3] | `mesh_bounds_max` | assembly space AABB (`:102`) |
| 100 | 16 | f32[4] | `mesh_sphere` | sphere around the box center: center xyz, radius w (`:103`) |
| 116 | 4 | u32 | `num_materials` | number of NUL terminated names in the blob (`:105`) |
| 120 | 48 | u32[12] | `counts` | element count of each array, table order (`:106`) |

`payload_size` must equal `sum(counts[i] * element_size[i])`; the builder
computes it that way (`:257-260`), its reader asserts it (`:333-339`), and the
viewer verifies it before touching the payload. Measured on the four shipped
2026-12-13 assets (key `payload_size`): 75,679,092 / 72,576,144 / 13,755,860 /
8,734,432 bytes, each equal to its array table.

### 2.1 What the header no longer carries, and when it stopped carrying it

The header shrink and the format bump are **two different builder revisions**, so
this document attributes them separately rather than calling all of it "what
version 4 did". Measured against the builder repository:

| Builder revision | `format_version` written | header | `PackedInstance` | node voxel span |
| --- | --- | --- | --- | --- |
| `c213d3b9` ("ARP Update 2026.6.5", the archived `2026.6.5/` assets) | 3 | 240 | 56, with `partIndex` | coarse to fine |
| `b5a40087` ("ARP Update 2026.6.6") | **still 3** | **168** | 56, with `partIndex` | coarse to fine |
| working tree, which baked the four shipped assets | **4** | 168 | **52**, no `partIndex` | **fine to coarse** |

The evidence, file plus line plus the pinning text:

* `b5a40087:AssemblyTreeDefinitions.h:78` reads `constexpr uint32_t FormatVersion =
  3;`, and the same commit's `AssemblyTreeResources.cpp:107` reads
  `static_assert(sizeof(FileHeader) == 168, "FileHeader layout changed.");` -- a
  168 byte header that writes format 3.
* The same commit still has `uint32_t partIndex;` at
  `b5a40087:AssemblyTreeResources.h:34` and
  `static_assert(sizeof(PackedInstance) == 56, "PackedInstance layout changed.");`
  at `:38`; the working tree has neither, and pins 52 at `:37`.
* `b5a40087:AssemblyTreeResources.h:65` still documents the span "ordered coarse to
  fine"; the working tree's `:65` says "ordered fine to coarse: LOD0 is the
  finest". So the reversal is the last of the three changes, and it is the one that
  belongs to format 4.

Three fields therefore disappear at `b5a40087`, not at the version bump, and each
was a header field of the archived assets:

* `builder_version` (`char[64]` at offset 32, reading `ARP AssemblyTree Builder
  2.0.0`). Nothing in the current sources writes or reads a build string, and the
  header puts `num_rays` at 32, so reading an archived asset with the current
  header decodes the ASCII `"ARP "` there and reports `num_rays = 542134849`; that
  is why the version gate has to be the second thing the reader looks at, not the
  last.
* `max_cluster_bricks` (offset 116, holding 128 in all four archived assets). It was
  a builder budget, never a format limit; nothing in the builder references it any
  more, and the header puts `num_materials` at 116.
* the 4 byte tail pad at 236 (zero in the archived assets, and the reason their
  struct reached 240). `counts` now ends the struct at 168.

Offset 16 (`payload_size`) and offset 24 (`voxel_materials_mask`) did not move
across any of the three revisions, so the first 32 bytes are laid out identically
whatever the header's total length turns out to be.

**The consequence for a reader, and for anything that prints a rejection.** Header
length is not a version discriminator, and 240 is not a property of format 3 -- it
is a property of the `c213d3b9` asset generation. A format-3 file with a 168 byte
header exists for anybody who baked with the 2026.6.6 builder, and it is rejected
correctly, because `format_version` sits at offset 8 in every one of these layouts
and the gate is `container_version` 2 plus `format_version` 4 (section 7). Error
text, fixtures and tests must therefore name the version they refuse, never the
header length they happen to have seen: "uses format version 3" is a claim about the
file, "expected a 240 byte header" is a claim about one asset generation.

### 2.2 Header fields the viewer must not over-read

`num_rays` is the requested setting, not the number the voxelizer used: the
builder rounds it up to a multiple of 16 and clamps it to 1024
(`ATreeBuilder.cpp:60`, `AssemblyTreeDefinitions.h:64`), and the baker clamps the
request to `1..1024` before that. `normal_precision` is likewise a request: the
stored attribute encoding is fixed at `NormalBits` 8 regardless of it
(`AssemblyTreeSettings.h:24-27`, `Encode/AssemblyTreeEncode.cpp:559`). A reader
keys the attribute record off `normal_bits`, never off `normal_precision`.

`mesh_bounds_min`/`mesh_bounds_max` are the root node's box: the builder assigns
`resources.meshBounds = hierarchy.front().bounds`
(`Encode/AssemblyTreeEncode.cpp:621`), and all four shipped assets agree with the
root record bit for bit. `mesh_sphere` is *not* the root node's LOD sphere. Its
center is the box center and its radius is grown over the instances' local-space
spheres and the BVH nodes' own levels (`:622-650`), which in the shipped assets
makes it smaller than the root's own sphere (asset A: 7.97517 against 10.57118,
asset D: 1.82860 against 1.97796). A reader that needs a sphere around the whole
tree takes the root node's `lod_sphere`; the header sphere is the builder's own
bounding job and answers a different question.

All four shipped assets carry: `container_version` 2, `format_version` 4, `flags`
1, `num_rays` 64, `ray_backup` 0.0, `separable` 0, `voxel_ndf` 1,
`voxel_opacity` 0, `normal_precision` -1, `normal_bits` 8, `uv_bits` 16,
`num_tex_coords` 1, `has_tangents` 0, `has_vertex_colors` 0, `num_materials` 2,
`voxel_materials_mask` 0x3, and 108 bytes of material names
(`/Tree_Yoshino_Cherry_01_X/Materials/TwoSided_Material`,
`/Tree_Yoshino_Cherry_01_X/Materials/Tileable_Material`).

## 3. Array table

The element sizes are fixed by the format, the counts come from the header. The
table order is the write order (`AssemblyTreeResources.cpp:40-55`), the sizes are
`kElementSizes` (`:59-72`), and the payload concatenation follows the same
sequence (`:264-275`).

| # | Name | Element size | Element |
| --- | --- | --- | --- |
| 0 | `material_names` | 1 | NUL terminated names, blob padded to 4 bytes (`:140-152`) |
| 1 | `instances` | **52** | `PackedInstance` (was 56) |
| 2 | `nodes` | 76 | `PackedNode` |
| 3 | `voxel_representation_indices` | 4 | u32 representation index |
| 4 | `representations` | 64 | `PackedCluster`, i.e. one row per representation |
| 5 | `material_ranges` | 12 | `PackedMaterialRange` |
| 6 | `decode_infos` | 64 | `PackedDecodeInfo` |
| 7 | `mesh_positions` | 12 | f32 x, y, z (`:57`) |
| 8 | `mesh_indices` | 4 | u32 vertex index, local to the representation |
| 9 | `mesh_attributes` | 1 | bytes, see section 5 |
| 10 | `bricks` | 20 | `PackedBrick` |
| 11 | `voxel_attributes` | 1 | bytes, see section 5 |

Each array is filled in a fixed order, so the same input produces the same bytes
(`AssemblyTreeResources.h:158-167`): nodes in DFS preorder from the root; the
representation rows one source mesh at a time, each mesh row then that mesh's levels
**fine to coarse**, then the BVH nodes' own levels in node order; the voxel index
array in node order; and material ranges, decode infos, mesh streams, bricks and
voxel attributes in representation order. Measured on the shipped assets: a node's
`voxel_index_offset` is exactly the running prefix of the previous nodes' counts
(all four, no exception), the indices inside a multi-level range are ascending on
every one of them (1181 / 787 / 618 / 146 ranges), and no row index exceeds
`counts[representations]`.

### 3.1 Viewer names, disk names

The viewer renamed `part` and `cluster` away (decision recorded in
`docs/CONTRACT.md` 10.87, spellings owned by `docs/NAMING.md`), and the rename reached
`ARRAY_NAMES` and the dtype field names. **No byte moves.** The payload is located by
position: `array_views` walks the twelve arrays in header order and multiplies
`counts[i]` by the pinned element size, so a viewer-side identifier cannot change what
a file contains (`atreeviewer/core/container.py:ARRAY_NAMES` at `:60` for the names, and the
`ARRAY_ELEMENT_SIZES` asserts at `:1169-1175` for the positions). This document keeps the
builder's words wherever it is quoting a byte, and this table is the bridge.

| Byte it describes | Builder's name (authoritative for the bytes) | Viewer name after the rename | NAMING.md row |
| --- | --- | --- | --- |
| array 4, the row per representation | `clusters`, `PackedCluster` | array label `representations`, dtype `REPRESENTATION_DTYPE`, reader attribute `representation_rows` | A01, A03, A43/A14 |
| array 3, the index stream a node's span reads | `voxelClusterIndices` / `voxel_cluster_indices` | `voxel_representation_indices` | A02 |
| `PackedNode.meshClusterIndex`, node offset 64 | `mesh_cluster_index` | `mesh_representation_index` | A122 |
| the flag bit that separates a mesh row from a voxel row, row offset 0 | `ClusterFlagVoxel` | `REPRESENTATION_FLAG_VOXEL` | A04 |
| a node's span pair, row offsets 68 and 72 | `voxelIndexOffset`, `voxelIndexCount` | unchanged in NAMING.md so far | -- |
| the reader's own accessor for the span | `AtreeResource.voxel_cluster_indices` | `voxel_representation_indices` | A44, A85 |

Two notes for whoever lands the rename:

* the `mesh_representation_index` field of `NODE_DTYPE` (`container.py:1083`, field `:1097`) needs A122's row
  for `synth_atree.NODE_DTYPE`, because the reader's dtype table and the fixture's are
  two separate string literals that have to agree; NAMING.md currently names only the
  fixture side.
* Where this document quotes a builder identifier -- `PackedCluster`, `voxelLOD`,
  `voxelIndexCount`, `AssemblyTreeResources.h:65` -- it is quoting a file that is not
  being renamed. Those stay. Sections 2, 3, 4 and 5 are byte descriptions, and their
  field names are the disk names; the viewer-facing vocabulary starts at section 6.

## 4. Structures

### PackedInstance (52 bytes)

`AssemblyTreeResources.h:32-37`, pinned by
`static_assert(sizeof(PackedInstance) == 52)`.

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | f32[3][4] | `transform` | rows 0..2 of the part-to-assembly matrix |
| 48 | f32 | `max_scale` | largest axis scale of the transform |

The matrix acts on **column vectors**, so the translation lives in column 3:
`p' = M @ p`, with the implicit last row `0 0 0 1`. `model.instance_matrix` lifts
the three rows to a 4x4 and `model.matrix_for_row_vectors` produces the
transposed form a row-vector shader wants.

**Version 3 stored `part_index` as a u32 at offset 0 and the record was 56 bytes.
It is gone.** The builder's input still has a part index per assembly node
(`ATreeBuilder.h:36-40`), but the encode step writes only the transform
(`Encode/AssemblyTreeEncode.cpp:566-578`), so nothing in the file names a part.
What survives is the grouping that identity produced, and it is recoverable: the
leaves that place one source mesh share the same `mesh_representation_index` *and* the
same voxel range. Measured: asset A has 1181 leaves pointing at 7 distinct mesh
rows, and for every one of those 7 the set of voxel ranges named by its leaves has
exactly one element; asset D has 146 leaves, 3 mesh rows, one range each. Section
6 and `docs/NAMING.md` carry the consequence for the ownership query.

`max_scale` is the largest of the three column scale factors of the 3x3, i.e.
`FMatrix44f::GetScaleVector().GetMax()` (`BuildMath.h:40-56`). Measured bit for
bit against all 1181 instances of asset A and all 146 of asset D: the stored
number equals the max column norm exactly, and equals the max *row* norm for only
827 and 105 of them, so the column formula is the one to reproduce.

`max_scale` matters for LOD selection: a local-space representation's
assembly-space error is `representation.lod_error * instance.max_scale`
(`AssemblyTreeResources.h:35`, applied at `Encode/AssemblyTreeEncode.cpp:383`).
Verified on the shipped
data: for every leaf, `node.lod_error` equals the coarsest error in its own voxel
range times its instance's `max_scale` (1181 / 787 / 618 / 146 nodes, no
violation).

### PackedNode (76 bytes)

`AssemblyTreeResources.h:52-67`, pinned by
`static_assert(sizeof(PackedNode) == 76)`. The size and every field offset are
unchanged since `c213d3b9`; what changed is what three of those offsets are
promised to hold -- the span order at `:68`/`:72`, the union that `:0`/`:12`/`:24`
describe, and the count of levels an internal node is expected to carry -- plus the
builder's name for `:44`.

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | f32[3] | `bounds_min` | subtree box, assembly space: the union of the children's boxes **and of every representation this node carries** (`:49-51`, `:54`) |
| 12 | f32[3] | `bounds_max` | same union (`:49-51`, `:55`) |
| 24 | f32[4] | `lod_sphere` | LOD sphere center xyz, radius w; the same union rule, so it contains the children's spheres and the node's own levels (`:56`; the builder's field name is `boundingSphere`, it was `boundingLOD` at `c213d3b9:56`) |
| 40 | f32 | `lod_error` | error of the node's **coarsest** representation (`:57`) |
| 44 | f32 | `parent_lod_error` | **finest** error of the parent's representations, `1e10` at the root (`:58`, `AssemblyTreeDefinitions.h:72`) |
| 48 | u32 | `mip_level` | 0 at a leaf, `1 + max(children)` above (`:59`) |
| 52 | u32 | `child0` | `0xFFFFFFFF` for a leaf |
| 56 | u32 | `child1` | `0xFFFFFFFF` for a leaf or a single-child node |
| 60 | u32 | `instance_index` | leaf only, else `0xFFFFFFFF` (`:62`) |
| 64 | u32 | `mesh_representation_index` | leaf only, else `0xFFFFFFFF` (`:63`) |
| 68 | u32 | `voxel_index_offset` | first entry in `voxel_representation_indices` (`:64`) |
| 72 | u32 | `voxel_index_count` | how many, **ordered fine to coarse: LOD0 is the finest** (`:65`) |

Node 0 is the root and the array is in DFS preorder, so a subtree occupies the
contiguous range `[node, node + size)` and every child index is larger than its
parent's index (`Encode/AssemblyTreeEncode.cpp:358-407`). Measured on all four
assets: no child index precedes its parent, and `mip_level` obeys the leaf rule
without exception. A single-instance assembly has no internal nodes at all: its
leaf is the root (`AssemblyTreeResources.h:46`, and the unit test that pins it,
`ARP/Source/Samples/AssemblyTreeBaker/UnitTest/UnitTests.cpp:766-770`, "The root of a
single instance assembly is a leaf.").

What moved since version 3, in the builder's own words:

* `:68`/`:72` name a ladder stored from the **fine** end: `voxelIndexCount` is
  "Number of voxel representations, ordered fine to coarse: LOD0 is the finest" (`:65`),
  where the same line at the pinned v3 revision read "ordered coarse to fine"
  (`AssemblyTreeResources.h:65` at `b5a40087`). This is the one real data change
  in this struct, and section 8.1 is the reader's side of it.
* `:44` is a rename, not a redefinition. The v3 builder called it
  `parentLODError`, "Error of the parent's finest level; RootParentLODError at the
  root" (`AssemblyTreeResources.h:58` at `b5a40087`); the v4 builder calls it
  `parentMinError`, "Finest error of the parent's representations" (`:58`). Same
  value, same sentinel. Measured on the v4 assets: for every parent-child link,
  the child's `:44` equals the *minimum* `lod_error` over the parent's own voxel
  range (2360 / 1572 / 1234 / 290 links, no violation), and the root holds `1e10`.
  The viewer's field name and summary key are a naming question for
  `docs/NAMING.md` (appendix B); the value is not.
* `:40` keeps its meaning -- the error of the node's coarsest representation,
  `getMaxError` over the node's own levels times `max_scale` for a leaf
  (`Encode/AssemblyTreeEncode.cpp:383`, `:397`, `:325-333`) -- and only the
  comment's noun changed, "coarsest voxel level" (`:57` at `b5a40087`) to
  "coarsest representation" (`:57`).
* `:0`/`:12`/`:24` describe a **wider union**. The v4 struct comment states it in one
  sentence -- "A node's box and LOD sphere are the union of its children's and of
  every representation the node carries itself" (`AssemblyTreeResources.h:48-50`) --
  where `c213d3b9:AssemblyTreeResources.h:54` had "the union of the children's boxes, or the box of a leaf
  instance's points" and no union sentence at all above it. The consequence is not
  cosmetic: an assertion of the form "a leaf's box equals the transformed point box
  of its instance", or "the root sphere is derived from its children only", is a
  different invariant now, and a viewer that culls against a box it fitted itself can
  be too tight without ever raising. Section 8.5 and `docs/CONTRACT.md` 10.89 carry
  the reader-side rule.
* An internal node is now expected to carry **one** voxel level, the root included.
  `AssemblyTreeResources.h:44-45` says "An internal node names two children and its
  own voxel level", where `c213d3b9:46-48` said "its own voxel levels: one, or for
  the root its proxy plus the extra levels above it. A single-child node only exists
  above a lone instance that has extra root levels." Measured, both halves are real:
  the v4 internal spans are `{1: 1180}`, `{1: 786}`, `{1: 617}`, `{1: 145}`, while the
  archived assets' internal spans were `{1: 1179, 3: 1}`, `{1: 785, 3: 1}`,
  `{1: 616, 3: 1}`, `{1: 144, 3: 1}` -- in v3 the root carried three levels, and asset
  D's v3 root ladder is `(0.141160, 0.106056, 0.079681)` on node 0, which has children
  1 and 248 and no mesh. This is a **shape of the shipped data, not an invariant**: a
  multi-level internal node is something a real generation of the builder produced, so
  a reader must not special-case "internal means one level" or "only the root can have
  several". Section 8.1 and `docs/CONTRACT.md` 10.89 say what the viewer does instead.
* Because of the line above, `child.parent_lod_error == parent.lod_error` happens to
  hold on every link of all four v4 assets (2360 / 1572 / 1234 / 290), and fails on
  exactly two links per archived asset -- the two children of their 3-level root. The
  equality is a consequence of internal nodes carrying one level, not a definition:
  the builder still computes the first with `getMaxError` and the second with
  `getMinError`. Dropping `:44` and reading the parent's `:40` instead is a latent bug
  the moment an internal node carries a ladder again.

### PackedCluster (64 bytes) -- one row per representation

`AssemblyTreeResources.h:80-103`, pinned by
`static_assert(sizeof(PackedCluster) == 64)`. Unchanged from version 3 in size
and offsets; `flags` is 0 for a mesh representation and `ClusterFlagVoxel` 1 for
a voxel one (`AssemblyTreeDefinitions.h:84-85`), and the payload of the other
kind is zero. Measured: on assets A and D the mesh rows have all five voxel-only
fields zero and the voxel rows have all six mesh-only fields zero, so `flags` is
the only discriminator a reader needs.

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | u32 | `flags` | 0 = mesh, 1 = voxel; the other payload is zero |
| 4 | f32 | `lod_error` | voxel size for a voxel representation, 0 for a mesh one (`:76-78`, `Representation.cpp:153`); the container stores no second pitch, so a reader that names the field `voxel_size` is copying this number, not measuring another one |
| 8 | u32 | `decode_info_index` | index into `decode_infos` |
| 12 | u32 | `first_material_range` | index into `material_ranges` |
| 16 | u32 | `num_material_ranges` | count of them |
| 20 | u32 | `num_verts` | mesh only |
| 24 | u32 | `position_offset` | mesh only, index into `mesh_positions` |
| 28 | u32 | `num_tris` | mesh only |
| 32 | u32 | `index_offset` | mesh only, index into `mesh_indices` |
| 36 | u32 | `attribute_offset` | mesh only, byte offset into `mesh_attributes` |
| 40 | u32 | `attribute_stride` | mesh only, bytes per vertex |
| 44 | u32 | `num_voxels` | voxel only |
| 48 | u32 | `brick_offset` | voxel only, index into `bricks` |
| 52 | u32 | `num_bricks` | voxel only |
| 56 | u32 | `voxel_attribute_offset` | voxel only, byte offset into `voxel_attributes` |
| 60 | u32 | `voxel_attribute_stride` | voxel only, bytes per voxel |

Mesh rows tile `mesh_positions`: the rows of one part are disjoint ranges and
their union is the whole array, so the sum of `num_verts` over mesh rows equals
`counts[mesh_positions]` (`Encode/AssemblyTreeEncode.cpp:706-708`). Measured on
all four assets: the identity holds, `attribute_offset` is strictly increasing,
and the mesh and voxel attribute streams are exactly
`sum(num_verts * attribute_stride)` and `sum(num_voxels *
voxel_attribute_stride)` bytes. One element is one vertex, a 12 byte `f32x3`, so
no division by three belongs here; `position_offset` is a vertex index, not a
byte offset.

One row per representation, and one decode info per row: `decode_infos` is sized
to the row count and `decode_info_index` is set to the row's own index
(`Encode/AssemblyTreeEncode.cpp:683-694`). Measured: `counts[decode_infos] ==
counts[representations]` and the field is the identity on all four assets. A reader must
still follow the field rather than assume it -- the indirection is what the
format declares (`AssemblyTreeResources.h:84`), and a synthetic file is free to
spell it out of order.

### PackedMaterialRange (12 bytes)

`AssemblyTreeResources.h:106-112`. `first_element` (u32) is relative to the
representation's first triangle, or first brick for a voxel one;
`num_elements` (u32); `material_index` (u32) indexes the material table. The
ranges of a representation are contiguous and cover every element exactly once
(`Encode/AssemblyTreeEncode.cpp:158-168`, `:173-229`). Measured on the four shipped
assets (key `material_ranges`): 2472 / 1684 / 1274 / 330 ranges tile without a gap.

### PackedDecodeInfo (64 bytes)

`AssemblyTreeResources.h:116-121`. `uv_scale` f32[4][2] then `uv_bias` f32[4][2],
one pair of components per UV set. Sets at or beyond `num_tex_coords` are zero.
Dequantization is `uv = bias + q * scale` with `q` the stored 16-bit value
(`AssemblyTreeResources.h:114-115`, `Encode/AssemblyTreeEncode.cpp:96-102`,
`:288-292`).

No component is negated and no origin is moved: the stored `v` keeps the origin of
the tool the asset was exported from, so `v = 0` is the *bottom* of the image and
`v = 1` the top. That is the GL convention, and it is what the USD import path
leaves behind too -- the reference sample gets it by baking the `UsdPreviewSurface`
y-flip into the imported UVs. Nothing in a decoder should "correct" it: the viewer
matches the reference by turning the decoded texture rows over once on the way to
the GPU, in `render/materials_gpu.load_image_rgba` (contract 10.50), so the `uv0`
channel can keep reporting the stored number and one map still lands correctly on
both the mesh and the voxel path. Flipping `v` here would flip every map twice.

### PackedBrick (20 bytes)

`AssemblyTreeResources.h:132-138`, pinned by
`static_assert(sizeof(PackedBrick) == 20)`. Unchanged from version 3.

| Offset | Type | Field |
| --- | --- | --- |
| 0 | u32[2] | `voxel_mask` |
| 8 | u32[2] | `position_and_max` |
| 16 | u32 | `vertex_offset` |

A brick is a 4x4x4 block of the representation's voxel grid. The occupancy bit of
voxel `(x, y, z)` inside the brick is `x | y << 2 | z << 4`
(`Representation.cpp:596-612`), and the mask is stored bit reversed so the builder
can count leading zeros (`AssemblyTreeResources.h:126-127`,
`AssemblyTreeResources.cpp:174-177`):

    mask64 = (reverse_bits_32(voxel_mask[0]) << 32) | reverse_bits_32(voxel_mask[1])

`position_and_max[0]` packs, least significant bit first: `block_max.x - 1` in
bits 0..1, `block_max.y - 1` in bits 2..3, `block_max.z - 1` in bits 4..5, then
the 19 bit signed origin `x` in bits 6..24 and the low 7 bits of `y` in bits
25..31. `position_and_max[1]` holds bits 7..18 of `y` in bits 0..11 and `z` in
bits 12..30 (`AssemblyTreeResources.cpp:179-190`,
`Encode/AssemblyTreeEncode.cpp:484-489`). Each component is sign extended from
19 bits (`AssemblyTreeDefinitions.h:18`), so it spans `-262144..262143`, and the
builder refuses a position that does not fit rather than truncating it
(`Encode/AssemblyTreeEncode.cpp:470-478`).

`vertex_offset` is the **global** index of the brick's first voxel in
`voxel_attributes`, that is `voxel_attribute_offset / voxel_attribute_stride` for
the representation's first brick (`Encode/AssemblyTreeEncode.cpp:740-746`). Bricks
inside a representation are ordered by strictly increasing `vertex_offset`, and a
brick's voxels occupy `[vertex_offset, vertex_offset + popcount(mask))` in
ascending mask bit order (`Representation.cpp:567-616`). Consequently the per
representation voxel count equals the sum of the mask popcounts. Measured on all
four assets: the first-brick identity, the strict increase, and the popcount sum
hold for every voxel row (key `voxel_rows`: 1229 / 835 / 634 / 162 of the stored
1236 / 842 / 637 / 165 rows), and no brick is empty or fully packed.

The center of a voxel, in the space the representation lives in, is

    (brick_origin + brick_offset + (0.5, 0.5, 0.5)) * lod_error

(`AssemblyTreeResources.h:76-78`, `Representation.cpp:480`). `decode.brick_fields`
and `decode.unpack_brick` do all of this in one vectorized pass.

## 5. Attribute streams

Both streams are fixed stride records. `normal_bits` has to be 8 -- section 7 says
what a reader does when it is not -- so each octahedral pair is two bytes followed
by two padding bytes (`AssemblyTreeDefinitions.h:38-41`). The record layouts and
the two stride formulas are unchanged in version 4
(`AssemblyTreeResources.h:210-231`):

Mesh record, `attribute_stride` bytes:

    normal   u8[2]  octahedral x, y        (bytes 2,3 padding)
    tangent  u8[4]  only when has_tangents: octahedral x, y of tangentX, then
                    0xFF when tangent.w >= 0 else 0x00, then padding
    color    u8[4]  only when has_vertex_colors: RGBA8
    uv0..n   u16[2] num_tex_coords pairs

Voxel record, `voxel_attribute_stride` bytes: identical, except the color field
is always present (the builder writes white when the source lacked colors --
`ATreeBuilder.cpp:51-54`, `Encode/AssemblyTreeEncode.cpp:760-767`).

    mesh_stride  = 4 + 4*has_tangents + 4*has_vertex_colors + 4*num_tex_coords
    voxel_stride = 4 + 4*has_tangents + 4                  + 4*num_tex_coords

Measured on the shipped assets: `num_tex_coords` 1 with neither tangents nor
vertex colors gives mesh stride 8 and voxel stride 12, and both streams are the
product of that stride and the element count.

Octahedral decoding mirrors `octahedronDecode` (`AssemblyTreeResources.cpp:196-209`,
`AssemblyTreeDefinitions.h:24`):

    fx = x * (2 / (2^bits - 1)) - 1
    fy = y * (2 / (2^bits - 1)) - 1
    fz = 1 - |fx| - |fy|
    t  = clamp(-fz, 0, 1)
    fx += (fx >= 0 ? -t : t)
    fy += (fy >= 0 ? -t : t)
    n  = normalize(fx, fy, fz)

`(0, 0)` decodes to -Z and the grid center decodes to +Z, which is what the
builder's encoder produces for an axis aligned normal; a zero-length input normal
is written as `(0, 0)` explicitly (`Encode/AssemblyTreeEncode.cpp:499-506`).

Colors normalize by 255 (`AssemblyTreeDefinitions.h:27-30`,
`Encode/AssemblyTreeEncode.cpp:138-144`). The alpha channel of a voxel color
carries the NDF anisotropy, not opacity, so the viewer's own opacity comes from
the material editor instead.

### 5.0 Which voxel color channel carries what

Two builder comments disagree about one byte, and neither of them is new in
version 4 -- so this is an upstream question that predates the format bump, not a
v4 change a reader has to catch up with. `AssemblyTreeResources.h` describes the
voxel record as "RGBA8 color (A is the NDF anisotropy, B the coverage when opacity
is on)" (`:218-221`), and `AssemblyTreeDefinitions.h:27-29` says the alpha channel
"carries the NDF anisotropy (or the coverage when opacity voxels are enabled)".
One puts the coverage in `b`, the other in `a`. Both sentences are verbatim in
`AssemblyTreeResources.h:221` and `AssemblyTreeDefinitions.h:47-49` at
`c213d3b9` -- the revision that baked the archived `2026.6.5` assets -- so a v3
reader faced exactly the same contradiction, and the archived assets' bytes carry
it too.

What the sources actually do is narrower than both. The builder writes the color
channel from the interpolated mesh color (`Encode/AssemblyTreeEncode.cpp:760-763`)
and then overwrites only `color.a` when `voxel_ndf` is on
(`Representation.cpp:489-497`). The coverage it computes from the ray samples
(`Representation.cpp:363`) is used to thin the voxel set when `voxel_opacity` is
*off* (`:385-412`) and never reaches a vertex attribute anywhere in the encode
step. So no checked-in code path puts a coverage number into `color.b`.

All four shipped assets have `voxel_opacity` 0, and `color.b` is 255 for every voxel
in them -- the whole attribute stream, re-read on 2026-12-13 as 1582185, 1412957,
511397 and 199227 records of stride 12 for A/B/C/D, not a sample -- which is what the
white default produces when the source mesh has no vertex colors.

Consequences for the reader, in order of safety:

* `color.a` keeps its documented meaning whenever `voxel_ndf` is 1, and sections
  5.1 to 5.3 stand on that.
* With `voxel_opacity` 0, `color.b` is an ordinary color channel. That is the only
  case the shipped assets and the tests exercise.
* With `voxel_opacity` 1, `color.b` is *claimed* by the header comment to carry
  coverage and is not produced by the current builder. A reader must not build a
  rule on it yet. Appendix C asks the lead whether the viewer should (a) read `b`
  as coverage only when `voxel_opacity` is 1, or (b) ignore `b` until the upstream
  writer exists. The viewer's current `A_DATA_COVERAGE` name (section 5.2) already
  reads the wrong byte for that setting, which is a second reason to keep this
  open.

### 5.1 A voxel normal is an axis, not a direction

`voxel_ndf` is 1 in every shipped asset, and when it is the builder overwrites
each voxel's interpolated mesh normal with the principal axis of that voxel's
normal distribution function: the area weighted second moment tensor of the
normals inside the cell, reduced to its most isotropic eigen pair, and the
leftover axis is what gets stored. See `Builder/Representation.cpp` 489-497 (the
`voxelNDF` branch of the voxel writing loop) and `Utils/SGGX.h` 128-164
(`fitIsotropic`), which picks the most nearly equal pair of scales into `alpha.x`,
the leftover into `alpha.y`, and `alpha.y`'s eigenvector as the center. An axis
has no agreed sign, and that changes what a reader may conclude from the bytes.

(The version 3 text of this section cited `Builder/Representation.cpp` 563-573
under the name `voxelsToVertices` and `Builder/SGGX.cpp` 141-173. Neither the
function name nor the file exists in the current sources; the citations above are
the version 4 locations of the same two decisions.)

The **sign carries nothing**. An eigenvector is defined only up to sign, so the
stored direction faces the surface or away from it according to the solver rather
than the geometry. Measured on asset A against the mesh normals the voxels were
built from, restricted to the voxels whose anisotropy byte says the axis is
trustworthy: 0.94 to 0.95 of them agree with the surface to within 0.9 absolute
dot product, and of those 0.58 point along the surface normal and 0.36 against
it -- while two neighbouring voxels agree with each other 0.86 of the time. So
the field is smooth and orientation free. A
reader that takes the sign for surface orientation puts a third of every voxel
leaf in the opposite hemisphere from the same leaf drawn as a mesh. The viewer
turns a voxel normal toward the eye whatever the material's double sided flag
says, in `shade_fragment()`, and carries that decision in the `axis_normal` slot
of `DrawParams`.

The **byte says whether the axis is the normal or the plane it lies in**. A
scale is the root mean square of the cell's normals along its direction, so a
large scale means they vary along it and a negligible one means they do not.
`fitIsotropic` averages the most nearly equal of the three scales into `alpha.x`,
keeps the leftover as `alpha.y` and its eigenvector as the axis, and the builder
writes `1 - 0.5 * alpha.y / alpha.x` where `alpha.x` exceeds `alpha.y` and
`0.5 * alpha.x / alpha.y` where it does not (`Representation.cpp:496`,
`SGGX.h:140-163`).

* A byte below 0.5 is the leftover scale standing over a negligible pair. The
  cell holds a patch of one normal, the axis is that normal, and only the sign is
  missing -- which is what the paragraph above says a sign is worth.
* A byte above 0.5 is a wide pair and a leftover of nothing. The normals lie in
  the plane across the axis, so the axis is the axis of a tube -- a twig, a leaf
  edge -- and it is a direction to shade *within* rather than to shade with.
* Three equal scales answer exactly 0.5 and take the first reading. For a cell
  that really is a ball of normals that reading is a coin toss, and 5.3's deciles
  say the middle of the scale is empty, so nothing is staked on it.

The anisotropy byte therefore predicts which end a record sits on. Bucketed the
same way, `color.a` below 0.10 averages 0.984 absolute dot product with 0.97 of
its voxels above 0.9, while `color.a` above 0.85 averages 0.129 with 0.008. That
second group is about 0.45 of all voxels, and 0.129 is far under the 0.5 a random
direction would average, so those axes lie systematically *in* the surface plane
rather than at random. A cell whose negligible pair is exactly zero reaches the
second reading by another road: the ratio the builder compares is `0 / 0`, which
is not a number and so never beats the running maximum (`SGGX.h:149-153`), and
the axis handed back is whichever eigenvector the solver returned for the
degenerate eigenvalue. Nothing else in the record recovers a direction within that
plane, and this viewer does not go looking for one outside it:
`ndf_visible_normal()` in `render/shaders/common.wgsl` answers with the mean of
the half of the ellipsoid the eye sees, which is a function of the axis and the
byte alone. What that mean leaves unexplained is the distribution's own spread
inside one cell, and the residual a voxel view of the normal channels keeps
against a mesh view is a measurement of it, not of the rule. See `docs/CONTRACT.md`
10.57 to 10.59 for the taper and the transfer this replaced, and 10.66 for the
reading that stands.

Those dot-product figures were measured on the version 3 asset A. The v4 assets
reproduce the *shape* of the byte: sampling the whole first voxel representation
of asset A gives `color.a` from 1 to 255 with a mean of 110 over 221,829 voxels,
the last one 92 to 163 with a mean of 129 over 425, and across the first 800,000
voxels of the stream 0.574 of the bytes sit below the 0.5 switch and 0.426 above
(it is 0.616/0.384 on C, 0.627/0.373 on D). The re-run of the agreement
measurement against v4 mesh normals is a verification task, not a format change;
section 9 marks it "still to be re-run".

### 5.2 The same byte means two different things in two streams

A mesh color is RGBA8 and its alpha is opacity, so `alpha_clip` fades a mesh out. A voxel color reuses
that byte for the NDF anisotropy, and the two uses are not merely unrelated, they are inverted: the
low end of the scale is the *trustworthy* case. Measured on asset A against the mesh normals the voxels
were built from, restricted to the voxels within 2.5 voxel widths of a mesh vertex -- the shell a camera
sees -- the records below 0.10 average 0.9865 absolute dot with the surface and those above 0.85 average
0.0764, while the median over that shell is 0.116 against a `DEFAULT_ALPHA_CLIP` of 0.333.

So a reader that treats the byte as opacity discards most of the visible surface in every material
channel, and discards the voxels whose normal is right first. `world_normal` and `base_color` are
material channels and `vertex_normal` is not, which is why the two normal channels can disagree with
each other over one asset. The viewer therefore says in `DrawParams.color_a_data` which of the two a
draw's lane is -- `A_DATA_COVERAGE` when the header's `voxel_ndf` is 0, `A_DATA_ANISOTROPY` when it is
1, `A_DATA_OPACITY` for a mesh -- and keeps vertex alpha at 1.0 for a voxel; the material editor's
opacity still applies, because that is the channel the rule points at. See `docs/CONTRACT.md` 10.56
and 10.63.

Section 5.0 is the reason the coverage name in that list is only half a story in
version 4: when `voxel_ndf` is 0 the header *also* says something about `color.b`,
and the ruling above is about `color.a`. Nothing about `voxel_ndf` changed between
versions, so the ruling stands as written for the byte it measured.

### 5.3 The anisotropy byte picks which normal a voxel carries

The same byte that section 5.2 refuses as opacity answers a second question: whether the record's axis
is a normal at all. Bucketed by decile against the mesh normals the voxels were built from -- each voxel
scored against the area weighted mean of the mesh normals around it, which is what the builder had in
hand when it made the axis -- the stored axis averages 2 to 13 degrees from that target in the deciles
below `color.a` 0.21 and 80 to 89 in those above, and the transition happens between 0.106 and 0.212 with
no bucket in between. On asset A's node 11 that puts the crossover near 0.21, well below the 0.30 a coarse
bucketing had suggested. So an isotropic distribution leaves a usable normal in the record and a
degenerate one leaves an axis lying in the surface plane, and the byte says which case a record is.

What a reader does with the degenerate half is its own choice, because nothing in the format records a
second normal there. Scoring it against that same target is not even a well posed question: a thin sheet
holds two sets of opposite mesh normals, they cancel in the area weighted mean, and what survives is a
residual whose length as a fraction of the area folded into it -- its coherence -- is low exactly where the
byte is high. The stored axis of a degenerate voxel measures 87 to 90 degrees from that residual, which is
what a direction lying in the plane of a surface whose average normal points elsewhere looks like, but the
comparison is against noise. What is not noise is the mesh itself, and a leaf node points at it: offset 64
of the node record gives the mesh representation the voxels of that node were sampled from, so a reader
that has both can ask the triangles which way the surface faces. Folded into the hemisphere of the nearest
triangle, so the two faces of a leaf cannot cancel, that answer reaches 0.88 to 0.92 of the voxels of the
shipped leaf and sits 10.8 degrees from the surface they lie in, against 22 for a plane fitted through the
voxel neighbourhood at 0.24 coverage, 52 for a box face and 90 for the stored axis.

That second source is reachable, and a reader may use it. This viewer no longer does. A direction read
off the mesh and written into the voxel draw makes the voxel channel's agreement with the mesh a
restatement of the mesh's own answer, and it stops being a voxel view of the tree on any frame that did
not load that representation -- a distant leaf, a mesh the asset does not ship, a session under a memory
budget. The facts above stand as a description of what the record leaves on the table, and
`docs/CONTRACT.md` 10.66 records the withdrawal of the transfer that used them; `render/voxel.surface_planes`
is gone with it.

What remains in the format about the side of a direction is the part no source can settle. The shipped
asset's triangles sit 0.71 of a voxel side from an antipodal one, so "the nearest triangle" between two
faces of a leaf is a coin toss and 0.26 to 0.38 of the plane directions a neighbourhood fit hands back
point the opposite way to their neighbours'. A leaf modelled as a closed solid carries no more sign
information in its voxels than the eigenvector does, which is why 5.1's rule turns the axis toward the
eye rather than trusting the byte's. `docs/CONTRACT.md` 10.62 measured the two faces and the ties,
10.61 the boundary an earlier trust lane was tested on, 10.59 the transfer it was tested with, 10.58 the
plane rule that preceded it and 10.57 the box face rule before that.

Every number in this section is a version 3 asset measurement. Node offset 64 is
the same field in version 4 and the NDF branch is the same code, so nothing here
is *invalidated*; what is unverified is whether the v4 rebake moved the
distributions. Section 9 lists the re-runs.

## 6. Spaces: what a representation lives in

This is the rule the renderer must never get wrong, and version 4 did not change
it (`AssemblyTreeResources.h:69-79`):

* A **mesh representation** is a whole source mesh in its own space. Draw it with
  the leaf's instance transform.
* A **voxel representation referenced by a leaf node** is one of that same
  mesh's LOD levels, so it is in the same space as the mesh and takes the same
  instance transform.
* A **voxel representation referenced by an internal node** is a BVH proxy that
  the builder already merged in assembly space. Its transform is the identity;
  applying the instance matrix to it would double transform it.

The shipped data shows the split directly. In asset A, 1181 leaves reference 76
distinct voxel representations and 7 mesh representations, and every one of those
76 is shared by more than one leaf -- up to 260 leaves at once -- with the leaves
that share one carrying different instance transforms. A row that several
differently placed leaves draw cannot be assembly space. The 1180 internal nodes
reference 1180 distinct voxel representations, exactly one each, with no overlap
with the leaf side; those are pre-merged assembly space proxies (and the builder
says every internal node has two children and one level of its own,
`Encode/AssemblyTreeEncode.cpp:339`). Assets B, C and D give the same picture:
mesh rows are shared, internal rows have a single owner.

`AtreeResource.representation_space(representation_index)` returns `"local"` or `"assembly"`
and `AtreeResource.transformed_positions(node, representation_index)` applies the rule for
the caller. The rule does not depend on the words: node bounds, LOD spheres and
`mesh_bounds_*` in the header are all assembly space.

The two string values are frozen by `docs/CONTRACT.md` 10.86: the local-space answer
is `"local"`, assembly space stays `"assembly"`, and an unrecognised value is a loud
failure rather than a silent fallback to the identity transform. **landed** --
`atreeviewer/core/model.py:26` defines `SPACE_LOCAL = "local"`,
`pack_draw_params` defaults to `space: str = DRAW_SPACE_LOCAL`
(`atreeviewer/render/geometry.py:pack_draw_params` `:870`), and lane 21 is packed through
`draw_space_lane` (`:861`, called at `:931`), which sends any other token to
`normalize_draw_space` (`:842`) and raises `GeometryUploadError` there. The retired
spelling has no alias in `DRAW_SPACE_LANES`, so a caller still handing it over fails on
the spot. The WGSL lane keeps its 0/1 meaning: the words are viewer-side, the byte is not.

The mesh representation is shared by every leaf that places its source mesh, so
several leaf nodes reference one row. `representation_owner_instance` and
`part_of_mesh_cluster` reported the lowest numbered owning leaf, purely so the
answer is stable across loads. **In version 4 there is no `part_index` to return,
so `part_of_mesh_cluster` has nothing behind it**: the identity that used to be a
number in the file is now the group of rows a leaf points at, and the only honest
owner query is over the nodes. `docs/NAMING.md` fixes the replacement signatures;
whatever they are, the derived facts the reader can offer are these, and all of
them are measurable on the shipped assets:

* the owning leaf set of a row, ordered, from the node records (the union of the
  `voxel_index_offset` ranges and the leaf `mesh_representation_index` values);
* for a leaf, its instance, its mesh row, and its ordered voxel range -- the
  triple that replaces a part index;
* the grouping of leaves that share a mesh row and a voxel range, which is what
  the retired `part_of_mesh_cluster` was really reporting.

**The one route that is closed.** Ownership is read from the node table and from
nothing else (`docs/CONTRACT.md` 10.85). A span's length, its position in
`voxel_representation_indices`, and the order of the rows are not evidence of an owner. On
today's data they look like evidence and are not: every leaf span is a contiguous
ascending run (asset A has 1181 multi-level spans but only 7 distinct index tuples,
`(52..61)` repeated 260 times being one of them), and the builder's own fill rule
promises only "voxel representation indices in node order"
(`AssemblyTreeResources.h:164`). A reader that groups by contiguity is
therefore correct on all four shipped assets and unrecoverable when the builder
orders a span any other way -- and a row can legitimately be referenced by a leaf
and by an internal node's neighbours in the same file, which no run length can see.

The same rule reads back through the instances: each of the 1181 instances of A is
named by exactly one leaf, none is unreferenced and none twice, and the number of
distinct mesh rows equals the source-mesh count (7 for A and B, 3 for C and D) -- so "which
mesh does this instance place" is answerable, but only by way of the leaf node.
Nothing in the file answers it from the instance record alone.

## 7. Versions and rejection rules

`container_version` describes the header and the array table, `format_version`
describes the decoded content. They change independently. The reader accepts
exactly container version 2 and format version 4 and raises `AtreeFormatError`
naming both the number it read and the number it wanted, because anything else
would produce plausible looking garbage.

The order of the gates matters, because the first 32 bytes are laid out the same in
every header the builder has written since container 2 (section 2.1): a version 3
asset passes the magic test and the container test, so `format_version` at offset 8
is the gate that rejects it, and nothing else is. Measured on the four files under
`assets/yoshino_cherry_01/2026.6.5`: magic `ATRE`, `container_version` 2,
`format_version` 3 -- the reader must stop there and say "format 3" rather than
continue into a header whose offset 32 is a build string.

Header length must not enter that decision, in either direction. The archived
assets are 240-byte-header files because they came from `c213d3b9`; a file baked by
`b5a40087` is a **format 3 file with a 168 byte header** (`AssemblyTreeDefinitions.h:78`
reading `constexpr uint32_t FormatVersion = 3;` under
`AssemblyTreeResources.cpp:107` reading
`static_assert(sizeof(FileHeader) == 168, "FileHeader layout changed.");`), and the
gate above refuses it with the same words. No such asset is in this repository -- the
rejection is proven by reading the sources, not by a sample -- so a reader that
derives the header length from `format_version`, or a message that promises a byte
count, agrees with the correct reader for the wrong reason and diverges the moment
count, agrees with the correct reader for the wrong reason and diverges the moment
such a file appears. This is why the reader consumes exactly `HEADER_SIZE` bytes
(`atreeviewer/core/container.py:34`, itemsize assert `:114`, length check `:237-240`,
version gate `:322-333`), and why the header offsets are asserted against the table
rather than derived from a version number (`:126-153`, set equality at `:160-162`).

Other conditions that are rejected rather than guessed. Each is still reachable on
a v4 file; the builder's own checks are cited where they exist:

* fewer than 168 bytes on disk (`AssemblyTreeResources.cpp:312`),
* a magic other than `ATRE` (`:314`),
* `num_tex_coords` outside 0..4 -- the writer clamps the request to `MaxUVs` 4
  (`ATreeBuilder.cpp:29`), and the decode info only has four slots,
* `num_materials` larger than the material name blob (`ContainerHeader.validate` `:364-370`),
* a payload shorter than `payload_size` (`decompress_payload` `:552-556`),
* payload bytes left after the twelve arrays have been read. The builder refuses its
  own version of this condition (`AssemblyTreeResources.cpp:401`, `"Assembly Tree file
  '{}' has trailing payload data."`), and `docs/CONTRACT.md` 10.88 makes the reader do
  the same. That landed: a payload shorter than the promise is refused
  (`container.py:decompress_payload` `:552-556`, `_fallback.py:_parse_payload` `:837-841`) and so
  is an over-long one, with the surplus count named (`container.py:decompress_payload` `:564-569`,
  `_fallback.py:_parse_payload` `:848-853`), before either reader slices. One asymmetry has to be stated
  rather than wished away: `read_container` takes the whole file into memory
  (`container.py:read_container` at `:597`) and `decompress_payload` measures the tail,
  so a plain tail is refuseable while a compressed one is not, because `payload_size` is the
  header carries (`AssemblyTreeResources.cpp:82`) and the decoder hides what it drops --
  measured on this interpreter, `lz4.frame.decompress(frame + b"JUNKBYTES")` returns the
  correct 11 bytes without complaint, and so does a frame followed by a second whole
  frame. A compressed file's tail is therefore *unchecked*, and saying otherwise would
  promise a guarantee the container cannot give,
* a `flags` bit other than bit 0. `AssemblyTreeResources.cpp:31` defines exactly one
  bit, `kFlagCompressed = 1`, and the writer only ever sets it (`AssemblyTreeResources.cpp:219`, read
  back at `AssemblyTreeResources.cpp:345`), so a second bit is a file the builder cannot have made.
  Ruled by 10.88 and already enforced: `if self.flags & ~FLAG_KNOWN_BITS` at `container.py:validate` `:334-338`
  with `FLAG_KNOWN_BITS = FLAG_COMPRESSED` at `:39`, mirrored at
  `_fallback.py:_parse_header` at `:756-760`. The shipped assets exercise neither answer:
  `flags` is `1` in all eight files, the four version 4 ones and the four archived
  version 3 ones, so this rule needs a fixture and not an asset.
* an LZ4 stream that fails to decode,
* a `payload_size` that disagrees with the array table (`container.py`, `ContainerHeader.validate` at `:389`),
* a brick mask whose popcount disagrees with `num_voxels`,
* a representation whose first brick `vertex_offset` disagrees with
  `voxel_attribute_offset`,
* non monotonic or out of range brick vertex offsets, and a brick with an empty
  mask -- the builder refuses one (`Encode/AssemblyTreeEncode.cpp:445`),
* a brick origin outside the 19 bit lane, which the builder refuses at write time
  and a reader must not silently sign extend (`:470-478`),
* material ranges that do not tile the representation's elements, and a material
  index at or above `MaxMaterials` 64 (`AssemblyTreeDefinitions.h:54-57`,
  `Encode/AssemblyTreeEncode.cpp:188` -- "material indices at or above it are
  rejected during input validation"),
* a node's voxel span whose `lod_error` **decreases** anywhere. Refusing it is
  `docs/CONTRACT.md` 10.82, and the message carries the node id, the byte offset of
  the offending entry and both values, on one ASCII line. **A tie is not a
  violation**: 94 of asset A's 1181 multi-level spans repeat a value and 1 of B's
  787 does; C and D have none (key `ties_coarse_end`). A's tied pair is the tail of
  the archetype-0 ladder, `..., 0.017683, 0.0258899592, 0.0258899592` at node 55
  (key `tied_spans_first20`), so a strict gate would reject A and B outright. Both
  readers enforce it identically; the mirror may be neither looser nor stricter,
* what is **not** refused, so that nobody adds it back: a `voxel_materials_mask` bit
  at or above `num_materials` is not an error (10.88). The mask says which materials
  own voxels, and a sparse mask costs a reader nothing; the shipped assets carry
  `0x3` with `num_materials` 2, so the case is unexercised rather than absent. A
  reader that rejected it would be inventing a density requirement the builder never
  states. The comment calls it "Materials used by voxel representations,
  FResources::VoxelMaterialsMask." (`AssemblyTreeResources.h:193-194`), and the only
  writer is an unconditional OR over the ranges this node's voxels actually reference
  (`Encode/AssemblyTreeEncode.cpp:773`: `resources.voxelMaterialsMask |= 1ull <<
  range.materialIndex;`) - a hole in that set is expressible and unremarkable,
* `normal_bits` other than the 8 the attribute record stores, because a wider
  octahedral code would be read out of a two byte lane and come back as a
  plausible looking direction,
* `uv_bits` other than the 16 the attribute record stores, for the same reason in
  the other direction,
* a voxel representation whose `lod_error` is not a positive number, because that
  field is the voxel edge: it scales the box extent, the representation bounds and
  the LOD rank, so a zero or a negative value is not a fine level but no size at
  all,
* a node whose voxel range runs outside the voxel index array, and an empty index
  array that some node still claims a range from. Both are reported rather than
  clipped, since a clipped range would print the node's representation list as
  though the asset held only the levels that survived.
* a representation that no node references, since then no transform rule applies
  -- the builder refuses the mirror-image case, a representation no node owns
  (`Encode/AssemblyTreeEncode.cpp:600`).

Version 3's list also carried nothing about `builder_version` or
`max_cluster_bricks`, because those were fields rather than rules; both simply
disappear with the header (section 2.1). Two more v3-era sentences went out with
them: the tail pad at offset 236 that had to be zero, and the budget that
`max_cluster_bricks` recorded.

The size disagreements name the unit, because both sides of the comparison are a
byte count and a bare integer reads like an element count:

    payload_size %d bytes does not match the array table, which needs %d bytes
    payload holds %d bytes, header promises %d bytes
    array %s needs %d bytes at offset %d, the payload holds %d bytes

Verbatim from `container.py:validate`, `decompress_payload` and `array_views`, with the first
mirrored at `_fallback.py:_parse_header`. No header offset belongs in it, only the file name the reader adds.

Every message is forced onto a single line of printable ASCII by
`errors.single_line_ascii`, because the CLI writes errors into a one line JSON
envelope.

The list above is enforced twice, by design. `cli/_fallback.py` is the header and
payload reader a `--fallback-reader` session uses when the core import is
unavailable, and it restates these conditions with the same numbers spelled out --
`normal_bits` 8, `uv_bits` 16, `num_tex_coords` 0..4, a positive `lod_error`, a
strictly increasing `vertex_offset` with no brick of zero voxels -- rather than
accepting a field and masking it down. A mirror that rejected less than the reader
it mirrors would answer a query about a file the product calls corrupt, so the two
are checked against each other by `tests/test_core_format.py` on the same fixture.
Both sides now have 168-byte and 52-byte constants in them, and the fixture that
checks them has to be a v4 fixture (section 9, tests row).

## 8. What the reader guarantees

The rules in this section are not stored in the file; the reader derives them,
and the UI and CLI are expected to consume them instead of re-deriving them.

### 8.1 Representation order

`AtreeResource.representations(node)` returns `RepresentationId` records in the
order the container stores them, and that order is meaningful:

* voxel levels come first, in stored order, which version 4 defines as **fine to
  coarse: entry 0 is LOD0, the finest level** (`AssemblyTreeResources.h:65`,
  `ATreeBuilder.h:25`, `Encode/AssemblyTreeEncode.cpp:305`, `:582`). Version 3
  stored the same range coarse to fine, so everything that read the ends of the
  range reads the opposite end now.
* the stored order is **non-decreasing in `lod_error`, not strictly so**.
  Measured on the 2026-12-13 bake (keys under `order`): asset A has 1181 nodes with
  a range of more than one level, 1087 strictly increasing and 94 whose two
  coarsest entries tie -- always the tail of the archetype-0 ladder: `...,
  0.017683, 0.0258899592, 0.0258899592` at node 55 -- and none decreasing anywhere;
  B gives 786 strictly increasing and 1 tied, C 618/0 and D 146/0 -- counts one wave-3
  probe printed. Two levels can therefore share an error, so a rank a reader prints comes
  from the stored position, not from a sort.
* a leaf that owns a mesh gets that mesh appended after all of its voxel levels.
  The mesh is not in the node's voxel range at all -- `PackedNode:64` names it and
  the range is filled from the node's voxel levels only
  (`Encode/AssemblyTreeEncode.cpp:670`, `:672-675`) -- so "appended" is a property
  of the reader's list, not of the bytes. A mesh is exact, so it is the finest
  representation there is -- and under the new order that puts it *after* the
  coarsest voxel level rather than after the finest one, which is why the rule has
  to be stated as "mesh last" and not derived from the errors. Measured: every leaf
  of all four assets owns a mesh row (1181 / 787 / 618 / 146), so the meshless leaf
  case below is defensive rather than exercised.
* `lod_error` is the row's own value for a voxel and `0.0` for a mesh.

The viewer side of this **has landed**, which is why the paragraph above is written in
the past tense rather than as an open item: `HierarchyIndex.representations`
(`atreeviewer/core/model.py:689-707`) returns the stored order and forbids a sort, and
`AtreeResource.default_representation` (`atreeviewer/core/resource.py:326`) states its
answer on values -- the mesh of a leaf that owns one, otherwise the `lod_error` end
reached through `finest_voxel` / `coarsest_voxel` -- so neither end of a node's list is
ever indexed. **One rule serves both ends of a tie: the earliest stored member wins**
(`model.py:finest_voxel` `:127-129`, `_voxel_end_by_error` `:85-86`), which is
also the rule 10.80 freezes. `docs/CONTRACT.md` 10.79/10.80/10.81 are the rulings that
require it and `docs/ARCHITECTURE.md` 2 says where the rule lives. Round 3 re-read
these sites after the merge; the outcomes above stay dev5's bytes and reviewer1's probe.

`AtreeResource.default_representation(node)` is the single answer to "what does
this node show first", and per `docs/CONTRACT.md` 10.79/10.80 it is stated on values
rather than on slots: **the mesh for a leaf that owns one, otherwise the level with the
smallest `lod_error` -- ties broken by the smallest LOD index -- and `None` only when
the node has no geometry at all**. The reader's only entry points for the two ends of a
ladder are `finest_voxel` and `coarsest_voxel` in `atreeviewer/core/model.py`; a call
site that indexes the list instead is the bug 10.81 bans.

What version 4 adds is that the two readings agree on the shipped data: every internal
node carries exactly one voxel level (measured: 1180 of 1180 in A, 786 of 786 in B, 617
of 617 in C, 145 of 145 in D), so "the coarsest proxy" and "the only proxy" select the
same row, and a leaf without a mesh shows LOD0. That count is an **observation about
these four assets, not an invariant of the format**. The archived generation contradicts
it on purpose: their root carries three levels (`{1: 1179, 3: 1}` for A, and the same one
3-level root in all four), so a multi-level internal node is a thing a real builder
release emitted. Section 4's PackedNode bullets and `docs/CONTRACT.md` 10.89 are the
sentence to keep in mind: code must not special-case the root, must not assume an
internal node has one level, and must not compute "the coarsest available LOD" by
looking for a span whose count is greater than one.

The labels a UI shows for the pick list are the `label` field of those records,
`"node %d voxel LOD %d (%.4f)"`, and the number in it is now the rank from the
fine end: LOD0 is the level with the smallest error. The places that print or compute
from that rank are pinned by contract 10.80; the wave-1 enumeration of them was retired.

### 8.2 JSON safe summaries

`AtreeResource.node_summary(node)` and `AtreeResource.representation_summary(rep)`
return plain, JSON safe, pure ASCII dictionaries whose key names are stable
contract. `representation_summary` accepts a `RepresentationId` or a bare row index.
`representation_dict(rep)` is the shared serialisation of one representation and
is what `node_summary["default_representation"]` holds, so the two never drift.

The key sets are unchanged as a contract between the reader and the UI/CLI; what
changes under version 4 is which of them the file can still answer, and the names moved
with the rename. `node_summary` keys: `node`, `leaf`,
`child0`, `child1`, `instance`, `mesh_representation`, `voxel_representations`,
`voxel_levels`, `mip_level`, `lod_error`, `parent_lod_error`, `bounds`,
`lod_sphere`, `representations`, `representation_labels`,
`default_representation`, `space`. `representations` is a count; the pickable
labels are the separate list. Absent indices are `None`, never a sentinel number.
`representation_summary` keys: `representation_index`, `node`, `label`, `kind`, `space`, `lod_error`,
`vertices`, `triangles`, `indices`, `voxels`, `bricks`, `elements`,
`attribute_stride`, `owner_node`, `owner_instance`, `materials`,
`material_runs`, `material_names`, `has_tangents`, `has_vertex_colors`,
`has_colors`, `num_tex_coords`, `uv_scale`, `uv_bias`. (`elements` and
`material_runs` were missing from the previous revision of this document; the
reader gained them in commit `c0e5159`, which cross-checks both against the
`material_ranges` rows the representation owns -- see `AtreeResource.representation_summary`
and `tests/test_material_columns.py`.)

Reading that list against version 4:

* `part` cannot be produced any more. The instance record no longer stores a part
  index (section 4), so the value the key carried is gone from the file. It is
  retired with the term, not re-derived; `docs/NAMING.md` says what replaces it.
* `parent_lod_error` is unchanged in value: it has always carried the parent's
  *finest* error (section 4, PackedNode offset 44), which is what the builder
  renamed to `parentMinError`. What version 4 changes is the sentence a reader
  writes around it -- the finest of the parent's *representations*, a set that now
  includes the mesh row and is stored fine to coarse. Any text that calls it "the
  parent's coarsest threshold" was wrong before and is wrong now.
* `voxel_levels` is a count of representations, and its order is now fine to
  coarse (section 8.1).
* `has_tangents`, `has_vertex_colors` and `num_tex_coords` are the header answers
  that the decoded `Geometry` obeys; `has_colors` is the per kind answer, since a
  voxel representation always carries a color slot. Unchanged in v4, and the
  formulas in section 5 are why.
* `uv_scale` / `uv_bias` come from the decode info named by
  `decode_info_index`, which the current writer sets to the row's own index
  (section 4). A reader follows the field; it does not assume it.

### 8.3 Brick arrays on a decoded voxel representation

`Geometry` carries `brick_counts` (`int32`, one entry per brick of the
representation, summing to `vertex_count`) and `voxel_brick_index` (`int64`, one
entry per voxel, giving the index of the brick that owns it). Both are empty for a
mesh representation. They are the inverse of each other, so

    np.repeat(np.arange(len(brick_counts)), brick_counts) == voxel_brick_index

holds for every voxel representation, and an occupancy mask that decodes to all 64
bits set is the only way a brick reaches `brick_counts == 64`.

Two more columns come out of the same pass, and they describe the range a brick
occupies rather than the 4x4x4 block it is packed into. `brick_origin` (`int32`,
`(N, 3)`) is the 19 bit signed origin of `position_and_max`, in grid cells, and
`brick_extent` (`int32`, `(N, 3)`) is `block_max`, so the range is

    brick_origin <= offset < brick_origin + brick_extent

per axis. `block_max` is stored as two bits plus one, so each component is
`1..4`; a decoded zero is refused by `render/voxel._brick_rows` rather than
widened to a guess, and a representation that carries voxels but no brick rows is
refused the same way instead of being drawn with an invented `4x4x4`.

For the grid offset of a voxel owned by brick `b`, recoverable without a float
tolerance as `np.rint(position / lod_error - 0.5) - brick_origin[b]`, the shipped
assets obey the tighter identity

    brick_extent[b] == max(offset) + 1   (per axis)

on every brick: the builder writes the range the mask implies, so a brick starts
at its lowest occupied cell and stops one past its highest. Ruling 10.67 counted
this on 334,694 bricks of two version 3 assets and found no exception. The v4
sources make that tighter than a measurement, not looser: `blockBounds` derives the
extent from the mask with leading and trailing zero counts
(`Encode/AssemblyTreeEncode.cpp:443-458`, applied at `:482` and packed at `:488`),
and `voxelsToBricks` sets the origin to the lowest occupied cell of the material's
share of the block (`Representation.cpp:593`). It is still not a *reader*
guarantee: a file whose `block_max` overshoots its mask decodes, and the renderer
draws the stored range as stored.

Emptiness *inside* a range is normal. The mean brick box of asset D holds 28 cells
for 5.7 occupied ones and no brick of either asset is fully packed -- re-checked on
the v4 assets, where no brick of A or D has an all-64 mask and none has an empty
one -- so the brick picture paints solid where the voxel picture paints a sparse
few. Two bricks' ranges can also interlock, because origins need not sit on a
lattice the extents respect (8% of D's origins are multiples of 4); the boxes then
overlap in cells neither brick occupies. Note that a 4x4x4 block split across two
materials becomes two brick rows (`Representation.cpp:546-565`), so "brick" is a
material-homogeneous run inside a block, not the block itself.

### 8.4 Double sided materials

A material name is the only double sided hint the file carries, so
`MaterialTable` interprets it once, at build time: the name substring `twosided`
(case insensitive) means double sided. `MaterialParams.double_sided` is tri-state
on the way in, `None` meaning "nothing was said", and every parameter set that
leaves a `MaterialTable` holds a real bool. An explicit bool, from the material
editor or a preset, is never overwritten. Readers take
`MaterialTable.double_sided(index)` and do not look at the name.

Unchanged by version 4. The shipped assets' names still carry the hint:
`.../Materials/TwoSided_Material` and `.../Materials/Tileable_Material`.

### 8.5 Boxes and spheres are read, never re-derived

The union rule in section 4 is the one v4 change that fails silently: a box that is
too tight drops geometry, it does not raise. The builder states the rule at
`AssemblyTreeResources.h:48-50` ("A node's box and LOD sphere are the union of its
children's and of every representation the node carries itself"), and the shipped data
shows the node's own contribution, not just the children's:

| asset | internal nodes with children | box strictly wider than the union of its children's boxes | worst slack | LOD sphere strictly larger than the children require |
| --- | --- | --- | --- | --- |
| A | 1,180 | 58 | 0.11404 (node 3) | 335 |
| C | 617 | 77 | 0.07618 (node 725) | 127 |
| D | 145 | 10 | 0.00909 (node 77) | 43 |

Every node in those examples carries exactly one voxel level, which is the "own
representation" the wider box belongs to. What a reader may rely on, and what it may
not:

* **May**: a child's box is inside its parent's box and a child's LOD sphere inside its
  parent's LOD sphere. Measured on all three assets above: zero violations over every
  parent-child link.
* **May**: `bounds_min`/`bounds_max`/`lod_sphere` are already in assembly space
  (`:49`), so culling needs no instance matrix. `docs/FORMAT.md` section 6 is the space
  rule this follows from.
* **May not**: derive a node's box from its children, by a union or by any other route.
  The 58 / 77 / 10 nodes above are the counterexample, and a frustum test built from
  children alone culls their own levels away.
* **May not**: assume a leaf's box equals the transformed point box of its mesh row. On
  the shipped assets it happens to -- all 146 leaves of D and the first 400 of C match
  their instance-transformed mesh point box to within `1e-5`, and none exceeds it --
  but that equality is what the *v3* comment promised, and the v4 comment replaced it
  with the union. A test may assert containment, never equality.
* **May not**: read a sphere out of the header as the tree's sphere. Section 2.2
  measures the header sphere as smaller than the root's own LOD sphere on every asset.

`docs/CONTRACT.md` 10.89 freezes the viewer-side consequence: the culling and bounds
readouts consume the stored records, and a projection that wants a tighter box says it
computed an approximation rather than calling it the node's bounds.

## 9. Section status against version 4

Legend. **holds** -- the bytes and the builder code still say this, and it was
re-checked on the v4 assets or sources in this pass. **corrected** -- the old text
was v3-specific and is rewritten here. **waiting on code** -- the format was
settled and the viewer had not caught up; no row below carries that tag after the
2026-12-13 re-check. **open** -- needs a decision or upstream
confirmation. Two compound tags appear below: **now ruled** means the behavior
already holds in code and a ruling in `docs/CONTRACT.md` section 10.8x freezes it
against a future change, and **measured** means the row carries numbers taken in
this pass rather than a claim about what the sources intend.

| Section | Status | What moved |
| --- | --- | --- |
| 1 file layout | corrected | header 240 -> 168; compression and the twelve-array payload hold |
| 2 header table | corrected | rebuilt at the v4 offsets, cited field by field to `AssemblyTreeResources.cpp:76-108` |
| 2.1 removed fields | corrected | `builder_version`, `max_cluster_bricks`, tail pad |
| 2.1 header timeline | corrected | the 168 byte shape is `b5a40087` at format 3, so header length is not a version discriminator; only the span order and the 52 byte instance belong to version 4 |
| 2.2 over-reading | holds | `num_rays`, `normal_precision` and the two spheres are settings/derived, cited to sources and measured |
| 3 array table | corrected | instance 56 -> 52, other sizes hold; fill order restated with the fine-to-coarse clause |
| 3.1 viewer and disk names | holds | the mapping table; no byte moves, and 10.87 fixes the bundling of the rename with the record dtype and the JSON keys |
| 4 PackedInstance | corrected | `part_index` gone, 52 bytes, `max_scale` formula pinned by measurement |
| 4 PackedNode | corrected | offsets and sizes hold; only the `:68`/`:72` storage order moved, `:44` is a builder rename |
| 4 PackedCluster | holds | 64 bytes, flags discriminator, tile identities and the decode-info identity measured |
| 4 PackedMaterialRange | holds | 12 bytes, tiling measured |
| 4 PackedDecodeInfo | holds | GL row origin, contract 10.50 unchanged |
| 4 PackedBrick | holds | bit layout measured on v4 bricks; 19-bit refusal cited |
| 5 attribute streams | holds | record layout and both stride formulas measured (8 and 12 on the shipped assets) |
| 5.0 coverage byte | **open** | the two header comments disagree, and no writer produces `color.b` coverage; see appendix C |
| 5.1 axis, not direction | holds, citations corrected | the NDF branch moved to `Representation.cpp:489-497` and `SGGX.h:128-164`; the dot-product figures are v3 measurements, byte distribution re-checked on v4 |
| 5.2 two meanings | holds | about `color.a`, which did not move; a pointer to 5.0 was added |
| 5.3 which normal | holds | offset 64 is the same field; the byte shape is a v4 read (662-667) and the fold counts were re-read off the shipped bricks on 2026-12-13, while the angular deciles stay the v3 run |
| 6 spaces | corrected | rule holds and is now evidenced; the ownership paragraph rewritten for a file without a part index |
| 6 ownership | corrected | the node table is the only source of an owner (10.85); span contiguity is measured shape, never a key |
| 6 draw space values | **landed** | `local`/`assembly` in `render/geometry.py:91-93`, `normalize_draw_space` (`:842-858`) refuses anything else, in the same commit as the rename (10.86) |
| 7 versions | corrected | container 2 plus format 4 only; gate order explained; two v3 sentences dropped, `payload_size`/`uv_bits`/19-bit/empty-mask bullets made explicit |
| 7 trailing bytes | **landed in both readers** | ruled by 10.88: the builder refuses payload past the array table (`AssemblyTreeResources.cpp:401`) and so do `container.py:decompress_payload` `:564-569` and `_fallback.py:_parse_payload` `:848-853`, naming the surplus; a compressed tail is still not observable (`lz4.frame` drops it silently) |
| 7 unknown flag bit | holds, now ruled | refused at `container.py:validate` `:334-338` and `cli/_fallback.py:_parse_header` `:756-760`; 10.88 freezes it, so a future bit is a deliberate change in both readers in one commit |
| 7 sparse material mask | holds, now ruled | not a refusal, by ruling (10.88): `AssemblyTreeResources.h:193-194` plus the writer at `Encode/AssemblyTreeEncode.cpp:773` state a union, not a dense set |
| 8.1 representation order | corrected, **landed in both readers** | fine-to-coarse, non-decreasing with ties broken by the earliest stored entry at both ends, mesh appended last; `core/model.py:representations` (`:689-707`) returns the stored order, `cli/_fallback.py:representations` (`:1357`) walks the span as stored |
| 8.1 decreasing ladder | **landed in both readers** | 10.82: refuse a decrease, allow ties, name node id + byte offset + both values; `core/container.py:validate_tree` stage 4 (`:747-776`) and `cli/_fallback.py:_check_voxel_spans` (`:1092-1111`); 0 decreasing spans on every asset (key `decreasing_spans`) |
| 8.2 summaries | corrected | `part` is unproducible, the vocabulary in the key list is retired, `elements`/`material_runs` documented at last |
| 8.3 brick arrays | holds | the tight extent identity is now provable from sources; emptiness and interlock measurements kept |
| 8.4 double sided | holds | unchanged, names still carry the hint |
| 8.5 bounds union | holds, measured | boxes and LOD spheres are read, never re-derived; 58/77/10 internal boxes are strictly wider than the union of their children's (10.89) |
| 8.9 parent error field | holds | offset 44 is the parent's finest error and is never merged with offset 40 (10.89); one level per internal node is an observation about four files |

Tests and fixtures to rebuild around this document, since none of them is a
`FORMAT.md` claim any more. The two writers are already v4:
`tests/fixtures/synth_atree.py` sets `HEADER_SIZE = 168` (`:128`) and an instance
element of 52 in `ELEMENT_SIZES` (`:228`), and a fresh
`synth_assets.write_default_asset` run writes `format_version` 4 into 7932 bytes that
the bundled reader loads. What is stale is the *cache*: the four
`cache/selftest/synth/*.atree` files in this worktree (measured 2026-12-13) still
carry the retired `format_version` 3 and 7776/7292 byte payloads, because
`tests/harness.py:179-195` reuses an existing file unless `--refresh` is passed, so
every suite that loads a synthetic asset through a v4-only reader fails on its own
fixture. `tests/test_core_format.py` no longer asserts a retired header length nor
reads a retired instance column; `tests/test_render_voxel.py` and
`test_render_channels.py` cite sections 5 and 5.1 by number, which is why those
numbers did not move.

## Appendix A. Version 3 to version 4 in one table

The left column is the archived `2026.6.5` shape, which is `c213d3b9`; the right column is
the working tree that baked the shipped v4 assets. The Evidence column names the revision
each change *lands in*, and several of them are not the version bump: the whole header
shape arrived at `b5a40087`, which still wrote `FormatVersion = 3`
(`b5a40087:AssemblyTreeDefinitions.h:78`). So a row that credited "version 4" with the
shrink would be attributing a 2026.6.6 documentation-and-layout change to a format change
that happened later, and would hide the fact that a 168 byte header can legitimately carry
`format_version` 3.

| Item | Version 3 | Version 4 | Evidence |
| --- | --- | --- | --- |
| `magic` | `ATRE` | `ATRE` | `AssemblyTreeResources.cpp:23` |
| `container_version` | 2 | 2 | `:28` |
| `format_version` | 3 | **4** | `AssemblyTreeDefinitions.h:78` |
| header length | 240 | **168** | `c213d3b9:AssemblyTreeResources.cpp:109` pins 240; `b5a40087:...:107` already pins 168, at format 3 |
| `builder_version` | char[64] at 32 | **removed** | `c213d3b9:AssemblyTreeResources.cpp:78` declares it; the `b5a40087` struct (`:75-106`) does not |
| `max_cluster_bricks` | u32 at 116 | **removed** | same pair: present at `c213d3b9`, gone at `b5a40087`, which is also where `num_materials` moves to offset 116 |
| tail pad | 4 bytes at 236 | **removed** | `counts` is the last field at `b5a40087` as well (`AssemblyTreeResources.cpp:106-108`) |
| instance element | 56 | **52** | `AssemblyTreeResources.h:37` |
| `PackedInstance.part_index` | u32 at 0 | **removed** | `:32-36`, `Encode/AssemblyTreeEncode.cpp:566-578` |
| node element | 76 | 76 | `:67` |
| node `:44` name | `parentLODError` | `parentMinError`; the value and the `1e10` sentinel are unchanged | `:58` versus the same line at `b5a40087`, measured |
| node voxel range order | coarse to fine | **fine to coarse**, LOD0 finest | the working tree `AssemblyTreeResources.h:65` versus the same line at `b5a40087`, which still ends ordered coarse to fine; `ATreeBuilder.h:25`; 0 decreasing adjacent pairs measured |
| cluster element | 64 | 64 | `:103` |
| brick element | 20 | 20 | `:138` |
| voxel color `b` | comment says coverage | comment says coverage, **text unchanged** | `AssemblyTreeResources.h:218-221`, verbatim at `c213d3b9:...:218-221`; the contradicting `alpha` comment is likewise at `c213d3b9:AssemblyTreeDefinitions.h:47-49`. No revision writes the coverage flag, so this is not a version 4 row at all (section 5.0) |
| array count and order | 12, table order | unchanged | `:40-55`, `:264-275` |

The four shipped v4 assets, measured through the header and the payload decompression
(dumped 2026-12-13; every figure re-derives from the bytes with `py -X utf8 tools/v4_layout.py <file>`): the table and `payload_size` agree in every row.

| Asset | File bytes | `payload_size` | instances | nodes | voxel indices | rows | bricks | voxels |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A | 56,686,507 | 75,679,092 | 1,181 | 2,361 | 8,888 | 1,236 | 299,451 | 18,986,220 bytes / 12 = 1,582,185 |
| B | 54,330,066 | 72,576,144 | 787 | 1,573 | 5,656 | 842 | 253,500 | 16,955,484 / 12 = 1,412,957 |
| C | 10,462,304 | 13,755,860 | 618 | 1,235 | 4,039 | 637 | 89,597 | 6,136,764 / 12 = 511,397 |
| D | 6,567,570 | 8,734,432 | 146 | 291 | 920 | 165 | 34,853 | 2,390,724 / 12 = 199,227 |

<!-- naming:keep-begin Appendix B is the retirement inventory: every line names a retired spelling on purpose -->
## Appendix B. Alignment TODOs for docs/NAMING.md

Every item below is a place where this document describes a viewer-facing name
that `docs/NAMING.md` is expected to retire or rename. They are listed as
questions, not decisions; nothing in this file should be read as pre-empting that
contract.

1. `AtreeResource.cluster_space`, `cluster_summary`, `representation_dict` and the
   `cluster` key inside it -- the row a representation points at.
2. `AtreeResource.instance_of_cluster`, `part_of_mesh_cluster`,
   `node_mesh_cluster`, `node_voxel_clusters`, `cluster_count`,
   `material_ids_of_cluster`, `_check_cluster`, `is_voxel_cluster` and the
   `geometry(cluster)` entry point.
3. Summary keys that name the retired vocabulary: `part`, `mesh_cluster`,
   `voxel_clusters`, `cluster`, `owner_node`, `owner_instance`, `space`,
   `kind` values `mesh` / `voxel`.
4. `RepresentationId.rank` / `.level` and the `label` text `"node %d voxel LOD %d
   (%.4f)"`, whose number now counts from the fine end.
5. `CLUSTER_DTYPE` and its field names, all gone from the tree; the numbers below locate them in
   that older tree: `container.py:633` for `mesh_cluster_index`, `num_cluster_verts` in the same
   literal, `voxel_cluster_indices` / `clusters` at `:51` / `:52`.  The first survives only as a
   CLI key, `cli/protocol.py:188`.  `CLUSTER_FLAG_VOXEL`, `KIND_MESH` / `KIND_VOXEL` and the
   `parent_lod_error` name against `parentMinError`: `docs/CONTRACT.md` 10.87 rules that the array names,
   these field names and the JSON keys that publish them move in **one** commit,
   because a half-done rename is invisible at import; the same ruling keeps the
   `mesh_cluster` / `part` node keys out of that bundle, so those two rows are this
   document's to answer and 10.71's archived-key compatibility rule's to time.
6. The stored-record convention itself: this document keeps calling the on-disk
   rows `PackedCluster` / `PackedInstance` and the source-mesh concept "part",
   because those are the builder's words. If `docs/NAMING.md` wants a different
   phrasing for "the record the builder wrote", this is the paragraph to change.
7. Text this document does not own but has to stay honest about: the `README.md`
   requirement matrix row 3.1 ("mesh clusters and voxel clusters, in the stored
   order") and the `docs/CONTRACT.md` API sketch at 180-183. Both are pinned by
   `tests/test_static_rules.py`, which compares the published README rows with the
   map data in `tests/test_cli_end_to_end.py`, so neither sentence can be renamed
   here -- the row and the map move in dev4's commit, or the rename ships with a
   red suite. Until it moves, `voxel clusters` in that row means the stored rows
   this document is describing, not a viewer noun that is being retired.

Round 3 landed them. `docs/NAMING.md` 1.4 and 2 answered every item above, and the
execution pass moved the identifiers in the product, the fixtures and the suites in
one branch, so the list now reads as a record rather than a question: item 1 is
A57/A59/A16 (`representation_space`, `representation_summary`, `representation_dict`
and the `representation_index` key inside them), item 2 is A49..A61 plus the seam E
deletion of the source-index query, item 3 is B05..B20, item 5 is A01..A04 and the
`container.py` dtype literal, and item 6 is unchanged on purpose: the builder's words
stay the builder's, which is W4/W5. Item 7 moved with this branch too, because the
README row, the map data in `tests/test_cli_end_to_end.py` and the
`docs/CONTRACT.md` API sketch are renamed in the same commits -- the sentence above
is what the pinned text said before that happened.

<!-- naming:keep-end -->

## Appendix C. Open questions for the lead

1. **Coverage byte.** `AssemblyTreeResources.h:218-221` puts coverage in `color.b`
   when `voxel_opacity` is on, `AssemblyTreeDefinitions.h:27-29` puts it in the
   alpha channel, and no code in the builder writes coverage into a color at all
   (section 5.0). Should the viewer (a) ignore `b` everywhere, (b) read `b` as
   coverage only when `voxel_opacity` is 1, or (c) refuse such a file as
   "unrepresentable until upstream writes it"? The shipped assets all have
   `voxel_opacity` 0, so any of the three is safe today; they differ the moment an
   opacity bake exists.
2. **Undefined header bits.** Decided by `docs/CONTRACT.md` 10.88, in both
   directions: a `flags` bit outside `FLAG_KNOWN_BITS` stays refused (the readers
   already do it, in `ContainerHeader.validate` at `:334-338` and
   `_fallback.py:_parse_header` at `:756-760`), and a `voxel_materials_mask` bit at or
   above `num_materials` is **not** refused, because the header field is documented
   as a union over the material ranges that exist (`AssemblyTreeResources.h:193-194`)
   and the only writer is an unconditional `|=` over those ranges
   (`Encode/AssemblyTreeEncode.cpp:773`). The shipped assets have `flags` 1 and mask
   `0x3` with `num_materials` 2 in all eight files, so both halves need a fixture,
   not an asset.
3. **Trailing file bytes.** Decided by 10.88 and landed: refused on both sides with
   a message naming all three numbers (`container.py:decompress_payload` `:564-569`,
   `_fallback.py:_parse_payload` `:848-853`), and with the honest limit written down -- a compressed
   tail is not observable through `lz4.frame`, which silently drops trailing junk and
   the guarantee is over every uncompressed file and every compressed file whose
   decoded length overshoots the promise, and section 7 says so rather than claiming
   more.
4. **Strictness of the LOD order.** Decided by 10.82: a decreasing step inside a
   node's span is refused, a tie is not: `ties_coarse_end` is 94 on A and 1 on B, so
   a strict-increase gate rejects two of the four shipped files. The refusal names the
   node id, the byte offset of the offending entry and both values
    (`container.py:validate_tree` `:766`, `cli/_fallback.py:_check_voxel_spans` `:1108`). 10.79's sort is
    gone from `core/model.py` *and* the degraded mirror: `cli/_fallback.py:representations` (`:1357`)
    walks the stored span, states that order (`:1363-1364`) and reports the disorder.
5. **`decode_info_index` identity.** Measured to be the row index in all four
   assets and unconditional in the writer. Should the reader rely on it (and then
   reject anything else) or keep following the field? The recommendation in
   section 4 is to follow the field and not to reject.
6. **Where the reader-side citations live.** This document cites builder files by
   path and line. Lines move; the sizes are pinned by `static_assert` and the
   offsets by field order, and those sources are not in this tree, so they stay. The
   reader side now anchors on the symbol that owns the fact -- `validate_tree` stage
   4, not a bare range -- so a merge that moves a function moves a locator and not a
   claim. `docs/CONTRACT.md` 10.91 freezes that form, 10.90 the visible strings.
7. **One refusal wording, landed.** The version gate answers "format version 3 is
   not supported, this build reads format 4" in both readers: `container.py:ContainerHeader.validate`
   at `:322-333` is the core site and `_fallback.py:_parse_header` `:743-750` restates it, no Python
   syntax the old fallback printed. Only the size and ladder sentences have a test: they
   are quoted by `synth_atree.py:1009-1017` and compared in full by `test_core_format.py:2588`,
   while no case pins the version sentence, so that half of the agreement rests on
   inspection alone. 10.82 asks for one frozen message shape on the ladder check; the two
   sentences match at `validate_tree` `:766-776`, `_check_voxel_spans` `:1106-1111`; the retired gap list's item 4 owned it.
