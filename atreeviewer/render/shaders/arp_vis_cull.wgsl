// arp_vis_cull.wgsl -- the ARP visibility raster's sub-texel box cull (raster.py).
//
// Reads   cs_cell_cull    g1 b0 ArpCamera, b1 the per block table the host offered,
//                         b2 array<ArpDraw>, b3 the merged DrawParams rows, b4 the merged
//                         vertex records, b5 one u32 per block (survivor counts), b6 the per
//                         block scratch the survivors are staged into.
//         cs_cell_bases   g0 b0 the counts (read), b1 one u32 per block (exclusive
//                         prefix, written here), b2 the four draw_indirect arguments
//                         (lane 1, the instance count, is written here).
//         cs_cell_compact g0 b0 the counts, b1 the bases, b2 the scratch (read), b3 the
//                         draw arguments, b4 the block table, b5 the packed survivor list
//                         the raster draws.
//
// This is the dispatch half of the cell form; ``arp_vis_cells.wgsl`` is the raster half that
// consumes what it emits, and the two files are separate modules because a pipeline layout has
// to name every binding its module declares: a compute entry point sharing a module with the
// raster's would drag the raster's group 0 and group 3 into the compute layout. The draw
// arguments and the list are TWO buffers and not one stream with the list at an offset,
// because a storage binding's offset has to respect the device's
// ``min_storage_buffer_offset_alignment`` -- 32 bytes here, measured -- and an argument block
// is 16. Buffer zero plus two buffers beats one buffer plus an alignment trap.
//
// Why this pass exists
// --------------------
// The voxel arm's visibility span is linear in the index slots it submits, measured on the
// certified instrument (``tools/gpu_frame_time.py --arp on``, tier D leaves, the shipped
// camera fit pose, 1280x720, quiet card, 9 sample runs per cell): the hardware+voxel payload
// submits 84,116,124 slots (2,336,559 boxes) and its raster pass prices 2.111 ms, the
// hardware+voxel_brick payload submits 13,799,808 slots (383,328 boxes) and prices 0.374 ms --
// 0.0251 and 0.0271 ms per million slots, a 0.0247 ms per million slope between the points with
// an intercept near zero. So the only lever is submitting fewer primitives, and the primitives
// worth not submitting are the ones that cannot reach a sample.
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
// Why three dispatches, and why none of them holds a lock
// ----------------------------------------------------
// The first cut of this file compacted the survivors with one ``atomicAdd`` per block: each
// block took its base slot from the instance count lane in whatever order the scheduler
// delivered it. The picture then depended on the delivery order -- two coplanar boxes at one
// window depth covering one sample decide by arrival, not by table order, and re-shooting the
// same state moved texels. So the compaction below is ordered by the table itself and holds
// no atomic anywhere:
//
//   1. ``cs_cell_cull`` runs the corner test and stages its survivors into a per block
//      scratch region at fixed slots (``flat block * 64 + rank``, the rank an in-block scan
//      of the shared flags), and writes one plain u32 survivor count per block. Rank within
//      a block is table order by construction; nothing between blocks is shared. The block
//      walks one record of the per block table the host packed, so the dispatch grid is the
//      survivor table's own length and no block of any row is empty: a row's padding blocks
//      do not exist to be launched, waited on and counted as zero.
//   2. ``cs_cell_bases`` turns the per block counts into an exclusive prefix in flat block
//      order -- row major, then block, which is exactly the order the indexed raster walks
//      the same boxes in. One workgroup, two passes over the counts: a stripe sum per lane,
//      a SCAN_BLOCK wide prefix of the stripe sums, then each lane walks its stripe again.
//      Integer adds only, so the answer is a function of the counts and of nothing else.
//   3. ``cs_cell_compact`` gathers the staged boxes into the packed list at
//      ``base + rank``. Lane ``k`` of a block always owns staged slot ``k`` (the staging is
//      packed by the same rank the count came from), so the gather is a pure copy and the
//      block that writes a slot is the only one that writes it.
//
// The instance count lane of the draw arguments is written by the second dispatch as
// ``last base + last count`` -- a function of the counts, not of the delivery order. The
// encoder still clears that lane first so a dispatch that never ran draws nothing rather than
// last frame's boxes; the overwrite makes the clear redundant and cheap.
//
// The order BETWEEN rows is the table order, which is the order every other form of this pass
// submits the same boxes in, so a depth tie between two coplanar voxels resolves the same way
// it resolves without the cull. ``tests/test_advrender_visibility.py`` renders the same frame
// twice through this path and requires the attachment byte for byte.
//
// Where the arithmetic went, dev5d
// -------------------------------
// The corner test used to build both matrices per corner: ``model * corner`` then
// ``view_proj * that``, sixteen mat4 products per box, re-read from the DrawParams row by
// every thread of every block. The product of the two is per ROW -- every box of a payload
// shares one DrawParams row and the camera is frame wide -- so lane 0 of a block assembles
// ``view_proj * model`` once into workgroup storage and every lane of the block reads it.
// With the product in hand a corner needs no matrix work at all: the eight corners of an
// axis aligned box are ``center +/- a1 +/- a2 +/- a3`` with ``a_i = half_i * column_i`` of
// the product, because a linear map takes the centre-plus-signed-half-sums form exactly. The
// eight clip positions and their guards below are the same eight numbers the per corner form
// produced -- a mat4 product regrouped, not an approximation -- up to floating point
// regrouping, whose only reachable consequence is a box whose bounds sit within an ulp of a
// sample centre answering the other way; such a box is sub texel, so a flip moves at most the
// texels one barely covering box would have written. The keep guards, the span guard and the
// sample lattice test are the shipped ones, byte for byte.

