// arp_lib_shadow.wgsl -- the shadow map's visibility term as a pure function library
// (owner dev4, SPEC 5 step 5 and SPEC 14; the consumer that pins this API is
// arp_shade.wgsl lines 20-45, which calls exactly ONE function from here).
//
// usage: the caller owns every binding and hands the resources in as arguments --
//   @group(0) @binding(1) var<uniform> arp_params: ArpParams;
//   @group(0) @binding(2) var<uniform> arp_shadow_block: ArpShadow;
//   @group(3) @binding(2) var arp_shadow_depth: texture_depth_2d;
//   @group(3) @binding(3) var arp_shadow_moments: texture_2d<f32>;
//   @group(3) @binding(4) var arp_shadow_sampler: sampler;
// and calls
//
//   fn arp_shadow_visibility(
//       shadow: ArpShadow, params: ArpParams, depth_map: texture_depth_2d,
//       moments: texture_2d<f32>, map_sampler: sampler,
//       world: vec3<f32>, normal: vec3<f32>) -> f32
//
// The return value is a unit visibility term: 1.0 fully lit, ARP_SHADOW_FLOOR fully shadowed.
// It is always finite and always inside [0, 1] for any finite input, because arp_shade.wgsl
// multiplies it straight into a radiance and stores the product.
//
// ---------------------------------------------------------------------------
// Zero bindings, zero entry points (SPEC 14)
// ---------------------------------------------------------------------------
// Both arp_shadow.wgsl (the pass that BUILDS the map and the moment map) and
// arp_shade.wgsl (the pass that reads them) include this file, and the loader
// concatenates an include chain into one module, so a @group/@binding or an entry point
// declared here would appear twice the moment both passes exist. Every texture, the
// sampler and both blocks therefore arrive as arguments.
//
// This file is concatenated BEFORE common.wgsl, so it names nothing from there: no
// FrameUniform, DrawParams, Material, Varyings, srgb_to_linear, finalize, tangent_frame,
// material_eval. Everything it needs from the ABI -- ArpShadow, ArpParams, the
// ARP_SHADOW_* mode codes, ARP_MAX_SAMPLES, arp_r1, arp_unit_angle, arp_hash3 -- lives in
// arp_abi.wgsl, which the loader always puts first.
//
// ---------------------------------------------------------------------------
// Why every map read is a textureLoad, and why map_sampler goes unused
// ---------------------------------------------------------------------------
// Measured on this device with the wgpu 0.33 naga build, in this worktree:
//
//   textureSampleLevel(depth_map, map_sampler, uv, 0.0)   -> "Sample level (exact) type
//                                                             has an invalid type"
//
// i.e. sampling a texture_depth_2d with an explicit level is refused, so a filtering
// sampler cannot reach the map from a library function at all. textureLoad on a depth
// texture compiles and is what every tap uses. Two consequences, both wanted:
//
//   * the bilinear weights a filtering sampler would have applied are gone, so a tap is
//     one texel and the filter is the tap pattern instead. That is the ordinary PCF
//     answer (a rotated jittered disk of N texel taps), it costs one load per tap instead
//     of four, and it is exactly reproducible: no hardware filtering rounding sits between
//     the map and the picture, which is what the pixel gate needs.
//   * map_sampler is accepted and never used, because arp_shade.wgsl's pinned signature
//     names it and the binding exists either way. Leaving it unused is the honest
//     outcome of the measurement above, not an oversight: the sampler is there for a pass
//     that samples a colour map, and a shadow map that cannot be sampled filtered has no
//     use for one.
//
// The moment map is textureLoad for a different reason (arp_shade.wgsl states it and
// raster.py's layout encodes it): shadow_moments is rg16float, which is not a
// float-filterable format, so its binding says unfilterable-float and a filtered read of
// it would fail PIPELINE creation, not shading.
//
// ---------------------------------------------------------------------------
// The laws this file implements, so the block packer and this reader cannot drift
// ---------------------------------------------------------------------------
// ArpShadow.light_view_proj is the whole light transform (ids.ortho_light_view_proj
// packed column major by abi.pack_shadow). A world point maps to
//
//   uv = (clip.x * 0.5 + 0.5, 0.5 - clip.y * 0.5)   window = clip.z
//
// with clip = light_view_proj * (world, 1) divided by clip.w when |clip.w| is large
// enough to divide by. The uv y flip puts row 0 at the top the way every other ARP
// attachment is read, and window is the WebGPU [0, 1] depth window, growing away from the
// light, so an occluder is a texel whose window depth is SMALLER than the receiver's.
//
// ArpShadow.bias = (constant, slope scale, normal bias, texel world size). The three bias
// lanes are WORLD units and nothing else, which is the unit ShadowVolume packs them in and
// the unit arp_lib_shadow_paint.wgsl reads them in; one law, three places that state it:
//   * lanes 24, 25 and 26 are light axis world, light axis world per unit of surface
//     gradient, and world along the receiver normal. params.py enters shadow.bias as a
//     number of MAP TEXELS of depth and resolve_volume in advrender/shadow.py turns that into
//     world by the volume's own texel size, so what this file receives is already the compare
//     it makes: a bias exists to beat the error one texel of a single-depth map carries, and
//     an error measured in texels is bridged by a distance measured in texels. Sizing it from
//     anything in the scene instead made the shipped default 3.65 texels wide on one framing,
//     2.008 on another and 68.3 on a third, which is a knob that is not a depth control.
//     shadow.normal_bias is the opposite case: a world push along a surface normal, entered as
//     a fraction of the caster's own smallest feature (the thinnest thing that casts, because
//     that is the feature an offset can hide) and the scene radius when the draw set carries no
//     world boxes. Sharpening a map must move where a shadow falls no further than it moves the
//     shadow itself. The two depth lanes are then packed at no less than one map texel, so
//     below a texel it is the quantisation and not the knob that decides the answer; the floor is
//     on the packed value only, which is what leaves the same knob value describing the same
//     compare whatever the asset's size and whatever the volume's extent.
//   * what this file compares is window depth, so the constant and slope lanes are
//     converted here and only here: the window bias is
//     clamp((constant + slope_scale * gradient) * window_per_world, 0, 0.5), where gradient
//     is the surface's own depth-gradient magnitude -- the tangent of the angle between the
//     surface and the plane perpendicular to the light, capped, because a tan at exact
//     grazing is unbounded and an unbounded bias erases the shadow.
//   * texel world size (lane 27) is world units per shadow texel and belongs to the tap
//     geometry alone: arp_shadow_pcss converts a penumbra width with it. The texel the depth
//     lanes were built from is the same number, but it is applied once, in the packer, so this
//     file must not multiply a bias lane by it again -- a second application would make the
//     compare grow as the square of the map's coarseness.
//   * a block nobody packed carries zeros, so it offsets nothing in either direction, and
//     the guards below answer "off" for it before a compare can run on it.
//
// ArpShadow.fade = (near, far) in the same window depth. A receiver at or past `far`
// casts nothing: the shadow term is mixed out to 1.0 linearly across the pair. A pair that
// does not increase (near == far, which is what the zero block carries) fades everything out,
// so "the shadow pass never ran" and "shadow is off" land on identical bits, which is SPEC
// 5.4's rule for every term.
//
// ArpShadow.texel = (1/rx, 1/ry, rx, ry) is deliberately NOT read here, and that is a
// decision rather than an oversight: every tap in this file is expressed in TEXEL units, so
// the quantity needed is the map's resolution, and textureDimensions() is the only source
// that cannot disagree with the texture being loaded. A block that says 2048 while the
// attachment is 1024 would move the disk pattern and the fade of a shadow rather than fail
// loudly, which is the worst kind of pixel-gate drift. The two agree by construction (both
// come from ids.shadow_resolution), and the res < 1 guard below is what a block that skipped
// allocation altogether still has to pass through.
//
// What the BUILDER side (arp_shadow.wgsl) owes this reader, so the guards above are the
// only behaviour at the volume edges: clear shadow_depth to window 1.0 and
// shadow_moments to (1, 1) before drawing, so a texel nothing was drawn into is the
// FARTHEST thing the map can say and never an occluder. Taps that run off the map edge
// are clamped to the border texel (the clamp-to-edge behaviour map_sampler would have
// given), which reads as "no occluder there" for the same reason.
//
// ---------------------------------------------------------------------------
// Modes, from params.shadow_mode
// ---------------------------------------------------------------------------
//   ARP_SHADOW_PCF   shadow_samples taps of a rotated golden disk inside shadow_radius.
//   ARP_SHADOW_PCSS  the same tap loop with a radius grown by a penumbra estimate that a
//                    blocker search over radius * shadow_blocker texels produces, and an
//                    early 1.0 when that search finds nothing in front of the receiver.
//   ARP_SHADOW_VSM   the two-moment (Chebyshev, blended toward a hard edge past one
//                    sigma of shadow_vsm_max_variance) test against the blurred moment
//                    map the caller supplies, read as ONE bilinear sample of the pair
//                    whose bound is taken against the nearest caster in those four taps.
// Anything else runs the PCF branch, so an unpacked or unknown code shades rather than
// doing something undefined.
//
// What a filter cannot answer is a visibility below ARP_SHADOW_FLOOR. The three modes are
// free to reach 0.0 on their own terms and step (4b) lifts them together, which is the
// difference between a cast shadow and a black plate; see that block for the measurement.

