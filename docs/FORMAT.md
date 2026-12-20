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
as it stood on 2026-12-20. That tree is commit `a4afd6ed` ("ARP Update 2026.6.7")
plus the staged edits five of the builder files carry, `AssemblyTreeResources.h`
among them, so a citation names the file the reader has to open rather than a
commit that reproduces it byte for byte. A claim about an earlier revision is
written with the commit in front of the file
(`c213d3b9:AssemblyTreeResources.h:54`). Everything is little endian with no
implicit padding. The builder pins each structure size with `static_assert`, and
`container.py` pins the same sizes with module level asserts, so a silent layout
change fails loudly at import time.

Two conventions hold for the whole document.

*Version.* The bytes described here are container version 2
(`AssemblyTreeResources.cpp:28`, checked at `:311-317`) with format version 5
(`AssemblyTreeDefinitions.h:78`, checked at `AssemblyTreeResources.cpp:318-324`).
Earlier formats have no readers: the viewer carries no decoder for them and no
compatibility switch, and the version gate rejects every other number outright.
Section 7 is the rejection list. Statements in this document attribute a byte
layout to a builder revision, never to a format number.

*Names.* A node's drawable content is a **representation**: either one mesh
representation or one voxel LOD representation. Format 5 closed the gap this
document used to have to point out, because the stored row is now
`PackedRepresentation` and the stored index array is `voxelRepresentationIndices`
(`AssemblyTreeResources.cpp:45-46`); the file and the viewer spell the same noun.
`part` in this document only ever means the builder's source mesh concept, never a
viewer object. `docs/NAMING.md` owns the viewer-side identifiers, JSON keys and
archived keys; the places where this document would have to follow it are
collected in appendix B.

## 1. File layout

    offset 0        header                168 bytes, never compressed
    offset 168      payload               payload_size bytes, lz4 frame or raw

The payload is the eleven arrays of section 3 concatenated in table order. There
is no index, no trailer and no second copy of anything: the header's element
counts are the only description of where each array starts, which is what the
builder's own array comment states (`AssemblyTreeResources.cpp:38-39`).

`flags & 1` selects compression (`kFlagCompressed`, `AssemblyTreeResources.cpp:31`,
written at `:217` and read back at `:341`). When set, the payload bytes form one
standard LZ4 frame (magic `04 22 4D 18`, checked on all four shipped assets),
decoded whole because the compressed stream cannot seek and the header already
promises the size (`:337-348`). When clear, the payload follows verbatim
(`:292`, read at `:352`). No other flag bit is defined, and the four shipped
assets all write 1.

The header is written before the compressor sees anything, so a version gate
never needs a decompression step:

    fs.write(reinterpret_cast<const char*>(&header), sizeof(header));   // :282

## 2. Header (168 bytes)

`FileHeader` is declared at `AssemblyTreeResources.cpp:74-105` and pinned by
`static_assert(sizeof(FileHeader) == 168)` at `:106`.

| Offset | Size | Type | Field | Meaning |
| --- | --- | --- | --- | --- |
| 0 | 4 | char[4] | `magic` | `ATRE` (`:23`, checked at `:310`) |
| 4 | 4 | u32 | `container_version` | layout of header plus arrays, currently 2 (`:28`, checked at `:311-317`) |
| 8 | 4 | u32 | `format_version` | layout of the decoded content, currently 5 (`AssemblyTreeDefinitions.h:78`, checked at `:318-324`) |
| 12 | 4 | u32 | `flags` | bit 0: payload is an LZ4 frame (`:31`, `:217`) |
| 16 | 8 | u64 | `payload_size` | uncompressed byte size of all eleven arrays (`:82`, `:253-257`) |
| 24 | 8 | u64 | `voxel_materials_mask` | bit i set when material i owns voxels (`:83`, set at `Encode/AssemblyTreeEncode.cpp:743-744`) |
| 32 | 4 | u32 | `num_rays` | builder setting (`:86`, `AssemblyTreeSettings.h:16`) |
| 36 | 4 | f32 | `ray_backup` | builder setting (`:87`) |
| 40 | 4 | u32 | `separable` | builder setting, boolean (`:88`) |
| 44 | 4 | u32 | `voxel_ndf` | builder setting, boolean (`:89`); see section 5.1 |
| 48 | 4 | u32 | `voxel_opacity` | builder setting, boolean (`:90`); see section 5.2 |
| 52 | 4 | i32 | `normal_precision` | builder setting, signed; the default `-1` means "not asked for" (`:91`, `AssemblyTreeSettings.h:21`) |
| 56 | 4 | u32 | `normal_bits` | octahedral bits per axis; the format stores 8 (`:94`, `AssemblyTreeDefinitions.h:25`) |
| 60 | 4 | u32 | `uv_bits` | UV quantization bits; the format stores 16 (`:95`, `AssemblyTreeDefinitions.h:33`) |
| 64 | 4 | u32 | `num_tex_coords` | UV sets per vertex and per voxel, 0..4 (`:96`, `AssemblyTreeDefinitions.h:36`) |
| 68 | 4 | u32 | `has_tangents` | the tangent lane is present in the attribute record (`:97`) |
| 72 | 4 | u32 | `has_vertex_colors` | the imported source had per vertex colors; it does **not** gate the color lane, which always exists (section 5.0) |
| 76 | 12 | f32[3] | `mesh_bounds_min` | assembly space AABB (`:101`) |
| 88 | 12 | f32[3] | `mesh_bounds_max` | assembly space AABB (`:102`) |
| 100 | 16 | f32[4] | `mesh_sphere` | sphere around the box center: center xyz, radius w (`:103`) |
| 116 | 4 | u32 | `num_materials` | number of NUL terminated names in the blob (`:105`) |
| 120 | 44 | u32[11] | `counts` | element count of each array, table order (`:104`, written at `:242-252`) |
| 164 | 4 | -- | *(unused)* | alignment padding of the 168 byte struct; the builder zero initializes the header (`:213`) and no writer or reader touches these four bytes |

`payload_size` must equal `sum(counts[i] * element_size[i])`; the builder computes
it that way (`:253-257`), checks the payload it assembled against it (`:272`), and
its reader recomputes and asserts before allocating (`:326-335`). The viewer
verifies it too, before touching the payload. Measured on the four shipped
format 5 assets (key `payload_size`): 71,976,932 / 71,139,228 / 9,720,896 /
8,179,312 bytes for A / B / C / D, each equal to its own array table; the files on
disk are 51,651,231 / 51,048,914 / 7,040,241 / 5,889,654 bytes because every one of
them is LZ4 framed.


### 2.1 What the header does not carry

The header is exactly the 24 fields of the table above and nothing else. There is
no build string, no per-instance part index, no brick budget, no offset table and
no trailer: `counts` is the last real field, it is `u32[11]`, it runs from 120 to
164, and the four bytes at 164..168 are **unused** -- the builder zero initializes
the struct (`AssemblyTreeResources.cpp:213`), never writes those four bytes again,
and no reader validates them (`:241-252` fills counts, `:382-395` reads the payload
from the counts alone). A writer is free to put anything there and a reader must
not look.

Two consequences, both of which the reader has to respect rather than discover:

* **Header length is not a version discriminator.** Every field above sits at an
  offset that is a property of this struct, and a file written by some other
  layout still delivers 168 readable bytes. If the gate at
  `AssemblyTreeResources.cpp:318-324` were skipped, nothing would fail: `num_rays`
  would read an ASCII fragment as an integer, `counts` would multiply element
  sizes of a table that no longer matches, and the payload would be carved at
  arbitrary places. The version check therefore has to be the *second* thing a
  reader looks at, right after the magic, before a single field is interpreted.
  Earlier formats have no readers in this repository and no compatibility branch:
  the gate rejects them outright.
* **Rejection text names the version, never the byte count.** "uses format version
  4, expected 5" is a claim about the file; "expected a 168 byte header" is a claim
  about one tool's output. Error strings, fixtures and tests state the number they
  refuse (section 7).

### 2.2 Header fields the viewer must not over-read

`num_rays` is the requested setting, not the number the voxelizer used: the
builder rounds it up to a multiple of 16 and clamps it to 1024
(`ATreeBuilder.cpp:55`, `AssemblyTreeDefinitions.h:64`), and the baker clamps the
request to `1..1024` before that. `normal_precision` is likewise a request: the
stored attribute encoding is fixed at `NormalBits` 8 regardless of it
(`AssemblyTreeSettings.h:24-27`, `Encode/AssemblyTreeEncode.cpp:118`). A reader
keys the attribute record off `normal_bits`, never off `normal_precision`.

`mesh_bounds_min`/`mesh_bounds_max` are the root node's box: the builder assigns
`resources.meshBounds = hierarchy.front().bounds`
(`Encode/AssemblyTreeEncode.cpp:604`), and all four shipped assets agree with the
root record bit for bit. `mesh_sphere` is *not* the root node's LOD sphere. Its
center is the box center and its radius is grown over the instances' local-space
spheres and the BVH nodes' own levels (`:601-633`), which in the shipped assets
makes it smaller than the root's own sphere (A: 7.26809 against 9.79233, B:
5.86166 against 6.62362, C: 2.98406 against 3.58062, D: 1.86845 against 1.92724).
A reader that needs a sphere around the whole tree takes the root node's
`lod_sphere`; the header sphere is the builder's own bounding job and answers a
different question.

All four shipped assets carry: `container_version` 2, `format_version` 5, `flags`
1, `num_rays` 64, `ray_backup` 0.0, `separable` 0, `voxel_ndf` 1,
`voxel_opacity` 0, `normal_precision` -1, `normal_bits` 8, `uv_bits` 16,
`num_tex_coords` 1, `has_tangents` 0, `has_vertex_colors` 0, `num_materials` 2,
`voxel_materials_mask` 0x3, and 108 bytes of material names
(`/Tree_Yoshino_Cherry_01_X/Materials/TwoSided_Material`,
`/Tree_Yoshino_Cherry_01_X/Materials/Tileable_Material`).

## 3. Array table

The element sizes are fixed by the format, the counts come from the header. The
table order is the write order (`AssemblyTreeResources.cpp:40-54`), the sizes are
`kElementSizes` (`:58-70`), and the payload concatenation follows the same
sequence (`:261-271`).

| # | Name | Element size | Element |
| --- | --- | --- | --- |
| 0 | `material_names` | 1 | NUL terminated names, blob padded to 4 bytes (`:138-150`) |
| 1 | `instances` | 52 | `PackedInstance` |
| 2 | `nodes` | 76 | `PackedNode` |
| 3 | `voxel_representation_indices` | 4 | u32 representation index |
| 4 | `representations` | **56** | `PackedRepresentation`, i.e. one row per representation |
| 5 | `material_ranges` | 12 | `PackedMaterialRange` |
| 6 | `decode_infos` | 64 | `PackedDecodeInfo` |
| 7 | `mesh_positions` | 12 | f32 x, y, z (`:66`, pinned at `:56`) |
| 8 | `mesh_indices` | 4 | u32 vertex index, local to the representation |
| 9 | `bricks` | 20 | `PackedBrick` |
| 10 | `attributes` | 1 | bytes, one record per mesh vertex and per voxel; see section 5 |

