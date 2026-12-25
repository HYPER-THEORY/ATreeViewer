// arp_hiz.wgsl -- build the ARP min-max depth pyramid (owner dev4).
//
// Include chain, fixed by SPEC section 14: arp_abi.wgsl, arp_lib_hiz_build.wgsl, this file.
// The library declares no bindings, so everything below belongs to this pass.
//
// What it reads: the ARP colour pass's depth32float attachment, single sample, at
// group 3 binding 0. What it writes: two r32float mip chains, one holding the nearest
// depth of each block and one the farthest, one compute dispatch per level.
//
// Why two chains and not one two channel chain. SPEC section 5.1 fixes the pyramid
// format as r32float with a mip chain carrying min-max, and naga refuses an rg16float
// storage texture (SPEC section 0), so a single texture cannot hold a pair that a
// compute pass is allowed to write. Two chains reduced side by side is the remaining
// conformant shape; arp_lib_hiz_build.wgsl hides it behind one logical vec2(min, max) per
// texel, so a caller sees a pair and hiz.py owns the split.
//
// Why compute and not a raster mip chain: a min/max reduce needs a per texel
// comparison of four sources, and the only way to get exact bounds on a non power of
// two tail is to read the level below directly. Rasterised mip generation would take
// the hardware's average, which is not a bound.
//
// Levels. hiz.py derives the count by delegating to ids.mip_chain_size -- floor(log2(max(w,
// h))) + 1, the same number context.py allocates targets.hiz with and dev5's AO reads through
// the ArpHiZ block -- builds one storage view per level, and dispatches ceil(size/8) workgroups
// per level with this same module: cs_hiz_base for level 0 and cs_hiz_reduce for every level
// above, with the level number in the group 0 scratch. That count is exactly how far the
// shader's own floor halving (arp_hiz_level_size) goes before it reaches 1x1, so the top level
// is the whole frame and the march starts from a bound that covers every texel. A level beyond
// the chain is never dispatched because the count comes from the block.
//
// One compute pass per level, and single mip views on both sides. WebGPU forbids binding
// a subresource as a sampled read and a storage write in the same pass, and a reduce that
// bound the whole chain while storing a level of it would do exactly that. So the source
// of a reduce is the level below, bound as its own view, which is why cs_hiz_reduce calls
// arp_hiz_reduce_pair() (source level pinned to 0) rather than arp_hiz_reduce_block() with
// a level argument. A march writes nothing, so dev5's AO pass binds the full chain views
// and keeps the level argument form.
//
// No textureGather, no depth copy back, no MSAA attachment (SPEC sections 0 and 5.2):
// the four taps of a reduce are textureLoad calls on explicit mip levels of a full
// chain view, and the depth input is loaded, not sampled, because a depth format
// cannot be filtered.

@group(0) @binding(3) var<uniform> ArpHiZBlock: ArpHiZ;
@group(0) @binding(5) var<uniform> ArpScratch: vec4<u32>;

@group(3) @binding(0) var HizDepth: texture_depth_2d;
@group(3) @binding(1) var HizMinChain: texture_2d<f32>;
@group(3) @binding(2) var HizMaxChain: texture_2d<f32>;

// One texel of the level this dispatch fills. The view is bound per level because a
// storage texture binding cannot name a mip from a uniform, which is the whole reason
// hiz.py keeps a list of storage views instead of one view of the whole chain.
@group(4) @binding(0) var HizMinLevel: texture_storage_2d<r32float, write>;
@group(4) @binding(1) var HizMaxLevel: texture_storage_2d<r32float, write>;

// The probe's own output, bound only by the probe pipeline.
@group(4) @binding(2) var HizProbeOut: texture_storage_2d<r32float, write>;

const ARP_HIZ_WORKGROUP: u32 = 8u;

// Level 0: the pyramid's leaf layer, straight from the depth attachment.
// min == max for a real surface and the empty marker for the cleared far plane, both
// decided by arp_hiz_leaf() in the library so the rule cannot drift from the reduce.
@compute
@workgroup_size(8, 8, 1)
fn cs_hiz_base(@builtin(global_invocation_id) gid: vec3<u32>) {
    let dims = vec2i(textureDimensions(HizDepth));
    if (gid.x >= u32(dims.x) || gid.y >= u32(dims.y)) {
        return;
    }
    // textureLoad on a depth texture returns the stored window depth; the level
    // argument is 0 because the ARP depth attachment has no mip chain.
    let layer = arp_hiz_leaf(textureLoad(HizDepth, vec2i(gid.xy), 0));
    textureStore(HizMinLevel, vec2i(gid.xy), vec4<f32>(layer.x, 0.0, 0.0, 1.0));
    textureStore(HizMaxLevel, vec2i(gid.xy), vec4<f32>(layer.y, 0.0, 0.0, 1.0));
}