// The divide guards and the caps the laws above refer to. Named because six of them are
// read back out of this text by tests/test_advrender_shadowlib.py's Python mirror.
const ARP_SHADOW_W_GUARD: f32 = 1.0e-6;
const ARP_SHADOW_FADE_GUARD: f32 = 1.0e-6;
const ARP_SHADOW_BIAS_MAX: f32 = 0.5;
const ARP_SHADOW_SLOPE_CAP: f32 = 4.0;
const ARP_SHADOW_SLOPE_FLOOR: f32 = 1.0e-3;
const ARP_SHADOW_VSM_SPAN: f32 = 1.0e-6;
const ARP_SHADOW_PCSS_SPAN: f32 = 1.0e-6;
const ARP_SHADOW_PCSS_KERNEL_MAX: f32 = 64.0;
const ARP_SHADOW_RADIUS_SLOPE_MAX: f32 = 4.0;
const ARP_SHADOW_FLOOR: f32 = 0.06;

// The map size shadow.radius is quoted against. The radius is a TEXEL count, and the world
// coverage of a texel moves with shadow.resolution, with shadow.extent and with how far the
// fit had to reach, so one number is a different physical penumbra in every one of those
// states. Measured on the reference bake at what was then the shipped default -- low sun, so
// the fit widened
// to a half of 6.23 and one texel is 0.0061 world units -- `shadow.radius` parked on 1.6 gave
// a mid-ramp ground area of 8.57% of the visible ground at 2048, 11.24% at 512 and 7.41% at
// 4096, while radius 0 gave 8.34% and radius 8 gave 11.35%. In other words the row that is
// supposed to control softness was controlled by shadow.resolution, and the shipped default
// was worth about three screen pixels of the eleven that a quarter of the same map covers.
//
// Scaling the kernel by res / ARP_SHADOW_RADIUS_REF makes the parameter mean "texels on a map
// of this many edges", which is a fixed world width for a fixed light volume: sharpening the
// map then buys silhouette detail without softening the edge, and coarsening it stops buying a
// penumbra nobody asked for. 2048 is the shipped default resolution, so in the shipped state the
// published number IS the texel count the disk walks, and the reference state is the one every
// picture of this lane was taken at. The default VALUE has since moved off 1.6 (see
// DEFAULT_SHADOW_RADIUS in advrender/shadow.py for the measured ladder), which changes the
// picture and not this law. The tap pattern, the tap count and the seeds are untouched: only the
// disk's radius moves.
//
// The second factor is the receiver's own slope, and it is the same law one dimension up: a
// penumbra of a given width MEASURED ACROSS THE LIGHT hits a surface tilted by theta away from
// the plane perpendicular to the light over a footprint wider by 1/cos(theta). With
// gradient = tan(theta) -- the quantity arp_shadow_gradient() already returns and caps --
// 1/cos is sqrt(1 + gradient^2), so the widening is exact rather than a fudge, and it is capped
// at ARP_SHADOW_RADIUS_SLOPE_MAX for the reason the slope term of the bias is capped at the same
// number on the same page: a tan at exact grazing is unbounded, and an unbounded kernel erases
// the shadow it is supposed to soften. This is why a low sun makes the ground edge so much
// softer than the contact edge on a leaf facing it, which is what an artist means by penumbra.
const ARP_SHADOW_RADIUS_REF: f32 = 2048.0;

