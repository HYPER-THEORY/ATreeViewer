# The `.atree` (Assembly Tree) file format

This document describes the bytes that `atreeviewer.core` reads. It is written
from, and kept in sync with, the builder sources:

    ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.h
    ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.cpp
    ARP/Source/AssemblyTree/Builder/AssemblyTreeDefinitions.h
    ARP/Source/AssemblyTree/Builder/Encode/AssemblyTreeEncode.cpp

Everything is little endian with no implicit padding. The builder pins each
structure size with `static_assert`, and `container.py` pins the same sizes with
module level asserts, so a silent layout change fails loudly at import time.

## 1. File layout

    offset 0        header                240 bytes, never compressed
    offset 240      payload               payload_size bytes, lz4 frame or raw

The payload is the twelve arrays of section 3 concatenated in table order. There
is no index, no trailer and no second copy of anything: the header's element
counts are the only description of where each array starts.

`flags & 1` selects compression. When set, the payload bytes form one standard
LZ4 frame (magic `04 22 4D 18`), decoded whole because the stream cannot seek.
When clear, the payload follows verbatim.

## 2. Header (240 bytes)

| Offset | Size | Type | Field | Meaning |
| --- | --- | --- | --- | --- |
| 0 | 4 | char[4] | `magic` | `ATRE` |
| 4 | 4 | u32 | `container_version` | layout of header plus arrays, currently 2 |
| 8 | 4 | u32 | `format_version` | layout of the decoded content, currently 3 |
| 12 | 4 | u32 | `flags` | bit 0: payload is an LZ4 frame |
| 16 | 8 | u64 | `payload_size` | uncompressed byte size of all twelve arrays |
| 24 | 8 | u64 | `voxel_materials_mask` | bit i set when material i owns voxels |
| 32 | 64 | char[64] | `builder_version` | NUL terminated build identifier |
| 96 | 4 | u32 | `num_rays` | builder setting |
| 100 | 4 | f32 | `ray_backup` | builder setting |
| 104 | 4 | u32 | `separable` | builder setting, boolean |
| 108 | 4 | u32 | `voxel_ndf` | builder setting, boolean |
| 112 | 4 | u32 | `opacity` | builder setting, boolean |
| 116 | 4 | u32 | `max_cluster_bricks` | builder budget, not a format limit |
| 120 | 4 | i32 | `normal_precision` | builder setting |
| 124 | 4 | u32 | `normal_bits` | octahedral bits per axis, 8 for shipped assets |
| 128 | 4 | u32 | `uv_bits` | UV quantization bits, 16 |
| 132 | 4 | u32 | `num_tex_coords` | UV sets per vertex, 0..4 |
| 136 | 4 | u32 | `has_tangents` | tangent field present in both streams |
| 140 | 4 | u32 | `has_vertex_colors` | color field present in the mesh stream |
| 144 | 12 | f32[3] | `mesh_bounds_min` | assembly space AABB |
| 156 | 12 | f32[3] | `mesh_bounds_max` | assembly space AABB |
| 168 | 16 | f32[4] | `mesh_sphere` | LOD sphere: center xyz, radius w |
| 184 | 4 | u32 | `num_materials` | number of NUL terminated names in the blob |
| 188 | 48 | u32[12] | `counts` | element count of each array, table order |
| 236 | 4 | pad | -- | always zero, reserved |

`payload_size` must equal `sum(counts[i] * element_size[i])`; the reader
verifies it before touching the payload.

## 3. Array table

The element sizes are fixed by the format, the counts come from the header.

| # | Name | Element size | Element |
| --- | --- | --- | --- |
| 0 | `material_names` | 1 | NUL terminated names, blob padded to 4 bytes |
| 1 | `instances` | 56 | `PackedInstance` |
| 2 | `nodes` | 76 | `PackedNode` |
| 3 | `voxel_cluster_indices` | 4 | u32 cluster index |
| 4 | `clusters` | 64 | `PackedCluster` |
| 5 | `material_ranges` | 12 | `PackedMaterialRange` |
| 6 | `decode_infos` | 64 | `PackedDecodeInfo` |
| 7 | `mesh_positions` | 12 | f32 x, y, z |
| 8 | `mesh_indices` | 4 | u32 vertex index, local to the cluster |
| 9 | `mesh_attributes` | 1 | bytes, see section 5 |
| 10 | `bricks` | 20 | `PackedBrick` |
| 11 | `voxel_attributes` | 1 | bytes, see section 5 |