Mesh vertices and voxels share the one `attributes` array
(`AssemblyTreeResources.h:79-80`); there is no second stream to keep the two kinds
in, and `getAttributeStride()` (`AssemblyTreeResources.h:221-224`) is the only
stride a reader needs. Measured on the four shipped assets, `attributes` holds
exactly `(sum of mesh row num_verts) + (sum of voxel row num_voxels)` records at
stride 12: A 1,362,151 + 1,018,516 rows for 28,568,004 bytes, B 1,362,151 +
980,686 for 28,114,044, C 151,558 + 212,877 for 4,373,220, D 151,558 + 124,979
for 3,318,444.

Each array is filled in a fixed order, so the same input produces the same bytes
(`AssemblyTreeResources.h:161-169`): nodes in DFS preorder from the root; the
representation rows part by part, each part's mesh row then that part's voxel
levels **fine to coarse**, then the BVH nodes' own levels in node order; the voxel
index array in node order; and material ranges, decode infos, mesh streams, bricks
and attributes in representation order. Measured on the shipped assets: a node's
`voxel_index_offset` is exactly the running prefix of the previous nodes' counts
(all four, no exception), the indices inside a multi-level range are ascending on
every one of them (7292 / 4701 / 3426 / 779 entries), and no row index exceeds
`counts[representations]`.


### 3.1 Disk names, viewer names

Format 5 renamed the stored concepts on the builder side too: the row is
`PackedRepresentation` (`AssemblyTreeResources.h:82-105`), the index stream a node's
span reads is `voxelRepresentationIndices` (`AssemblyTreeResources.cpp:45`,
`AssemblyTreeResources.h:62-63`), and the node's mesh pointer is
`meshRepresentationIndex` (`:61`). The retired spellings survive in the builder as
prose about its Unreal source -- "The common representation header, FPackedCluster
with 32-bit fields" (`:68`) -- and as the baker's *part* concept, which is what a
source mesh is called on the way in. This document uses *representation* for the
row and *part* only for that source mesh.

**No byte moves with a name.** The payload is located by position: the reader walks
the eleven arrays in header order and multiplies `counts[i]` by the pinned element
size (`AssemblyTreeResources.cpp:38-39`, `:58-70`, applied at `:382-395`), so a
viewer-side identifier cannot change what a file contains. `docs/NAMING.md` owns
the viewer's spellings; the table pins the residue that a reader translating a
dump actually needs.

| Byte it describes | Builder's name (authoritative for the bytes) | Viewer's name | NAMING.md row |
| --- | --- | --- | --- |
| array 4, the row per representation | `PackedRepresentation`, `representations` | `REPRESENTATION_DTYPE`, `representation_rows`, array label `representations` | A01, A03 |
| array 3, the index stream a node's span reads | `voxelRepresentationIndices` | `voxel_representation_indices` | A02 |
| a node's mesh pointer, node offset 64 | `meshRepresentationIndex` | `mesh_representation_index` | A06, A122 |
| the row's kind, row offset 0 | `type`: 0 mesh, 1 voxel (`AssemblyTreeResources.h:84`) | `is_voxel`, `kind` | A04 |
| the one attribute stream, array 10 | `attributes` (`AssemblyTreeResources.cpp:52`) | `attributes` | A08 |
| a node's span pair, node offsets 68 and 72 | `voxelIndexOffset`, `voxelIndexCount` | unchanged | -- |

The kind field deserves the emphasis it got: it is a **value, not a bit, and not an
enum**. `type` holds 0 for a mesh row and 1 for a voxel row
(`AssemblyTreeResources.h:84`), written as those literals at
`Encode/AssemblyTreeEncode.cpp:684` and `:716`. The builder's own
`RepresentationType` numbers them differently -- Unknown 0, Mesh 1, Voxel 2,
Billboard 3 (`Representation.h:34-40`) -- so a reader that casts the stored integer
through that enum reads every mesh row as a voxel row. Section 8.1 is the reader's
side of it.

Where this document quotes a builder identifier -- `PackedRepresentation`,
`voxelLOD`, `voxelIndexCount`, `AssemblyTreeResources.h:63` -- it is quoting a file
this repository does not rename. Sections 2, 3, 4 and 5 are byte descriptions, and
their field names are the disk names; the viewer-facing vocabulary starts at
section 6.


## 4. Structures

### PackedInstance (52 bytes)

`AssemblyTreeResources.h:32-36`, pinned by
`static_assert(sizeof(PackedInstance) == 52)` at `:37`.

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | f32[3][4] | `transform` | rows 0..2 of the part-to-assembly matrix |
| 48 | f32 | `max_scale` | largest axis scale of the transform |

The matrix acts on **column vectors**, so the translation lives in column 3:
`p' = M @ p`, with the implicit last row `0 0 0 1`. `model.instance_matrix` lifts
the three rows to a 4x4 and `model.matrix_for_row_vectors` produces the
transposed form a row-vector shader wants.

**The record names no part.** `PackedInstance` is a transform and a scale and
nothing else (`AssemblyTreeResources.h:34-35`); the encode step writes exactly
those two things (`Encode/AssemblyTreeEncode.cpp:549-561`), so no byte in the file
says which source mesh an instance places. What survives is the grouping that
identity produced, and it is recoverable: the leaves that place one source mesh
share the same `mesh_representation_index` *and* the same voxel range. Measured on
the four shipped assets: 7 distinct mesh rows carry A's 1181 leaves and B's 787,
3 carry C's 618 and D's 146, and for every one of those rows the set of voxel
ranges named by its leaves has exactly one element. Section 6 and
`docs/NAMING.md` carry the consequence for the ownership query.

`max_scale` is the largest of the three column scale factors of the 3x3, i.e.
`FMatrix44f::GetScaleVector().GetMax()` (`BuildMath.h:40-55`, called at
`Encode/AssemblyTreeEncode.cpp:560`). Measured with the builder's own float32
arithmetic over all 1181 / 787 / 618 / 146 instances: the stored number equals the
max **column** norm bit for bit in every instance of every asset, and equals the
max **row** norm for only 827 / 574 / 419 / 105 of them, so the column formula is
the one to reproduce.

`max_scale` matters for LOD selection: a local-space representation's
assembly-space error is `representation.lod_error * instance.max_scale`
(`AssemblyTreeResources.h:35`, applied at `Encode/AssemblyTreeEncode.cpp:362`).
Verified on the shipped data: for every leaf, `node.lod_error` equals the coarsest
error in its own voxel range times its instance's `max_scale` (1181 / 787 / 618 /
146 nodes, no violation, exact float32 equality).

### PackedNode (76 bytes)

`AssemblyTreeResources.h:50-64`, pinned by
`static_assert(sizeof(PackedNode) == 76)` at `:65`. Every field below is a line of
the builder's own struct, and the line is what a reader has to argue from:

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | f32[3] | `bounds_min` | subtree box, assembly space: the union of the children's boxes **and of every representation this node carries** (`:52`) |
| 12 | f32[3] | `bounds_max` | same union (`:53`) |
| 24 | f32[4] | `lod_sphere` | LOD sphere center xyz, radius w; the same union rule, so it contains the children's spheres and the node's own levels (`:54`) |
| 40 | f32 | `lod_error` | error of the node's **coarsest** representation (`:55`) |
| 44 | f32 | `parent_lod_error` | **finest** error of the parent's representations, `1e10` at the root (`:56`, `AssemblyTreeDefinitions.h:72`) |
| 48 | u32 | `mip_level` | 0 at a leaf, `1 + max(children)` above (`:57`) |
| 52 | u32 | `child0` | `0xFFFFFFFF` for a leaf (`:58`) |
| 56 | u32 | `child1` | `0xFFFFFFFF` for a leaf or a single-child node (`:59`) |
| 60 | u32 | `instance_index` | leaf only, else `0xFFFFFFFF` (`:60`) |
| 64 | u32 | `mesh_representation_index` | leaf only, else `0xFFFFFFFF` (`:61`) |
| 68 | u32 | `voxel_index_offset` | first entry in `voxel_representation_indices` (`:62`) |
| 72 | u32 | `voxel_index_count` | how many, **ordered fine to coarse: LOD0 is the finest** (`:63`) |

Node 0 is the root and the array is in DFS preorder, so a subtree occupies the
contiguous range `[node, node + size)` and every child index is larger than its
parent's index (`AssemblyTreeResources.h:43-44`, `Encode/AssemblyTreeEncode.cpp:337-338`,
`"Preorder puts every child after its parent"` at `:392`). Measured on all four
assets: no child index precedes its parent, and `mip_level == 0` is exactly the
leaf test on all 5482 rows.

The builder states the two roles of a row in one sentence -- "A leaf names an
instance, its part's mesh representation and its part's voxel levels. An internal
node names two children and its own voxel level. A single instance has no internal
nodes: its leaf is the root." (`a4afd6ed:AssemblyTreeResources.h:44-46`) -- and the
shipped data is that sentence: A has 2367 rows = 1181 leaves + 1186 internal, B
1579 = 787 + 792, C 1240 = 618 + 622, D 296 = 146 + 150, each leaf carrying an
`instance_index` and a `mesh_representation_index` and each internal row carrying
neither. Six of A's internal rows and 6, 5, 5 of B's, C's and D's have
`child1 == 0xFFFFFFFF`, which is the single-child case the field comment names.

Two rules tie the error fields together, and the builder computes them from two
different aggregates, which is why a reader must store both:

* `lod_error` at offset 40 is the node's coarsest error: `partNode.maxError *
  maxScale` for a leaf and `treeNode.maxError` for an internal node
  (`Encode/AssemblyTreeEncode.cpp:362`, `:380`, copied to the row at `:647`).
* `parent_lod_error` at offset 44 is the **parent's finest** error:
  `childParentMinError = treeNode.minError` is pushed onto both children at
  `Encode/AssemblyTreeEncode.cpp:387-389`, and the root gets
  `RootParentLODError` = 1e10 (`:335`, `AssemblyTreeDefinitions.h:72`). Measured:
  for every parent-child link of the four assets (2366 / 1578 / 1239 / 295 links),
  the child's offset 44 equals the minimum `lod_error` over the parent's own voxel
  span, with no exception, and the root holds `1e10`. The two fields are therefore
  equal on this data -- an internal node carries one level in every shipped file,
  `{1: 1186}`, `{1: 792}`, `{1: 622}`, `{1: 150}` -- but that is an **observation
  about four files, not an invariant**; `docs/CONTRACT.md` 10.89 rules the two
  fields apart, and dropping offset 44 in favour of the parent's offset 40 is a
  latent bug the moment an internal node carries a ladder again.

The leaf spans are the part ladders, and they are long: A's 1181 leaves hold
`{5: 572, 6: 264, 4: 251, 7: 94}` entries, B's `{5: 414, 4: 200, 6: 172, 7: 1}`,
C's `{4: 286, 5: 332}`, D's `{4: 101, 5: 45}`. Within a span the `lod_error` values
are strictly increasing in stored order on all 16198 entries of the four assets --
no ties, no decrease anywhere -- which is the gate of section 8.1 and of
`docs/CONTRACT.md` 10.82 read against this generation of files. A tie stays legal:
it is the builder's `numVoxels` chain that produces strict increase here, not a
format rule.

A box or a sphere is the union the comment promises, and the builder never fits one
from the points at load time: a leaf takes `instance.transformedBoundingBox` and
`instance.transformedBoundingSphere` (`Encode/AssemblyTreeEncode.cpp:360-361`), an
internal node takes `treeNode.boundingBox` and `treeNode.boundingSphere` (`:378-379`), and the union statement above it (`AssemblyTreeResources.h:46-48`) is the
reason a viewer must read these two fields rather than recompute them --
section 8.5.

### PackedRepresentation (56 bytes) -- one row per representation

`AssemblyTreeResources.h:82-104`, pinned by
`static_assert(sizeof(PackedRepresentation) == 56)` at `:105`. A row is either a
mesh or voxels and "the other payload is zero" (`:68-69`), with the kind stated as
a value at offset 0 (`:84`).

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | u32 | `type` | 0 = mesh, 1 = voxel; the literals are written at `Encode/AssemblyTreeEncode.cpp:684`, `:716` |
| 4 | f32 | `lod_error` | voxel size for a voxel row (`:85`, `Representation.cpp:154`), **0 for a mesh row** (`Encode/AssemblyTreeEncode.cpp:685`); in part space for a part's levels, which the runtime scales by the instance's `max_scale` (`AssemblyTreeResources.h:76-77`, `:85`) |
| 8 | u32 | `decode_info_index` | index into `decode_infos` (`:86`) |
| 12 | u32 | `first_material_range` | index into `material_ranges` (`:87`) |
| 16 | u32 | `num_material_ranges` | count of them (`:88`) |
| 20 | u32 | `num_verts` | mesh lane: vertices of this row (`:91`) |
| 24 | u32 | `position_offset` | mesh lane: index into `mesh_positions` (`:92`) |
| 28 | u32 | `num_tris` | mesh lane (`:93`) |
| 32 | u32 | `index_offset` | mesh lane: index into `mesh_indices` (`:94`) |
| 36 | u32 | `num_voxels` | voxel lane (`:97`) |
| 40 | u32 | `brick_offset` | voxel lane: index into `bricks` (`:98`) |
| 44 | u32 | `num_bricks` | voxel lane (`:99`) |
| 48 | u32 | `attribute_offset` | **both kinds**: byte offset into `attributes` (`:102`) |
| 52 | u32 | `attribute_stride` | **both kinds**: bytes per vertex or voxel (`:103`) |

The offsets above are the struct in declaration order and the table has the same
shape as the builder's, because format 5 reordered the record to put the shared
attribute pair last: the mesh lane is 20..32, the voxel lane 36..44, the shared
lane 48..52 (`:90-103`). There is one `attribute_offset`, not one per kind
(`:79-80`).

Measured on the four shipped assets, and the only discriminator a reader needs:

* `type` is 0 or 1 and nothing else (A 7 mesh + 1224 voxel rows of 1231, B 7 + 830
  of 837, C 3 + 636 of 639, D 3 + 164 of 167).
* The other kind's lane is zero in every row: no mesh row has a nonzero
  `num_voxels`, `brick_offset` or `num_bricks`, and no voxel row has a nonzero
  `num_verts`, `position_offset`, `num_tris` or `index_offset` (0 violations across
  all 3074 rows).
* `attribute_stride` is 12 in every row, which is
  `getAttributeStride()` = `NormalBytes + ColorBytes + numTexCoords * UVBytes`
  (`AssemblyTreeResources.h:221-224`) with `has_tangents` 0.
* `attribute_offset` is non-decreasing in row order and strictly increasing between
  two non-empty rows; a row that holds nothing repeats the running end of the
  stream.
* `decode_info_index` is the row's own index on every row of all four files, and
  `counts[decode_infos] == counts[representations]` (`:247`,
  `Encode/AssemblyTreeEncode.cpp:675`). A reader must still **follow the field**
  rather than assume it: the indirection is what the format declares
  (`AssemblyTreeResources.h:86`), and a synthetic file is free to spell it out of
  order.

Mesh rows tile `mesh_positions` and `mesh_indices`: the union of the mesh lanes is
the whole array, in contiguous pieces, so `sum(num_verts)` over mesh rows equals
`counts[mesh_positions]` and `sum(num_tris) * 3` equals `counts[mesh_indices]`
(`Encode/AssemblyTreeEncode.cpp:687-694`). Measured: 1362151 / 1362151 / 151558 /
151558 positions and 5749113 indices in each of the four files, with no gap and no
overlap. One element is one vertex, a 12 byte `f32x3`, so no division by three
belongs here; `position_offset` is a vertex index, not a byte offset.

Voxel rows tile `bricks` the same way: `sum(num_bricks)` over voxel rows equals
`counts[bricks]` (180974 / 169142 / 37004 / 21401), and `sum(num_voxels)` gives the
voxel rows of the attribute stream -- 1018516 / 980686 / 212877 / 124979.

### PackedMaterialRange (12 bytes)

`AssemblyTreeResources.h:108-113`, pinned at `:114`. `first_element` (u32) is
relative to the representation's first triangle, or first brick for a voxel one
(`:110`); `num_elements` (u32); `material_index` (u32) indexes the material table
(`:112`). The ranges of a representation are contiguous and cover every element
exactly once: the builder starts the walk at `firstElement = 0`
(`Encode/AssemblyTreeEncode.cpp:215`, mesh ranges `:158-168`, voxel ranges
`:173-265`) and appends per representation
(`Encode/AssemblyTreeEncode.cpp:678-680`). Measured on the four shipped assets: 2407 /
1650 / 1260 / 324 ranges tile every row's triangle or brick count without a gap or
an overlap, `sum(num_material_ranges)` equals `counts[material_ranges]`, and only
two material indices appear (0 and 1), matching `num_materials` 2 and
`voxel_materials_mask` 0x3.

### PackedDecodeInfo (64 bytes)

`AssemblyTreeResources.h:118-122`, pinned at `:123`. `uv_scale` f32[4][2] then
`uv_bias` f32[4][2], one pair of components per UV set; sets at or beyond
`num_tex_coords` are zero (`:116-117`, `Encode/AssemblyTreeEncode.cpp:269-297`).
Dequantization is `uv = bias + q * scale` with `q` the stored 16-bit value
(`AssemblyTreeResources.h:116`, `Encode/AssemblyTreeEncode.cpp:96-102`, scale
computed as `range / 65535.0f` at `:292`). Measured on the shipped files, whose
`num_tex_coords` is 1: no decode info has a nonzero value outside the first set,
the widest row uses 4 of the 16 floats, and A holds 6 all-zero rows of 1231 (B, C
and D hold 2 each) -- rows for representations that carry no UV range to decode.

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

`AssemblyTreeResources.h:135-140`, pinned by
`static_assert(sizeof(PackedBrick) == 20)` at `:141`.

| Offset | Type | Field |
| --- | --- | --- |
| 0 | u32[2] | `voxel_mask` |
| 8 | u32[2] | `position_and_max` |
| 16 | u32 | `vertex_offset` |

A brick is a 4x4x4 block of the representation's voxel grid. The occupancy bit of
voxel `(x, y, z)` inside the brick is `x | y << 2 | z << 4`
(`AssemblyTreeResources.h:146`, produced by the `i % 4`, `i / 4 % 4`, `i / 16` walk
at `Representation.cpp:605-616`), and the mask is stored bit reversed so the builder
can count leading zeros (`AssemblyTreeResources.h:128-129`,
`Encode/AssemblyTreeEncode.cpp:446-447`, undone at
`AssemblyTreeResources.cpp:175`):

    mask64 = (reverse_bits_32(voxel_mask[0]) << 32) | reverse_bits_32(voxel_mask[1])

`position_and_max[0]` packs, least significant bit first: `block_max.x - 1` in
bits 0..1, `block_max.y - 1` in bits 2..3, `block_max.z - 1` in bits 4..5, then
the 19 bit signed origin `x` in bits 6..24 and the low 7 bits of `y` in bits
25..31. `position_and_max[1]` holds bits 7..18 of `y` in bits 0..11 and `z` in
bits 12..30 (`AssemblyTreeResources.cpp:177-188`, written at
`Encode/AssemblyTreeEncode.cpp:470-471`, read back at `AssemblyTreeResources.cpp:179-190`).
Each component is sign extended from 19 bits
(`AssemblyTreeDefinitions.h:18`), so it spans `-262144..262143`, and the builder
refuses a position that does not fit rather than truncating it
(`Encode/AssemblyTreeEncode.cpp:452-460`), and refuses a brick with no voxels at
all (`:428`).

`vertex_offset` is the index of the brick's first voxel **relative to the
representation's first voxel in `attributes`**, not a global row number
(`AssemblyTreeResources.h:131-133`; the encode step hands `packBrick` the
representation-local value it rebuilt at `Encode/AssemblyTreeEncode.cpp:723`, `:260`,
and documents it at `Encode/AssemblyTreeEncode.h:42`). The row of the brick's
`k`-th voxel -- `k` counting the set bits of the unpacked mask in ascending order --
is therefore

    row = rep.attribute_offset / rep.attribute_stride + brick.vertex_offset + k

and the voxels of a representation are laid out brick by brick in stored brick
order. Measured on the four shipped assets: in every one of the 1224 / 830 / 636 /
164 voxel rows, `vertex_offset` of the first brick is 0 and each later brick's
`vertex_offset` is exactly the running sum of the mask popcounts before it (180974 /
169142 / 37004 / 21401 bricks, no exception), the row that formula names is inside
the row block the representation owns, and the sum of the popcounts equals
`num_voxels`. No brick is empty and none is fully packed: 0 of 180974 A bricks hit
64, and the same holds for B, C and D.

The center of a voxel, in the space the representation lives in, is

    (brick_origin + brick_offset + (0.5, 0.5, 0.5)) * lod_error

(`AssemblyTreeResources.h:75-77`). `decode.brick_fields` and `decode.unpack_brick`
do all of this in one vectorized pass.

## 5. The attribute stream

There is one stream. `attributes` is the last payload array and its element size is 1
(`AssemblyTreeResources.cpp:52`, `:69`), so a representation's `attribute_offset` is a
byte offset into it and `attribute_stride` is its record width; both fields carry the
same meaning for a mesh row and for a voxel row, because "Mesh vertices and voxels share
one attribute stream and one layout" (`AssemblyTreeResources.h:79-80`, `:102-103`). The
two kinds are written by the same four calls in the same order
(`Encode/AssemblyTreeEncode.cpp:698-712` for a mesh row, `:727-741` for a voxel row), and
nothing about a record depends on the kind of the row that owns it:

    record i of representation R = attributes[attribute_offset + i * attribute_stride]
        i in [0, num_verts)    for a mesh row
        i in [0, num_voxels)   for a voxel row

The layout, in the order the writers append (`Encode/AssemblyTreeEncode.cpp:114-154`):

    normal   u8[4]  octahedral x, y at normal_bits, then two padding bytes
                    (appendNormal, :114-123)
    tangent  u8[4]  only when has_tangents: octahedral x, y of the tangent direction,
                    0x00 when tangent.w is negative else 0xFF, one padding byte
                    (appendTangent, :125-136; guarded at the call sites :702, :731)
    color    u8[4]  always present: RGBA8 (appendColor, :138-144)
    uv0..n   u16[2] per set, little-endian (:104-108), num_tex_coords sets
                    (appendUVs, :146-154)

and one stride formula, taken from the file's own flags rather than from any row
(`AssemblyTreeResources.h:221-224`, constants
`AssemblyTreeDefinitions.h:41`, `:44`, `:49`, `:52`):

    stride = NormalBytes + (has_tangents ? TangentBytes : 0) + ColorBytes + num_tex_coords * UVBytes

The stride is a property of the file, not of a representation. The header says whether an
optional lane exists, and the builder says what happens when one part carries the
attribute and another does not: "When a part carries them the whole stream stores them;
representations whose input lacked them store the default tangent or white instead"
(`AssemblyTreeResources.h:182-184`; the defaults are `Encode/AssemblyTreeEncode.cpp:110-112`
and are reached at `:704`, `:733`). Every row therefore repeats the same
`attribute_stride`, and dividing a row's `attribute_offset` by it gives that row's first
record index in the stream.

**The color lane is not optional in this format.** `has_vertex_colors` records whether the
imported source carried per-vertex colors (`Encode/AssemblyTreeEncode.cpp:546` reads it off
the tree, `AssemblyTreeResources.cpp:96` is the header field, written `:231`, read back
`:372`), and it changes the *value* the writer puts in the four bytes rather than their
presence: `appendColor` runs for every record of every kind (`:708-709`, `:737-738`), and a
representation without colors gets `kWhite` (`:112`). A reader that sized the record from
that flag would read the shipped files at the wrong stride; a reader that gated the lane on
it would skip a field that is there.

Measured on the four shipped assets, all four of which report `normal_bits` 8, `uv_bits`
16, `num_tex_coords` 1, `has_tangents` 0, `has_vertex_colors` 0 (section 2.2): the stride is
4 + 4 + 4 = 12 in every row of every file, the stream is 28,568,004 / 28,114,044 /
4,373,220 / 3,318,444 bytes, and it therefore holds 2,380,667 / 2,342,837 / 364,435 /
276,537 records for A/B/C/D -- exactly the mesh-row vertex counts plus the voxel-row voxel
counts that section 3 states as the array's invariant. Over those records, in whole-stream
passes rather than samples:

* bytes 2 and 3 are zero in every record of all four files, which is `appendNormal`'s
  padding (`Encode/AssemblyTreeEncode.cpp:121-122`) and nothing else;
* `r`, `g`, `b` are 255 in every record, mesh and voxel alike -- the source has no vertex
  colors and the default white is what the bytes show;
* `a` is 255 in every mesh record (1,362,151 / 1,362,151 / 151,558 / 151,558) and spans 1
  to 255 in the voxel records, with means 110.6 / 110.3 / 107.3 / 101.3. That byte is the
  NDF anisotropy, and sections 5.1 to 5.3 are about it;
* the UV pair uses the full 16-bit width -- both components reach 65535 -- and is zero in
  both components in only 18 / 3 / 5 / 3 voxel records, and in no mesh record;
* two mesh records of A and the same two of B carry the octahedral pair (0, 0), which is
  what the builder writes for a zero-length normal (`Encode/AssemblyTreeEncode.cpp:482-489`);
  no voxel record in any of the four files does, and C and D have none at all.

Octahedral decoding mirrors `octahedronDecode` (`AssemblyTreeResources.cpp:194-207`,
`AssemblyTreeDefinitions.h:25`):

    fx = x * (2 / (2^bits - 1)) - 1
    fy = y * (2 / (2^bits - 1)) - 1
    fz = 1 - |fx| - |fy|
    t  = clamp(-fz, 0, 1)
    fx += (fx >= 0 ? -t : t)
    fy += (fy >= 0 ? -t : t)
    n  = normalize(fx, fy, fz)

`(0, 0)` decodes to -Z and the grid center decodes to +Z, which is what
`octahedronEncodePrecise` (`Encode/AssemblyTreeEncode.cpp:478-530`) produces for an axis
aligned normal; it picks the better of the four cells around the exact point (`:496-530`),
so a reader round-tripping a normal should not expect its own nearest-integer answer.

Colors normalize by 255 with `FLinearColor::QuantizeRound` semantics, where NaN and
negative values go to 0 (`Encode/AssemblyTreeEncode.cpp:88-93`), and they keep 8 bits per
channel whatever the build asked for in `normal_precision`
(`AssemblyTreeDefinitions.h:27-30`). UVs decode as `uv = bias + q * scale` per component
(`AssemblyTreeResources.h:116-117`), the scale being the representation's measured UV range
divided by 65535 and a zero range storing zero (`Encode/AssemblyTreeEncode.cpp:291-292`),
with sets past the source's UV count left at zero (`:273`, `:150`).

### 5.0 Which voxel color channel carries what

Two builder comments disagree about one byte. `AssemblyTreeResources.h:215-218` describes
the record as "RGBA8 color (A is the NDF anisotropy, B the coverage when opacity is on;
white when the input has no colors)", while `AssemblyTreeDefinitions.h:27-29` says the
alpha channel "carries the NDF anisotropy (or the coverage when opacity voxels are
enabled)". One puts the coverage in `b`, the other in `a`.

What the sources do is narrower than both. The builder writes the color lane from the
interpolated mesh color, or white, and never branches on the voxel settings there
(`Encode/AssemblyTreeEncode.cpp:737-738`). The NDF branch of the voxel loop then overwrites
**only** `color.a` (`Representation.cpp:490-498`). The coverage the rays measure
(`Representation.cpp:364`) is used to thin the voxel set when `voxel_opacity` is off
(`:385-412`) and never reaches a vertex attribute anywhere in the encode step. So no
checked-in code path puts a coverage number into `color.b`.

All four shipped assets have `voxel_opacity` 0, and `color.b` is 255 in every voxel record
of every one of them -- 1,018,516 / 980,686 / 212,877 / 124,979 voxels read out of the whole
stream of each file. That is what the white default produces when the source mesh has no
vertex colors, and it is the state of the only data this viewer is tested on.

Consequences for the reader, in order of safety:

* `color.a` keeps its documented meaning whenever `voxel_ndf` is 1, and sections 5.1 to 5.3
  stand on that. All four shipped assets have `voxel_ndf` 1.
* With `voxel_opacity` 0 -- every asset here -- `color.b` is an ordinary color channel, and
  an ordinary color channel these assets never fill.
* With `voxel_opacity` 1, `color.b` is *claimed* by the header comment to carry coverage and
  is not produced by the current builder. A reader must not build a rule on it yet. Appendix
  C asks the lead whether the viewer should (a) read `b` as coverage only when
  `voxel_opacity` is 1, or (b) ignore `b` until an upstream writer exists. The viewer's
  `A_DATA_COVERAGE` name (section 5.2) already leans toward (a) on a byte no shipped asset
  carries, which is a second reason to keep this open.

### 5.1 A voxel normal is an axis, not a direction

`voxel_ndf` is 1 in every shipped asset, and when it is the builder overwrites each voxel's
interpolated mesh normal with the principal axis of that voxel's normal distribution
function: the area weighted second moment tensor of the normals inside the cell, reduced to
its most isotropic eigen pair, and the leftover axis is what gets stored. See
`Representation.cpp:490-498` (the `voxelNDF` branch of the voxel writing loop) and
`Utils/SGGX.h:128-164` (`fitIsotropic`), which picks the most nearly equal pair of scales
into `alpha.x`, the leftover into `alpha.y`, and `alpha.y`'s eigenvector as the center. An
axis has no agreed sign, and that changes what a reader may conclude from the bytes.

The **sign carries nothing**. `center` is an eigenvector (`SGGX.h:160`), defined only up to
sign, so the stored direction faces the surface or away from it according to the solver
rather than the geometry. A reader that takes the sign for surface orientation is free to
put any fraction of a voxel leaf in the opposite hemisphere from the same leaf drawn as a
mesh. The viewer turns a voxel normal toward the eye whatever the material's double sided
flag says, in `shade_fragment()`, and carries that decision in the `axis_normal` slot of
`DrawParams` (`render/geometry.py:pack_draw_params`).

The **byte says whether the axis is the normal or the plane it lies in**. A scale is the
root mean square of the cell's normals along its direction, so a large scale means they vary
along it and a negligible one means they do not. `fitIsotropic` averages the most nearly
equal of the three scales into `alpha.x`, keeps the leftover as `alpha.y` and its
eigenvector as the axis, and the builder writes `1 - 0.5 * alpha.y / alpha.x` where `alpha.x`
exceeds `alpha.y` and `0.5 * alpha.x / alpha.y` where it does not (`Representation.cpp:497`,
`SGGX.h:162-163`).

* A byte below 0.5 is the leftover scale standing over a negligible pair. The cell holds a
  patch of one normal, the axis is that normal, and only the sign is missing -- which is
  what the paragraph above says a sign is worth.
* A byte above 0.5 is a wide pair and a leftover of nothing. The normals lie in the plane
  across the axis, so the axis is the axis of a tube -- a twig, a leaf edge -- and it is a
  direction to shade *within* rather than to shade with.
* Three equal scales answer exactly 0.5, and on the shipped files they answer nothing,
  because the answer is not in the data: `quantizeUNormTo8` of 0.5 is 128
  (`Encode/AssemblyTreeEncode.cpp:89-93`) and not one record of the 2,380,667 / 2,342,837 /
  364,435 / 276,537 in A/B/C/D has that byte. Degenerate cells reach the second reading by
  another road instead: the ratio the loop compares is `0 / 0`, which is not a number and so
  never beats the running maximum (`SGGX.h:147-153`), and the axis handed back is whichever
  eigenvector the solver returned for the degenerate eigenvalue.

Nothing else in the record recovers a direction inside that plane, and this viewer does not
go looking for one outside it: `ndf_visible_normal()` in `render/shaders/common.wgsl` answers
with the mean of the half of the ellipsoid the eye sees, which is a function of the axis and
the byte alone. What that mean leaves unexplained is the distribution's own spread inside one
cell, and the residual a voxel view of the normal channels keeps against a mesh view is a
measurement of it, not of the rule. `docs/CONTRACT.md` 10.57 to 10.59 record the taper and the
transfer this replaced and 10.66 the reading that stands; the agreement measurements those
rulings were tested on were made against the retired asset generation, so how far the rule
holds on these four files is an open item in Appendix C.

### 5.2 The same byte means two different things in two streams

A mesh color is RGBA8 and its alpha is opacity, so `alpha_clip` fades a mesh out. A voxel
color reuses that byte for the NDF anisotropy, and the two uses are not merely unrelated,
they are inverted: the low end of the voxel scale is the *trustworthy* case, and the low end
of the mesh scale is the one an opacity clip throws away.

The shipped streams show the inversion directly. Mesh alpha is 255 in every mesh record of
all four files, so today's meshes survive any clip the material editor can set. Voxel alpha
is spread over the whole range instead: medians 70 / 63 / 85 / 61 as a byte, 0.584 / 0.584 /
0.619 / 0.631 of records below the 0.5 switch of section 5.1, and 0.535 / 0.545 / 0.498 /
0.587 of records at or below 84 -- which is the byte a clip left at the material editor's
`DEFAULT_ALPHA_CLIP` of 0.333 (`core/materials.py`) discards. So a reader that treats the
voxel byte as opacity discards about half of every leaf -- over half in three of the four
files -- and discards the voxels whose normal is right first.

`world_normal` and `base_color` are material channels and `vertex_normal` is not, which is
why the two normal channels can disagree with each other over one asset. The viewer
therefore says in `DrawParams.color_a_data` which of the two a draw's lane is --
`A_DATA_COVERAGE` when the header's `voxel_ndf` is 0, `A_DATA_ANISOTROPY` when it is 1,
`A_DATA_OPACITY` for a mesh (`render/geometry.py:64`, `pack_draw_params`) -- and keeps vertex
alpha at 1.0 for a voxel; the material editor's opacity still applies, because that is the
channel the rule points at. See `docs/CONTRACT.md` 10.56 and 10.63.

Section 5.0 is the reason the coverage name in that list is only half a story: when
`voxel_ndf` is 0 the header comment *also* claims `color.b`, and the ruling above is about
`color.a`. Nothing about `voxel_ndf` is a version switch, so the ruling stands as written for
the byte it measured.

### 5.3 The anisotropy byte picks which normal a voxel carries

The same byte that section 5.2 refuses as opacity answers a second question: whether the
record's axis is a normal at all. Read the byte as section 5.1 does and a record whose byte
sits low carries a usable surface normal with an unknown sign, while a record whose byte sits
high carries an axis lying in the surface plane and no normal. Nothing in the format records
a second normal for that second case, and scoring the stored axis against any single
reference direction is not a well posed question there: a thin sheet holds two sets of
opposite mesh normals, they cancel in the area weighted mean the builder started from, and
what survives is a residual whose length is low exactly where the byte is high.

What is not noise is the mesh itself, and a leaf node points at it: offset 64 of the node
record gives the mesh representation the voxels of that node were sampled from
(`AssemblyTreeResources.h:61`), so a reader that has both can ask the triangles which way the
surface faces. That second source is reachable, and a reader may use it. This viewer no longer
does. A direction read off the mesh and written into the voxel draw makes the voxel channel's
agreement with the mesh a restatement of the mesh's own answer, and it stops being a voxel
view of the tree on any frame that did not load that representation -- a distant leaf, a mesh
the asset does not ship, a session under a memory budget. `docs/CONTRACT.md` 10.66 records the
withdrawal of the transfer that used it, and `render/voxel.surface_planes` is gone with it;
10.62 measured the two faces of a leaf and the ties that make a nearest triangle a coin toss,
10.61 the boundary an earlier trust lane was tested on, 10.59 the transfer it was tested with,
10.58 the plane rule that preceded it and 10.57 the box face rule before that. Those
measurements are of the retired asset generation, which section 7 says has no reader; the
format facts they rested on -- the node's mesh pointer, the one sign-free axis, the byte's
two readings -- are the ones restated above.

What the current files do add is the shape of the byte across a part's levels, measured over
whole streams. Taking the voxel rows of a part in the order section 3 states -- fine to
coarse -- asset A's first part runs 221,829 / 82,327 / 28,706 / 9,251 / 2,710 / 718 / 157
voxels with byte means 110.3 / 116.4 / 121.3 / 125.7 / 121.5 / 123.0 / 124.3 and minima 1 / 2
/ 3 / 9 / 19 / 49 / 72. Two things are worth a reader's attention. The floor rises with the
level: a coarse cell samples the surface more sparsely, so fewer of them hold a patch of one
normal, and the coarsest rows of A's first part hold no saturated record at all (maxima 254 /
253 / 227 against 255 in the four finer rows). And the split never collapses: even in the
coarsest row, 0.573 of the voxels still sit below the switch, so a rule that special-cases one
end of the byte has to run at every level.

## 6. Spaces: what a representation lives in

This is the rule the renderer must never get wrong, and the builder states it in the
comment above the row it applies to (`AssemblyTreeResources.h:71-80`):

* A **mesh representation** is a whole part, its positions float32 in part space
  (`AssemblyTreeResources.h:71-73`). Draw it with the leaf's instance transform.
* A **voxel representation referenced by a leaf node** is one of that same part's LOD
  levels -- "A part's voxel levels are in part space" (`:76-77`) -- so it is in the same
  space as the mesh row of the same leaf and takes the same instance transform.
* A **voxel representation referenced by an internal node** is a BVH proxy that the builder
  merged in assembly space ("the BVH's proxies in assembly space", `:77`). Its transform is
  the identity; applying the instance matrix to it would double transform it.

The shipped data shows the split directly, and it partitions the voxel rows. Asset A's
2367 nodes are 1181 leaves and 1186 internal nodes. The leaves reference 38 distinct voxel
rows in 7 spans, the internal nodes reference 1186 distinct rows at exactly one each, no
row appears on both sides, and 38 + 1186 is every voxel row in the file. B is 38 + 792 of
830, C is 14 + 622 of 636, D is 14 + 150 of 164. Six of A's proxies carry no voxels at all
(`num_voxels` 0; two each in B, C and D) -- a node with no level of its own, which is a row
to skip rather than a row to distrust.

The leaf side is shared and the proxy side is not, and the sharing is what makes the space
question answerable from the bytes. A's 1181 leaves fall into exactly 7 groups by
(mesh row, voxel span), sized 260 / 251 / 249 / 167 / 97 / 94 / 63, and within each group
every leaf names a different instance with a different 12-float matrix -- 260 distinct
transforms around one mesh row and one set of voxel rows in the largest group, and 1181
distinct matrices across the whole instance array. B, C and D repeat the pattern at their
own sizes (groups of 209 / 204 / 200 / 114 / 58 / 1 / 1, 286 / 264 / 68, 101 / 27 / 18). A
row that several differently placed leaves draw cannot be assembly space.

`AtreeResource.representation_space(representation_index)` returns `"local"` or `"assembly"`
and `AtreeResource.transformed_positions(node, representation_index)` applies the rule for
the caller. The rule does not depend on the words: node bounds, LOD spheres and
`mesh_bounds_*` in the header are all assembly space.

The two string values are frozen by `docs/CONTRACT.md` 10.86: the local-space answer is
`"local"`, assembly space stays `"assembly"`, and an unrecognised value is a loud failure
rather than a silent fallback to the identity transform. **landed** -- `atreeviewer/core`
defines `SPACE_LOCAL = "local"`, `pack_draw_params` defaults to `space: str = DRAW_SPACE_LOCAL`,
and the lane is packed through `draw_space_lane`, which sends any other token to
`normalize_draw_space` and raises `GeometryUploadError` there; no alias for a token outside
`DRAW_SPACE_LANES` exists, so a caller still handing one over fails on the spot. The WGSL
lane keeps its 0/1 meaning: the words are viewer-side, the byte is not.

A mesh row is shared by every leaf that places its source part, so several leaf nodes
reference one row, and `representation_owner_instance` reports the lowest numbered owning
leaf purely so the answer is stable across loads. There is no part index in the format to
return behind any of this: `PackedNode` (`AssemblyTreeResources.h:50-64`) and
`PackedInstance` (`:32-36`) carry none, so the identity that a part index used to encode is
now the group of rows a leaf points at, and the only honest owner query runs over the nodes.
`docs/NAMING.md` fixes the surviving names; whatever the signatures end up being, the derived
facts a reader can offer are these, and all of them are measurable on the shipped assets:

* the owning leaf set of a row, ordered, from the node records (the union of the
  `voxel_index_offset` ranges and the leaf `mesh_representation_index` values);
* for a leaf, its instance, its mesh row, and its ordered voxel range -- the triple that
  stands in for a part index;
* the grouping of leaves that share a mesh row and a voxel range, which is the 7 / 7 / 3 / 3
  groups above and is what the retired `part_of_mesh_cluster` was really reporting.

**The one route that is closed.** Ownership is read from the node table and from nothing
else (`docs/CONTRACT.md` 10.85). A span's length, its position in
`voxel_representation_indices`, and the order of the rows are not evidence of an owner. On
today's data they look like evidence and are not: every leaf span is a contiguous ascending
run of row indices (all 7 of A's tuples, all 3 of C's, without exception), and the builder's
fill rule promises only "voxel representation indices in node order"
(`AssemblyTreeResources.h:165`). A reader that groups by contiguity is therefore correct on
all four shipped assets and unrecoverable when a builder orders a span any other way -- and
"no row is on both sides" is an outcome of the orderings section 3 lists, not a promise among
them, so a future file can hand one row to a leaf and to an internal node's neighbours, which
no run length can see.

The same rule reads back through the instances: each of A's 1181 instances is named by
exactly one leaf, none is unreferenced and none twice (787 in B, 618 in C, 146 in D), and the
number of distinct mesh rows equals the source-mesh count -- 7 for A and B, 3 for C and D --
so "which mesh does this instance place" is answerable, but only by way of the leaf node.
Nothing in the file answers it from the instance record alone.

## 7. Versions and rejection rules

`container_version` describes the header and the array table, `format_version` describes the
decoded content, and they change independently. The reader accepts exactly container version 2
(`AssemblyTreeResources.cpp:28`) and format version 5 (`AssemblyTreeDefinitions.h:78`) and
raises `AtreeFormatError` naming both the number it read and the number it wanted, because
anything else would produce plausible looking garbage. There is no other branch to take:
earlier versions have no decoder in this viewer and no switch that selects one, so a file
that asks for any other format version is refused in the same breath as one that asks for a
container it never wrote.

The order of the gates matters, because the first 32 bytes are laid out the same in every
header the builder has written since container 2 (section 2.1). A file of another format
version passes the magic test and the container test, so `format_version` at offset 8 is the
gate that rejects it and nothing else is, and the reader must stop there rather than continue
into a header whose offset 32 means something else. The builder's own `deserialize` runs the
same order -- magic (`AssemblyTreeResources.cpp:310`), container (`:311-317`), format
(`:318-324`), the array table summed against `payload_size` (`:326-335`) -- and the viewer
mirrors it (`container.py:ContainerHeader.validate`).

Header length must not enter that decision, in either direction. 168 is the size of this
header (`AssemblyTreeResources.cpp:106`), not a version marker: the reader consumes exactly
`HEADER_SIZE` bytes, asserts that size against the offset table rather than deriving one from
the other, and never promises a byte count in a version message (`container.py`,
`ContainerHeader.HEADER_SIZE` and the offset asserts). A gate that keyed on length would
agree with the correct reader for the wrong reason and diverge the moment the header moved.

Other conditions that are rejected rather than guessed. The builder checks the first group
itself and is silent about the rest -- `deserialize` copies `normal_bits`, `uv_bits`,
`num_tex_coords`, `has_tangents` and `has_vertex_colors` straight into the resources without
looking at them (`AssemblyTreeResources.cpp:368-372`) -- so where no builder line is cited the
gate belongs to the reader, by ruling and not by inheritance:

* fewer than 168 bytes on disk (`AssemblyTreeResources.cpp:308`),
* a magic other than `ATRE` (`:310`),
* a `num_tex_coords` outside 0..4 -- the writer clamps the request to `MaxUVs` 4
  (`ATreeBuilder.cpp:32`), and `PackedDecodeInfo` has exactly four slots
  (`AssemblyTreeResources.h:120-121`),
* `num_materials` larger than the material name blob (`ContainerHeader.validate`),
* a payload shorter than `payload_size` (the builder refuses it at
  `AssemblyTreeResources.cpp:355`; the reader in `decompress_payload`),
* payload bytes left after the eleven arrays have been read. The builder refuses its own
  version of this condition (`AssemblyTreeResources.cpp:396`, `"Assembly Tree file '{}' has
  trailing payload data."`), and `docs/CONTRACT.md` 10.88 makes the reader do the same. That
  landed: a payload shorter than the promise is refused and so is an over-long one, with the
  surplus count named, before either reader slices (`container.py:decompress_payload`,
  `_fallback.py:_parse_payload`). One asymmetry has to be stated rather than wished away:
  `read_container` takes the whole file into memory and `decompress_payload` measures the
  tail, so a plain payload is refuseable while a compressed one is not, because `payload_size`
  is all the header carries (`AssemblyTreeResources.cpp:80`) and the decoder hides what it
  drops -- measured on this interpreter, `lz4.frame.decompress(frame + b"JUNKBYTES")` returns
  the correct 11 bytes without complaint, and so does a frame followed by a second whole
  frame. A compressed file's tail is therefore *unchecked*, and saying otherwise would promise
  a guarantee the container cannot give,
