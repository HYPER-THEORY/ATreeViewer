// arp_lib_hiz.wgsl -- the min-max depth pyramid as a pure read library (owner dev4,
// SPEC 5 step 4 and SPEC 14). The consumers that pin this API are arp_ao.wgsl lines 24-44
// (the GTAO and contact marches) and dev4's own arp_hiz.wgsl (the pass that builds it).
//
// usage: the caller owns every binding and hands the pyramid in as an argument --
//   @group(0) @binding(3) var<uniform> arp_ao_hz: ArpHiZ;
//   @group(3) @binding(2) var arp_ao_hiz: texture_2d<f32>;
// and calls
//
//   fn arp_hiz_min_depth(hiz: texture_2d<f32>, hz: ArpHiZ,
//                        uv: vec2<f32>, level: u32) -> f32
//   fn arp_hiz_max_depth(hiz: texture_2d<f32>, hz: ArpHiZ,
//                        uv: vec2<f32>, level: u32) -> f32
//
// Both answer LINEAR EYE DEPTH: the arp_eye_depth domain, positive distance away from the
// camera plane, never a [0, 1] window value. That is what the functions can promise and
// what the allocation forces, and the reason is in the signature: an ArpHiZ block carries
// only the extent and the mip count (arp_abi.wgsl), so a reader of a window-depth pyramid
// could not convert it without the camera block, and the pinned signatures do not take one.
// The BUILD side therefore converts: arp_hiz.wgsl's level-0 dispatch writes
// arp_eye_depth(cam.depth_range.x, far, window) per texel -- it is the pass that has the
// camera -- and every coarser level is a min over its four children. Reducing in the window
// domain and converting once at the end would be equivalent for min (the map is monotone)
// but the stored value must be the eye depth either way.
//
// ---------------------------------------------------------------------------
// Zero bindings, zero entry points (SPEC 14)
// ---------------------------------------------------------------------------
// arp_hiz.wgsl (compute, builds the chain) and arp_ao.wgsl (compute, marches it) both
// include this file, so a @group/@binding or an entry point here would be declared twice
// the moment both passes exist. This file is also concatenated BEFORE common.wgsl, so it
// names nothing from there; everything it uses -- ArpHiZ, arp_eye_depth -- is arp_abi.wgsl.
//
// ---------------------------------------------------------------------------
// The format question, answered against the tree rather than invented
// ---------------------------------------------------------------------------
// render/advrender/context.py allocates the target this library reads:
//
//   _HIZ_FORMAT = "r32float", _USAGE_HIZ = STORAGE_BINDING | TEXTURE_BINDING,
//   mip_level_count = hiz_mip_count(w, h) = ids.mip_chain_size = floor(log2(max(w,h))) + 1
//
// with one whole-chain view (targets.hiz_view, which is what advrender/ao.py binds at
// group 3 binding 2, as unfilterable-float) plus one single-level view per mip for the
// build dispatches. So the pyramid is ONE texture and one 32-bit lane per texel, and a
// min-max PAIR does not fit in it: two eye depths would have to be packed, and any packing
// of two arbitrary positive floats into 32 bits is a quantisation of both.
//
// This library therefore reads the chain that exists: texel .r is the NEAREST eye depth of
// the block, and arp_hiz_max_depth answers with the same value. That is the semantics
// advrender's landed AO suite already builds and asserts against -- its CPU pyramid
// (tests/test_advrender_ao.py's hiz_mips, "min-only pyramid; empty texels already hold the
// far eye depth") and its stand-in for this file both read one f32 lane and give min and
// max the same answer -- so the merge point is a substitution, not a re-derivation.
//
// The consequence, stated plainly: an equal max is an UNDERestimate of a block's far edge
// whenever the block is not flat. For the one question a max answers in a march -- "is the
// whole ray in front of this block, so the block can be skipped" -- an underestimate can
// only say no, which costs a step and never drops an occluder, so the conservative
// direction is the one that is wrong here. A true max needs a second channel: set
// context.py's _HIZ_FORMAT to rg32float, have arp_hiz.wgsl store vec2(min, max) per texel
// (r32float and rg32float are both unfilterable, so ao.py's layout entry does not move),
// and read lane .g in arp_hiz_mip_depth below. One constant-sized texture, one line of
// Python, no signature change: that change belongs to whoever owns the build side, and
// nothing in this file blocks it.
//
// ---------------------------------------------------------------------------
// The footprint rule, and what "empty" means
// ---------------------------------------------------------------------------
// Level 0 is the full-resolution depth; level L covers a 2^L texel square of it, which is
// what arp_ao.wgsl's arp_ao_level_for picks a level with. Three details that matter:
//
//   * The extent of a mip is WebGPU's own rule, max(1, floor(edge / 2^level)), applied per
//     axis. At a non-square extent the short axis reaches 1xN before the long axis does and
//     the extra levels repeat it; reading the repeated level is harmless, and clamping a
//     level to hz.size.z is what keeps a caller that asks for a level past the chain from
//     loading a mip that was never allocated (an out-of-range textureLoad answers 0, and 0
//     eye depth means "the nearest thing in the frame", which would darken everything).
//   * uv is 0..1 screen space, y downward, and is clamped into the frame rather than
//     wrapped: a march that runs one texel past the edge keeps reading the border block
//     instead of the opposite side.
//   * "Empty" is the build side's job: a block with no geometry holds the far-plane eye
//     depth, so a caller asking "is anything nearer than me" skips it for free. What this
//     file adds is the case the build side cannot see -- a texel of a level nobody wrote,
//     which loads as 0 -- and it answers that with the same end of the domain, ARP_HIZ_NONE,
//     so an uninitialised pyramid behaves like an empty one rather than like a wall in front
//     of the camera.
//
// No textureGather (SPEC 0), no filtered read: rg16float aside, r32float is not a
// float-filterable format, so every lookup here is a textureLoad at an explicit mip level,
// which is also what makes the answer bit-reproducible from the CPU mirror.