## 4. Structures

### PackedInstance (56 bytes)

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | u32 | `part_index` | part this placement refers to |
| 4 | f32[3][4] | `transform` | rows 0..2 of the part-to-assembly matrix |
| 52 | f32 | `max_scale` | largest axis scale of the transform |

The matrix acts on **column vectors**, so the translation lives in column 3:
`p' = M @ p`, with the implicit last row `0 0 0 1`. `model.instance_matrix`
lifts the three rows to a 4x4 and `model.matrix_for_row_vectors` produces the
transposed form a row-vector shader wants.

`max_scale` matters for LOD selection: a part space cluster's assembly space
error is `cluster.lod_error * instance.max_scale`.

### PackedNode (76 bytes)

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | f32[3] | `bounds_min` | subtree box, assembly space |
| 12 | f32[3] | `bounds_max` | subtree box, assembly space |
| 24 | f32[4] | `lod_sphere` | LOD sphere center xyz, radius w |
| 40 | f32 | `lod_error` | error of the node's coarsest voxel level |
| 44 | f32 | `parent_lod_error` | parent's finest error, `1e10` at the root |
| 48 | u32 | `mip_level` | 0 at a leaf, `1 + max(children)` above |
| 52 | u32 | `child0` | `0xFFFFFFFF` for a leaf |
| 56 | u32 | `child1` | `0xFFFFFFFF` for a leaf or a single-child node |
| 60 | u32 | `instance_index` | leaf only, else `0xFFFFFFFF` |
| 64 | u32 | `mesh_cluster_index` | leaf only, else `0xFFFFFFFF` |
| 68 | u32 | `voxel_index_offset` | first entry in `voxel_cluster_indices` |
| 72 | u32 | `voxel_index_count` | how many, ordered coarse to fine |

Node 0 is the root and the array is in DFS preorder, so a subtree occupies the
contiguous range `[node, node + size)` and every child index is larger than its
parent's index.

### PackedCluster (64 bytes)

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | u32 | `flags` | 0 = mesh, 1 = voxel; the other payload is zero |
| 4 | f32 | `lod_error` | voxel size for a voxel cluster, 0 for a mesh cluster; the container stores no second pitch, so a reader that names the field `voxel_size` is copying this number, not measuring another one |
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

Mesh clusters tile `mesh_positions`: the clusters of one part are disjoint
ranges and their union is the whole array, so the sum of `num_verts` over mesh
clusters equals `counts[mesh_positions]`. One element is one vertex, a 12 byte
`f32x3`, so no division by three belongs here; `position_offset` is a vertex
index, not a byte offset.

### PackedMaterialRange (12 bytes)

`first_element` (u32) is relative to the cluster's first triangle, or first
brick for a voxel cluster; `num_elements` (u32); `material_index` (u32) indexes
the material table. The ranges of a cluster are contiguous and cover every
element exactly once.

### PackedDecodeInfo (64 bytes)

`uv_scale` f32[4][2] then `uv_bias` f32[4][2], one pair of components per UV
set. Sets at or beyond `num_tex_coords` are zero. Dequantization is
`uv = bias + q * scale` with `q` the stored 16-bit value.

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

| Offset | Type | Field |
| --- | --- | --- |
| 0 | u32[2] | `voxel_mask` |
| 8 | u32[2] | `position_and_max` |
| 16 | u32 | `vertex_offset` |

A brick is a 4x4x4 block of the cluster's voxel grid. The occupancy bit of voxel
`(x, y, z)` inside the brick is `x | y << 2 | z << 4`, and the mask is stored
bit reversed so the builder can count leading zeros:

    mask64 = (reverse_bits_32(voxel_mask[0]) << 32) | reverse_bits_32(voxel_mask[1])

`position_and_max[0]` packs, least significant bit first: `block_max.x - 1` in
bits 0..1, `block_max.y - 1` in bits 2..3, `block_max.z - 1` in bits 4..5, then
the 19 bit signed origin `x` in bits 6..24 and the low 7 bits of `y` in bits
25..31. `position_and_max[1]` holds bits 7..18 of `y` in bits 0..11 and `z` in
bits 12..30. Each component is sign extended from 19 bits, so it spans
`-262144..262143`.

`vertex_offset` is the **global** index of the brick's first voxel in
`voxel_attributes`, that is `cluster.voxel_attribute_offset / voxel_attribute_stride`
for the cluster's first brick. Bricks inside a cluster are ordered by strictly
increasing `vertex_offset`, and a brick's voxels occupy
`[vertex_offset, vertex_offset + popcount(mask))` in ascending mask bit order.
Consequently the per cluster voxel count equals the sum of the mask popcounts.