// How wide a band of map the side walls dissolve their shadow across, as a fraction of the
// window's own uv range. See arp_shadow_edge_weight(): the number is a fraction of the light
// volume rather than a texel count because the volume is the thing whose edge is in question,
// and a texel count would make the band move when the user sharpened the map.
const ARP_SHADOW_EDGE_FADE: f32 = 0.01;

// ---------------------------------------------------------------------------
// Projection
// ---------------------------------------------------------------------------

// The light direction as a unit vector. params.light_dir is normalised when the block is
// packed (params.py says so), and a zero-length stand-in would make every slope term
// below divide by nothing, so the guard returns a direction rather than a NaN.
fn arp_shadow_light_dir(params: ArpParams) -> vec3<f32> {
    let d = params.light_dir.xyz;
    let squared = dot(d, d);
    if (squared <= 1.0e-12) {
        return vec3<f32>(0.0, 0.0, 1.0);
    }
    return d / sqrt(squared);
}

// Where a world point lands in the map: uv in xy, window depth in z, clip.w in lane w so
// the caller can tell a point behind a perspective light from a point inside the volume.
// The w guard is arp_abi.wgsl's own (arp_texel, arp_ndc_depth): a point exactly on the
// eye plane comes back finite and enormous instead of NaN.
fn arp_shadow_project(shadow: ArpShadow, world: vec3<f32>) -> vec4<f32> {
    let clip = shadow.light_view_proj * vec4<f32>(world, 1.0);
    let inv = select(1.0, 1.0 / clip.w, abs(clip.w) > ARP_SHADOW_W_GUARD);
    let ndc = clip.xyz * inv;
    return vec4<f32>(ndc.x * 0.5 + 0.5, 0.5 - ndc.y * 0.5, ndc.z, clip.w);
}