struct ArpCellRow {
    row: u32,           // the table row this block walks, an index into arp_draws
    cells: u32,         // boxes in that row's range
    first_cell: u32,    // ArpDraw.first_index / 36: which box of the payload the range starts at
    block: u32,         // which 64-box block OF THIS ROW this record is: cell = block * 64 + lane
};

// The draw arguments, their own 16 byte buffer with the ``INDIRECT`` usage: lane 1 is the
// instance count the bases dispatch computes and the draw reads. The host zeroes THAT LANE on
// the GPU -- ``clear_buffer(args, 4, 4)`` at the head of the encoder, before the three
// dispatches -- and writes lanes 0, 2 and 3 once per draw set, because a per frame CPU write
// of a lane an in flight frame is still reading is a race the queue cannot see. The packed
// survivor list is a second buffer bound whole, so no binding carries an offset and no
// alignment limit has a say.
struct ArpCellArgs {
    args: array<u32, 4>,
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
// The scan dispatch's width. The counts it walks are one u32 per staged block -- 36,600 on
// the reference frame -- and one workgroup of 256 lanes stripes them 143 per lane, where the
// 64 lane first cut striped 572. The limit it has to respect is the device's
// maxComputeInvocationsPerWorkgroup, 256 in wgpu's default request; the value lives here and
// in raster.py's SCAN_BLOCK, pinned equal by the visibility tests.
const ARP_SCAN_BLOCK: u32 = 256u;

@group(1) @binding(0) var<uniform> arp_cull_camera: ArpCamera;
@group(1) @binding(1) var<storage, read> arp_cull_rows: array<ArpCellRow>;
@group(1) @binding(2) var<storage, read> arp_cull_draws: array<ArpDraw>;
@group(1) @binding(3) var<storage, read> arp_cull_params: array<vec4<f32>>;
@group(1) @binding(4) var<storage, read> arp_cull_vertices: array<vec4<f32>>;
@group(1) @binding(5) var<storage, read_write> arp_cull_counts: array<u32>;
@group(1) @binding(6) var<storage, read_write> arp_cull_scratch: array<vec2<u32>>;

// Dispatches 2 and 3 share one bind group: the counts they both read, the exclusive prefix
// dispatch 2 writes and dispatch 3 reads, the scratch dispatch 1 staged into, the draw
// arguments, the block table the first dispatch walks, and the packed list dispatch 3 fills.
// One layout, two pipelines.
@group(0) @binding(0) var<storage, read> arp_counts: array<u32>;
@group(0) @binding(1) var<storage, read_write> arp_bases: array<u32>;
@group(0) @binding(2) var<storage, read_write> arp_scratch: array<vec2<u32>>;
@group(0) @binding(3) var<storage, read_write> arp_args: array<u32, 4>;
@group(0) @binding(4) var<storage, read> arp_rows: array<ArpCellRow>;
@group(0) @binding(5) var<storage, read_write> arp_list: array<vec2<u32>>;

var<workgroup> arp_alive: array<u32, ARP_CULL_BLOCK>;
var<workgroup> arp_stripe_sum: array<u32, ARP_SCAN_BLOCK>;
var<workgroup> arp_stripe_base: array<u32, ARP_SCAN_BLOCK>;
// The per row product ``view_proj * model``, assembled by lane 0 of each block and read by
// all of them. Every box of a payload row shares the one DrawParams row, so this is the only
// matrix the block's corner tests need.
var<workgroup> arp_mvp: mat4x4<f32>;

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
// ``low`` and ``high`` are the box's own two corner records in the payload's space, and
// ``mvp`` is the block's ``view_proj * model``. The centre and the three half spans go
// through the product once; each corner is then the centre's clip position plus the three
// signed half-span columns, which is the same eight clip positions the per corner form made,
// regrouped. Their window texel bounds are tested against the integer sample lattice: a
// bound ``[x0, x1]`` holds a centre ``i + 0.5`` iff ``ceil(x0 - 0.5) <= floor(x1 - 0.5)``.
fn arp_box_reaches_texel(mvp: mat4x4<f32>, low: vec3<f32>, high: vec3<f32>) -> bool {
    let center = (low + high) * 0.5;
    let half = (high - low) * 0.5;
    let c0 = mvp * vec4<f32>(center, 1.0);
    // WGSL indexes a mat4x4 by COLUMN, and a linear map takes ``m * vec4(x, 0, 0, 0)`` to
    // ``x * column 0`` -- so the three half spans are scalings of the product's columns and
    // the corner loop multiplies no matrix at all.
    let a1 = half.x * mvp[0];
    let a2 = half.y * mvp[1];
    let a3 = half.z * mvp[2];
    var x0 = 1.0e30;
    var y0 = 1.0e30;
    var x1 = -1.0e30;
    var y1 = -1.0e30;
    for (var k: u32 = 0u; k < ARP_CORNERS_PER_BOX; k = k + 1u) {
        let sx = select(-1.0, 1.0, (k & 1u) != 0u);
        let sy = select(-1.0, 1.0, (k & 2u) != 0u);
        let sz = select(-1.0, 1.0, (k & 4u) != 0u);
        let clip = vec4<f32>(
            c0.xyz + sx * a1.xyz + sy * a2.xyz + sz * a3.xyz,
            c0.w + sx * a1.w + sy * a2.w + sz * a3.w
        );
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

// Dispatch 1: one workgroup per record of the per block table, one thread per box of that
// 64-box block, over a 1D grid that IS the table: flat = block.x, and no record names an
// empty block, so the grid launches exactly the blocks that own boxes. Lane 0 assembles the
// row's ``view_proj * model`` into workgroup storage first; the rest of the block waits one
// barrier and reads it. A survivor is staged at ``flat * 64 + rank`` -- a slot only this
// block writes -- and the block's count is one plain store by its lane 0.
@compute
@workgroup_size(ARP_CULL_BLOCK, 1, 1)
fn cs_cell_cull(@builtin(workgroup_id) block: vec3<u32>,
                @builtin(local_invocation_id) lane: vec3<u32>) {
    let entry = arp_cull_rows[block.x];
    let draw = arp_cull_draws[entry.row];
    if (lane.x == 0u) {
        arp_mvp = arp_cull_camera.view_proj * arp_cull_model(draw.params_row);
    }
    workgroupBarrier();
    let flat = block.x;
    let cell = entry.block * ARP_CULL_BLOCK + lane.x;
    var alive: u32 = 1u;
    if (cell >= entry.cells) {
        alive = 0u;
    } else {
        // Record 0 and record 7 - 1 = 6 of the box: (-, -, -) and (+, +, +) of
        // voxel._CORNER_SIGNS, the two corners that bound the cube on all three axes.
        let origin = (entry.first_cell + cell) * ARP_CORNERS_PER_BOX;
        let low = arp_corner(draw.vertex_base, origin);
        let high = arp_corner(draw.vertex_base, origin + ARP_CORNERS_PER_BOX - 2u);
        let span = high - low;
        if (span.x > 0.0 && span.y > 0.0 && span.z > 0.0) {
            alive = select(0u, 1u, arp_box_reaches_texel(arp_mvp, low, high));
        }
    }
    arp_alive[lane.x] = alive;
    workgroupBarrier();
    if (lane.x == 0u) {
        var total: u32 = 0u;
        for (var i: u32 = 0u; i < ARP_CULL_BLOCK; i = i + 1u) {
            total = total + arp_alive[i];
        }
        arp_cull_counts[flat] = total;
    }
    workgroupBarrier();
    if (alive == 0u) {
        return;
    }
    var rank: u32 = 0u;
    for (var i: u32 = 0u; i < lane.x; i = i + 1u) {
        rank = rank + arp_alive[i];
    }
    arp_cull_scratch[flat * ARP_CULL_BLOCK + rank] = vec2<u32>(entry.row, cell);
}

// Dispatch 2: one workgroup turns the per block counts into an exclusive prefix in flat
// order, and the total into the instance count lane the indirect draw reads. Two passes
// over the counts, one stripe per lane, integer adds only: the result is a function of the
// counts and of nothing the scheduler chooses.
@compute
@workgroup_size(ARP_SCAN_BLOCK, 1, 1)
fn cs_cell_bases(@builtin(local_invocation_id) lane: vec3<u32>) {
    let total_blocks = arrayLength(&arp_counts);
    let stripe = (total_blocks + ARP_SCAN_BLOCK - 1u) / ARP_SCAN_BLOCK;
    let lo = lane.x * stripe;
    let hi = min(lo + stripe, total_blocks);
    var sum: u32 = 0u;
    for (var i: u32 = lo; i < hi; i = i + 1u) {
        sum = sum + arp_counts[i];
    }
    arp_stripe_sum[lane.x] = sum;
    workgroupBarrier();
    if (lane.x == 0u) {
        var run: u32 = 0u;
        for (var i: u32 = 0u; i < ARP_SCAN_BLOCK; i = i + 1u) {
            arp_stripe_base[i] = run;
            run = run + arp_stripe_sum[i];
        }
        // Lane 1 of the draw arguments is the instance count, which is the list length by
        // construction. Lanes 0, 2 and 3 (vertex count, first vertex, first instance) belong
        // to the host and no dispatch writes them.
        arp_args[1u] = run;
    }
    workgroupBarrier();
    var run: u32 = arp_stripe_base[lane.x];
    for (var i: u32 = lo; i < hi; i = i + 1u) {
        arp_bases[i] = run;
        run = run + arp_counts[i];
    }
}

// Dispatch 3: one thread per staged slot gathers the packed list, over the same 1D grid as
// the corner test. Lane ``k`` of a block owns staged slot ``k`` by the way dispatch 1 packs,
// so ``lane.x < count`` is the whole alive question and the write target ``base + lane.x`` is
// a slot only this thread writes. The block table is not read here: flat is the workgroup's
// own x and the counts, bases and scratch are indexed by it directly.
@compute
@workgroup_size(ARP_CULL_BLOCK, 1, 1)
fn cs_cell_compact(@builtin(workgroup_id) block: vec3<u32>,
                   @builtin(local_invocation_id) lane: vec3<u32>) {
    let flat = block.x;
    let count = arp_counts[flat];
    if (lane.x < count) {
        arp_list[arp_bases[flat] + lane.x] =
            arp_scratch[flat * ARP_CULL_BLOCK + lane.x];
    }
}
