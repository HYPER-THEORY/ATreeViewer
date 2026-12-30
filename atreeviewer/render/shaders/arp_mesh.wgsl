// arp_mesh.wgsl -- the ARP visibility raster (owner dev3, SPEC 5 step 3, SPEC 14).
//
// Reads   g0 b0 ArpCamera, g0 b4 array<ArpDraw>, g0 b5 the pass scratch vec4<u32>
//         whose x lane carries the draw index this call is rasterising.
//         g3 b0 the merged DrawParams rows, g3 b1 the merged u32 index list,
//         g3 b2 the merged vertex records (dev2's ArpDrawSet buffers).
// Writes  the visibility attachment (rgba32uint) with vec4u(draw id, global primitive
//         id, node id, 1u), and the depth attachment (depth32float) with the ordinary
//         less-than test and a depth write.
// Writes  NOTHING else. No colour, no normal, no material index and no shadow term
//         live in this pass: arp_shade.wgsl resolves all of them from the id written
//         here (SPEC 0, core trade-off). The indexed form's alpha-margin rule binds a
//         group 2 per draw to DECIDE coverage, and still writes only the id word.
//
// Include chain (SPEC 14): arp_abi.wgsl only. common.wgsl is deliberately NOT
// prefixed: the fragment stage evaluates nothing, and the two DrawParams lanes this
// pass touches are read as raw vec4 words so no second copy of that ABI appears here.
//
// Why the visibility raster has two shapes, and only one of them is in this file
// -----------------------------------------------------------------------------
// The visibility buffer has to name the *primitive* (SPEC 5.1, lane y).
//
// The non-indexed trio below (``vs_mesh``/``vs_voxel`` + ``fs_main``) is the shipped
// form: it issues draw(index_count) so @builtin(vertex_index) names a SLOT IN THE
// MERGED INDEX LIST, and the vertex stage reads the vertex id out of arp_indices
// itself and fetches the attribute record from arp_vertices as storage. That costs one
// vertex invocation per index slot -- three per triangle -- and it makes the primitive
// id exact as prim = prim_base + vertex_index / 3u. It was written that way because
// @builtin(primitive_index) looked unavailable on this machine: measured, "the
// primitive_index extension is not supported in the current environment", and
// @builtin(barycentrics) is refused too. That measurement was taken on a device that
// had not asked for the ``primitive-index`` feature, and it was wrong about the reason.
//
// The indexed trio -- ``vs_mesh_indexed``/``vs_voxel_indexed`` + ``fs_indexed``, in
// ``arp_mesh_indexed.wgsl``, never here -- draws the same ranges with
// draw_indexed(index_count, 1, index_base, vertex_base, 0) against the merged streams bound
// as a real index buffer and vertex buffer, so one box costs its 8 corner records instead
// of 36 index slots, and the primitive id comes from @builtin(primitive_index) in the
// FRAGMENT stage. It lives in a file of its own because a module that mentions that builtin
// is refused at PARSE time by a device that has not requested the feature, and the shipped
// entry points above have to keep compiling for every device. Re-measured on wgpu-py 0.33 /
// wgpu-native, Vulkan, NVIDIA RTX 4070 SUPER:
//   * the builtin is refused at the VERTEX stage even with the feature and the enable
//     directive: "Built-in PrimitiveIndex is not available at this stage". The vertex
//     stage is NOT a different query here; the candidate form this file was expected to
//     move to does not exist on this backend.
//   * it is accepted at the FRAGMENT stage, which is the only stage that needs it: the
//     id is written per texel, so a flat varying was never required.
//   * both stages additionally need ``enable primitive_index;`` at the top of the module
//     AND ``primitive-index`` in the device's required features. Without the feature the
//     directive itself is refused: "unsupported enable-extension".
//
// Why prim cannot come from vertex_index once the draw is indexed
// --------------------------------------------------------------
// Measured on the same device: for an INDEXED draw, @builtin(vertex_index) is the index
// VALUE plus base_vertex, not the position of the index in the list. It stops counting
// 0..index_count and starts naming vertices, so slot / 3u stops being a primitive id.
// That is what makes the fragment builtin load-bearing rather than cosmetic, and it is
// why the two trios are kept apart instead of one entry point serving both.
//
// Geometry-local index convention (dev2 ABI, SPEC 6.5)
// ----------------------------------------------------
// arp_indices holds the source geometry's own index values, NOT merged ones, because
// encoder.copy_buffer_to_buffer cannot rebase and copy_buffer_to_buffer is the only
// merge path SPEC 6.5 allows. A merged attribute record is therefore
// arp_vertices[(ArpDraw.vertex_base + arp_indices[ArpDraw.index_base + k]) * 8u + slot].
// arp_shade.wgsl resolves the same three records with the same expression, so the
// triangle the raster names is the triangle the shading pass rebuilds. If dev2 ever
// rebases on merge, set ArpDraw.vertex_base to 0 for every range and both files follow.
//
// Vertex record layout: eight 16 byte vec4 slots, stride 128 (geometry.VERTEX_STRIDE),
// the layout mesh.wgsl documents slot by slot. Slot 0 is the only one this pass reads.
//
// Alpha is not resolved here -- in this file
// -----------------------------------------
// A cutout leaf quad covers every texel under it because this pass binds no material and
// therefore cannot run the alpha_clip test. arp_shade.wgsl discards those texels, so the
// pixel goes to whatever the clear left rather than to the surface behind: a deferred
// pass without an alpha-aware depth prepass. Documented in render/advrender/raster.py
// and in arp_shade.wgsl's header.
//
// dev8d moved the fix into the indexed form: ``fs_indexed`` in arp_mesh_indexed.wgsl
// reads the material library the shade pass binds and discards a fragment whose map
// alpha loses the shipped clip test, so the texel falls to the surface behind -- which
// is what the shipped forward pass's 4x MSAA had been showing at those texels. THIS
// file still carries no such rule: a device without ``primitive-index`` draws the
// non-indexed entry points below and keeps the pre-dev8d behaviour, recorded here as
// the known defect it is rather than silently half-fixed.