* a `flags` bit other than bit 0. `AssemblyTreeResources.cpp:31` defines exactly one bit,
  `kFlagCompressed = 1`, the writer only ever sets it (`:217`), and the reader branches on it
  at `:341`, so a second bit is a file the builder cannot have made. Ruled by 10.88 and
  enforced in `ContainerHeader.validate` against `FLAG_KNOWN_BITS`, mirrored in
  `_fallback.py:_parse_header`. The shipped assets exercise neither answer: `flags` is 1 in all
  four files, so this rule needs a fixture and not an asset,
* an LZ4 stream that fails to decode,
* a `payload_size` that disagrees with the array table (`ContainerHeader.validate`; the
  builder at `AssemblyTreeResources.cpp:326-335`),
* a brick mask whose popcount disagrees with the owning representation's `num_voxels`,
* a brick array that breaks the prefix rule of section 4: a first `vertex_offset` that is not
  0, an offset that does not advance by the previous brick's mask popcount, or a last brick
  whose offset plus popcount overshoots `num_voxels`. Measured over the whole of it --
  1,224 / 830 / 636 / 164 voxel rows and 180,974 / 169,142 / 37,004 / 21,401 bricks -- the
  rule holds without exception, and the builder's own fill loop is what makes it
  (`Encode/AssemblyTreeEncode.cpp:722-723`),
