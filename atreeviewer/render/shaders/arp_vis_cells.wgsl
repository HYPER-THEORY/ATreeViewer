// arp_vis_cells.wgsl -- the ARP visibility raster, sub-texel cell form (raster.py).
//
// Reads   g0 b0 ArpCamera, g0 b4 array<ArpDraw>, g0 b7 this frame's surviving box list,
//         g3 b0/b1/b2 (the merged DrawParams rows, index list and vertex records).
// Writes  the same visibility attachment (rgba32uint) with vec4u(draw id, global primitive
//         id, node id, 1u) and the same depth plane as the other two entry point pairs.
//
// The third form of this pass, and what it buys
// --------------------------------------------
// ``arp_mesh.wgsl`` draws one non indexed call per table row and ``arp_mesh_indexed.wgsl``
// draws one indexed call per run of placements on one payload. Both submit every box of every
// row that is not wholly off screen, and the voxel arm's span is linear in what they submit:
// measured on the certified instrument (``tools/gpu_frame_time.py --arp on``, tier D leaves at
// 1280x720, the shipped camera fit pose, quiet card, 9 sample runs per cell), the
// hardware+voxel payload submits 84,116,124 index slots and its raster pass prices 2.111 ms,
// the hardware+voxel_brick payload submits 13,799,808 and prices 0.374 ms -- 0.0251 and 0.0271
// ms per million slots, a 0.0247 ms per million slope between the points. Nothing in that is
// per texel; the frame covers 2.7% of the target.
//
// So this form submits less. ``arp_vis_cull.wgsl`` keeps only the boxes whose projected screen
// bounds contain at least one sample centre of the single sample target, which is the set of
// boxes that can store an id or write a depth at all, and the boxes it keeps arrive here as one
// list, drawn by one ``draw_indirect`` whose instance count is that list's length. On the
// reference frame -- tier D leaves, acceptance fit 0.80, 1280x720 -- that count is 793,806 of
// the row table's 2,336,559 boxes (33.97% surviving, 66.03% of the boxes and of the index slots
// not submitted), and it is the GPU's own number, not a numpy re-implementation of the test:
// the argument block carries COPY_SRC, so ``tools/cell_survivors.py`` reads lane 1 back after a
// settled frame. The first cut of this header quoted 196,479 and 91.6% -- the pre build numpy
// pricing instrument's answer, which the real cull never reproduced.
//
// This is a cull, not a reduction. No node is dropped, no LOD is switched, no proxy is
// substituted, no resolution moves, and nothing gets coarser: it is the rule
// ``raster._off_screen`` already applies to a row -- do not draw what provably reaches no pixel
// -- applied to the box, the granularity the voxel arm needs. The owner's culling ruling and the
// authorisation of GPU driven culling with indirect draws are what this file is built under, and
// the upstream box builder is untouched: the eight corner records and the 36 index slots per box
// that ``voxel.voxel_boxes`` already produces are the geometry read here.
//
// Why the ids survive
// -------------------
// ``arp_shade.wgsl`` resolves a texel's ``vec4u(draw, prim, node)`` through
// ``arp_vertices[draw.vertex_base + arp_indices[draw.index_base + 3 * (prim - draw.prim_base) + k]]``,
// so ``prim`` has to stay a position in the merged index list and the triangle the raster
// covered has to be the triangle that expression rebuilds. Both hold by construction: the
// selection this form makes is over which boxes are submitted, never over index values, and the
// two numbers below are the merged list's own arithmetic
//
//     index slot of this vertex  = draw.index_base + cell * ARP_INDICES_PER_BOX + slot
//     primitive id of this face  = draw.prim_base + cell * ARP_TRIS_PER_BOX + slot / 3u
//
// with ``arp_indices`` read at that slot, so the record transformed here is the record the
// shading pass resolves. ``cell`` is the box's position in its row's range -- the value the
// grouped indexed form read out of ``@builtin(primitive_index)`` -- and it travels in the
// instance list instead. That is also why this file carries no ``enable primitive_index;`` and
// builds on a device that never asked for the feature, which ``arp_mesh_indexed.wgsl`` does not
// get to claim: the face is ``slot / 3u`` of a non indexed draw, which
// ``tests/test_advrender_visibility.py`` pins against the merged list, exactly as
// ``arp_mesh.wgsl`` does.
//
// Why one draw covers the whole arm
// --------------------------------
// Every instance of a payload used to need the same ``first_index``, which is what forced the
// indexed form to group rows by range and to read a box's corner record through a raster
// builtin. Here the per instance variety -- which row, which box -- is in the list, and the
// index window is computed per instance in the vertex stage, so one call carries all rows of
// all payloads of the voxel arm: 292 rows became 6 calls for grouping, and becomes 1 for this.
// A storage read of the merged index list replaces the fixed function fetch, one per vertex
// slot either way.
//
// The three shared lines below -- the group 0 and group 3 declarations and
// ``arp_row_transform`` with ``ARP_PARAM_VEC4S`` -- are a verbatim copy of
// ``arp_mesh.wgsl``'s, pinned equal by ``tests/test_advrender_visibility.py``, because SPEC 14
// makes a file that declares bindings an entry file and the loader refuses to include one.
// ``arp_clip``, ``arp_indices`` as a storage array and the ``ArpDraw`` struct come from
// ``arp_abi.wgsl``, which the loader prefixes and which declares nothing.

