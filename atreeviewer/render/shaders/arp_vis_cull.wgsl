// arp_vis_cull.wgsl -- the ARP visibility raster's sub-texel box cull (raster.py).
//
// Reads   g1 b0 ArpCamera, g1 b1 the rows the host offered to this cull, g1 b2 array<ArpDraw>,
//         g1 b3 the merged DrawParams rows, g1 b4 the merged vertex records.
// Writes  g1 b5: one vec4 of ``draw_indirect`` arguments whose instance count lane is counted
//         up here, and the list of boxes that survived it, as vec2(row, cell).
//
// This is the dispatch half of the cell form; ``arp_vis_cells.wgsl`` is the raster half that
// consumes what it emits, and the two files are separate modules because a pipeline layout has
// to name every binding its module declares: a compute entry point sharing a module with the
// raster's would drag the raster's group 0 and group 3 into the compute layout.
//
// Why this pass exists
// --------------------
// The voxel arm's visibility span is linear in the index slots it submits, measured on the
// certified instrument (``tools/gpu_frame_time.py``, commit e8898b4, quiet card, tier D leaves
// at 1280x720, all three cells certifying): 84,116,124 slots cost 2.2641 ms, 48,467,088 cost
// 1.3199 ms and 23,013,612 cost 0.6318 ms, which is 0.0269, 0.0272 and 0.0275 ms per million
// slots. Nothing about that slope is per texel: the frame covers 2.7% of the target, and the
// earlier size sweep found 2.2508 ms at 320x180 against 2.1094 ms at 1280x720. So the only
// lever is submitting fewer primitives, and the primitives worth not submitting are the ones
// that cannot reach a sample.
//
// A voxel box is an axis aligned cube. Project its eight corners through the frame's own
// jittered ``view_proj``, take the screen bounds, and ask whether a sample centre of the
// single sample ``rgba32uint`` target lies inside them. If none does, no triangle of the box
// covers a sample, so the box stores no id and writes no depth: drawing it or not drawing it
// leaves the same bytes. That question is a cull of the kind the owner authorised outright --
// "frustum culling, back face culling where the material is single sided, and occlusion
// culling against the frame's own depth" -- asked at the box instead of the row, and it is not
// a node dropped, an LOD swapped, a proxy substituted or a resolution lowered.
//
// On the reference frame 196,479 of 2,336,559 boxes answer yes (``cache/mine4/subtexel.py``,
// the same arithmetic in numpy over the live draw set), so 91.6% of the slots the voxel arm
// submits cannot reach a texel.
//
// Why the answer has to be conservative
// -----------------------------------
// This may only drop what provably writes nothing, so every doubt is resolved in favour of
// drawing:
//
//   * a corner on the far side of the eye plane, or a box with a non finite texel position:
//     kept, because the clipper's output for such a box is not something reasoned about here;
//   * a box whose projected depth leaves the ``[0, 1]`` window: kept, for the same reason;
//   * a box whose two corner records do not differ positively on all three axes: kept. The
//     box here is read from ``voxel._CORNER_SIGNS``, where record ``i * 8 + 0`` is
//     ``(-, -, -)`` and record ``i * 8 + 6`` is ``(+, +, +)`` of the same cube
//     (``voxel.voxel_boxes``: "unit ``i`` owns vertices ``i*8 .. i*8+7``"), and a payload that
//     laid its corners out differently shows up as a non positive span. The 36 index slots and
//     the 12 primitives per box are the same convention, and
//     ``tests/test_advrender_visibility.py`` pins both against the builder.
//
// Why one atomic per block
// ----------------------
// A per box ``atomicAdd`` on one counter is 196,479 serialised increments on the reference
// frame and 2.3 million on a frame that culls nothing, which is the case where the cull has
// already saved nothing and must not add a millisecond. So each 64 box block counts its own
// survivors in shared memory and its lane 0 takes one base slot from the instance count lane of
// the indirect args. The rank within the block is a scan over the block's own flags, so the
// boxes of a block keep their table order -- a per lane atomic would have shuffled it.
//
// The order BETWEEN blocks is the order the scheduler delivers them, which is the one thing
// about this form that is not pinned to a sequence. Two boxes at an exactly equal window depth
// covering one exactly common sample would then be able to swap. The fill rule gives the shared
// edge of two coplanar voxels to exactly one of them, which is the everyday case, and
// ``tests/test_advrender_visibility.py`` renders the same frame twice through this path and
// requires the attachment byte for byte.