fn arp_shadow_inside(uv: vec2<f32>) -> bool {
    return uv.x >= 0.0 && uv.x <= 1.0 && uv.y >= 0.0 && uv.y <= 1.0;
}

// Window depth units per world unit along the light axis. This is the LENGTH of the
// projection's depth row, not one of its components: the row is the light axis rotated
// and scaled, so a single component reads zero for the noon sun, which is the case a
// viewer reaches most days. For ids.ortho_light_view_proj it is exactly 1/(far - near).
fn arp_shadow_window_per_world(shadow: ArpShadow) -> f32 {
    let m = shadow.light_view_proj;
    return length(vec3<f32>(m[0][2], m[1][2], m[2][2]));
}

// ---------------------------------------------------------------------------
// Adaptive bias
// ---------------------------------------------------------------------------

// The surface's depth-gradient magnitude: how many texels of window depth the surface
// moves per texel it moves across the map, which is tan(incidence). A face lit head on
// needs no slope term at all; a grazing face needs the most, and gets the cap rather than
// infinity, because past half the volume depth the shadow is gone anyway and an
// unbounded bias would have erased it at every grazing contact in the frame.
fn arp_shadow_gradient(normal: vec3<f32>, light_dir: vec3<f32>) -> f32 {
    let squared = dot(normal, normal);
    if (squared <= 1.0e-12) {
        return 1.0;
    }
    let ndl = abs(dot(normal, light_dir)) / sqrt(squared);
    let side = sqrt(max(1.0 - ndl * ndl, 0.0));
    return min(side / max(ndl, ARP_SHADOW_SLOPE_FLOOR), ARP_SHADOW_SLOPE_CAP);
}

// How much a receiver's own slope widens the penumbra it is asked for, as a multiplier on the
// kernel radius. See the ARP_SHADOW_RADIUS_REF note: a shadow of width w measured ACROSS the light
// lands on a surface tilted by theta from the plane normal to the light as w / cos(theta), and
// arp_shadow_gradient() returns tan(theta), so 1/cos is sqrt(1 + gradient^2) exactly. The cap is
// the same number the slope term of the bias is capped at, for the same reason: an unbounded
// multiplier at grazing turns one lookup into a kernel the size of the map.
fn arp_shadow_slope_spread(gradient: f32) -> f32 {
    let g = max(gradient, 0.0);
    return min(sqrt(1.0 + g * g), ARP_SHADOW_RADIUS_SLOPE_MAX);
}

// The window-depth bias for a receiver: the world-unit constant plus the world-unit slope
// term, converted by the volume's own depth scale and clamped into the band the law above
// states. The conversion is what makes the number a distance rather than a fraction of the
// map: a wider light volume (shadow.extent) has a smaller window depth per world unit, so
// the same bias reaches the same physical surface either way.
fn arp_shadow_bias_window(shadow: ArpShadow, gradient: f32) -> f32 {
    let per_world = max(arp_shadow_window_per_world(shadow), 0.0);
    return clamp((shadow.bias.x + shadow.bias.y * gradient) * per_world,
                 0.0, ARP_SHADOW_BIAS_MAX);
}

// The normal offset in world units, which is the unit the packer put it in: shadow.bias.z
// is shadow.normal_bias times the caster's own smallest feature, or times the scene radius
// when no caster row carries a world box. No texel factor here -- lane 27 is the tap
// geometry's unit, and a normal offset that changed size when shadow.resolution moved would
// move the shadow instead of sharpening it.
fn arp_shadow_normal_offset(shadow: ArpShadow) -> f32 {
    return max(shadow.bias.z, 0.0);
}

// ---------------------------------------------------------------------------
// Tap pattern
// ---------------------------------------------------------------------------

// One tap of a unit disk, in texels: a golden-angle spiral whose radius is the sqrt of a
// low discrepancy number (so the disk is area-uniform) and whose angle is another. Both
// come from arp_abi.wgsl's arp_r1, so the pattern is a function of the tap index and one
// per-surface-point seed and nothing else: no RNG, no noise texture, same picture twice.
fn arp_shadow_disk_tap(index: u32, seed: f32) -> vec2<f32> {
    let radius = sqrt(arp_r1(index, seed));
    return arp_unit_angle(arp_r1(index, seed + 0.371)) * radius;
}

// A continuous texel coordinate plus an offset, rounded down and clamped into the map.
// `base` is uv * resolution - 0.5, so floor(base) is the texel that contains uv, and the
// clamp is the clamp-to-edge behaviour the map's sampler would have given.
fn arp_shadow_texel(base: vec2<f32>, offset: vec2<f32>, res: vec2<f32>) -> vec2i {
    let c = clamp(base + offset, vec2<f32>(0.0, 0.0), res - vec2<f32>(1.0, 1.0));
    return vec2i(floor(c));
}

// ---------------------------------------------------------------------------
// PCF
// ---------------------------------------------------------------------------