struct ArpCellVarying {
    @builtin(position) clip: vec4<f32>,
    @location(0) @interpolate(flat) draw_id: u32,
    @location(1) @interpolate(flat) prim_id: u32,
    @location(2) @interpolate(flat) node_id: u32,
};

// ---- verbatim from arp_mesh.wgsl: the bindings the merged draw stream is read through
@group(0) @binding(0) var<uniform> arp_camera: ArpCamera;
@group(0) @binding(4) var<storage, read> arp_draws: array<ArpDraw>;
// The boxes this frame's cull left standing, as vec2(table row, box index in that row's range).
// ``arp_vis_cull.wgsl`` writes this buffer and its instance count lane in one dispatch.
@group(0) @binding(7) var<storage, read> arp_cells: array<vec2<u32>>;

@group(3) @binding(0) var<storage, read> arp_draw_params: array<vec4<f32>>;
@group(3) @binding(1) var<storage, read> arp_indices: array<u32>;
@group(3) @binding(2) var<storage, read> arp_vertices: array<vec4<f32>>;

// ---- verbatim from arp_mesh.wgsl: the DrawParams row and its transform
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

// One box of one voxel payload, as the merged streams hold it: 36 index slots, 12 primitives,
// 8 corner records. These are the same three numbers ``arp_vis_cull.wgsl`` dispatches and
// indexes by, and the visibility tests pin the two files against each other and against
// ``voxel.INDICES_PER_VOXEL``.
const ARP_INDICES_PER_BOX: u32 = 36u;
const ARP_TRIS_PER_BOX: u32 = 12u;

// ``slot`` runs 0..35 over one box's triangle list and ``inst`` is the position in this frame's
// surviving box list, which restarts at 0 for every call.
fn arp_cell_vertex(slot: u32, inst: u32) -> ArpCellVarying {
    var out: ArpCellVarying;
    let packed = arp_cells[inst];
    let row = packed.x;
    let cell = packed.y;
    let draw = arp_draws[row];
    // The slot the fixed function fetch would have read for this face of this box, so the
    // corner record -- and therefore the triangle arp_shade rebuilds -- is unchanged.
    let local = arp_indices[draw.index_base + cell * ARP_INDICES_PER_BOX + slot];
    let position = arp_vertices[(draw.vertex_base + local) * ARP_VERTEX_VEC4S];
    let world = arp_row_transform(draw.params_row) * vec4<f32>(position.xyz, 1.0);
    out.clip = arp_clip(arp_camera, world.xyz);
    out.draw_id = row;
    out.prim_id = draw.prim_base + cell * ARP_TRIS_PER_BOX + slot / 3u;
    // ArpDraw.node is an i32 and the attachment is unsigned: the bit pattern is stored so
    // that ids.unpack_visibility can hand -1 back for a record with no node.
    out.node_id = bitcast<u32>(draw.node);
    return out;
}

@vertex
fn vs_cell_box(@builtin(vertex_index) slot: u32,
               @builtin(instance_index) inst: u32) -> ArpCellVarying {
    return arp_cell_vertex(slot, inst);
}

@fragment
fn fs_cell(in: ArpCellVarying) -> @location(0) vec4<u32> {
    // w = 1 marks "a surface owns this texel". The attachment is cleared to
    // vec4u(0,0,0,0), so a miss stays distinguishable from draw 0 (SPEC 5.1). Same store as
    // fs_main and fs_indexed, from the same three lanes.
    return vec4<u32>(in.draw_id, in.prim_id, in.node_id, 1u);
}