The center of a voxel, in the space the cluster lives in, is

    (brick_origin + brick_offset + (0.5, 0.5, 0.5)) * lod_error

`decode.brick_fields` and `decode.unpack_brick` do all of this in one vectorized
pass.

## 5. Attribute streams

Both streams are fixed stride records. `normal_bits` has to be 8 -- section 7 says what a
reader does when it is not -- so each octahedral pair is two bytes followed by two padding
bytes.

Mesh record, `attribute_stride` bytes:

    normal   u8[2]  octahedral x, y
    tangent  u8[3]  only when has_tangents: octahedral x, y of tangentX, then
                    0xFF when tangent.w >= 0 else 0x00 (byte 3 is padding)
    color    u8[4]  only when has_vertex_colors: RGBA8
    uv0..n   u16[2] num_tex_coords pairs

Voxel record, `voxel_attribute_stride` bytes: identical, except the color field
is always present (the builder writes white when the source lacked colors).

    mesh_stride  = 4 + 4*has_tangents + 4*has_vertex_colors + 4*num_tex_coords
    voxel_stride = 4 + 4*has_tangents + 4                  + 4*num_tex_coords

Octahedral decoding mirrors `octahedronDecode`:

    fx = x * (2 / (2^bits - 1)) - 1
    fy = y * (2 / (2^bits - 1)) - 1
    fz = 1 - |fx| - |fy|
    t  = clamp(-fz, 0, 1)
    fx += (fx >= 0 ? -t : t)
    fy += (fy >= 0 ? -t : t)
    n  = normalize(fx, fy, fz)

`(0, 0)` decodes to -Z and the grid center decodes to +Z, which is what the
builder's encoder produces for an axis aligned normal.

Colors normalize by 255. The alpha channel of a voxel color carries the NDF
anisotropy or the coverage, not opacity, so the viewer's own opacity comes from
the material editor instead.

### 5.1 A voxel normal is an axis, not a direction

`voxel_ndf` is 1 in every shipped asset, and when it is the builder overwrites
each voxel's interpolated mesh normal with the principal axis of that voxel's
normal distribution function: the area weighted second moment tensor of the
normals inside the cell, reduced to its most isotropic eigen pair, and the
leftover axis is what gets stored. See `Builder/Representation.cpp` 563-573
(`voxelsToVertices`) and `Builder/SGGX.cpp` 141-173 (`fitIsotropic`). An axis has
no agreed sign, and that changes what a reader may conclude from the bytes.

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
`0.5 * alpha.x / alpha.y` where it does not.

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
is not a number and so never beats the running maximum, and the axis handed back
is whichever eigenvector the solver returned for the degenerate eigenvalue.
Nothing else in the record recovers a direction within that plane, and this
viewer does not go looking for one outside it: `ndf_visible_normal()` in
`render/shaders/common.wgsl` answers with the mean of the half of the ellipsoid
the eye sees, which is a function of the axis and the byte alone. What that mean
leaves unexplained is the distribution's own spread inside one cell, and the
residual a voxel view of the normal channels keeps against a mesh view is a
measurement of it, not of the rule. See `docs/CONTRACT.md` 10.57 to 10.59 for the
taper and the transfer this replaced, and 10.66 for the reading that stands.

### 5.2 The same byte means two different things in two streams

A mesh color is RGBA8 and its alpha is opacity, so `alpha_clip` fades a part out. A voxel color reuses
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
of the node record gives the mesh cluster the voxels of that node were sampled from, so a reader that has
both can ask the triangles which way the surface faces. Folded into the hemisphere of the nearest
triangle, so the two faces of a leaf cannot cancel, that answer reaches 0.88 to 0.92 of the voxels of the
shipped leaf and sits 10.8 degrees from the surface they lie in, against 22 for a plane fitted through the
voxel neighbourhood at 0.24 coverage, 52 for a box face and 90 for the stored axis.

That second source is reachable, and a reader may use it. This viewer no longer does. A direction read
off the mesh and written into the voxel draw makes the voxel channel's agreement with the mesh a
restatement of the mesh's own answer, and it stops being a voxel view of the tree on any frame that did
not load that cluster -- a distant leaf, a mesh the asset does not ship, a session under a memory budget.
The facts above stand as a description of what the record leaves on the table, and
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