// The filtered test every mode ends up in: `samples` taps of a disk of this radius, each
// one texel fetch compared against the biased receiver depth. A tap at or in front of the
// limit is lit, so the answer is the fraction of the kernel that sees the light.
fn arp_shadow_pcf(
    depth_map: texture_depth_2d,
    samples: u32,
    base: vec2<f32>,
    res: vec2<f32>,
    radius: f32,
    limit: f32,
    seed: f32
) -> f32 {
    var lit = 0.0;
    var used = 0.0;
    for (var i: u32 = 0u; i < ARP_MAX_SAMPLES; i = i + 1u) {
        if (i >= samples) { break; }
        let coord = arp_shadow_texel(base, arp_shadow_disk_tap(i, seed) * radius, res);
        let depth = textureLoad(depth_map, coord, 0);
        lit = lit + select(0.0, 1.0, depth >= limit);
        used = used + 1.0;
    }
    if (used <= 0.0) {
        return 1.0;
    }
    return lit / used;
}

// ---------------------------------------------------------------------------
// PCSS
// ---------------------------------------------------------------------------

// The blocker search: the same disk, wider by shadow_blocker, keeping only the texels
// that are in front of the receiver. Returns (mean window depth, window spread of the
// blockers, count), and a count of 0 means nothing was found: the receiver sees the light
// and no kernel is needed.
fn arp_shadow_blockers(
    depth_map: texture_depth_2d,
    samples: u32,
    base: vec2<f32>,
    res: vec2<f32>,
    radius: f32,
    limit: f32,
    seed: f32
) -> vec3<f32> {
    var sum = 0.0;
    var sum2 = 0.0;
    var found = 0.0;
    for (var i: u32 = 0u; i < ARP_MAX_SAMPLES; i = i + 1u) {
        if (i >= samples) { break; }
        let coord = arp_shadow_texel(base, arp_shadow_disk_tap(i, seed + 0.113) * radius, res);
        let depth = textureLoad(depth_map, coord, 0);
        if (depth < limit) {
            sum = sum + depth;
            sum2 = sum2 + depth * depth;
            found = found + 1.0;
        }
    }
    if (found <= 0.0) {
        return vec3<f32>(0.0, 0.0, 0.0);
    }
    let mean = sum / found;
    let spread = sqrt(max(sum2 / found - mean * mean, 0.0));
    return vec3<f32>(mean, spread, found);
}

// PCSS. The light is directional, so there is no source point whose size could set a
// penumbra and no distance ratio to divide by: what stands in for the light size is the
// DEPTH SPREAD of the blockers themselves (a caster that occupies a range of depths and a
// cluster of casters at different depths both blur the edge), and what stands in for the
// blocker-to-receiver ratio is how far the receiver sits into the light volume. Contact
// stays sharp, the far end of the volume gets the widest kernel, and shadow_blocker scales
// both, which is what its description in params.py promises.
fn arp_shadow_pcss(
    depth_map: texture_depth_2d,
    shadow: ArpShadow,
    params: ArpParams,
    samples: u32,
    base: vec2<f32>,
    res: vec2<f32>,
    radius: f32,
    receiver: f32,
    bias: f32,
    seed: f32
) -> f32 {
    let limit = receiver - bias;
    let knob = max(params.shadow_blocker, 0.0);
    let search = max(radius * knob, 1.0);
    let block = arp_shadow_blockers(depth_map, samples, base, res, search, limit, seed);
    if (block.z <= 0.0) {
        return 1.0;
    }
    let per_world = max(arp_shadow_window_per_world(shadow), ARP_SHADOW_PCSS_SPAN);
    let gap_world = max(receiver - block.x, 0.0) / per_world;
    let spread_world = block.y / per_world;
    let volume_world = 1.0 / per_world;
    let reach = clamp(gap_world / max(volume_world, ARP_SHADOW_PCSS_SPAN), 0.0, 1.0);
    let penumbra_world = spread_world * knob * reach;
    let texel_world = max(shadow.bias.w, ARP_SHADOW_PCSS_SPAN);
    // Never smaller than what was asked for, and capped, so a deep stack of casters cannot
    // turn one lookup into a kernel the size of the map.
    let kernel = min(radius + penumbra_world / texel_world,
                     max(radius, ARP_SHADOW_PCSS_KERNEL_MAX));
    return arp_shadow_pcf(depth_map, samples, base, res, kernel, limit, seed);
}

// ---------------------------------------------------------------------------
// VSM
// ---------------------------------------------------------------------------