struct ArpCellRow {
    row: u32,           // the table row this block walks, an index into arp_draws
    cells: u32,         // boxes in that row's range
    first_cell: u32,    // ArpDraw.first_index / 36: which box of the payload the range starts at
    spare: u32,
};

// The draw arguments and the surviving boxes, one buffer: lane 1 is the instance count the
// dispatch counts up and the draw reads, so it is the counter itself rather than a value
// copied across afterwards. The host zeroes THAT LANE on the GPU -- ``clear_buffer(stream,
// 4, 4)`` at the head of the encoder, which wgpu orders before this dispatch and after the
// previous frame's draw -- and writes lanes 0, 2 and 3 once per draw set, because a per frame
// CPU write of a lane an in flight frame is still incrementing is a race the queue cannot see.
struct ArpCellStream {
    args: array<atomic<u32>, 4>,
    cells: array<vec2<u32>>,
};

// ---- verbatim from arp_mesh.wgsl: the DrawParams stride, and one vertex record's width.
// One DrawParams record is eight vec4 words: geometry.DRAW_PARAMS_SIZE is 128 BYTES and
// common.wgsl's DrawParams fills all 32 of its float lanes, so the stride is the byte
// size over four, not the lane count. With the lane count here every range after the
// first reads its matrix from past the end of the stream, gets zeros, and collapses the
// whole range onto the origin: no area, no coverage, and no error to say so.
const ARP_PARAM_VEC4S: u32 = 8u;
// One vertex record is eight vec4 lanes (geometry.VERTEX_STRIDE).
const ARP_VERTEX_VEC4S: u32 = 8u;
const ARP_INDICES_PER_BOX: u32 = 36u;
const ARP_CORNERS_PER_BOX: u32 = 8u;
const ARP_CULL_BLOCK: u32 = 64u;

@group(1) @binding(0) var<uniform> arp_cull_camera: ArpCamera;
@group(1) @binding(1) var<storage, read> arp_cull_rows: array<ArpCellRow>;
@group(1) @binding(2) var<storage, read> arp_cull_draws: array<ArpDraw>;
@group(1) @binding(3) var<storage, read> arp_cull_params: array<vec4<f32>>;
@group(1) @binding(4) var<storage, read> arp_cull_vertices: array<vec4<f32>>;
@group(1) @binding(5) var<storage, read_write> arp_cull_stream: ArpCellStream;

var<workgroup> arp_alive: array<u32, ARP_CULL_BLOCK>;
var<workgroup> arp_block_base: u32;

// One corner record of one box, in the payload's own space.
fn arp_corner(vertex_base: u32, record: u32) -> vec3<f32> {
    return arp_cull_vertices[(vertex_base + record) * ARP_VERTEX_VEC4S].xyz;
}

// The row's model: the same DrawParams row ``arp_row_transform`` in arp_vis_cells.wgsl and
// arp_mesh.wgsl assembles, from the same stride, so the cull and the raster project one box
// through one matrix.
fn arp_cull_model(params_row: u32) -> mat4x4<f32> {
    let base = params_row * ARP_PARAM_VEC4S;
    return mat4x4<f32>(
        arp_cull_params[base],
        arp_cull_params[base + 1u],
        arp_cull_params[base + 2u],
        arp_cull_params[base + 3u]
    );
}

