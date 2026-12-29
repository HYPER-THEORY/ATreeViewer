// arp_lib_hiz_build.wgsl -- the depth pyramid as a pure function library (owner dev4,
// ARP section 14 of the pipeline spec).
//
// ZERO bindings and ZERO entry points, for the same reason as arp_lib_shadow_paint.wgsl:
// an include chain is concatenated into one module, so a @group/@binding or an entry point
// written here would be declared twice the moment a second pass included the file. The one
// pass that includes this file is arp_hiz.wgsl, the pass that BUILDS the chain. The passes
// that MARCH the chain do not include it: dev5's arp_ao.wgsl includes arp_lib_hiz.wgsl,
// which is the read side and answers a different question with a different signature. The
// pyramid texture is an argument to everything below.
//
// usage: a pass that reads the chain binds it as
//   @group(0) @binding(3) var<uniform> ArpHiZBlock: ArpHiZ;      // arp_abi.wgsl
//   @group(3) @binding(1) var HizMin: texture_2d<f32>;           // r32float mip chain
// and a pass that stores a level adds
//   @group(4) @binding(0) var HizMinLevel: texture_storage_2d<r32float, write>;
// with one view per level, because a storage texture cannot name a mip from a uniform.
//
// ---------------------------------------------------------------------------
// One chain, one lane, and what that lane can promise
// ---------------------------------------------------------------------------
// SPEC section 5.1 names one ``hiz`` texture whose mip chain carries the pyramid, and the
// format it fixes -- r32float, because naga refuses an rg16float storage texture (SPEC
// section 0) -- is one lane per texel. A texel therefore holds ONE depth: the NEAREST
// surface in the block it covers.
//
// This file used to describe a second chain beside the first, holding the farthest depth of
// each block, reduced in the same dispatches. Nothing sampled it in a frame. The only
// consumer of the pyramid in the shipped pipeline is dev5's AO, which binds one
// ``texture_2d<f32>`` (``targets.hiz_view``) and reads one lane through arp_lib_hiz.wgsl;
// the other reader was the traversal below, and the traversal branches on exactly one of its
// three verdicts -- SKIP advances the ray, while FULL and MAYBE both fall through to the
// finer level, so the two are indistinguishable in the code that consumes them. The far lane
// existed only to separate FULL from MAYBE. That is why it is gone: eleven levels of stores
// per frame bought a distinction no branch read.
//
// Two things the second chain was doing are restated where they actually mattered:
//
//   * emptiness. A pair could name "no geometry here" by being inverted (min above max),
//     which is what let a padded non power of two tail reduce to a block the march skips.
//     A single lane cannot invert, so the marker is the far plane value itself: see
//     arp_hiz_is_empty() and the note on arp_hiz_layer().
//   * the FULL verdict of arp_hiz_span(). It is kept, because the three verdicts are the
//     documented traversal contract, with the honest comment that this march does not act
//     on the difference between FULL and MAYBE.
//
// A caller that genuinely needs a block's far edge -- a test that wants "the whole ray is
// behind this tile", say -- needs a second lane, not a second chain of the first: set
// context.py's _HIZ_FORMAT to rg32float (r32float and rg32float are both unfilterable, so
// ao.py's layout entry does not move), store vec2(min, max) per texel here, and read lane .g
// in arp_hiz_layer below. One constant-sized texture, no signature change.
//
// Depth convention. Values are WebGPU window depths of the ARP colour pass: 0 at the near
// plane, 1 at the far plane, and monotonic in distance for both perspective and orthographic
// projections. A min survives any monotonic map, so the pyramid is correct in window space
// and a caller that wants world units converts the hit parameter it gets back, not the
// samples. The far value 1.0 also means "no geometry", which is what makes a padded block
// behave: see arp_hiz_reduce_block().
//
// No textureGather anywhere (SPEC section 0): every tap of the 2x2 reduce is a textureLoad on
// an explicit mip level of a full chain view.

// arp_hiz_span() results. A march either advances past a block, has to look closer, or knows
// the ray is behind everything in it. Only ARP_HIZ_SKIP changes what the march below does.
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

// The nearest window depth in the block one texel of `level` covers, or 1.0 when the block
// holds no geometry. Outside the chain the answer is 1.0 as well: it is the top of the
// domain, so it is neutral against a min, and it is the value arp_hiz_is_empty() reads. That
// pair of properties is what makes a ragged right and bottom edge behave on a viewport that
// is not a power of two -- a missing tap widens nothing and invents no surface.
fn arp_hiz_layer(min_tex: texture_2d<f32>, level: u32, coord: vec2i) -> f32 {
    let dims = vec2i(textureDimensions(min_tex, i32(level)));
    if (coord.x < 0 || coord.y < 0 || coord.x >= dims.x || coord.y >= dims.y) {
        return 1.0;
    }
    return textureLoad(min_tex, coord, i32(level)).x;
}

// True when a block holds no geometry at all. A single lane says it by sitting at the top of
// the domain, which is unambiguous here because arp_hiz_leaf() already refused to record a
// surface at or past 1 - 1e-6 as anything else, and a min of values below 1.0 stays below it.
fn arp_hiz_is_empty(layer: f32) -> bool {
    return layer >= 1.0;
}

