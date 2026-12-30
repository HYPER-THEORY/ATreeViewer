// arp_mesh_indexed.wgsl -- the ARP visibility raster, indexed form (raster.py).
//
// Reads   g0 b0/b4/b5/b6 and g3 b0, plus the merged streams as a VERTEX buffer (slot 0,
//         stride 128: the record at location 0 and the record's map uv -- slot 4's first
//         half, offset 64 -- at location 1) and an INDEX buffer instead of g3 b1/b2
//         storage, which is the whole point of this file: a box costs its 8 corner records
//         rather than its 36 expanded ones. ``fs_indexed`` takes its draw row from the
//         placement table at g0 b6, which is what lets one draw call cover every placement
//         of one payload. Since dev8d it also reads g1 b0 (the frame's ``FrameUniform``)
//         and g2 b0..b3 (the material library), the inputs of the alpha-margin rule in
//         ``fs_indexed``.
// Writes  the same visibility attachment (rgba32uint) with vec4u(draw id, global
//         primitive id, node id, 1u), and the same depth plane.
//
// One entry point trio, and it draws GROUPS
// ----------------------------------------
// ``vs_mesh_indexed`` / ``vs_voxel_indexed`` / ``fs_indexed`` rasterise one run of table rows
// that share an index range, a vertex base and a pipeline variant, one instance per row. The
// reference asset's 292 rows are 6 such runs. A row that stands alone is a group of one and
// draws with instanceCount 1, which is exactly the one call per row this file issued before,
// so nothing about a singleton changes: same pipeline, same index range, same id.
//
// Why this is a separate module and not the bottom of arp_mesh.wgsl
// ---------------------------------------------------------------
// @builtin(primitive_index) is an enable-gated builtin, and a module that mentions it has
// to carry `enable primitive_index;` in front of every item AND compile on a device that
// requested the ``primitive-index`` feature. Measured on wgpu-py 0.33 / wgpu-native,
// Vulkan, NVIDIA GeForce RTX 4070 SUPER:
//   * directive absent: "the `primitive_index` enable extension is not enabled";
//   * directive present, feature not requested: "the `primitive_index` extension is not
//     supported in the current environment" / "unsupported enable-extension";
//   * both present, VERTEX stage: "Built-in PrimitiveIndex is not available at this
//     stage" -- the builtin cannot be taken at the vertex stage and carried down as a
//     varying, so the fragment stage has to take it itself;
//   * both present, FRAGMENT stage: accepted, and the value is the triangle's position in
//     this draw call, counted in index order (a 4 indexed triangle draw read back 0, 1, 2,
//     3).
// The refusal is a PARSE-time one: it does not matter which entry point a pipeline asks
// for. Appending the builtin to arp_mesh.wgsl therefore takes the SHIPPED module down on
// every device that has not asked for the feature, and with it the whole ARP frame. The
// shared device does ask now -- device.PREFERRED_FEATURES carries primitive-index and this
// machine grants it -- but the ask is a wish, so a session that forced its own door (a
// named backend, a power preference, its own required_features) and any adapter without the
// feature still build a device that has not. A separate module can
// only cost the pass that asks for it.
//
// Why the declarations below are copied and not included
// ----------------------------------------------------
// SPEC 14 makes an ARP shader that declares @group/@binding entries an ENTRY file and the
// loader refuses to include one: "arp include arp_mesh declares @group(0) @binding(0)
// var<uniform> arp_camera: ArpCamera;, so it is an entry file and cannot be included (9
// such lines)". So this file cannot sit on top of arp_mesh.wgsl, and the three binding
// lines, the DrawParams stride constant and ``arp_row_transform`` appear here as a
// verbatim copy of arp_mesh.wgsl's. They are pinned equal by
// ``tests/test_advrender_visibility.py``: an edit to the shared block of arp_mesh.wgsl
// that does not move this one with it fails a test rather than drawing a different tree.
// ``arp_clip`` and the ABI structs come from arp_abi.wgsl, which the loader prefixes and
// which declares nothing, so the clip half of the position is the same function. Since
// dev8d the chain is arp_abi.wgsl + common.wgsl: the alpha-margin rule has to read the
// same ``Material`` struct and the same ``mat_*`` helpers ``shade_fragment`` reads --
// one dialect, not two -- and common.wgsl declares no bindings of its own, so SPEC 14
// lets it be included.
//
// The enable directive itself is prepended by ArpVisibilityStage._indexed_source(), not
// written here, because the loader places this file AFTER arp_abi.wgsl and an enable
// directive that is not first in the module is refused.
//
// Why prim cannot come from vertex_index in an indexed draw
// --------------------------------------------------------
// Measured on the same device: for an INDEXED draw @builtin(vertex_index) is the index
// VALUE plus base_vertex, not the slot of the index in the list -- [2, 3, 4] for a draw
// that read 12 indices from first_index 6 of a list whose values were 0, 1 and 2. It
// stops counting primitives and starts naming vertices, so arp_mesh.wgsl's
// ``prim_base + slot / 3u`` has no indexed counterpart and the fragment builtin is load
// bearing, not cosmetic.
//
// Geometry-local index convention (dev2 ABI, SPEC 6.5)
// ---------------------------------------------------
// The merged list holds each source geometry's own index values, so the fixed-function
// fetch needs ``base_vertex = ArpDraw.vertex_base`` to turn one into a merged record
// offset -- the rule shadow.py's ``_draw_range`` already encodes, on these same two
// buffers, for the caster paint. arp_shade.wgsl rebuilds the named triangle from
// ``arp_vertices[(vertex_base + arp_indices[index_base + 3 * prim + k])]``, which is the
// record the fetch selected for the same corner, so the triangle the visibility raster
// covers and the triangle the shading pass resolves stay one triangle.