// The moment pair as ONE bilinear sample, and the nearest caster that sample can see.
//
// shadow_moments is rg16float, which is not float-filterable, so the hardware cannot do this and
// the library does it by hand: four loads, both channels from the same four taps with the same
// weights, exactly as arp_lib_shadow_paint.wgsl's arp_shadow_vsm() reads the map it just wrote.
// Reading ONE texel instead -- the shape this function had -- quantises a blurred field back onto
// the texel grid: the smooth gradient the blur pass spent two render passes building arrives at
// the shading pass as a staircase one texel wide, which is why vsm and a hard pcf came back the
// same picture. The bilinear pair is what makes shadow.vsm_blur reach the frame.
//
// The third value is the leak control. Chebyshev bounds the LIT MASS of a depth distribution, and
// near a silhouette the distribution it is given is bimodal -- part caster, part the cleared
// window 1.0 -- so the bound is loose in exactly the direction that shows: a texel one step
// outside a thin caster is told "mostly lit", and a texel the kernel only just touches a caster
// on is told the same. The mean the bound is taken against is therefore the NEAREST caster depth
// anywhere in the four taps rather than the interpolated mean. Inside a shadow nothing changes (all
// four taps are the same caster), the penumbra still comes from the interpolated variance, and a
// kernel that can see a caster cannot answer fully lit. The cost is stated where it belongs: this
// makes a vsm shadow one kernel wider than the geometry, and it is the reason vsm reads as the
// softest and darkest of the three modes rather than the same edge three ways.
fn arp_shadow_moment_filter(
    moments: texture_2d<f32>,
    grid: vec2<f32>,
    dims: vec2<f32>
) -> vec3<f32> {
    let frac = grid - floor(grid);
    let wx = vec2<f32>(1.0 - frac.x, frac.x);
    let wy = vec2<f32>(1.0 - frac.y, frac.y);
    // Four taps, written out rather than looped: the file's own tap-loop rule is that every loop
    // is bounded by ARP_MAX_SAMPLES with a break, which is the right law for a kernel whose width
    // the user sets and the wrong one for a fixed bilinear cross. The weights are the same pair
    // for both channels, which is the only way a moment average stays a moment average.
    let c00 = textureLoad(moments, arp_shadow_texel(grid, vec2<f32>(-frac.x, -frac.y), dims), 0).xy;
    let c10 = textureLoad(moments, arp_shadow_texel(grid, vec2<f32>(wx.x, -frac.y), dims), 0).xy;
    let c01 = textureLoad(moments, arp_shadow_texel(grid, vec2<f32>(-frac.x, wy.y), dims), 0).xy;
    let c11 = textureLoad(moments, arp_shadow_texel(grid, vec2<f32>(wx.x, wy.y), dims), 0).xy;
    var pair = wx.x * (wy.x * c00 + wy.y * c01) + wx.y * (wy.x * c10 + wy.y * c11);
    let nearest = min(min(c00.x, c10.x), min(c01.x, c11.x));
    // E[d^2] >= E[d]^2 for any distribution, and the two averages are independent enough to
    // break it near a step edge; a negative variance would invert the bound below.
    if (pair.y < pair.x * pair.x) {
        pair.y = pair.x * pair.x;
    }
    return vec3<f32>(pair.x, pair.y, min(nearest, pair.x));
}

// The two-moment test on the blurred moment map the caller hands over: x is the mean
// window depth of the casters, y the mean of its square, so the variance is
// y - x*x and Chebyshev bounds the occluded fraction of a texel by
// variance / (variance + delta^2) for a receiver delta behind the mean.
//
// Both variance knobs do real work here. shadow_vsm_min_variance floors the variance: in
// a flat region the two moments agree to f32 precision, sigma2 comes out 0, and the bound
// then answers 0 for every receiver behind the mean -- a hard fully shadowed edge across a
// surface nothing is in front of. The floor keeps that region in the soft range the mode
// exists for. shadow_vsm_max_variance ceilings it, which is what stops a heavily blurred
// map from lighting the far side of a thin caster, and it is also the unit the blend below
// measures in.
//
// How far that ceiling reaches is set by the moments rather than by the parameter. Both
// lanes come from depths clamped into the 0..1 window (arp_shadow_moments_of), and both
// blur axes mix them with positive, renormalised weights, so m.g - m.r*m.r is a variance
// over a unit interval and cannot pass a quarter of it: a shadow_vsm_max_variance at or
// over 0.25 never cuts sigma2, because sigma2 is already at or below that number. Only
// the ramp below still reads the ceiling there, and it needs a receiver further than
// sqrt(ceiling) of window depth behind the mean to move a texel at all.
// ARP_SHADOW_VSM_SPAN is that sqrt's divide guard, not the edge of the reachable band:
// at 1.0e-6 it sits under every published stop, so no part of the row's range dies there.
// ShadowStage._report_variance states the same two facts on the frame lane.
//
// The bound is an upper bound rather than an estimate, and near an edge it is loose: a
// small delta pushes it toward 1, which is the halo VSM is known for and which makes a thin
// caster glow at its own silhouette. Past one sigma of the ceiling variance the answer is
// therefore ramped to 0 over the next sigma, which puts the core of the shadow back down;
// inside one sigma the bound is untouched.
fn arp_shadow_vsm(
    moments: texture_2d<f32>,
    grid: vec2<f32>,
    dims: vec2<f32>,
    params: ArpParams,
    receiver: f32
) -> f32 {
    let m = arp_shadow_moment_filter(moments, grid, dims);
    let mean = m.z;
    let min_variance = max(params.shadow_vsm_min_variance, 0.0);
    let max_variance = max(params.shadow_vsm_max_variance, min_variance);
    let sigma2 = clamp(m.y - m.x * m.x, min_variance, max_variance);
    let delta = receiver - mean;
    if (delta <= 0.0) {
        return 1.0;
    }
    let bound = sigma2 / (sigma2 + delta * delta);
    let sigmas = delta / sqrt(max(max_variance, ARP_SHADOW_VSM_SPAN));
    let beyond = clamp(sigmas - 1.0, 0.0, 1.0);
    return clamp(bound * (1.0 - beyond), 0.0, 1.0);
}