// What a footprint with no data answers with. Finite, so the arithmetic that consumes it
// stays finite, and far beyond any depth the camera can be placed at, so every "is
// anything nearer" test in a march reads no. The contract's own answer for an empty block
// is the far-plane eye depth, which the builder stores; this is the fallback for texels the
// builder never reached.
const ARP_HIZ_NONE: f32 = 1.0e18;

// Levels in the chain, at least one, so a zero mip count cannot make a clamp run
// backwards and turn every read into a negative level.
fn arp_hiz_levels(hz: ArpHiZ) -> u32 {
    return max(u32(hz.size.z), 1u);
}

// The level this read can actually serve: a call that asks for something coarser than the
// chain gets the coarsest thing that exists, whose footprint is a superset of the one asked
// for. Monotone in the right direction for a min -- a bigger footprint is never nearer.
fn arp_hiz_level(hz: ArpHiZ, level: u32) -> u32 {
    return min(level, arp_hiz_levels(hz) - 1u);
}

// Texel extent of one level, WebGPU's halving rule per axis, floored at 1. Derived from the
// block rather than from textureDimensions because the two agree only at level 0: a texture
// dimension query cannot name a level for a non-depth texture.
fn arp_hiz_level_extent(hz: ArpHiZ, level: u32) -> vec2<f32> {
    let div = exp2(f32(level));
    let base = max(hz.size.xy, vec2<f32>(1.0, 1.0));
    return max(floor(base / div), vec2<f32>(1.0, 1.0));
}

// The block of `level` that a screen uv falls in, clamped into that level.
fn arp_hiz_texel(hz: ArpHiZ, uv: vec2<f32>, level: u32) -> vec2i {
    let extent = arp_hiz_level_extent(hz, level);
    let last = vec2i(i32(extent.x) - 1, i32(extent.y) - 1);
    return clamp(vec2i(floor(uv * extent)), vec2i(0, 0), last);
}

// One read of one block. This is THE function of this file: min and max are the same lane
// of the same load until the pyramid carries a pair (see the format note above), so a
// change of format is a change here and nowhere else.
fn arp_hiz_mip_depth(hiz: texture_2d<f32>, hz: ArpHiZ, uv: vec2<f32>, level: u32) -> f32 {
    let level_i = arp_hiz_level(hz, level);
    let coord = arp_hiz_texel(hz, uv, level_i);
    let value = textureLoad(hiz, coord, i32(level_i)).r;
    // Not "> 0" alone: a NaN compares false against everything, so the one test that
    // rejects both a never-written texel and corrupt data is the negated comparison.
    if (!(value > 0.0)) {
        return ARP_HIZ_NONE;
    }
    return value;
}

// Linear eye depth of the NEAREST geometry in the 2^level texel footprint that contains uv.
// An empty footprint answers the far-plane eye depth, because that is what the builder
// stored there; a footprint with no data at all answers ARP_HIZ_NONE, the same end of the
// domain. Either way the caller's "is anything nearer than me" test skips it for free.
fn arp_hiz_min_depth(hiz: texture_2d<f32>, hz: ArpHiZ, uv: vec2<f32>, level: u32) -> f32 {
    return arp_hiz_mip_depth(hiz, hz, uv, level);
}

// Linear eye depth of the FARTHEST geometry in the same footprint. One r32float lane per
// texel cannot carry both, so this is the block's min: a value that is never greater than
// the true max, which is the safe direction for the skip test a max drives. The format
// change that makes it exact is stated in this file's header.
fn arp_hiz_max_depth(hiz: texture_2d<f32>, hz: ArpHiZ, uv: vec2<f32>, level: u32) -> f32 {
    return arp_hiz_mip_depth(hiz, hz, uv, level);
}