// Whether one box can reach a sample centre of the visibility target.
//
// ``center`` and ``half`` are in the payload's own space. The eight corners go through the
// row's model and the frame's jittered ``view_proj`` -- ``arp_clip``'s own two steps, written
// out because the loop needs ``clip.w`` for itself -- and their window texel bounds are tested
// against the integer sample lattice: a bound ``[x0, x1]`` holds a centre ``i + 0.5`` iff
// ``ceil(x0 - 0.5) <= floor(x1 - 0.5)``.
fn arp_box_reaches_texel(model: mat4x4<f32>, center: vec3<f32>,
                         half: vec3<f32>) -> bool {
    var x0 = 1.0e30;
    var y0 = 1.0e30;
    var x1 = -1.0e30;
    var y1 = -1.0e30;
    for (var k: u32 = 0u; k < ARP_CORNERS_PER_BOX; k = k + 1u) {
        let sx = select(-1.0, 1.0, (k & 1u) != 0u);
        let sy = select(-1.0, 1.0, (k & 2u) != 0u);
        let sz = select(-1.0, 1.0, (k & 4u) != 0u);
        let local = center + vec3<f32>(sx, sy, sz) * half;
        let clip = arp_cull_camera.view_proj * (model * vec4<f32>(local, 1.0));
        if (!(clip.w > 1.0e-6)) {
            return true;
        }
        let inv = 1.0 / clip.w;
        let ndc = clip.xyz * inv;
        if (ndc.z < -1.0 || ndc.z > 1.0) {
            return true;
        }
        let tx = (ndc.x * 0.5 + 0.5) * arp_cull_camera.screen.x;
        let ty = (0.5 - ndc.y * 0.5) * arp_cull_camera.screen.y;
        if (!(tx > -1.0e30 && tx < 1.0e30 && ty > -1.0e30 && ty < 1.0e30)) {
            return true;
        }
        x0 = min(x0, tx);
        y0 = min(y0, ty);
        x1 = max(x1, tx);
        y1 = max(y1, ty);
    }
    let lo = vec2<f32>(ceil(x0 - 0.5), ceil(y0 - 0.5));
    let hi = vec2<f32>(floor(x1 - 0.5), floor(y1 - 0.5));
    if (hi.x < lo.x || hi.y < lo.y) {
        return false;
    }
    if (lo.x >= arp_cull_camera.screen.x || lo.y >= arp_cull_camera.screen.y) {
        return false;
    }
    if (hi.x < 0.0 || hi.y < 0.0) {
        return false;
    }
    return true;
}

// One thread per box of one row. ``block.x`` is the row of ``arp_cull_rows`` and
// ``block.y * 64 + lane.x`` is the box, so a row whose box count is not a multiple of the
// block size leaves threads that read the count and return: the dispatch is sized from the
// largest row and the waste is bounded by one block per row.
@compute
@workgroup_size(ARP_CULL_BLOCK, 1, 1)
fn cs_cell_cull(@builtin(workgroup_id) block: vec3<u32>,
                @builtin(local_invocation_id) lane: vec3<u32>) {
    let entry = arp_cull_rows[block.x];
    let cell = block.y * ARP_CULL_BLOCK + lane.x;
    var alive: u32 = 1u;
    if (cell >= entry.cells) {
        alive = 0u;
    } else {
        let draw = arp_cull_draws[entry.row];
        // Record 0 and record 7 - 1 = 6 of the box: (-, -, -) and (+, +, +) of
        // voxel._CORNER_SIGNS, the two corners that bound the cube on all three axes.
        let origin = (entry.first_cell + cell) * ARP_CORNERS_PER_BOX;
        let low = arp_corner(draw.vertex_base, origin);
        let high = arp_corner(draw.vertex_base, origin + ARP_CORNERS_PER_BOX - 2u);
        let span = high - low;
        if (span.x > 0.0 && span.y > 0.0 && span.z > 0.0) {
            alive = select(0u, 1u, arp_box_reaches_texel(
                arp_cull_model(draw.params_row), (low + high) * 0.5, span * 0.5));
        }
    }
    arp_alive[lane.x] = alive;
    workgroupBarrier();
    if (lane.x == 0u) {
        var total: u32 = 0u;
        for (var i: u32 = 0u; i < ARP_CULL_BLOCK; i = i + 1u) {
            total = total + arp_alive[i];
        }
        // Lane 1 of the draw arguments is the instance count, which is the list length by
        // construction. Lanes 0, 2 and 3 (vertex count, first vertex, first instance) belong
        // to the host and this dispatch never writes them.
        arp_block_base = atomicAdd(&arp_cull_stream.args[1u], total);
    }
    workgroupBarrier();
    if (alive == 0u) {
        return;
    }
    var rank: u32 = 0u;
    for (var i: u32 = 0u; i < lane.x; i = i + 1u) {
        rank = rank + arp_alive[i];
    }
    arp_cull_stream.cells[arp_block_base + rank] = vec2<u32>(entry.row, cell);
}
