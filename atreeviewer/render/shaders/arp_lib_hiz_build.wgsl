// arp_lib_hiz_build.wgsl -- the min-max depth pyramid as a pure function library
// (owner dev4, ARP section 14 of the pipeline spec).
//
// ZERO bindings and ZERO entry points, for the same reason as arp_lib_shadow_paint.wgsl:
// arp_hiz.wgsl (the pass that builds the pyramid) and dev5's arp_ao.wgsl (the passes
// that march along a ray through it) both include this file, and an include chain is
// concatenated into one module, so a @group/@binding here would be declared twice.
// Both pyramid textures are arguments.
//
// usage: a pass that reads the pyramid binds it as
//   @group(0) @binding(3) var<uniform> ArpHiZBlock: ArpHiZ;      // arp_abi.wgsl
//   @group(3) @binding(1) var HizMin: texture_2d<f32>;           // r32float mip chain
//   @group(3) @binding(2) var HizMax: texture_2d<f32>;           // r32float mip chain
// and a pass that stores a level adds
//   @group(4) @binding(0) var HizMinLevel: texture_storage_2d<r32float, write>;
//   @group(4) @binding(1) var HizMaxLevel: texture_storage_2d<r32float, write>;
// with one view per level, because a storage texture cannot name a mip from a uniform.
//
// Why two textures and not one two channel texture. SPEC section 5.1 fixes the
// pyramid format as r32float with a mip chain holding min-max pairs. naga refuses an
// rg16float storage texture (SPEC section 0), and r32float is the only format listed,
// so the pair lives in two single channel chains reduced side by side. The two
// channels are still read and written as one logical vec2(min, max) by every function
// below, so a caller that gets a two channel pyramid from somewhere else only has to
// change these loads.
//
// Depth convention. Values are WebGPU window depths of the ARP colour pass: 0 at the
// near plane, 1 at the far plane, and monotonic in distance for both perspective and
// orthographic projections. Min and max survive any monotonic map, so the pyramid is
// correct in window space and a caller that wants world units converts the hit
// parameter it gets back, not the samples. The far value 1.0 also means "no geometry",
// which is what makes a padded block behave: see arp_hiz_reduce_block().
//
// No textureGather anywhere (SPEC section 0): every tap of the 2x2 reduce is a
// textureLoad on an explicit mip level of a full chain view.

// arp_hiz_span() results. A march either advances past a block, has to look closer,
// or knows the ray is behind everything in it.
const ARP_HIZ_SKIP: u32 = 0u;
const ARP_HIZ_MAYBE: u32 = 1u;
const ARP_HIZ_FULL: u32 = 2u;

// ---------------------------------------------------------------------------
// Geometry of the chain
// ---------------------------------------------------------------------------

// The level 0 extent, from the block a pass already has.
fn arp_hiz_base_size(hiz: ArpHiZ) -> vec2<f32> {
    return max(hiz.size.xy, vec2<f32>(1.0, 1.0));
}

// How many levels were built. Clamped to at least one so a zero mip count cannot
// make a loop run backwards.
fn arp_hiz_levels(hiz: ArpHiZ) -> u32 {
    return max(u32(hiz.size.z), 1u);
}

// Texel extent of one level: halved with a shift, floored at 1, which is what the
// per-level texture views in hiz.py were created with.
fn arp_hiz_level_size(base: vec2<f32>, level: u32) -> vec2<f32> {
    let div = exp2(f32(level));
    return max(floor(base / div), vec2<f32>(1.0, 1.0));
}

// The texel of one level that a level-0 texel coordinate falls in. Clamped into the
// level rather than wrapped, so a march that runs one texel past the edge keeps
// reading the border block instead of the opposite side of the frame.
fn arp_hiz_level_texel(base: vec2<f32>, level: u32, coord: vec2<f32>) -> vec2i {
    let here = floor(coord / exp2(f32(level)));
    let size = vec2i(arp_hiz_level_size(base, level)) - vec2i(1, 1);
    return clamp(vec2i(here), vec2i(0, 0), max(size, vec2i(0, 0)));
}