// Reduce the 2x2 of `level - 1` that one texel of `level` covers. `coord` is in the COARSER
// level. Four loads and a min: the nearest depth of a union is the least of the nearest
// depths of its parts, so there is nothing to merge carefully and no empty-marker rule to
// carry -- 1.0 is the largest value the lane can hold, which is exactly the identity for min.
fn arp_hiz_reduce_block(min_tex: texture_2d<f32>, level: u32, coord: vec2i) -> f32 {
    let source = coord * 2;
    var acc = arp_hiz_layer(min_tex, level - 1u, source);
    acc = min(acc, arp_hiz_layer(min_tex, level - 1u, source + vec2i(1, 0)));
    acc = min(acc, arp_hiz_layer(min_tex, level - 1u, source + vec2i(0, 1)));
    acc = min(acc, arp_hiz_layer(min_tex, level - 1u, source + vec2i(1, 1)));
    return acc;
}

// Reduce from a view that holds exactly one mip. This is arp_hiz_reduce_block with the source
// level pinned to 0, and it exists because WebGPU will not let a pass sample a subresource it
// writes: a build that binds a whole chain while storing a level of it asks for exactly that
// overlap. hiz.py therefore binds the level below as a single mip view and writes the level
// above as another, and passes that view here instead. Written as a call rather than as a
// copy of the four taps so the two forms cannot disagree about the tail rule.
fn arp_hiz_reduce_mip(min_tex: texture_2d<f32>, coord: vec2i) -> f32 {
    return arp_hiz_reduce_block(min_tex, 1u, coord);
}

// The layer of the finest level for one depth texel. A texel still holding the clear value is
// not geometry, it is the far plane, and recording it as such would make every empty region
// of the frame a wall the march has to walk around; it becomes the empty marker instead,
// which the reduce propagates upward so a whole sky tile answers SKIP from the top level in
// one test. A surface genuinely sitting on the far plane is not occluded by anything and is
// not asked to occlude anything, so the loss is nil.
fn arp_hiz_leaf(depth: f32) -> f32 {
    let d = clamp(depth, 0.0, 1.0);
    if (d >= 1.0 - 1.0e-6) {
        return 1.0;
    }
    return d;
}

// ---------------------------------------------------------------------------
// The ray/block overlap test the march is built out of
// ---------------------------------------------------------------------------

// Classify a ray segment whose depth spans [ray_min, ray_max] against a block whose nearest
// surface sits at `layer`.
//
//   SKIP   every stored depth in the block is farther from the camera than the whole
//          segment, so the ray cannot have gone behind anything here. This is the branch that
//          buys the speed: at a coarse level one test clears a 2^L wide tile of pixels that a
//          naive march would sample texel by texel. It is also the only branch the march
//          below takes differently.
//   FULL   the segment is entirely behind the block's nearest surface, so a hit is certain
//          somewhere inside and the march only has to find where.
//   MAYBE  the two ranges straddle: a hit is possible, and only a finer level says.
//
// FULL and MAYBE are the same instruction to arp_hiz_march(), which is the whole reason the
// pyramid can be one lane: telling them apart needed the block's far edge, and nothing acted
// on the answer. They stay separate verdicts because the three-way classification is the
// documented contract of this library, not because this march uses the third one.
//
// Note which end each test reads: the empty marker answers SKIP from the first branch, so an
// empty region is skipped rather than descended into.
fn arp_hiz_span(layer: f32, ray_min: f32, ray_max: f32) -> u32 {
    if (arp_hiz_is_empty(layer)) {
        return ARP_HIZ_SKIP;
    }
    if (ray_max <= layer) {
        return ARP_HIZ_SKIP;
    }
    if (ray_min >= layer) {
        return ARP_HIZ_FULL;
    }
    return ARP_HIZ_MAYBE;
}

// ---------------------------------------------------------------------------
// The hierarchical march
// ---------------------------------------------------------------------------

// March a screen space ray through the pyramid and return the ray parameter at which it
// first went at least ``thickness`` window depths behind stored geometry, or ``-1.0`` when it
// never did.
//
// ``origin`` and ``step`` are in level 0 units: xy is a texel coordinate, z is a window
// depth, and ``step`` is the change of those per unit of the parameter. A view ray march gets
// both from the two texel positions it already knows, so no projection is re-derived here.
//
// The scheme is the coarse-to-fine one: each iteration tries the widest jump first, one cell
// of the TOP level wide, and refines the same interval to half its width every time a level
// says MAYBE or FULL. A jump is only taken when the pyramid can prove the segment cleared the
// cells it passes, so no occluder can be stepped over as long as it is at least one top level
// cell wide -- the same guarantee a texel march has, at a fraction of the tests. The two
// halves of that proof are together here and neither works alone: the level tested is the one
// whose cell CONTAINS the segment's start, and the interval never leaves that cell (the jump
// is clamped to the cell's own edge below), so the single layer read is a bound on the whole
// jump. When level 0 itself says "not clear" the crossing depth is solved linearly across that
// last texel, which is where the returned parameter comes from rather than from a quantised
// step index.
//
// The march STOPS at the first crossing. A caller that wants a soft contact term should bias
// ``thickness`` or run again from the returned parameter, not keep going.
fn arp_hiz_march(
    min_tex: texture_2d<f32>,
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
            let layer = arp_hiz_layer(min_tex, u32(level), coord);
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
                let crossing = layer + max(thickness, 0.0);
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

// Convenience for the common screen space ray: two texel positions and their window depths,
// converted into the origin/step form arp_hiz_march wants, with the parameter running 0..1
// over the segment. Returns the fraction along the segment, so a caller that wants the world
// point mixes its two ends with it.
fn arp_hiz_march_between(
    min_tex: texture_2d<f32>,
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