struct ArpIndexedVarying {
    @builtin(position) clip: vec4<f32>,
    @location(0) @interpolate(flat) draw_id: u32,
    @location(1) @interpolate(flat) node_id: u32,
    // The record's map uv, interpolated perspective-correct (WGSL's default for a
    // user varying) exactly as the shipped mesh raster and arp_shade.wgsl's
    // reconstruction both treat it. Slot 4 of the merged record, at offset 64.
    @location(2) uv0: vec2<f32>,
};

// ---- verbatim from arp_mesh.wgsl: the bindings the merged draw stream is read through
@group(0) @binding(0) var<uniform> arp_camera: ArpCamera;
@group(0) @binding(4) var<storage, read> arp_draws: array<ArpDraw>;
@group(0) @binding(5) var<uniform> arp_scratch: vec4<u32>;

@group(3) @binding(0) var<storage, read> arp_draw_params: array<vec4<f32>>;

// ---- dev8d: groups 1 and 2, the inputs of the alpha-margin rule in fs_indexed below.
// The names and binding slots are arp_shade.wgsl's, spelled identically so a bind group
// built for the shade pass binds here unchanged -- which is also why raster.py builds
// the visibility pipeline's groups 1 and 2 from the shipped renderer's own layouts.
// NormalMap is declared for completeness of the row and read by nothing in this module.
@group(1) @binding(0) var<uniform> Frame: FrameUniform;
@group(2) @binding(0) var MapSampler: sampler;
@group(2) @binding(1) var BaseColorMap: texture_2d<f32>;
@group(2) @binding(2) var NormalMap: texture_2d<f32>;
@group(2) @binding(3) var<storage, read> Mat: Material;
// ---- verbatim from arp_mesh.wgsl: the DrawParams row and its transform
// One DrawParams record is eight vec4 words: geometry.DRAW_PARAMS_SIZE is 128 BYTES and
// common.wgsl's DrawParams fills all 32 of its float lanes, so the stride is the byte
// size over four, not the lane count. With the lane count here every range after the
// first reads its matrix from past the end of the stream, gets zeros, and collapses the
// whole range onto the origin: no area, no coverage, and no error to say so.
const ARP_PARAM_VEC4S: u32 = 8u;
fn arp_row_transform(params_row: u32) -> mat4x4<f32> {
    let base = params_row * ARP_PARAM_VEC4S;
    return mat4x4<f32>(
        arp_draw_params[base],
        arp_draw_params[base + 1u],
        arp_draw_params[base + 2u],
        arp_draw_params[base + 3u]
    );
}