// ---------------------------------------------------------------------------
// Loads and reduction
// ---------------------------------------------------------------------------

// One layer as the logical pair (nearest depth, farthest depth) in a block.
// Outside the chain the answer is the empty marker (1, 0): a min of 1 is neutral
// against a real min, a max of 0 is neutral against a real max, and a pair with
// min above max names "no geometry here" -- which is what lets a non power of two
// tail reduce to a block that the march skips instead of one it invents geometry in.
fn arp_hiz_layer(min_tex: texture_2d<f32>, max_tex: texture_2d<f32>, level: u32, coord: vec2i) -> vec2<f32> {
    let dims = vec2i(textureDimensions(min_tex, i32(level)));
    if (coord.x < 0 || coord.y < 0 || coord.x >= dims.x || coord.y >= dims.y) {
        return vec2<f32>(1.0, 0.0);
    }
    let lo = textureLoad(min_tex, coord, i32(level)).x;
    let hi = textureLoad(max_tex, coord, i32(level)).x;
    return vec2<f32>(lo, hi);
}

// Combine two layers. Independent min and max, so the result is the exact bound of
// the union, and the empty marker propagates only when both sides are empty.
fn arp_hiz_merge(a: vec2<f32>, b: vec2<f32>) -> vec2<f32> {
    var lo = min(a.x, b.x);
    var hi = max(a.y, b.y);
    if (lo > hi) {
        // One side was empty: keep the other side's bounds rather than an inverted
        // pair, so a half filled tail block still describes the geometry it holds.
        lo = select(a.x, b.x, a.x > a.y);
        hi = select(a.y, b.y, a.y < a.x);
    }
    return vec2<f32>(lo, hi);
}

// Reduce the 2x2 of `level - 1` that one texel of `level` covers. `coord` is in the
// COARSER level. Missing neighbours read as the empty marker, which is what makes a
// ragged right and bottom edge behave on a viewport that is not a power of two.
fn arp_hiz_reduce_block(
    min_tex: texture_2d<f32>,
    max_tex: texture_2d<f32>,
    level: u32,
    coord: vec2i
) -> vec2<f32> {
    let source = coord * 2;
    var acc = arp_hiz_layer(min_tex, max_tex, level - 1u, source);
    acc = arp_hiz_merge(acc, arp_hiz_layer(min_tex, max_tex, level - 1u, source + vec2i(1, 0)));
    acc = arp_hiz_merge(acc, arp_hiz_layer(min_tex, max_tex, level - 1u, source + vec2i(0, 1)));
    acc = arp_hiz_merge(acc, arp_hiz_layer(min_tex, max_tex, level - 1u, source + vec2i(1, 1)));
    return acc;
}

// Reduce from views that hold exactly one mip. This is arp_hiz_reduce_block with the source
// level pinned to 0, and it exists because WebGPU will not let a pass sample a subresource it
// writes: a build that binds a whole chain while storing a level of it asks for exactly that
// overlap. hiz.py therefore binds the level below as a single mip view and writes the level
// above as another, and passes those views here instead. Written as a call rather than as a
// copy of the four taps so the two forms cannot disagree about the tail rule.
fn arp_hiz_reduce_pair(min_tex: texture_2d<f32>, max_tex: texture_2d<f32>, coord: vec2i) -> vec2<f32> {
    return arp_hiz_reduce_block(min_tex, max_tex, 1u, coord);
}

// The layer of the finest level for one depth texel: a 1x1 block whose min and max
// are the same value. A texel still holding the clear value is not geometry, it is the
// far plane, and recording it as such would make every empty region of the frame a
// wall the march has to walk around; it becomes the empty marker instead, which the
// reduce then propagates upward so a whole sky tile answers SKIP from the top level in
// one test. A surface genuinely sitting on the far plane is not occluded by anything
// and is not asked to occlude anything, so the loss is nil.
fn arp_hiz_leaf(depth: f32) -> vec2<f32> {
    let d = clamp(depth, 0.0, 1.0);
    if (d >= 1.0 - 1.0e-6) {
        return vec2<f32>(1.0, 0.0);
    }
    return vec2<f32>(d, d);
}

