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
| 4 | f32 | `lod_error` | voxel size for a voxel cluster, 0 for a mesh cluster |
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
clusters equals `counts[mesh_positions] / 3`.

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

Both streams are fixed stride records. `normal_bits` is 8 for the shipped
assets, so each octahedral pair is two bytes followed by two padding bytes.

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
the material editor instead. That sentence is about the product, not about the
reader's taste: a shader that multiplies the byte into alpha is reading it as
opacity, and it discards the solid voxels whose distribution happens to be tight.
See `docs/CONTRACT.md` 10.56 to 10.58, and sections 5.1 and 5.2 below, for what
the byte does state.

### 5.1 A voxel normal is an axis, not a direction

`voxel_ndf` is 1 in every shipped asset, and when it is the builder overwrites
each voxel's interpolated mesh normal with the principal axis of that voxel's
normal distribution function: the area weighted second moment tensor of the
normals inside the cell, reduced to its most isotropic eigen pair, and the
leftover axis is what gets stored. See `Builder/Representation.cpp`
(`voxelsToVertices`) and `Builder/SGGX.cpp` (`fitIsotropic`). An axis has no
agreed sign, and that changes what a reader may conclude from the bytes.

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

The **axis can be degenerate**, and the same byte that records the spread says
so. `Builder/Cluster.cpp` 2153-2164 writes it from the two spreads
`SGGX::FitIsotropic` returns:

    a = 0.5 * X / Y        when X <= Y
    a = 1 - 0.5 * Y / X    when X > Y

which side of `0.5` the byte falls on selects the branch, and the branch states
what the stored axis *is*. At or below `0.5` it is the dominant direction of the
distribution, so it is the surface normal. Above `0.5` it is one of the
directions that are not: an axis lying in the surface plane.

Measured on asset A against the mesh normals the voxels were built from, node
1979's finest cluster sorts on that line almost without error. `a <= 0.5` is 0.678
of its voxels and averages 0.975 absolute dot with the surface, 0.010 of them
under 0.5; `a > 0.5` is 0.322 and averages 0.094, 0.957 of them under 0.5. Across
all 1230 voxel clusters of the asset, `a > 0.5` is 0.414 of all voxels. 0.094 is
far under the 0.5 a random direction would average, so those axes lie
systematically *in* the surface plane rather than at random. The byte is not a
magnitude and was never a confidence: it is a branch, and the branch says
something a reader can draw.

### 5.2 What a spread byte draws

The byte is the aspect ratio of the ellipsoid and both builder branches invert
to the same number, because `SGGX::FitIsotropic` returns the mean of the most
isotropic pair as `X` and the spread along the kept axis as `Y`:

    t = Y / X = (a <= 0.5 ? 0.5 / a : 2 * (1 - a))

so a cell holds a second moment `Sigma = X^2 (I + (t*t - 1) A A^T)`, up to the
area scale the byte drops. `t > 1` clusters the normals on the stored axis,
`t = 1` is a sphere, and `t < 1` spreads them through it.

That is the whole record, and it is enough to answer what the reader is really
asking, which is which way the visible part of that set points. The mean of the
half of an ellipsoid facing the eye is proportional to `Sigma . to_eye`, so

    n = normalize(to_eye + (t*t - 1) * dot(axis, to_eye) * axis)

in `shade_fragment()`'s helper `ndf_visible_normal()`, with `to_eye` the
direction from the voxel to the camera. A mean is the most a set of directions
compresses to without inventing one, and this closed form is exact in each case
the byte names on its own: the axis for a needle, whose visible half averages
onto it; the eye direction for a sphere, which is the mean of a visible
hemisphere; the perpendicular through the axis facing the eye for a disk. It is
quadratic in the axis, so it carries no sign of the eigenvector, as 5.1 requires.

The formula is derived and checked, not fitted. Compared with UE's own sampler of
the same distribution, `SGGX.ush` `SGGX_DvisSample` (32-43), which stretches a
cosine sample into the ellipsoid and weights it by visibility, at 200k samples
per cell it sits 0.0 to 2.5 degrees off the sampled mean for every byte at or
above 0.5 and every viewing angle, and 12.9 degrees at its worst, a sharp lobe
seen across its own axis. `docs/CONTRACT.md` 10.57 mixed the axis toward the
eye facing perpendicular by `saturate((a - 0.5) * 2)`; that weight is in neither
the builder nor the distribution, it stood 81 degrees off the sampled mean at
`t = 1`, and 10.58 replaced it.

What this does *not* recover is the normal of the cell. A brick that spans a twig
has one stored ellipsoid for its whole box, so the circumference of the twig is
absent from the record rather than present and unrendered: measured on the woody
node 1981 of asset A, the mesh frame turns 163 degrees around a twig while the
voxel frame turns 55, and the only per pixel quantity the voxel draw has is the
eye direction, which changes by 0.3 degrees across a brick of the finest level
and 2.1 degrees across a whole twig. The drawn field is therefore the mean
direction the data supports and not the arc a mesh shows. Against the mesh
normals the same voxels were built from the channel averages 14.6 degrees at the
median with 0.564 of its pixels within 20 degrees, where the axis painted as a
normal averages 71.9 to 89.7.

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

The rule was audited for the normals as well as the positions, because a normal
left in another basis is the failure a reader cannot see. It holds: the builder
moves a voxel's position by the instance transform (`Builder/Representation.cpp`
212) and its normal by that same instance's normal matrix (302 and 376) before
either is fitted (567-569), so both leave one representation in one space; and
`voxelsToBricks` (607) only masks coordinate bits (`voxel.x & ~3`), so nothing is
mirrored or permuted on the way. That last point is where UE needs a companion
step and this format does not: UE folds a voxel position into an octant and turns
the decoded normal accordingly, and it rotates the decoded normal by the instance
matrix at draw time (`NaniteEncodeGeometryData.cpp` 128-166 for the octahedral
pair, `NaniteVertexFactory.ush` 723 and 767 for `LocalToWorldNoScale`). Here every
normal is already a plain float3 in the space its positions are in, so
`transform_for` is the whole of it for both attribute channels.
`VoxelNormalByteTest.test_a_voxel_axis_and_a_mesh_normal_share_the_instance_basis`
draws a voxel axis and a mesh normal under one 79.9 degree matrix and requires one
painted direction.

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

### 8.4 Double sided materials

A material name is the only double sided hint the file carries, so
`MaterialTable` interprets it once, at build time: the name substring `twosided`
(case insensitive) means double sided. `MaterialParams.double_sided` is tri-state
on the way in, `None` meaning "nothing was said", and every parameter set that
leaves a `MaterialTable` holds a real bool. An explicit bool, from the material
editor or a preset, is never overwritten. Readers take
`MaterialTable.double_sided(index)` and do not look at the name.