* non monotonic or out of range brick vertex offsets, and a brick with an empty mask -- the
  builder refuses one (`Encode/AssemblyTreeEncode.cpp:428`, "A brick has no voxels."),
* a brick origin outside the 19 bit signed lane, which the builder refuses at write time
  (`Encode/AssemblyTreeEncode.cpp:453-461`) and a reader must not silently sign extend,
* material ranges that do not tile the representation's elements, a voxel representation whose
  range count differs from its brick count (`Encode/AssemblyTreeEncode.cpp:175`), and a
  material index at or above `MaxMaterials` 64 (`AssemblyTreeDefinitions.h:57`, checked at
  `Encode/AssemblyTreeEncode.cpp:188`),
* a node's voxel span whose `lod_error` **decreases** anywhere. Refusing it is
  `docs/CONTRACT.md` 10.82, and the message carries the node id, the byte offset of the
  offending entry and both values, on one ASCII line. **A tie is not a violation**, and on
  these four files the question does not arise: all 16,198 entries of the four index arrays
  are strictly increasing (section 4). A file can still tie two levels, and a gate that
  demanded strict growth would reject it, which is why 10.82 says decrease. Both readers
  enforce it identically; the mirror may be neither looser nor stricter,
* what is **not** refused, so that nobody adds it back: a `voxel_materials_mask` bit at or
  above `num_materials` is not an error (10.88). The mask says which materials own voxels, and
  a sparse mask costs a reader nothing. The comment calls it "Materials used by voxel
  representations, FResources::VoxelMaterialsMask." (`AssemblyTreeResources.h:196-197`), and
  the only writer is an unconditional OR over the ranges this representation's voxels actually
  reference (`Encode/AssemblyTreeEncode.cpp:744`), so a hole in that set is expressible and
  unremarkable. The shipped assets are the dense case -- `0x3` with `num_materials` 2 in all
  four -- so the sparse case is unexercised rather than absent, and a reader that rejected it
  would be inventing a density requirement the builder never states,