// ---------------------------------------------------------------------------
// The fade to no shadow
// ---------------------------------------------------------------------------

// 1.0 at or before fade.x, 0.0 at or after fade.y, linear between. A pair that does not
// increase is the block nobody packed: there is no range to fade across, so the answer is the
// unshadowed end of it everywhere, which is what makes "the shadow pass never ran" and "shadow
// is off" agree on every texel rather than on all but a millionth of one.
fn arp_shadow_fade_weight(shadow: ArpShadow, receiver: f32) -> f32 {
    let start = shadow.fade.x;
    let stop = shadow.fade.y;
    if (stop <= start + ARP_SHADOW_FADE_GUARD) {
        return 0.0;
    }
    return clamp((stop - receiver) / (stop - start), 0.0, 1.0);
}

// The side walls of the light volume, treated the way the far wall above treats its depth.
//
// A receiver outside the window answers 1.0 -- the map simply does not cover it -- and that is
// the right answer for the sky and for floor the light never reaches. It is the wrong *shape*
// of answer for a receiver just inside the border when a shadow happens to run up to it: the
// texel on the inside is dark and the texel on the outside is lit, so the edge of the map is
// drawn on the floor as a straight line, and a floor plane that is larger than the fitted volume
// (ground.size is a whole scene radius, the fit is capped by SHADOW_FIT_REACH_CAP) shows that
// line whether or not anything was cut. Releasing the shadow across the last
// ARP_SHADOW_EDGE_FADE of uv makes the same 1.0 arrive as a gradient instead of a boundary, so
// the worst a too small window can do is run out of shadow gradually.
//
// 1.0 at the centre, 0.0 on the border, linear between: multiplied into the shadow *amount* the
// way the depth fade is, so the value at the border is exactly the value outside it and the two
// answers cannot disagree by one step.
fn arp_shadow_edge_weight(uv: vec2<f32>) -> f32 {
    let nearest = min(min(uv.x, 1.0 - uv.x), min(uv.y, 1.0 - uv.y));
    return clamp(nearest / max(ARP_SHADOW_EDGE_FADE, 1.0e-6), 0.0, 1.0);
}

// ---------------------------------------------------------------------------
// The one public function
// ---------------------------------------------------------------------------