// One coarser level. Scratch lane 0 carries the level this dispatch writes, and the
// source is that level minus one, bound as its own view, so this pass reads a mip range it
// does not write. HizMinChain and HizMaxChain are those two single level views here.
@compute
@workgroup_size(8, 8, 1)
fn cs_hiz_reduce(@builtin(global_invocation_id) gid: vec3<u32>) {
    let level = max(ArpScratch.x, 1u);
    let base = arp_hiz_base_size(ArpHiZBlock);
    let size = vec2i(arp_hiz_level_size(base, level));
    if (gid.x >= u32(size.x) || gid.y >= u32(size.y)) {
        return;
    }
    let coord = vec2i(gid.xy);
    let layer = arp_hiz_reduce_pair(HizMinChain, HizMaxChain, coord);
    textureStore(HizMinLevel, coord, vec4<f32>(layer.x, 0.0, 0.0, 1.0));
    textureStore(HizMaxLevel, coord, vec4<f32>(layer.y, 0.0, 0.0, 1.0));
}

// Clear one level to the empty marker. hiz.py runs this down the chain from reset(), so
// "reset clears the contents" is a statement about the texels and not only about a cache
// key: a pyramid that still holds last asset's depths would be sampled by an AO pass that
// has no way to tell it is stale, and an empty marker is the one value that is inert for
// every caller -- arp_hiz_span() answers SKIP for it, so a cleared pyramid costs a march
// nothing rather than a march through invented geometry.
@compute
@workgroup_size(8, 8, 1)
fn cs_hiz_clear(@builtin(global_invocation_id) gid: vec3<u32>) {
    let level = ArpScratch.x;
    let base = arp_hiz_base_size(ArpHiZBlock);
    let size = vec2i(arp_hiz_level_size(base, level));
    if (gid.x >= u32(size.x) || gid.y >= u32(size.y)) {
        return;
    }
    let coord = vec2i(gid.xy);
    textureStore(HizMinLevel, coord, vec4<f32>(1.0, 0.0, 0.0, 1.0));
    textureStore(HizMaxLevel, coord, vec4<f32>(0.0, 0.0, 0.0, 1.0));
}

// A march probe over the level 0 grid: one screen space ray per texel, started at that
// texel's own depth, and the parameter at which the ray went behind stored geometry
// written out as a float.
//
// This is the entry that makes the pyramid testable. A depth32float attachment cannot
// be copied back and the pyramid's value is a traversal property, not a texel property,
// so the only honest assertion available to tests/test_advrender_shadow.py is that the
// hierarchical march and a brute force texel by texel march of the same depth buffer
// reach the same crossing -- which is what reading this output beside a CPU replica of
// arp_hiz_span() proves. dev5's arp_ao.wgsl does not need it: it calls the library
// directly from its own entry points.
//
// Scratch carries the ray direction as four f32 bit patterns: texel step in x and y,
// window depth step in z, and the traversal limit in w. The step budget is the whole
// ARP_MAX_STEPS cap and the thickness is zero, because a probe measures geometry, not
// tuning. Origin z comes from the depth texel itself, so every ray starts on the
// surface the visibility pass put there.
@compute
@workgroup_size(8, 8, 1)
fn cs_hiz_probe(@builtin(global_invocation_id) gid: vec3<u32>) {
    let base = arp_hiz_base_size(ArpHiZBlock);
    let dims = vec2i(textureDimensions(HizDepth));
    if (gid.x >= u32(dims.x) || gid.y >= u32(dims.y)) {
        return;
    }
    let coord = vec2i(gid.xy);
    let depth = clamp(textureLoad(HizDepth, coord, 0), 0.0, 1.0);
    let origin = vec3<f32>(f32(coord.x) + 0.5, f32(coord.y) + 0.5, depth);
    let step = vec3<f32>(
        bitcast<f32>(ArpScratch.x),
        bitcast<f32>(ArpScratch.y),
        bitcast<f32>(ArpScratch.z)
    );
    let limit = bitcast<f32>(ArpScratch.w);
    var hit = arp_hiz_march(
        HizMinChain,
        HizMaxChain,
        base,
        arp_hiz_levels(ArpHiZBlock),
        origin,
        step,
        limit,
        ARP_MAX_STEPS,
        0.0
    );
    // A miss is reported as the traversal limit rather than a negative number, so a
    // caller that only wants "how far along the ray was it clear" reads the output
    // directly, and a hit at parameter 0 stays distinguishable from an uninitialised
    // texel.
    if (hit < 0.0) {
        hit = limit;
    }
    textureStore(HizProbeOut, coord, vec4<f32>(hit, 0.0, 0.0, 1.0));
}