// Slots 0 and 4 of one merged vertex record (geometry.VERTEX_STRIDE is 128 bytes, eight
// vec4 lanes, position first, map uv in slot 4), bound by ArpVisibilityStage with
// array_stride 128, a float32x4 attribute at offset 0 and a float32x2 at offset 64.
// mesh.wgsl writes ``Draw.transform * vec4(position.xyz, 1.0)`` and then
// ``Frame.proj * Frame.view * world``; the first half is the copy above
// and the second is arp_clip, so this pass and every ARP reprojection agree on the one
// jittered matrix (arp_abi.wgsl, arp_clip). The uv rides along unchanged for
// fs_indexed's alpha-margin rule; the position half alone is what the id and depth are.
//
// The placement table, and why the draw table still answers every question
// ----------------------------------------------------------------------
// ``ArpDrawSet`` is a table of PLACEMENTS. Three payloads in the reference asset carry 146
// of its nodes between them, and two placements of one payload differ by exactly one thing:
// which ``DrawParams`` row transforms them. Without grouping the pass is asked for one draw
// call per placement, and each call re-reads the same 64 byte ``ArpDraw`` lane to find the
// same ``index_base``, ``vertex_base``, ``prim_base`` and material it read for the previous
// placement, and pays a bind group, a pipeline state write and a driver command for what is
// one matrix apart. Grouping means one ``draw_indexed`` per (index range, variant) whose
// instances differ only by their row of the table, and the only per instance value the raster
// needs is WHICH ROW. So ``arp_instances`` is a list of row numbers, packed by
// ``ArpVisibilityStage._draw_groups`` from the same ``records`` list ``pack_draw_table``
// packed into ``arp_draws``, and everything else -- the transform, ``prim_base``, ``node`` --
// is still read out of ``arp_draws`` by the row number itself.
//
// That is the contract this must not break, stated as the rule it follows: a texel stores
// vec4u(draw id, primitive id, node id, 1) and ``arp_shade.wgsl`` rebuilds the triangle from
// the PAIR. Grouping therefore renumbers nothing. The id a texel carries is the row it named
// when that row owned its own draw call, ``node`` and ``params_row`` come from that row's own
// lane, and the primitive id is that row's own ``prim_base`` plus the triangle's position in
// the range. A second reason to read the row back out of ``arp_draws`` rather than to widen
// the instance record: ``prim_base`` and ``node`` then cannot disagree with the table the
// shading pass resolves, because they ARE the table.
//
// g0 b5 keeps its dynamic offset and carries one lane per DRAW CALL: x is where this call's
// instances start in ``arp_instances``. Lanes y and z carry the group's row count and its
// ``prim_base`` so a frame trace can name a group from its lane, and nothing reads them.
//
// @builtin(primitive_index) and instances -- measured, not assumed
// ---------------------------------------------------------------
// ``prim_base + prim`` only survives grouping if ``prim`` restarts at 0 for every instance.
// Measured on wgpu-py 0.33 / wgpu-native, Vulkan, NVIDIA GeForce RTX 4070 SUPER
// (``cache/mine2/prim_inst.py``): a 6 index / 2 triangle draw with instanceCount 3 writes
// prim {0, 1} in every instance, so the builtin counts the primitives of ONE instance and is
// not a running counter over the call. It is the same value the ungrouped form produced,
// because the ungrouped form issued one call per instance -- which is the assumption the
// whole file rests on, and it is the one thing here that a timing run would never show wrong.
@group(0) @binding(6) var<storage, read> arp_instances: array<u32>;

fn arp_visibility_vertex_record(record: vec4<f32>, slot: u32, uv0: vec2<f32>) -> ArpIndexedVarying {
    var out: ArpIndexedVarying;
    let row = arp_instances[arp_scratch.x + slot];
    let draw = arp_draws[row];
    let world = arp_row_transform(draw.params_row) * vec4<f32>(record.xyz, 1.0);
    out.clip = arp_clip(arp_camera, world.xyz);
    out.draw_id = row;
    out.uv0 = uv0;
    // ArpDraw.node is an i32 and the attachment is unsigned: the bit pattern is stored so
    // that ids.unpack_visibility can hand -1 back for a record with no node. The same word
    // the non-indexed entry points write, from the same record.
    out.node_id = bitcast<u32>(draw.node);
    return out;
}