// True when a layer holds no geometry at all.
fn arp_hiz_is_empty(layer: vec2<f32>) -> bool {
    return layer.x > layer.y;
}

// ---------------------------------------------------------------------------
// The ray/block overlap test the march is built out of
// ---------------------------------------------------------------------------

// Classify a ray segment whose depth spans [ray_min, ray_max] against a block whose
// depths span [layer.x, layer.y].
//
//   SKIP   every stored depth in the block is farther from the camera than the whole
//          segment, so the ray cannot have gone behind anything here. This is the
//          branch that buys the speed: at a coarse level one test clears a 2^L wide
//          tile of pixels that a naive march would sample texel by texel.
//   FULL   the segment is entirely behind the nearest surface, so a hit is certain
//          somewhere inside and the march only has to find where.
//   MAYBE  the two ranges straddle: a hit is possible, and only a finer level says.
//
// Note which end each test reads: the "no geometry" marker (1, 0) answers SKIP from
// the first branch, so an empty region is skipped rather than descended into.
fn arp_hiz_span(layer: vec2<f32>, ray_min: f32, ray_max: f32) -> u32 {
    if (layer.x > layer.y) {
        return ARP_HIZ_SKIP;
    }
    if (ray_max <= layer.x) {
        return ARP_HIZ_SKIP;
    }
    if (ray_min >= layer.y) {
        return ARP_HIZ_FULL;
    }
    return ARP_HIZ_MAYBE;
}

// ---------------------------------------------------------------------------
// The hierarchical march
// ---------------------------------------------------------------------------