fn arp_shadow_visibility(
    shadow: ArpShadow,
    params: ArpParams,
    depth_map: texture_depth_2d,
    moments: texture_2d<f32>,
    map_sampler: sampler,
    world: vec3<f32>,
    normal: vec3<f32>
) -> f32 {
    // (1) Off answers first, before a single texture coordinate is computed, so "off" and
    // "the shadow pass never ran" cannot differ by one bit anywhere in the frame.
    if (params.shadow_enable == 0u) {
        return 1.0;
    }

    // A normal that points nowhere still has to bias somewhere: facing the light is the
    // one choice that adds no slope term and no offset direction of its own, which is the
    // behaviour a degenerate vertex normal asked for in arp_shade.wgsl.
    let light_dir = arp_shadow_light_dir(params);
    var n = light_dir;
    let nn = dot(normal, normal);
    if (nn > 1.0e-12) {
        n = normal / sqrt(nn);
    }

    // (2) The receiver sample is pushed along its own normal and re-projected, so the uv
    // moves with the depth. Then the window bias handles what a normal offset cannot: a
    // surface whose depth gradient is steep against the light axis.
    let shifted = world + n * arp_shadow_normal_offset(shadow);
    let p = arp_shadow_project(shadow, shifted);

    // (3) Outside the light volume, in every direction it can be outside. clip.w is 1 for
    // an orthographic light, so the first test also catches the all zero block -- a shadow
    // transform nobody packed -- and answers it the same way as "off".
    if (p.w <= ARP_SHADOW_W_GUARD) {
        return 1.0;
    }
    if (!arp_shadow_inside(p.xy)) {
        return 1.0;
    }
    // A receiver in front of the light-side wall has nothing between it and the light.
    if (p.z <= 0.0) {
        return 1.0;
    }

    let res = vec2<f32>(textureDimensions(depth_map, 0u));
    if (res.x < 1.0 || res.y < 1.0) {
        return 1.0;
    }
    let base = p.xy * res - vec2<f32>(0.5, 0.5);
    let receiver = p.z;
    let samples = min(max(params.shadow_samples, 1u), ARP_MAX_SAMPLES);
    let gradient = arp_shadow_gradient(n, light_dir);
    // The one place shadow.radius stops being a texel count: see ARP_SHADOW_RADIUS_REF. The
    // disk, its seeds and the tap count are untouched, so a frame that keeps the resolution and
    // faces the light keeps every bit of this picture.
    let radius = max(params.shadow_radius, 0.0) * (res.x / ARP_SHADOW_RADIUS_REF)
                 * arp_shadow_slope_spread(gradient);
    let bias = arp_shadow_bias_window(shadow, gradient);
    // Per surface point, not per screen texel: the pattern a tap loop rotates by is stable
    // while a surface holds still, which is what lets TAA average the residual instead of
    // boiling it, and the camera block is not this function's to reach for a frame counter.
    let seed = arp_hash3(world.x, world.y, world.z);

    var vis = 1.0;
    if (params.shadow_mode == ARP_SHADOW_VSM) {
        let dims = min(vec2<f32>(textureDimensions(moments)), res);
        // The moment grid is built from the moment map's own dimensions, not from `base`: the two
        // maps are allocated together and are the same edge in every shipped state, and a tap
        // grid expressed in the wrong one of the two would move the penumbra rather than fail.
        vis = arp_shadow_vsm(moments, p.xy * dims - vec2<f32>(0.5, 0.5), dims, params, receiver);
    } else if (params.shadow_mode == ARP_SHADOW_PCSS) {
        vis = arp_shadow_pcss(depth_map, shadow, params, samples, base, res, radius,
                              receiver, bias, seed);
    } else {
        vis = arp_shadow_pcf(depth_map, samples, base, res, radius, receiver - bias, seed);
    }

    // (4) Dissolve the term across ArpShadow.fade, then make the answer safe.
    //
    // The band test is written as two negated compares joined by AND because that is the
    // only shape that keeps a legitimate 0.0 (a fully shadowed texel, which is what the
    // whole mode exists to produce) while still catching the one input that cannot be
    // ordered at all: a NaN fails >= 0.0 AND fails <= 1.0, so it is the only value that
    // takes the early return. A single negated compare would have been the obvious way to
    // reject a NaN and would have erased every hard shadow in the frame, so it stays out.
    // Everything above this line already lands inside [0, 1], so the clamp is a formality
    // for a value that came from an out of range texture load; the builder's clear to
    // window 1.0 is what keeps it from being needed in practice.
    vis = 1.0 - (1.0 - vis) * arp_shadow_fade_weight(shadow, receiver);
    if (!(vis >= 0.0) && !(vis <= 1.0)) {
        return 1.0;
    }
    // (4b) The floor a real light leaves in a shadow.
    //
    // A directional light with one radiance value has no extent, so the physically exact answer for
    // a fully occluded texel is 0.0 -- and the frame is not a physically exact camera. The shipped
    // rig lights with a hemisphere ambient as well (light.ambient_intensity), and a visibility of
    // exactly zero takes the DIRECT term away entirely, which is what turns a cast shadow into a
    // black plate: every leaf, branch and floor texel under the canopy loses the only term with a
    // hue in it and reads as the background ramp. Measured on the reference bake at the shipped
    // defaults -- the ground plate crop, cache/shadow/out/crops/*_C_default_plate.png, luminance
    // read back over the source texels -- the plate sat at 19.4 min and 20.4 at p5 against a lit
    // ground reaching 106, and the floor lifted them to 27.3 and 27.4 while leaving p95 at 106.14
    // unchanged: the dark end moved and the bright end did not, which is a floor and not a wash.
    // A small floor keeps a fraction of the light direction in the shadow -- which is what a
    // skylit, non-point sun actually does -- without letting the shadow lift off the receiver.
    // It sits after the band test rather than inside it, so the 0.0 above is still a legal, still
    // still-checked answer; it sits before the edge release, so a receiver the volume lets go of
    // still reaches 1.0 exactly, and "shadow off" and "the pass never ran" stay bit identical.
    vis = max(vis, ARP_SHADOW_FLOOR);
    // (5) Release the term across the last band of map uv, so the border of the light volume is
    // not a straight edge drawn on the floor. Both factors multiply the same shadow amount, so
    // the order against the depth fade above changes nothing: the product is what the receiver
    // sees. It sits after the band test because a uv that was not finite never reached here --
    // step (3) returns for anything outside [0, 1] -- so this line can only scale a value already
    // known to be ordered, and the clamp stays the last word.
    vis = 1.0 - (1.0 - vis) * arp_shadow_edge_weight(p.xy);
    return clamp(vis, 0.0, 1.0);
}