## 6. Spaces: part versus assembly

This is the rule the renderer must never get wrong:

* A **mesh cluster** is a whole part in part space. Draw it with the leaf's
  instance transform.
* A **voxel cluster referenced by a leaf node** is one of the part's own LOD
  levels, so it is part space as well and takes the same instance transform.
* A **voxel cluster referenced by an internal node** is a BVH proxy that the
  builder already merged in assembly space. Its transform is the identity;
  applying the instance matrix to it would double transform it.

`AtreeResource.cluster_space(cluster)` returns `"part"` or `"assembly"` and
`AtreeResource.transformed_positions(node, cluster)` applies the rule for the
caller. Node bounds, LOD spheres and `mesh_bounds_*` in the header are all
assembly space.

A mesh cluster is shared by every instance of its part, so several leaf nodes
reference one cluster. `instance_of_cluster` and `part_of_mesh_cluster` report
the lowest numbered owning leaf, purely so the answer is stable across loads.

## 7. Versions and rejection rules

`container_version` describes the header and the array table, `format_version`
describes the decoded content. They change independently. The reader accepts
exactly container version 2 and format version 3 and raises
`AtreeFormatError` naming the numbers otherwise, because anything else would
produce plausible looking garbage.

Other conditions that are rejected rather than guessed:

* fewer than 240 bytes on disk,
* a magic other than `ATRE`,
* `num_tex_coords` outside 0..4,
* `num_materials` larger than the material name blob,
* a payload shorter than `payload_size`,
* an LZ4 stream that fails to decode,
* a brick mask whose popcount disagrees with `num_voxels`,
* a cluster whose first brick `vertex_offset` disagrees with
  `voxel_attribute_offset`,
* non monotonic or out of range brick vertex offsets,
* material ranges that do not tile the cluster's elements,
* `normal_bits` other than the 8 the attribute record stores, because a wider
  octahedral code would be read out of a two byte lane and come back as a
  plausible looking direction,
* a voxel cluster whose `lod_error` is not a positive number, because that field
  is the voxel edge: it scales the box extent, the cluster bounds and the LOD
  rank, so a zero or a negative value is not a fine level but no size at all,
* a node whose voxel range runs outside the voxel cluster index array, and an
  empty index array that some node still claims a range from. Both are reported
  rather than clipped, since a clipped range would print the node's
  representation list as though the asset held only the levels that survived.
* a cluster that no node references, since then no transform rule applies.

The size disagreements name the unit, because both sides of the comparison are a
byte count and a bare integer reads like an element count:

    payload_size %d bytes does not match the array table, which needs %d bytes
    payload holds %d bytes, header promises %d bytes
    array %s needs %d bytes at offset %d, the payload holds %d bytes

The first is prefixed with the file name by `read_container`, which is the form
the CLI shows to the user.

Every message is forced onto a single line of printable ASCII by
`errors.single_line_ascii`, because the CLI writes errors into a one line JSON
envelope.

The list above is enforced twice, by design. `cli/_fallback.py` is the header and
payload reader a `--fallback-reader` session uses when the core import is unavailable,
and it restates these conditions with the same numbers spelled out -- `normal_bits` 8,
`uv_bits` 16, `num_tex_coords` 0..4, a positive `lod_error`, a strictly increasing
`vertex_offset` with no brick of zero voxels -- rather than accepting a field and
masking it down. A mirror that rejected less than the reader it mirrors would answer a
query about a file the product calls corrupt, so the two are checked against each other
by `tests/test_core_format.py` on the same fixture.

## 8. What the reader guarantees

The rules in this section are not stored in the file; the reader derives them,
and the UI and CLI are expected to consume them instead of re-deriving them.

### 8.1 Representation order

`AtreeResource.representations(node)` returns `RepresentationId` records in the
order the container stores them, and that order is meaningful:

* voxel levels come first, strictly coarse to fine, that is in descending
  `lod_error`, so the finest level is last. The stable sort in the reader keeps
  the stored sequence, and the shipped assets and every synthetic tree built by
  `tests/fixtures/synth_atree.py` agree with it.
* a leaf that owns a mesh gets that mesh appended after all of its voxel levels.
  A mesh is exact, so it is the finest representation there is.
* `lod_error` is the cluster's own value for a voxel and `0.0` for a mesh.