* `normal_bits` other than the 8 the attribute record stores, because a wider octahedral code
  would be read out of a two byte lane and come back as a plausible looking direction,
* `uv_bits` other than the 16 the attribute record stores, for the same reason in the other
  direction,
* a voxel representation whose `lod_error` is not a positive number, because that field is the
  voxel edge: it scales the box extent, the representation bounds and the LOD rank, so a zero
  or a negative value is not a fine level but no size at all,
* a node whose voxel range runs outside the voxel index array, and an empty index array that
  some node still claims a range from. Both are reported rather than clipped, since a clipped
  range would print the node's representation list as though the asset held only the levels
  that survived,
* a representation that no node references, since then no transform rule applies -- and the
  builder refuses the case outright (`Encode/AssemblyTreeEncode.cpp:583`, "The assembly tree
  has representations no node owns."), along with one encoded twice (`:572`).

The size disagreements name the unit, because both sides of the comparison are a byte count
and a bare integer reads like an element count:

    payload_size %d bytes does not match the array table, which needs %d bytes
    payload holds %d bytes, header promises %d bytes
    array %s needs %d bytes at offset %d, the payload holds %d bytes

Verbatim from `container.py:validate`, `decompress_payload` and `array_views`, with the first
mirrored at `_fallback.py:_parse_header`. No header offset belongs in it, only the file name
the reader adds.

Every message is forced onto a single line of printable ASCII by
`errors.single_line_ascii`, because the CLI writes errors into a one line JSON envelope.

The list above is enforced twice, by design. `cli/_fallback.py` is the header and payload
reader a `--fallback-reader` session uses when the core import is unavailable, and it restates
these conditions with the same numbers spelled out -- `normal_bits` 8, `uv_bits` 16,
`num_tex_coords` 0..4, a positive `lod_error`, a strictly increasing `vertex_offset` with no
brick of zero voxels -- rather than accepting a field and masking it down. A mirror that
rejected less than the reader it mirrors would answer a query about a file the product calls
corrupt, so the two are checked against each other on the same fixture. Both sides carry the
168 byte header and the element sizes of section 3 as constants, so both belong to this
version: a fixture built on any other layout tests a gate that no longer exists, and the
fixtures are dev8's to rebuild.

## 8. What the reader guarantees

The rules in this section are not stored in the file; the reader derives them, and the UI
and CLI are expected to consume them instead of re-deriving them.

### 8.1 Representation order

`AtreeResource.representations(node)` returns `RepresentationId` records in the order the
container stores them, and that order is meaningful:

* voxel levels come first, in stored order, which is **fine to coarse: entry 0 is LOD0, the
  finest level** (`AssemblyTreeResources.h:63` "ordered fine to coarse: LOD0 is the finest",
  the builder's own node field `Encode/AssemblyTreeEncode.cpp:305`, and the write order at
  `:565`). Everything that reads an end of a range reads the end named by that rule, and a
  reader that indexes the list instead of asking for an end is the bug 10.81 bans.
* the stored order is **non-decreasing in `lod_error`, not strictly so**. On the four shipped
  files it happens to be strictly increasing: 16,198 entries across the four index arrays, 0
  ties and 0 decreases (section 4). Nothing in the format promises that, so a rank a reader
  prints comes from the stored position, not from a sort, and the tie rule below is what makes
  the two agree.
* a leaf that owns a mesh gets that mesh appended after all of its voxel levels. The mesh is
  not in the node's voxel range at all -- `PackedNode` offset 64 names it
  (`AssemblyTreeResources.h:61`, filled at `Encode/AssemblyTreeEncode.cpp:653`) and the range is
  filled from the node's voxel levels only (`:655-658`) -- so "appended" is a property of the
  reader's list, not of the bytes. A mesh is exact, so it is the finest representation there
  is (`AssemblyTreeResources.h:72-73`, `Encode:685`) -- which under the stored order puts it
  *after* the coarsest voxel level rather than after the finest one, and is why the rule has to
  be stated as "mesh last" rather than derived from the errors. Measured: every leaf of all
  four assets owns a mesh row (1181 / 787 / 618 / 146 leaves naming 7 / 7 / 3 / 3 distinct rows,
  section 6), so the meshless leaf case below is defensive rather than exercised.
* `lod_error` is the row's own value for a voxel and `0.0` for a mesh.

The viewer side of this **has landed**: `HierarchyIndex.representations` returns the stored
order and forbids a sort, and `AtreeResource.default_representation` states its answer on
values -- the mesh of a leaf that owns one, otherwise the `lod_error` end reached through
`finest_voxel` / `coarsest_voxel` -- so neither end of a node's list is ever indexed.
**One rule serves both ends of a tie: the earliest stored member wins**
(`model.py:finest_voxel`, `_voxel_end_by_error`), which is also the rule 10.80 freezes.
`docs/CONTRACT.md` 10.79/10.80/10.81 are the rulings that require it and
`docs/ARCHITECTURE.md` 2 says where the rule lives.

`AtreeResource.default_representation(node)` is the single answer to "what does this node show
first", and per `docs/CONTRACT.md` 10.79/10.80 it is stated on values rather than on slots:
**the mesh for a leaf that owns one, otherwise the level with the smallest `lod_error` -- ties
broken by the smallest LOD index -- and `None` only when the node has no geometry at all**. The
reader's only entry points for the two ends of a ladder are `finest_voxel` and `coarsest_voxel`
in `atreeviewer/core/model.py`; a call site that indexes the list instead is the bug 10.81 bans.

What the shipped data adds is that the two readings agree on it: every internal node carries
exactly one voxel level (1,186 of 1,186 in A, 792 of 792 in B, 622 of 622 in C, 150 of 150 in
D -- section 4's internal span histograms, each a single `{1: n}` entry), so "the coarsest
proxy" and "the only proxy" select the same row, and a leaf without a mesh shows LOD0. Six of
A's proxies and two of each of B, C and D select a row with `num_voxels` 0, which is a level
that came out empty rather than a broken reference. That count is an **observation about these
four assets, not an invariant of the format**: `voxel_index_count` is a count and not a flag
(`AssemblyTreeResources.h:62-63`), and the ordering rule at `:161-169` places no limit on how
many levels a node may carry. `docs/CONTRACT.md` 10.89 is the sentence to keep in mind: code
must not special-case the root, must not assume an internal node has one level, and must not
compute "the coarsest available LOD" by looking for a span whose count is greater than one.

The labels a UI shows for the pick list are the `label` field of those records,
`"node %d voxel LOD %d (%.4f)"`, and the number in it is the rank from the fine end: LOD0 is
the level with the smallest error. The places that print or compute from that rank are pinned
by contract 10.80.

### 8.2 JSON safe summaries

`AtreeResource.node_summary(node)` and `AtreeResource.representation_summary(rep)` return
plain, JSON safe, pure ASCII dictionaries whose key names are stable contract.
`representation_summary` accepts a `RepresentationId` or a bare row index.
`representation_dict(rep)` is the shared serialisation of one representation and is what
`node_summary["default_representation"]` holds, so the two never drift.

The key sets are unchanged as a contract between the reader and the UI/CLI; what the format
decides is which of them the file can still answer, and the names moved with the rename.
`node_summary` keys: `node`, `leaf`, `child0`, `child1`, `instance`, `mesh_representation`,
`voxel_representations`, `voxel_levels`, `mip_level`, `lod_error`, `parent_lod_error`,
`bounds`, `lod_sphere`, `representations`, `representation_labels`,
`default_representation`, `space`. `representations` is a count; the pickable labels are the
separate list. Absent indices are `None`, never a sentinel number.
`representation_summary` keys: `representation_index`, `node`, `label`, `kind`, `space`,
`lod_error`, `vertices`, `triangles`, `indices`, `voxels`, `bricks`, `elements`,
`attribute_stride`, `owner_node`, `owner_instance`, `materials`, `material_runs`,
`material_names`, `has_tangents`, `has_vertex_colors`, `has_colors`, `num_tex_coords`,
`uv_scale`, `uv_bias`. (`elements` and `material_runs` were missing from an earlier revision of
this document; the reader gained them in commit `c0e5159`, which cross-checks both against the
`material_ranges` rows the representation owns -- see `AtreeResource.representation_summary` and
`tests/test_material_columns.py`.)

Reading that list against the format:

* `part` cannot be produced. Neither the instance record (`AssemblyTreeResources.h:32-36`) nor
  the node record (`:50-64`) stores a part index, so the value the key carried is not in the
  file. It is retired with the term, not re-derived; `docs/NAMING.md` says what replaces it, and
  section 6 lists the derived facts that stand in for it.
* `parent_lod_error` carries the parent's *finest* error (section 4, PackedNode offset 44),
  which is what the stored field says outright -- "Finest error of the parent's representations;
  RootParentLODError at the root" (`AssemblyTreeResources.h:56`). The set whose minimum it is
  includes the parent's mesh row and is stored fine to coarse, so any text that calls the key
  "the parent's coarsest threshold" is wrong about the value and not merely about the wording.
* `voxel_levels` is a count of representations, in the fine to coarse order of section 8.1.
* `has_tangents` and `num_tex_coords` are the header answers that the decoded `Geometry` obeys,
  because both feed the one stride formula (section 5). `has_vertex_colors` is provenance: it
  says whether the imported source carried colors, and it does not gate a lane
  (`AssemblyTreeResources.h:182-184`, `Encode/AssemblyTreeEncode.cpp:708`, `:737`). `has_colors`
  is therefore true of both kinds in this format -- every record owns four color bytes -- and on
  the shipped files it is true of every record while the color itself is white.
* `uv_scale` / `uv_bias` come from the decode info named by `decode_info_index`, which the
  current writer sets to the row's own index (section 4). A reader follows the field; it does
  not assume it.

### 8.3 Brick arrays on a decoded voxel representation

`Geometry` carries `brick_counts` (`int32`, one entry per brick of the representation, summing
to `vertex_count`) and `voxel_brick_index` (`int64`, one entry per voxel, giving the index of
the brick that owns it). Both are empty for a mesh representation. They are the inverse of each
other, so

    np.repeat(np.arange(len(brick_counts)), brick_counts) == voxel_brick_index

holds for every voxel representation, and an occupancy mask that decodes to all 64 bits set is
the only way a brick reaches `brick_counts == 64`.

Two more columns come out of the same pass, and they describe the range a brick occupies rather
than the 4x4x4 block it is packed into. `brick_origin` (`int32`, `(N, 3)`) is the 19 bit signed
origin of `position_and_max`, in grid cells, and `brick_extent` (`int32`, `(N, 3)`) is
`block_max`, so the range is

    brick_origin <= offset < brick_origin + brick_extent

per axis. `block_max` is stored as two bits plus one, so each component is `1..4`; a decoded
zero is refused by `render/voxel._brick_rows` rather than widened to a guess, and a
representation that carries voxels but no brick rows is refused the same way instead of being
drawn with an invented `4x4x4`.

For the grid offset of a voxel owned by brick `b`, recoverable without a float tolerance as
`np.rint(position / lod_error - 0.5) - brick_origin[b]`, the shipped assets obey the tighter
identity

    brick_extent[b] == max(offset) + 1   (per axis)

on every brick. Measured across all 180,974 / 169,142 / 37,004 / 21,401 bricks of A/B/C/D: the
stored `block_max` equals the mask's own extent on every brick, and no brick's mask has an
empty lane on any axis, so the origin sits on the lowest occupied cell. That is tighter than a
measurement: `blockBounds` derives the extent from the mask with leading and trailing zero
counts (`Encode/AssemblyTreeEncode.cpp:426-441`, applied at `:465` and packed at `:470-471`),
and `voxelsToBricks` sets the origin to the lowest occupied cell of the material's share of the
block (`Representation.cpp:603`). It is still not a *reader* guarantee: a file whose `block_max`
overshoots its mask decodes, and the renderer draws the stored range as stored.

Emptiness *inside* a range is normal. The mean brick box holds 27.98 cells for 5.63 occupied
ones in A, 28.99 for 5.80 in B, 27.08 for 5.75 in C and 29.04 for 5.84 in D, and across those
four files no brick is fully packed and none is empty -- so the brick picture paints solid
where the voxel picture paints a sparse few. Two bricks' ranges can also interlock, because
origins need not sit on a lattice the extents respect (8.4 / 8.8 / 7.4 / 8.9 percent of origins
are multiples of 4 on all three axes); the boxes then overlap in cells neither brick occupies.
Note that a 4x4x4 block split across two materials becomes two brick rows
(`Representation.cpp:556-560`, where the brick set is keyed on the block *and* the material), so
"brick" is a material-homogeneous run inside a block, not the block itself.

### 8.4 Double sided materials

A material name is the only double sided hint the file carries, so `MaterialTable` interprets it
once, at build time: the name substring `twosided` (case insensitive) means double sided.
`MaterialParams.double_sided` is tri-state on the way in, `None` meaning "nothing was said", and
every parameter set that leaves a `MaterialTable` holds a real bool. An explicit bool, from the
material editor or a preset, is never overwritten. Readers take
`MaterialTable.double_sided(index)` and do not look at the name.

Nothing in format 5 changes that. The shipped assets' names still carry the hint, as the full
USD path of the material prim: `/Tree_Yoshino_Cherry_01_A/Materials/TwoSided_Material` and
`/Tree_Yoshino_Cherry_01_A/Materials/Tileable_Material` in A, the same two under B's root, and
the same pair in C and D -- `num_materials` is 2 in all four, and the name blob is padded with
NULs to a multiple of 4 bytes (`AssemblyTreeResources.cpp:138-150`).

### 8.5 Boxes and spheres are read, never re-derived

The union rule is the change in this area that fails silently: a box that is too tight drops
geometry, it does not raise. The builder states it above the node struct
(`AssemblyTreeResources.h:46-48`: "Bounds, LOD bounds and errors are in assembly space. A node's
box and LOD sphere are the union of its children's and of every representation the node carries
itself"), and the shipped data shows the node's own contribution, not just the children's:

| asset | internal nodes with children | box strictly wider than the union of its children's boxes | worst slack | LOD sphere strictly larger than the children require |
| --- | --- | --- | --- | --- |
| A | 1,186 | 20 | 0.86225 (node 834) | 270 |
| B | 792 | 20 | 0.94512 (node 557) | 184 |
| C | 622 | 21 | 0.42446 (node 258) | 101 |
| D | 150 | 1 | 0.13504 (node 129) | 32 |

Every node in those examples carries exactly one voxel level, which is the "own representation"
the wider box belongs to. What a reader may rely on, and what it may not:

* **May**: a child's box is inside its parent's box and a child's LOD sphere inside its parent's
  LOD sphere. Measured on all four assets over every parent-child link: zero violations.
* **May**: `bounds_min`/`bounds_max`/`lod_sphere` are already in assembly space
  (`AssemblyTreeResources.h:46`), so culling needs no instance matrix. Section 6 is the space
  rule this follows from.
* **May not**: derive a node's box from its children, by a union or by any other route. The
  20 / 20 / 21 / 1 nodes above are the counterexample, and a frustum test built from children
  alone culls their own levels away.
* **May not**: assume a leaf's box equals the transformed point box of its mesh row. It does not,
  on any of these files: comparing each leaf's box against its instance-transformed mesh row
  point by point gives 0 equalities out of 1181 / 787 / 618 / 146 leaves, with the node box wider
  than the mesh box by up to 0.73 / 0.78 / 0.27 / 0.26 world units -- the leaf's own voxel levels
  are in the union too. Containment does hold: no leaf's mesh box escapes its node box by more
  than a float epsilon. A test may assert containment, never equality.
* **May not**: read a sphere out of the header as the tree's sphere. Section 2.2 measures the
  header sphere as smaller than the root's own LOD sphere on every asset.

`docs/CONTRACT.md` 10.89 freezes the viewer-side consequence: the culling and bounds readouts
consume the stored records, and a projection that wants a tighter box says it computed an
approximation rather than calling it the node's bounds.

<!-- naming:keep-begin Appendix B is the retirement inventory: every line names a retired spelling on purpose -->
## Appendix B. Alignment with docs/NAMING.md

`docs/NAMING.md` owns the vocabulary and this document follows it: the word for one
stored geometry row is *representation*, never *cluster*, and every `cluster`
spelling still readable here is one this appendix names on purpose. The rename has
landed in the product, so `representation_space`, `representation_summary`,
`representation_dict` and its `representation_index` key (A57/A59/A16), the
`node_voxel_representations` family (A49..A61) and the summary keys (B05..B20) are
what the viewer-facing code prints; sections 1 to 8 above use those names and add no
new spelling to rename. The builder's own words stay the builder's --
`PackedRepresentation`, `PackedInstance`, and "part" for the source mesh behind an
instance (W4/W5) -- which is why section 4 is written against the records and
section 6 against the viewer objects.

What the format 5 pass changes here is a set of *values* inside that contract, not
its vocabulary. Each item is a correction `docs/NAMING.md` still owes to the current
format; the row id says where to look and the decision stays there.

1. **A04** -- the `CLUSTER_FLAG_VOXEL` row and its successor spelling
   `REPRESENTATION_FLAG_VOXEL`. Format 5 has no kind flag at all: `type` is a plain
   `uint32` holding the literal `0` for a mesh and `1` for a voxel
   (`AssemblyTreeResources.h:84`), and the writer passes those literals rather than
   a flag word (`Encode/AssemblyTreeEncode.cpp:684`, `:716`). The row is obsolete,
   not renamed; no constant of either spelling exists to rename to. Section 4 lists
   the two values and section 3 has no flag row.
2. **A06** -- the sentence "Byte offset 60 in the 76 byte node record is unchanged".
   The record is still 76 bytes (`AssemblyTreeResources.h:65`); the field is not at
   60 any more. `meshRepresentationIndex` sits at 64 in format 5 because
   `instanceIndex` moved ahead of it (`:60`, `:61`), which is also the offset pair in
   `container.py:NODE_DTYPE`. The name ruling stands, the offset sentence does not.
3. **A120** -- the fixture-side row that bundles `CLUSTER_DTYPE`,
   `CLUSTER_FLAG_VOXEL` and the `cluster_space` list. The first two follow A03 and
   A04, so the flag half disappears with item 1 above; the space *values* stay the
   derived ones this document describes in section 6, which the row already captures
   as `"part"` becoming `"local"`.
4. **A123** -- the sentence "`ELEMENT_SIZES` values are already v4
   (`(1, 52, 76, ...)` at :99)". The locator has drifted (the fixture's table is
   `tests/fixtures/synth_atree.py:228` on this branch, owned by dev8) and the values
   are twelve sizes for a layout that no longer exists. Format 5 has eleven arrays
   and the tuple is `(1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1)`, which is
   `kElementSizes` verbatim (`AssemblyTreeResources.cpp:58-70`) and what section 3
   prints. `mesh_attributes` and `voxel_attributes` are off that list because the
   payload has one attribute stream.
5. **W2 and D17** -- the two record tables that still head a 64 byte
   `PackedCluster`. The v5 record is `PackedRepresentation` at 56 bytes
   (`AssemblyTreeResources.h:82-105`), its mesh half and voxel half are chosen by the
   `type` literal instead of by a flag, and its two attribute fields point into one
   stream. The heading, the byte count in it and the field rows move together; the
   form section 3 and section 4 use is "PackedRepresentation (56 bytes) -- one row
   per representation".
6. **The `instance` row of 1.2, the opening sentence of 1.3, and B15** -- prose that
   attributes the current record layout to version 4 ("v4 still stores
   `PackedInstance` (52 bytes ...)", "v4 removes `PackedInstance::part_index`",
   "`builder_version` | DELETE (v4 header, dev3)"). The instance record is 52 bytes in
   format 5 as well, it has no `part_index`, and the header has no builder-version
   field (`AssemblyTreeResources.h:82`, section 2), so the sentences are true about
   the format but point at the wrong version.
7. **The tooling rows that name the v4 forensic probes** -- the note in 5's Scope that
   keeps `tools/_v4survey.py` and `tools/_order_scan.py` in a count, the two grep
   recipes in 5 that carry `--exclude='_v4survey.py'`, and the bullets in 7 that call
   those probes out-of-scope evidence and ask whether a shipped-asset scan recurses
   into an archived asset tree. This branch deletes the probes as history (the README
   tool list is where they are documented today), and no document points at an
   archived asset directory any more, so both halves of those rows go with the files.

<!-- naming:keep-end -->

## Appendix C. Open questions for the lead

1. **Coverage byte.** `AssemblyTreeResources.h:215-218` puts coverage in `color.b`
   when `voxel_opacity` is on, `AssemblyTreeDefinitions.h:27-29` puts it in the alpha
   channel, and no code in the builder writes coverage into a color at all (section
   5.0). Should the viewer (a) ignore `b` everywhere, (b) read `b` as coverage only
   when `voxel_opacity` is 1, or (c) refuse such a file as "unrepresentable until
   upstream writes it"? The four shipped assets all have `voxel_opacity` 0 and the
   alpha byte is 255 in every mesh row and a graded coverage in voxel rows (section
   5.2), so any of the three is safe today; they differ the moment an opacity bake
   exists.
2. **Undefined header bits.** Decided by `docs/CONTRACT.md` 10.88, in both directions:
   a `flags` bit outside the known set stays refused -- `ContainerHeader.validate` and
   `cli/_fallback.py:_parse_header` both do it today, and `flags` is 1 in all four
   assets, so nothing else is exercised -- and a `voxel_materials_mask` bit at or above
   `num_materials` is **not** refused, because the header field is documented as a
   union over the material ranges that exist (`AssemblyTreeResources.h:196-197`) and the
   only writer is an unconditional `|=` over those ranges
   (`Encode/AssemblyTreeEncode.cpp:743-744`). The shipped assets have mask `0x3` with
   `num_materials` 2 in all four files, so both halves of 10.88 need a fixture, not an
   asset; the fixtures are dev8's and the format 5 attribute arrays are now the eleven
   of section 3, so the fixture table has to shrink by two rows and one size
   (`tests/fixtures/synth_atree.py:ELEMENT_SIZES`).
3. **Trailing file bytes.** Decided by 10.88 and landed: refused on both sides with a
   message naming all three numbers (`container.py:decompress_payload`,
   `cli/_fallback.py:_parse_payload`), and with the honest limit written down -- a
   compressed tail is not observable through `lz4.frame`, which silently drops trailing
   junk, so the guarantee is over every uncompressed file and every compressed file
   whose decoded length overshoots the promise. Section 7 says that and section 7 is
   what the format 5 rewrite keeps: the builder's own version of the check is the cursor
   equality at `AssemblyTreeResources.cpp:396`.
4. **Strictness of the LOD order.** Decided by 10.82: a decreasing step inside a node's
   span is refused, a tie is not. On the format 5 assets the tolerance is unobservable:
   leaf spans are strictly increasing across 10,716 consecutive pairs (4,925 / 3,122 /
   2,186 / 483 for A / B / C / D), with 0 ties and 0 decreases, and every internal
   node's span holds exactly one proxy entry, which no comparison touches. So the refusal
   that 10.82 froze -- `container.py:validate_tree` and
   `cli/_fallback.py:_check_voxel_spans`, both naming the node, the byte offset and the
   two values -- is now reachable only from a fixture, and the tie half of it needs a
   deliberately flat ladder in that fixture. 10.79's sort stays gone from
   `core/model.py` and from the degraded mirror: `cli/_fallback.py:representations` walks
   the stored span, states that order and reports disorder instead of fixing it.
5. **`decode_info_index` identity.** Measured again on the format 5 assets: the field
   equals the representation's own row index in all 1,231 / 837 / 639 / 167 rows, the
   decode-info array has exactly one entry per representation, and the writer fills it
   unconditionally. Should the reader rely on it (and then reject anything else) or keep
   following the field? The recommendation in section 4 is to follow the field and not to
   reject, because nothing in the header or the array table promises the coincidence.
6. **Where the reader-side citations live.** This document cites builder files by path
   and line. Lines move; the sizes are pinned by `static_assert` and the offsets by field
   order, and those sources are not in this tree, so they stay. The reader side anchors on
   the symbol that owns the fact -- `validate_tree` stage 4, not a bare range -- so a merge
   that moves a function moves a locator and not a claim; that matters more in this round,
   because `container.py`, `resource.py`, `model.py` and `cli/_fallback.py` are being
   rewritten around format 5 while this document is rewritten around the builder.
   `docs/CONTRACT.md` 10.91 freezes the form, 10.90 the visible strings.
7. **One refusal wording, to be re-landed.** The version gate has to answer with the
   number it refuses: "uses format version 4, expected 5" for the archived-round files and
   "uses container version 1, expected 2" for a container mismatch, in both readers
   (`ContainerHeader.validate` is the core site, `cli/_fallback.py:_parse_header` restates
   it). The format 4 strings are what the previous round froze, so the two sentences, the
   fixture that quotes them and the suite that compares them move together in this round;
   the tests name the symbols rather than the numbers, and 10.90 is the ruling that keeps
   the visible text in one place. The size and ladder sentences are the halves that have a
   test; the version sentence historically had none, so the agreement rests on inspection
   until a case pins it.
8. **The normal-agreement statistics in section 5 are not re-run.** Section 5.1 to 5.2
   now carry only what the format 5 bytes show directly: the alpha distribution, the
   share of rows whose octahedral pair decodes to an axis, and the absence of the
   `byte == 128` case. The older measurements -- voxel normal versus the mesh normal of the
   same surface point, and the coverage deciles by level -- were taken against the retired
   asset generation and need a nearest-neighbour pass over the new rows, which the
   interpreter used for the gate runs cannot do (no `scipy` there). Either add that
   dependency to the measurement recipe or drop the comparison from the contract of
   section 5; the documented rules do not depend on it, only the emphasis does.
9. **Version archaeology is gone by decision.** The section that tracked "what is still
   true of the previous format" and the one-table v3-to-v4 comparison are deleted rather
   than updated: format 4 and format 3 have no readers in this repository, the gate refuses
   them outright, and the archived asset directories those sections measured are not
   referenced any more. Anything that used to live there is now either a normative sentence
   in sections 1 to 8 or an item in this appendix; the retired forensic probes under
   `tools/` are listed as history in `README.md` and in `docs/CONTRACT.md`'s tooling
   rulings rather than kept runnable, and rebuilding the synthetic fixtures onto format 5 is
   dev8's task, not this document's.