// The merged vertex buffer is a storage array of vec4 in arp_mesh.wgsl and a vertex stream
// here; both name a record, so one entry point pair covers both representations exactly as
// vs_mesh and vs_voxel do -- a voxel's box corners are records like a mesh's are, and the
// difference between them is the cull mode the pipeline carries, not the shader. The
// instance slot is what makes one call cover a run of placements: ``@builtin(instance_index)``
// is the position in the group's own list, and it restarts at 0 for every call.
@vertex
fn vs_mesh_indexed(@location(0) record: vec4<f32>,
                   @location(1) uv0: vec2<f32>,
                   @builtin(instance_index) slot: u32) -> ArpIndexedVarying {
    return arp_visibility_vertex_record(record, slot, uv0);
}

@vertex
fn vs_voxel_indexed(@location(0) record: vec4<f32>,
                    @location(1) uv0: vec2<f32>,
                    @builtin(instance_index) slot: u32) -> ArpIndexedVarying {
    return arp_visibility_vertex_record(record, slot, uv0);
}

@fragment
fn fs_indexed(in: ArpIndexedVarying,
              @builtin(primitive_index) prim: u32) -> @location(0) vec4<u32> {
    // prim counts the triangles of one instance in index order, which is the order the
    // merged list holds them, so draw.prim_base + prim is the same global primitive id
    // arp_mesh.wgsl derives from slot / 3u. arp_shade.wgsl multiplies it back by three to
    // find its three index slots and reads nothing else.
    let draw = arp_draws[in.draw_id];

    // ---- The alpha-margin rule (dev8d) ------------------------------------------
    // Diagnosis, measured on this device with GPU probes reading the visibility and HDR
    // attachments at the 94 pure-black texels the census had isolated: a sub-pixel
    // sliver of a leaf quad wins this single-sample raster at the texel centre, its
    // interpolated uv lands in the atlas's fully transparent margin, and the deferred
    // shade pass then samples base colour (0,0,0) alpha 0.00 there -- 94 of 94, reached
    // and margin, on every affected texel. The Megaplant leaf model never clips and
    // never multiplies by the map alpha, so the radiance is 0 and the tone mapper lands
    // the pixel at pure black. The shipped forward pass shows the leaf behind instead
    // because its 4x MSAA resolves the sliver at one sample of four. arp_shade.wgsl's
    // header names the missing owner: "The fix is an alpha-aware visibility pass, not a
    // change here." This is that pass, for the indexed form real devices draw with.
    //
    // The rule is shade_fragment's clip test, with two deliberate deviations, both
    // because that test answers "what does the pixel show" and this one answers "what
    // surface owns the texel":
    //   * the Megaplant never-clip gate is NOT carried over. It exists so the debug
    //     view does not fade with the silhouette channel -- shipped dilutes margin
    //     fragments through its MSAA resolve, and SPEC 5.2's single sample has no
    //     resolve to hide behind. A margin sliver that survives here still shows the
    //     black it showed, so it must lose the texel here.
    //   * the vertex-colour opacity factor is not multiplied in. This stage fetches
    //     slots 0 and 4 only, and a voxel's color.a is NDF anisotropy/coverage data
    //     (docs/FORMAT.md 5.2), not opacity. The material row's base_color.a IS read,
    //     as in shade_fragment.
    // Voxel records keep the old behaviour by the ARP_FLAG_VOXEL gate below -- and a
    // record with no material group is bound the neutral zeroed Material, whose "no
    // base colour map" keeps the fragment, so coverage is what it was before the rule.
    if ((draw.flags & ARP_FLAG_VOXEL) == 0u && mat_has_base_color_map(Mat) > 0u) {
        let clip = select(Frame.alpha_clip, mat_alpha_clip(Mat),
                          mat_alpha_clip(Mat) >= 0.0);
        let bc = textureSampleLevel(BaseColorMap, MapSampler, in.uv0, f32(Frame.mip));
        if (Mat.base_color.a * bc.a < clip) {
            discard;
        }
    }

    // w = 1 marks "a surface owns this texel"; a cleared texel stays vec4u(0,0,0,0), so a
    // miss remains distinguishable from draw 0 (SPEC 5.1). Same store as fs_main.
    return vec4<u32>(in.draw_id, draw.prim_base + prim, in.node_id, 1u);
}