`AtreeResource.default_representation(node)` is the single answer to "what does
this node show first": the coarsest voxel level for an internal node, the mesh
for a leaf that owns one, otherwise the finest voxel level, and `None` only when
the node has no geometry at all. The labels a UI shows for the pick list are the
`label` field of those records, `"node %d voxel LOD %d (%.4f)"` with the rank in
the coarse to fine order, or the mesh label with its triangle count.

### 8.2 JSON safe summaries

`AtreeResource.node_summary(node)` and `AtreeResource.cluster_summary(rep)`
return plain, JSON safe, pure ASCII dictionaries whose key names are stable
contract. `cluster_summary` accepts a `RepresentationId` or a bare cluster index.
`representation_dict(rep)` is the shared serialisation of one representation and
is what `node_summary["default_representation"]` holds, so the two never drift.

`node_summary` keys: `node`, `leaf`, `child0`, `child1`, `instance`, `part`,
`mesh_cluster`, `voxel_clusters`, `voxel_levels`, `mip_level`, `lod_error`,
`parent_lod_error`, `bounds`, `lod_sphere`, `representations`,
`representation_labels`, `default_representation`, `space`. `representations` is
a count; the pickable labels are the separate list. Absent indices are `None`,
never a sentinel number.

`cluster_summary` keys: `cluster`, `node`, `label`, `kind`, `space`, `lod_error`,
`vertices`, `triangles`, `indices`, `voxels`, `bricks`, `attribute_stride`,
`owner_node`, `owner_instance`, `materials`, `material_names`, `has_tangents`,
`has_vertex_colors`, `has_colors`, `num_tex_coords`, `uv_scale`, `uv_bias`.
`has_tangents`, `has_vertex_colors` and `num_tex_coords` are the header answers
that the decoded `Geometry` obeys; `has_colors` is the per kind answer, since a
voxel cluster always carries a color slot.

### 8.3 Brick arrays on a decoded voxel cluster

`Geometry` carries `brick_counts` (`int32`, one entry per brick of the cluster,
summing to `vertex_count`) and `voxel_brick_index` (`int64`, one entry per voxel,
giving the index of the brick that owns it). Both are empty for a mesh cluster.
They are the inverse of each other, so

    np.repeat(np.arange(len(brick_counts)), brick_counts) == voxel_brick_index

holds for every voxel cluster, and an occupancy mask that decodes to all 64 bits
set is the only way a brick reaches `brick_counts == 64`.

Two more columns come out of the same pass, and they describe the range a brick
occupies rather than the 4x4x4 block it is packed into. `brick_origin` (`int32`,
`(N, 3)`) is the 19 bit signed origin of `position_and_max`, in grid cells, and
`brick_extent` (`int32`, `(N, 3)`) is `block_max`, so the range is

    brick_origin <= offset < brick_origin + brick_extent

per axis. `block_max` is stored as two bits plus one, so each component is
`1..4`; a decoded zero is refused by `render/voxel._brick_rows` rather than
widened to a guess, and a cluster that carries voxels but no brick rows is refused
the same way instead of being drawn with an invented `4x4x4`.

For the grid offset of a voxel owned by brick `b`, recoverable without a float
tolerance as `np.rint(position / lod_error - 0.5) - brick_origin[b]`, the shipped
assets obey the tighter identity

    brick_extent[b] == max(offset) + 1   (per axis)

on every brick: the builder writes the range the mask implies, so a brick starts at
its lowest occupied cell and stops one past its highest. Ruling 10.67 counted this
on 334,694 bricks of two assets and found no exception, but it is a measurement and
not a reader guarantee -- a file whose `block_max` overshoots its mask still decodes,
and the renderer draws the stored range as stored.

Emptiness *inside* a range is normal. The mean brick box of asset D holds 28 cells
for 5.7 occupied ones and no brick of either asset is fully packed, so the brick
picture paints solid where the voxel picture paints a sparse few. Two bricks'
ranges can also interlock, because origins need not sit on a lattice the extents
respect (8% of D's origins are multiples of 4); the boxes then overlap in cells
neither brick occupies.

### 8.4 Double sided materials

A material name is the only double sided hint the file carries, so
`MaterialTable` interprets it once, at build time: the name substring `twosided`
(case insensitive) means double sided. `MaterialParams.double_sided` is tri-state
on the way in, `None` meaning "nothing was said", and every parameter set that
leaves a `MaterialTable` holds a real bool. An explicit bool, from the material
editor or a preset, is never overwritten. Readers take
`MaterialTable.double_sided(index)` and do not look at the name.