struct ArpVisibilityVarying {
    @builtin(position) clip: vec4<f32>,
    @location(0) @interpolate(flat) draw_id: u32,
    @location(1) @interpolate(flat) prim_id: u32,
    @location(2) @interpolate(flat) node_id: u32,
};

@group(0) @binding(0) var<uniform> arp_camera: ArpCamera;
@group(0) @binding(4) var<storage, read> arp_draws: array<ArpDraw>;
@group(0) @binding(5) var<uniform> arp_scratch: vec4<u32>;

@group(3) @binding(0) var<storage, read> arp_draw_params: array<vec4<f32>>;
@group(3) @binding(1) var<storage, read> arp_indices: array<u32>;
@group(3) @binding(2) var<storage, read> arp_vertices: array<vec4<f32>>;

// One DrawParams record is eight vec4 words: geometry.DRAW_PARAMS_SIZE is 128 BYTES and
// common.wgsl's DrawParams fills all 32 of its float lanes, so the stride is the byte
// size over four, not the lane count. With the lane count here every range after the
// first reads its matrix from past the end of the stream, gets zeros, and collapses the
// whole range onto the origin: no area, no coverage, and no error to say so.
const ARP_PARAM_VEC4S: u32 = 8u;
// One vertex record is eight vec4 lanes (geometry.VERTEX_STRIDE).
const ARP_VERTEX_VEC4S: u32 = 8u;

fn arp_row_transform(params_row: u32) -> mat4x4<f32> {
    let base = params_row * ARP_PARAM_VEC4S;
    return mat4x4<f32>(
        arp_draw_params[base],
        arp_draw_params[base + 1u],
        arp_draw_params[base + 2u],
        arp_draw_params[base + 3u]
    );
}

// The world position of one slot of the merged index list, through the same DrawParams
// row the shipped pipeline binds for this range. mesh.wgsl writes
// ``Draw.transform * vec4(in.position.xyz, 1.0)`` and then
// ``Frame.proj * Frame.view * world``; the first half is reproduced here verbatim and
// the second goes through arp_clip so the visibility raster and every ARP reprojection
// agree on the one jittered matrix (arp_abi.wgsl, arp_clip).
fn arp_slot_position(draw: ArpDraw, slot: u32) -> vec3<f32> {
    let local = arp_indices[draw.index_base + slot];
    let record = (draw.vertex_base + local) * ARP_VERTEX_VEC4S;
    let position = arp_vertices[record];
    let world = arp_row_transform(draw.params_row) * vec4<f32>(position.xyz, 1.0);
    return world.xyz;
}

// One entry point per representation kind, both calling one helper. mesh.wgsl and
// voxel.wgsl are separate modules in the shipped pipeline for the reason stated in
// voxel.wgsl's header: the voxel side is the seam a software rasterizer replaces, and
// keeping the entry points apart means the replacement touches one module. The vertex
// record layout is identical today, which is why the body is shared rather than
// duplicated, and ARP_FLAG_VOXEL on this record is what makes Python bind the other
// pipeline, not a difference in this code.
fn arp_visibility_vertex(slot: u32) -> ArpVisibilityVarying {
    var out: ArpVisibilityVarying;
    let draw = arp_draws[arp_scratch.x];
    let world = arp_slot_position(draw, slot);
    out.clip = arp_clip(arp_camera, world);
    out.draw_id = arp_scratch.x;
    // prim_base is index_base / 3u (arp_abi.wgsl), so prim_base + slot / 3u is the
    // primitive's position in the merged list, which is the number arp_shade.wgsl
    // multiplies back by three to find its three index slots.
    out.prim_id = draw.prim_base + slot / 3u;
    // ArpDraw.node is an i32 and the attachment is unsigned: the bit pattern is stored
    // so ids.unpack_visibility can hand -1 back for a record with no node.
    out.node_id = bitcast<u32>(draw.node);
    return out;
}

@vertex
fn vs_mesh(@builtin(vertex_index) slot: u32) -> ArpVisibilityVarying {
    return arp_visibility_vertex(slot);
}

@vertex
fn vs_voxel(@builtin(vertex_index) slot: u32) -> ArpVisibilityVarying {
    return arp_visibility_vertex(slot);
}

@fragment
fn fs_main(in: ArpVisibilityVarying) -> @location(0) vec4<u32> {
    // w = 1 marks "a surface owns this texel". The attachment is cleared to
    // vec4u(0,0,0,0), so a miss stays distinguishable from draw 0 (SPEC 5.1).
    return vec4<u32>(in.draw_id, in.prim_id, in.node_id, 1u);
}