// March a screen space ray through the pyramid and return the ray parameter at which
// it first went at least ``thickness`` window depths behind stored geometry, or
// ``-1.0`` when it never did.
//
// ``origin`` and ``step`` are in level 0 units: xy is a texel coordinate, z is a
// window depth, and ``step`` is the change of those per unit of the parameter. A view
// ray march gets both from the two texel positions it already knows, so no projection
// is re-derived here.
//
// The scheme is the coarse-to-fine one: each iteration tries the widest jump first,
// one cell of the TOP level wide, and refines the same interval to half its width
// every time a level says MAYBE or FULL. A jump is only taken when the pyramid can
// prove the segment cleared the cells it passes, so no occluder can be stepped over
// as long as it is at least one top level cell wide -- the same guarantee a texel
// march has, at a fraction of the tests. The two halves of that proof are together here
// and neither works alone: the level tested is the one whose cell CONTAINS the segment's
// start, and the interval never leaves that cell (the jump is clamped to the cell's own
// edge below), so the single layer read is a bound on the whole jump. When level 0 itself
// says "not clear" the crossing depth is solved linearly across that last texel, which is
// where the returned parameter comes from rather than from a quantised step index.
//
// The march STOPS at the first crossing. A caller that wants a soft contact term
// should bias ``thickness`` or run again from the returned parameter, not keep going.
fn arp_hiz_march(
    min_tex: texture_2d<f32>,
    max_tex: texture_2d<f32>,
    base: vec2<f32>,
    mip_count: u32,
    origin: vec3<f32>,
    step: vec3<f32>,
    t_max: f32,
    max_steps: u32,
    thickness: f32
) -> f32 {
    let top = max(mip_count, 1u) - 1u;
    // Texel travel per unit of the ray parameter. A ray that barely moves sideways
    // has almost no screen space extent to skip, and one that runs along the screen
    // spends its depth range on a single column; both are handled by scaling the
    // jump width by this rather than by special casing them.
    let travel = max(length(step.xy), 1.0e-4);
    let budget = clamp(max_steps, 1u, ARP_MAX_STEPS);
    var t = 0.0;
    for (var guard: u32 = 0u; guard < ARP_MAX_STEPS; guard = guard + 1u) {
        if (guard >= budget) {
            break;
        }
        if (t >= t_max) {
            return -1.0;
        }
        // Where the ray is at this parameter. Every level's test below reads the cell that
        // contains this point, never a point further along the jump.
        let start = vec2<f32>(origin.x + step.x * t, origin.y + step.y * t);
        var settled = false;
        for (var level: i32 = i32(top); level >= 0; level = level - 1) {
            let cell = exp2(f32(level));
            // The interval starts where the ray is and stops at the edge of the very cell the
            // layer below is read from, so that one bound covers every texel the jump crosses.
            // On an axis the ray does not travel along there is no edge ahead to stop at.
            let speed = max(abs(step.xy), vec2<f32>(1.0e-9));
            let low = floor(start / cell) * vec2<f32>(cell, cell);
            let edge = select(low, low + vec2<f32>(cell, cell), step.xy > vec2<f32>(0.0));
            var room = abs(edge - start) / speed;
            // A hair short of the edge is accumulation, not distance. Stepping the hair spends
            // the march's finite budget crawling toward a boundary it never crosses, and a
            // march that runs out of steps reports a miss; the cell width beyond the boundary
            // is where the next iteration would have started anyway.
            room = room + select(
                vec2<f32>(0.0, 0.0),
                vec2<f32>(cell, cell) / speed,
                abs(edge - start) < vec2<f32>(1.0e-5 * cell)
            );
            room = select(room, vec2<f32>(1.0e9, 1.0e9), abs(step.xy) <= vec2<f32>(1.0e-9));
            let dt = min(min(cell / travel, min(room.x, room.y)), t_max - t);
            if (dt <= 1.0e-9) {
                return -1.0;
            }
            let d_start = origin.z + step.z * t;
            let d_end = origin.z + step.z * (t + dt);
            let coord = arp_hiz_level_texel(base, u32(level), start);
            let layer = arp_hiz_layer(min_tex, max_tex, u32(level), coord);
            let verdict = arp_hiz_span(layer, min(d_start, d_end), max(d_start, d_end));
            if (verdict == ARP_HIZ_SKIP) {
                t = t + dt;
                settled = true;
                break;
            }
            if (level == 0) {
                // A single texel, and the ray is not in front of it. Where the ray
                // passed the stored depth is the answer; the linear solve is exact
                // for the segment and, at one texel wide, indistinguishable from the
                // true crossing to within the depth precision of the map.
                let crossing = layer.x + max(thickness, 0.0);
                let span_depth = d_end - d_start;
                var fraction = 1.0;
                if (abs(span_depth) > 1.0e-9) {
                    fraction = (crossing - d_start) / span_depth;
                }
                return t + dt * clamp(fraction, 0.0, 1.0);
            }
            // MAYBE or FULL at a coarse level: the interval is too wide to say
            // anything, so the same t is retried at half the width. Falling through
            // without advancing is the refinement, and the loop is bounded by
            // mip_count, not by the caller's step budget.
        }
        if (!settled) {
            // Every level refused to clear the segment and level 0 was reached, which
            // is the branch above. Reaching here means the geometry ran out of t, so
            // reporting a miss is the honest answer rather than looping.
            return -1.0;
        }
    }
    return -1.0;
}

// Convenience for the common screen space ray: two texel positions and their window
// depths, converted into the origin/step form arp_hiz_march wants, with the parameter
// running 0..1 over the segment. Returns the fraction along the segment, so a caller
// that wants the world point mixes its two ends with it.
fn arp_hiz_march_between(
    min_tex: texture_2d<f32>,
    max_tex: texture_2d<f32>,
    base: vec2<f32>,
    mip_count: u32,
    start_xyz: vec3<f32>,
    end_xyz: vec3<f32>,
    max_steps: u32,
    thickness: f32
) -> f32 {
    let delta = end_xyz - start_xyz;
    let hit = arp_hiz_march(
        min_tex,
        max_tex,
        base,
        mip_count,
        start_xyz,
        delta,
        1.0,
        max_steps,
        thickness
    );
    if (hit < 0.0) {
        return -1.0;
    }
    return clamp(hit, 0.0, 1.0);
}
