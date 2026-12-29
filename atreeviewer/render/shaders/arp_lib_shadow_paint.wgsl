// arp_lib_shadow_paint.wgsl -- shadow projection, bias and filtering as pure functions
// (owner dev4, ARP section 14 of the pipeline spec).
//
// ZERO bindings and ZERO entry points, deliberately: arp_shadow.wgsl (the prepass
// that paints the map) and dev3's arp_shade.wgsl (the shading pass that samples it)
// both include this file, and wgpu concatenates an include chain into one module, so
// a single @group/@binding declaration here would be a duplicate definition in the
// shading pass and the module would not compile. Every texture and every matrix is
// therefore an ARGUMENT -- WGSL allows a texture or a sampler as a function parameter
// exactly for this shape of reuse -- and the caller owns the binding.
//
// usage: a pass that reads the map binds the block and the textures as
//   @group(0) @binding(2) var<uniform> ArpShadowBlock: ArpShadow;  // arp_abi.wgsl
//   @group(3) @binding(0) var ShadowDepthMap: texture_depth_2d;    // shadow_depth
//   @group(3) @binding(1) var ShadowMomentMap: texture_2d<f32>;    // shadow_moments, rg16float
// and calls arp_shadow_sample(), or one of the three filter entries directly.
//
// The three filters, and why each is shaped the way it is:
//
//   pcf   a fixed Vogel disk of bilinear depth compares. The disk is computed from
//         the tap index instead of a table so any sample count from 4 to 32 lands on
//         a uniform coverage of the unit disk rather than on a truncated table.
//   pcss  searches the same disk for blockers, averages their depth, and grows the
//         kernel by the penumbra estimate of a penumbra. It needs a LINEAR depth
//         buffer to reason about distances, which an orthographic light volume gives
//         for free -- the stored window depth is proportional to the distance from
//         the light plane -- so no near/far un-projection is needed anywhere here.
//   vsm   stores (d, d*d), blurs it separably and reads it back as twice the one-sided Gaussian
//         tail of that moment pair behind its mean. The variance ceiling bounds how wide a depth
//         band one texel may smear the light across; a receiver in front of every tap answers fully
//         lit, see arp_shadow_vsm_visibility().
//
// Machine constraints this file obeys, all from SPEC section 0, all re-verified:
//   * no textureGather -- naga rejects it, so every tap is a textureLoad.
//   * no comparison sampler on a depth texture -- the 4 taps of the bilinear filter
//     are compared by hand, which is also what lets a tap outside the map read as
//     "lit" instead of relying on border clamp mode of a depth sampler.
//   * rg16float cannot be a storage texture -- the moment blur is a render pass, not
//     a compute pass, and the moment map is sampled with textureLoad.
//
// Depth convention. The light projection built here is the WebGPU window: a stored
// depth of 0 is the near plane of the light volume and 1 is the far plane. A depth
// attachment that was cleared and never written therefore holds 1.0, meaning "the
// far wall of the volume", which compares as LIT against any receiver in front of
// it -- an empty shadow map shadows nothing, which is what makes the enable switch a
// pure no-op. The moment map needs the same property by hand, so its clear value is
// (1, 1), and arp_shadow_moments_of() is the only place that turns a depth into a
// moment pair.

// ---------------------------------------------------------------------------
// Light projection
// ---------------------------------------------------------------------------

// The most stable coordinate axis for building a light basis around a direction.
// Named differently from common.wgsl's ortho_axis() because arp_shade.wgsl includes
// both files and a second definition of the same name would not compile.
fn arp_shadow_hint_axis(n: vec3<f32>) -> vec3<f32> {
    let a = abs(n);
    if (a.x <= a.y && a.x <= a.z) {
        return vec3<f32>(1.0, 0.0, 0.0);
    }
    if (a.y <= a.z) {
        return vec3<f32>(0.0, 1.0, 0.0);
    }
    return vec3<f32>(0.0, 0.0, 1.0);
}

// World -> light rotation, as three ROWS: x is the light's right, y is its up and z
// points back toward the light. ``light_dir`` is the surface -> light direction, the
// same vector ArpParams.light_dir carries, so the light looks along -light_dir and a
// surface whose light-space z is more negative is farther from the light.
//
// The handedness is fixed by the axis pick, not by the input, so a light that moves
// across a pole does not roll the map by 180 degrees between two frames.
fn arp_shadow_light_basis(light_dir: vec3<f32>) -> mat3x3<f32> {
    let back = normalize(light_dir);
    let hint = arp_shadow_hint_axis(back);
    let right = normalize(cross(hint, back));
    let up = cross(back, right);
    return mat3x3<f32>(
        vec3<f32>(right.x, up.x, back.x),
        vec3<f32>(right.y, up.y, back.y),
        vec3<f32>(right.z, up.z, back.z)
    );
}

// Light space -> clip for an orthographic volume of half size ``extent``.
//
// ``near`` and ``far`` are LIGHT AXIS coordinates of the two walls of the volume, measured
// from the volume centre along the light direction. The light axis GROWS toward the light
// (it is the third row of arp_shadow_light_basis, which is light_dir itself), so the wall
// the light hits first has the larger value: a caller building a volume centred on the
// scene passes near = +extent and far = -extent, and near > far is required, not a typo.
//
// The window depth then maps near -> 0 and far -> 1, growing away from the light, which is
// the sense a WebGPU depth attachment stores in and the sense every compare below works in.
// Column major, as every WGSL matrix is: the depth mapping is row 2, which the helpers
// recover from columns 2 and 3, so the world/unit scale never needs its own lane.
fn arp_shadow_ortho(extent: f32, near: f32, far: f32) -> mat4x4<f32> {
    let half = max(extent, 1.0e-6);
    let span = max(near - far, 1.0e-6);
    return mat4x4<f32>(
        vec4<f32>(1.0 / half, 0.0, 0.0, 0.0),
        vec4<f32>(0.0, 1.0 / half, 0.0, 0.0),
        vec4<f32>(0.0, 0.0, -1.0 / span, 0.0),
        vec4<f32>(0.0, 0.0, near / span, 1.0)
    );
}

// The full world -> shadow-map clip matrix, which is ArpShadow.light_view_proj.
// ``center`` is the scene centre the volume is built around and ``extent`` is its
// half size in world units, so the volume is a square of 2*extent on a side.
fn arp_shadow_light_matrix(
    light_dir: vec3<f32>,
    center: vec3<f32>,
    extent: f32,
    near: f32,
    far: f32
) -> mat4x4<f32> {
    let basis = arp_shadow_light_basis(light_dir);
    let proj = arp_shadow_ortho(extent, near, far);
    // view = translate by -center then rotate into the light basis, written as one
    // 4x4 so the caller passes nothing but the matrix around.
    let rot = mat4x4<f32>(
        vec4<f32>(basis[0], 0.0),
        vec4<f32>(basis[1], 0.0),
        vec4<f32>(basis[2], 0.0),
        vec4<f32>(vec3<f32>(0.0, 0.0, 0.0), 1.0)
    );
    let to_center = mat4x4<f32>(
        vec4<f32>(1.0, 0.0, 0.0, 0.0),
        vec4<f32>(0.0, 1.0, 0.0, 0.0),
        vec4<f32>(0.0, 0.0, 1.0, 0.0),
        vec4<f32>(-center, 1.0)
    );
    return proj * (rot * to_center);
}

// Window depth of a world point under a light projection, without the perspective
// divide the point does not need in an orthographic volume. Kept separate from
// arp_abi.wgsl's arp_ndc_depth(), which takes a view and a projection apart.
fn arp_shadow_window_depth(lvp: mat4x4<f32>, world: vec3<f32>) -> f32 {
    let clip = lvp * vec4<f32>(world, 1.0);
    return clip.z;
}

// Texel coordinates of a world point inside the map, in 0..1, with y flipped so that
// row 0 is the top of the texture the way every other ARP attachment is read.
fn arp_shadow_uv(lvp: mat4x4<f32>, world: vec3<f32>) -> vec2<f32> {
    let clip = lvp * vec4<f32>(world, 1.0);
    return vec2<f32>(clip.x * 0.5 + 0.5, 0.5 - clip.y * 0.5);
}

// Where a world point lands in the map: uv in xy, window depth in z. The single
// projection a caller needs before it can ask any of the filters a question.
fn arp_shadow_project(lvp: mat4x4<f32>, world: vec3<f32>) -> vec3<f32> {
    let clip = lvp * vec4<f32>(world, 1.0);
    return vec3<f32>(clip.x * 0.5 + 0.5, 0.5 - clip.y * 0.5, clip.z);
}

// True when a uv lies inside the map. A false answer means nothing was ever drawn
// there, so the caller should treat the point as unshadowed.
fn arp_shadow_inside(uv: vec2<f32>) -> bool {
    return uv.x >= 0.0 && uv.x <= 1.0 && uv.y >= 0.0 && uv.y <= 1.0;
}

// Window depth units per world unit along the light axis, read back out of the
// projection. It is the LENGTH of the depth row, not one of its components: the row is the
// light axis rotated into world space and scaled by -1/(near-far), and the rotation is
// orthonormal, so the magnitude of its xyz part is the scale for any light direction. A
// single component would read zero for a light whose axis is perpendicular to that
// component, which is exactly the noon sun case a viewer reaches most days.
fn arp_shadow_window_per_world(lvp: mat4x4<f32>) -> f32 {
    return length(vec3<f32>(lvp[0][2], lvp[1][2], lvp[2][2]));
}

// The two walls of the light volume as ``(near, far)`` light axis coordinates, recovered
// from the same two coefficients the window is built from: 1/|depth row| is the span and
// the row's translation term times that span is where the light side wall sits. x > y
// always, because the light axis grows toward the light.
//
// The pair is measured from the WORLD origin, not from the volume centre: the centre the
// matrix was built around is folded into the row's translation term and cannot be told
// apart from the wall position by reading the matrix alone. The span x - y is the depth of
// the volume and needs no centre, which is all arp_shadow_light_distance() takes from here.
fn arp_shadow_light_range(lvp: mat4x4<f32>) -> vec2<f32> {
    let scale = max(length(vec3<f32>(lvp[0][2], lvp[1][2], lvp[2][2])), 1.0e-6);
    let span = 1.0 / scale;
    let near = lvp[3][2] * span;
    return vec2<f32>(near, near - span);
}

// Distance from the light SIDE of the volume, in world units, for a window depth. A
// directional light has no source point to measure from, so the ratios that build a
// penumbra are taken from the near wall: window 0 sits on it, window 1 on the far wall,
// and the span between them is the depth of the volume. Measuring from the volume
// origin instead would put half the scene at a negative distance and the penumbra ratio
// would invert there.
fn arp_shadow_light_distance(lvp: mat4x4<f32>, window: f32) -> f32 {
    let range = arp_shadow_light_range(lvp);
    let span = max(range.x - range.y, 1.0e-6);
    return clamp(window, 0.0, 1.0) * span;
}

// ---------------------------------------------------------------------------
// Adaptive bias
// ---------------------------------------------------------------------------

// tan of the angle between the surface and the plane perpendicular to the light.
// A surface facing the light has slope 0, one grazing it has a large slope, and the
// depth it writes moves by about ``slope`` texels per texel it moves across the map,
// which is exactly the term a fixed bias has to grow with to stop self shadowing.
fn arp_shadow_depth_slope(normal: vec3<f32>, light_dir: vec3<f32>) -> f32 {
    let ndl = abs(dot(normalize(normal), normalize(light_dir)));
    let side = sqrt(max(1.0 - ndl * ndl, 0.0));
    return side / max(ndl, 1.0e-4);
}

// A receiver sample pushed along its own normal by ArpShadow.bias.z world units,
// which is the offset that keeps a shadow from crawling up a thin caster. Zero
// normal bias, or a zero normal, returns the point unchanged.
fn arp_shadow_shift_along_normal(
    world: vec3<f32>,
    normal: vec3<f32>,
    bias: vec4<f32>
) -> vec3<f32> {
    let squared = dot(normal, normal);
    if (squared <= 0.0) {
        return world;
    }
    return world + (normal * (bias.z / sqrt(squared)));
}

// The adaptive depth bias in WORLD units of light distance. Lanes 24 and 25 arrive in that
// unit already -- resolve_volume in advrender/shadow.py builds them as a number of map texels
// of depth at the volume's own texel size, and arp_lib_shadow.wgsl converts the same pair to
// window depth with its own arp_shadow_window_per_world, so the two libraries read one law.
// The texel enters that once, in the packer. Multiplying a bias lane by ArpShadow.bias.w here
// would apply it twice, so the compare would grow as the square of the map's coarseness;
// keeping the scene out of it is the point of the sizing, because a distance the fit and the
// framing decide is how one knob value came to read 3.65 map texels on one framing and 68.3 on
// another.
fn arp_shadow_bias_world(bias: vec4<f32>, slope: f32) -> f32 {
    return bias.x + bias.y * slope;
}

// The same bias in window depth units, ready to add to a receiver depth. The scale
// comes from the projection, so a wider light volume automatically gets a smaller
// depth bias for the same world offset.
fn arp_shadow_bias_depth(lvp: mat4x4<f32>, bias: vec4<f32>, slope: f32) -> f32 {
    return arp_shadow_bias_world(bias, slope) * arp_shadow_window_per_world(lvp);
}

// The linear ramp that lets a shadow dissolve before it reaches the end of the
// volume, from ArpShadow.fade = (near, far) in window depth. 1.0 inside the range,
// 0.0 at or past far, so anything drawn near the far wall stops being an occluder.
fn arp_shadow_fade(fade: vec4<f32>, window: f32) -> f32 {
    let start = max(fade.x, 0.0);
    let stop = max(fade.y, start + 1.0e-6);
    return clamp((stop - window) / (stop - start), 0.0, 1.0);
}

// ---------------------------------------------------------------------------
// Sampling helpers
// ---------------------------------------------------------------------------

// One tap of the disk: a Vogel spiral, uniform for any count, deterministic for any
// frame, and cheap enough that a variant with a folded constant sample count costs
// nothing extra. The result is a unit disk offset; the caller scales it by a radius.
fn arp_shadow_disk_tap(index: u32, count: u32) -> vec2<f32> {
    let n = f32(index) + 0.5;
    let total = max(f32(count), 1.0);
    let radius = sqrt(n / total);
    let angle = n * 2.39996323;
    return vec2<f32>(cos(angle), sin(angle)) * radius;
}

// The stored depth at one integer texel, or 1.0 outside the map: nothing was ever
// drawn there, so it cannot be an occluder. The same value a cleared attachment
// holds, which keeps the border and the empty case indistinguishable.
fn arp_shadow_store(tex: texture_depth_2d, coord: vec2i) -> f32 {
    let dims = vec2i(textureDimensions(tex));
    if (coord.x < 0 || coord.y < 0 || coord.x >= dims.x || coord.y >= dims.y) {
        return 1.0;
    }
    return textureLoad(tex, coord, 0);
}

// One bilinear-filtered compare: the four texels around uv are compared against the
// receiver depth and the results are blended by the bilinear weights. That is a
// 4 tap PCF with no comparison sampler and no textureGather, both of which naga
// refuses, and it is what makes radius 0 read as a hard edge rather than as noise.
fn arp_shadow_compare(tex: texture_depth_2d, uv: vec2<f32>, receiver: f32) -> f32 {
    let dims = vec2<f32>(textureDimensions(tex));
    let grid = uv * dims - vec2<f32>(0.5, 0.5);
    let base = vec2i(floor(grid));
    let frac = grid - vec2<f32>(base);
    var total = 0.0;
    for (var j: u32 = 0u; j < 2u; j = j + 1u) {
        for (var i: u32 = 0u; i < 2u; i = i + 1u) {
            let stored = arp_shadow_store(tex, base + vec2i(i32(i), i32(j)));
            let wx = select(1.0 - frac.x, frac.x, i == 1u);
            let wy = select(1.0 - frac.y, frac.y, j == 1u);
            total = total + wx * wy * select(0.0, 1.0, stored >= receiver);
        }
    }
    return clamp(total, 0.0, 1.0);
}

// ---------------------------------------------------------------------------
// pcf -- fixed kernel
// ---------------------------------------------------------------------------

// A fixed disk of ``samples`` bilinear compares spread over ``radius`` shadow texels.
// Radius 0 collapses to the single filtered tap, which is the hard shadow mask.
// Returns 1.0 for fully lit and 0.0 for fully shadowed.
fn arp_shadow_pcf(
    tex: texture_depth_2d,
    uv: vec3<f32>,
    radius: f32,
    samples: u32
) -> f32 {
    let res = max(f32(textureDimensions(tex).x), 1.0);
    let step = max(radius, 0.0) / res;
    if (step <= 0.0) {
        return arp_shadow_compare(tex, uv.xy, uv.z);
    }
    var total = 0.0;
    var used = 0.0;
    for (var i: u32 = 0u; i < ARP_MAX_SAMPLES; i = i + 1u) {
        if (i >= samples) {
            break;
        }
        let tap = arp_shadow_disk_tap(i, samples) * step;
        total = total + arp_shadow_compare(tex, uv.xy + tap, uv.z);
        used = used + 1.0;
    }
    if (used <= 0.0) {
        return arp_shadow_compare(tex, uv.xy, uv.z);
    }
    return clamp(total / used, 0.0, 1.0);
}

// ---------------------------------------------------------------------------
// pcss -- blocker search and a kernel that grows with the penumbra
// ---------------------------------------------------------------------------

// Search a wider disk for texels in front of the receiver and average their depth.
// Returns (mean window depth, blocker count); a count of 0 means the search found
// nothing in front of the receiver, which the caller reads as "no penumbra".
fn arp_shadow_blocker_search(
    tex: texture_depth_2d,
    uv: vec3<f32>,
    radius: f32,
    samples: u32,
    spread: f32
) -> vec2<f32> {
    let res = max(f32(textureDimensions(tex).x), 1.0);
    // The search reaches further than the filter by ``spread``; the params describe
    // shadow.blocker as both the width of the search and how much of the spread the
    // penumbra estimate keeps, so one number covers both and stays out of the ABI.
    let step = max(radius, 0.0) * max(spread, 1.0) / res;
    if (step <= 0.0) {
        return vec2<f32>(0.0, 0.0);
    }
    var total = 0.0;
    var found = 0.0;
    for (var i: u32 = 0u; i < ARP_MAX_SAMPLES; i = i + 1u) {
        if (i >= samples) {
            break;
        }
        let tap = arp_shadow_disk_tap(i, samples) * step;
        let stored = arp_shadow_store(tex, vec2i(floor((uv.xy + tap) * res - vec2<f32>(0.5, 0.5))));
        if (stored < uv.z) {
            total = total + stored;
            found = found + 1.0;
        }
    }
    if (found <= 0.0) {
        return vec2<f32>(0.0, 0.0);
    }
    return vec2<f32>(total / found, found);
}

// Penumbra radius in shadow texels, from the blocker depth. The classic estimate is
// w_pen = w_blocker * (receiver - blocker) / receiver, in DISTANCES from the light,
// which is why both values are pushed through arp_shadow_light_distance() first: the
// window depth has an offset, and a ratio taken on it would put the penumbra of a
// contact point at the full kernel width.
// ``blocker_depth`` is the window value, ``receiver_depth`` the biased window value.
fn arp_shadow_penumbra(
    lvp: mat4x4<f32>,
    blocker_depth: f32,
    receiver_depth: f32,
    radius: f32,
    spread: f32
) -> f32 {
    let blocker = arp_shadow_light_distance(lvp, blocker_depth);
    let receiver = arp_shadow_light_distance(lvp, receiver_depth);
    if (receiver <= 1.0e-6 || receiver <= blocker) {
        return 0.0;
    }
    let ratio = (receiver - blocker) / receiver;
    return max(radius, 0.0) * max(spread, 1.0) * clamp(ratio, 0.0, 1.0);
}

// Blocker search, penumbra estimate, then the pcf kernel at the estimated radius.
// A texel with no blocker in front of it is lit, and a texel whose blockers touch it
// gets the fixed kernel, so pcss and pcf agree exactly at a contact shadow.
fn arp_shadow_pcss(
    tex: texture_depth_2d,
    lvp: mat4x4<f32>,
    uv: vec3<f32>,
    radius: f32,
    samples: u32,
    spread: f32
) -> f32 {
    let found = arp_shadow_blocker_search(tex, uv, radius, samples, spread);
    if (found.y <= 0.0) {
        return 1.0;
    }
    let penumbra = arp_shadow_penumbra(lvp, found.x, uv.z, radius, spread);
    return arp_shadow_pcf(tex, uv, penumbra, samples);
}

// ---------------------------------------------------------------------------
// vsm -- moments, separable blur, two sided Chebyshev
// ---------------------------------------------------------------------------

// The pair written into the moment map for one depth. d and d*d, so a blur is a
// valid low pass over both and the variance comes out of the difference.
fn arp_shadow_moments_of(depth: f32) -> vec2<f32> {
    let d = clamp(depth, 0.0, 1.0);
    return vec2<f32>(d, d * d);
}

// A moment pair read back from the map: xy of an rg16float texel, which a cleared
// texel hands back as (1, 1) if the pass cleared it that way.
fn arp_shadow_moment_load(tex: texture_2d<f32>, coord: vec2i) -> vec2<f32> {
    let dims = vec2i(textureDimensions(tex));
    if (coord.x < 0 || coord.y < 0 || coord.x >= dims.x || coord.y >= dims.y) {
        return vec2<f32>(1.0, 1.0);
    }
    return textureLoad(tex, coord, 0).xy;
}

// One axis of the separable moment blur: a triangular kernel over ``radius`` texels
// along ``direction``, sampled at ``taps`` evenly spaced points including both ends.
// ``direction`` is a TEXEL step -- vec2(1,0) for the row pass, vec2(0,1) for the
// column pass -- and ``radius`` is in texels too, so the two multiply directly.
// A blurred moment pair is normalised as a pair: E[d] and E[d^2] must come from the
// same weights, or the variance it feeds the Chebyshev bound is meaningless.
fn arp_shadow_blur_axis(
    tex: texture_2d<f32>,
    coord: vec2i,
    radius: f32,
    direction: vec2<f32>,
    taps: u32
) -> vec2<f32> {
    let reach = max(radius, 0.0);
    if (reach <= 0.0) {
        return arp_shadow_moment_load(tex, coord);
    }
    // Below 2 taps the two ends are not both represented, and the kernel would be a
    // single sample no wider than the source texel.
    let count = clamp(taps, 2u, ARP_MAX_SAMPLES);
    let origin = vec2<f32>(coord);
    var total = vec2<f32>(0.0, 0.0);
    var weight_sum = 0.0;
    for (var i: u32 = 0u; i < ARP_MAX_SAMPLES; i = i + 1u) {
        if (i >= count) {
            break;
        }
        let t = 2.0 * f32(i) / max(f32(count) - 1.0, 1.0) - 1.0;
        let w = 1.0 - abs(t) + 0.05;
        let here = vec2i(floor(origin + direction * (t * reach) + vec2<f32>(0.5, 0.5)));
        total = total + w * arp_shadow_moment_load(tex, here);
        weight_sum = weight_sum + w;
    }
    if (weight_sum <= 0.0) {
        return arp_shadow_moment_load(tex, coord);
    }
    var mean = total / weight_sum;
    // Near a step edge the two independent averages can land off the moment curve.
    // d2 >= d1*d1 holds for any real distribution, so the pair is pushed back onto it
    // rather than letting a negative variance invert the bound below.
    if (mean.y < mean.x * mean.x) {
        mean.y = mean.x * mean.x;
    }
    return mean;
}

// Two sided Chebyshev bound on the LIT mass of a depth distribution with mean
// ``sigma``-squared variance, evaluated at a signed ``delta`` = receiver - mean.
// Returns (lower, upper):
//   delta > 0  the receiver is behind the mean stored depth. Cantelli bounds the
//              probability that a sample reaches it at all, so lit is at most
//              s2/(s2+delta^2) and there is no first moment bound from below.
//   delta <= 0 the receiver is nearer the light than the mean. The same inequality
//              bounds the SHADOWED mass, so lit is at least 1 - s2/(s2+delta^2) and
//              at most 1.
// The shading side takes the far side estimate and the NEAR side upper bound, which
// is what arp_shadow_vsm_visibility() does; the pair is exposed anyway because a
// contact shadow march wants the pessimistic half.
fn arp_shadow_chebyshev(sigma2: f32, delta: f32) -> vec2<f32> {
    let s2 = max(sigma2, 1.0e-9);
    let bound = s2 / (s2 + delta * delta);
    if (delta > 0.0) {
        return vec2<f32>(0.0, bound);
    }
    return vec2<f32>(1.0 - bound, 1.0);
}

// The band for one receiver depth against a moment pair, with the variance clamped
// into [min_variance, max_variance]. The floor keeps a perfectly flat region from
// dividing by nothing -- without it a flat lit plane would read as an infinitely
// sharp edge. The ceiling is the width limit: a thin caster whose blurred kernel
// spans a large depth range has a huge variance, and an unclamped one lets one texel
// smear light further than the caster is thick.
//
// The shipped visibility does not read this any more -- arp_shadow_vsm_visibility() answers the
// Gaussian tail, which sits under the far edge of the band everywhere -- and it stays because the
// band is what that claim is checked against, here and in tests/test_advrender_shadowlib.py, and
// because a contact shadow march wants the pessimistic half.
fn arp_shadow_vsm_bounds(
    moments: vec2<f32>,
    receiver: f32,
    min_variance: f32,
    max_variance: f32
) -> vec2<f32> {
    let mean = moments.x;
    let raw = moments.y - mean * mean;
    let floor_v = max(min_variance, 0.0);
    let ceil_v = max(max_variance, floor_v);
    let sigma2 = clamp(raw, floor_v, ceil_v);
    return arp_shadow_chebyshev(sigma2, receiver - mean);
}

// The lit fraction a moment pair implies at a receiver depth, as the tail of the Gaussian the pair
// pins down: Phi(-delta/sigma) for a receiver delta behind the mean, sigma the clamped standard
// deviation. Abramowitz & Stegun 7.1.26, the same polynomial and the same divide guard as
// arp_lib_shadow.wgsl's helper of the same name -- the two libraries are never concatenated into
// one module, and a probe that priced a different law than the frame shades with is exactly the
// instrument fault this lane opened with.
fn arp_shadow_gaussian_tail(value: f32, sigma: f32) -> f32 {
    let z = value / max(sigma, 1.0e-6);
    let x = abs(z) * 0.7071067811865476;
    let t = 1.0 / (1.0 + 0.3275911 * x);
    let poly = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741
        + t * (-1.453152027 + t * 1.061405429))));
    let near = 0.5 * poly * exp(-x * x);
    return select(near, 1.0 - near, z < 0.0);
}

// The visibility a shading pass multiplies the direct term by.
//
// On the far side the answer is twice the one-sided Gaussian tail of the moment pair, not
// Chebyshev's bound on it. The bound is an upper bound on the LIT mass, so taking it as the estimate
// is the brightest answer the two moments allow, and on a bimodal window (part caster, part the
// cleared far plane) it is loose in the direction that shows: measured against the depth map of the
// frame itself, it left 554 of 2563 fully shadowed ground texels at half light or brighter, where
// the doubled tail leaves 386 (mean leak 0.264 down to 0.168). The factor of two is what makes the
// doubled form rather than the plain Phi(-delta/sigma) the law here, and it is the near side below.
// The tail is never brighter than the bound either -- 2 * Phi(-x) < 1/(1+x^2) for x > 0 -- so this
// is a tightening, not a licence.
//
// Two things about that tail are load-bearing, and each is a picture the mode was reported for.
//
// The leak it closes is the bound's own looseness, not a wrong reference: swapping the bound for a
// tighter estimate while keeping the nearest-caster reference moves the measured leak not at all
// (0.2644 against 0.2649), which is what the instrument first said about this mode.
//
// It is doubled. The plain Phi(-delta/sigma) is the tighter estimate and scores better on the
// photographed ground (0.084 against 0.168), and it is not shipped, because it answers 0.5 wherever
// the receiver sits exactly at ``nearest`` -- and that is a surface the map holds as a caster, which
// is every leaf card, and the ground plane of tests/test_advrender_shadow.py's vsm case. Such a
// surface loses half its light for being itself in the map, which is the wash this mode was reported
// for in a new uniform. Twice the one-sided tail reaches 1.0 at that point continuously, so no tie
// has to be broken and no tolerance has to be tuned. The guard below states the same fact for a
// receiver in front of every tap; the rest of the acne is what the adaptive bias removes before this
// function is reached, which is why the bias is folded into ``receiver`` by the caller and not
// applied here. Measuring the tail from ``nearest`` rather than from the mean holds the tie too and
// is not the law, for the reason in arp_lib_shadow.wgsl: the min lane does not move under the blur.
// ``arp_shadow_vsm_bounds`` stays exposed as the band the tail is checked against, which is what
// tests/test_advrender_shadowlib.py does with it.
fn arp_shadow_vsm_visibility(
    moments: vec2<f32>,
    nearest: f32,
    receiver: f32,
    min_variance: f32,
    max_variance: f32
) -> f32 {
    let mean = moments.x;
    if (receiver <= nearest) {
        return 1.0;
    }
    let floor_v = max(min_variance, 0.0);
    let ceil_v = max(max_variance, floor_v);
    let sigma2 = clamp(moments.y - mean * mean, floor_v, ceil_v);
    return clamp(2.0 * arp_shadow_gaussian_tail(receiver - mean, sqrt(sigma2)), 0.0, 1.0);
}

// The full vsm lookup: load the (possibly blurred) moments around uv and bound the
// lit mass at the biased receiver depth.
fn arp_shadow_vsm(
    tex: texture_2d<f32>,
    uv: vec2<f32>,
    receiver: f32,
    min_variance: f32,
    max_variance: f32
) -> f32 {
    let res = vec2<f32>(textureDimensions(tex));
    let grid = uv * res - vec2<f32>(0.5, 0.5);
    let base = vec2i(floor(grid));
    let frac = grid - vec2<f32>(base);
    // Bilinear over the mean channel only would desynchronise the two moments, so
    // the pair is interpolated together: both channels come from the same four taps.
    var m = vec2<f32>(0.0, 0.0);
    var nearest = 1.0;
    for (var j: u32 = 0u; j < 2u; j = j + 1u) {
        for (var i: u32 = 0u; i < 2u; i = i + 1u) {
            let wx = select(1.0 - frac.x, frac.x, i == 1u);
            let wy = select(1.0 - frac.y, frac.y, j == 1u);
            let tap = arp_shadow_moment_load(tex, base + vec2i(i32(i), i32(j)));
            m = m + (wx * wy) * tap;
            // The same four taps give the nearest caster depth, which is what
            // arp_lib_shadow.wgsl's arp_shadow_moment_filter() returns as its third lane and what
            // the guard below reads. The tail itself stays measured from the interpolated mean, so
            // the blur pass and the variance lanes are what set the penumbra.
            nearest = min(nearest, tap.x);
        }
    }
    return arp_shadow_vsm_visibility(m, nearest, receiver, min_variance, max_variance);
}

// ---------------------------------------------------------------------------
// Self shadowing, measured from the map itself
// ---------------------------------------------------------------------------

// The largest window depth step to a 4 neighbour of one texel. On a flat surface this
// is the raster noise, and on a slanted one it is the surface's own gradient, which is
// the quantity the slope term of the bias exists to cover.
//
// It is exposed because a pass that has no surface normal at hand -- the ground plane,
// or a validation pass over the map -- still needs the same bias number, and because
// it is exactly what tests/test_advrender_shadow.py measures acne with.
fn arp_shadow_map_slope(tex: texture_depth_2d, coord: vec2i) -> f32 {
    let here = arp_shadow_store(tex, coord);
    var worst = abs(here - arp_shadow_store(tex, coord + vec2i(1, 0)));
    worst = max(worst, abs(here - arp_shadow_store(tex, coord + vec2i(-1, 0))));
    worst = max(worst, abs(here - arp_shadow_store(tex, coord + vec2i(0, 1))));
    worst = max(worst, abs(here - arp_shadow_store(tex, coord + vec2i(0, -1))));
    return worst;
}

// The adaptive bias for one texel, already in window depth units, from the map's own
// gradient. This is the identity that makes it agree with arp_shadow_bias_depth():
// a slope measured as window depth per texel is (world slope * scale), which is exactly
// the quantity bias.y is a world amount per, so the slope term needs no conversion here
// and only the constant term does -- and neither of them needs a texel factor here, because
// both lanes arrive in world units with the map's texel already applied once, in
// advrender/shadow.py (see arp_shadow_bias_world).
fn arp_shadow_texel_bias(tex: texture_depth_2d, shadow: ArpShadow, coord: vec2i) -> f32 {
    let scale = arp_shadow_window_per_world(shadow.light_view_proj);
    let constant = shadow.bias.x * scale;
    return constant + shadow.bias.y * arp_shadow_map_slope(tex, coord);
}

// Does a surface shadow itself here? The texel's own stored depth is taken as the
// receiver, pushed back by the adaptive bias, and the filter runs at the given radius.
// A value below 1 is acne: the map found an occluder in front of the very surface it
// was painted from. Radius 0 makes it a bare compare and hides nothing, which is why
// the metric is reported at the radius a frame actually uses.
fn arp_shadow_self_shadow(
    tex: texture_depth_2d,
    shadow: ArpShadow,
    coord: vec2i,
    radius: f32,
    taps: u32
) -> f32 {
    let dims = max(f32(textureDimensions(tex).x), 1.0);
    let stored = arp_shadow_store(tex, coord);
    let receiver = stored - arp_shadow_texel_bias(tex, shadow, coord);
    let centre = (vec2<f32>(f32(coord.x), f32(coord.y)) + vec2<f32>(0.5, 0.5)) / dims;
    return arp_shadow_pcf(tex, vec3<f32>(centre, receiver), radius, taps);
}

// ---------------------------------------------------------------------------
// Dispatcher
// ---------------------------------------------------------------------------

// One call, whichever filter the pass was built for. ``mode`` is a shadow.mode code
// (ARP_SHADOW_PCF, ARP_SHADOW_PCSS or ARP_SHADOW_VSM from arp_abi.wgsl), so a caller
// that specialises its pipeline at compile time on the same constant can call the
// matching filter above directly and let the linker drop this one.
//
// ``depth`` reads the depth map, ``moments`` the moment map; a pass that has only one
// of the two binds a dummy for the other, since only the selected branch touches it.
// ``shadow`` is the ArpShadow block and supplies the projection, the fade and the
// bias lanes. ``min_variance``/``max_variance`` come from ArpParams lanes 44 and 45
// rather than from ArpShadow.spare, which arp_abi.wgsl documents as all zero and
// dev4 does not repurpose: a pass that samples vsm binds ArpParams anyway for
// shadow.radius and shadow.samples.
fn arp_shadow_sample(
    mode: u32,
    shadow: ArpShadow,
    depth: texture_depth_2d,
    moments: texture_2d<f32>,
    world: vec3<f32>,
    normal: vec3<f32>,
    light_dir: vec3<f32>,
    radius: f32,
    samples: u32,
    spread: f32,
    min_variance: f32,
    max_variance: f32
) -> f32 {
    let lvp = shadow.light_view_proj;
    let bias = shadow.bias;
    let slope = arp_shadow_depth_slope(normal, light_dir);
    // The sample point leaves the surface along its normal first, then the depth
    // bias grows with how obliquely the light meets it.
    let shifted = arp_shadow_shift_along_normal(world, normal, bias);
    let projection = arp_shadow_project(lvp, shifted);
    let receiver = projection.z - arp_shadow_bias_depth(lvp, bias, slope);
    if (!arp_shadow_inside(projection.xy)) {
        return 1.0;
    }
    let lit_by_distance = arp_shadow_fade(shadow.fade, projection.z);
    var visibility = 1.0;
    if (mode == ARP_SHADOW_VSM) {
        visibility = arp_shadow_vsm(
            moments,
            projection.xy,
            receiver,
            min_variance,
            max_variance
        );
    } else if (mode == ARP_SHADOW_PCSS) {
        visibility = arp_shadow_pcss(depth, lvp, vec3<f32>(projection.xy, receiver), radius, samples, spread);
    } else {
        visibility = arp_shadow_pcf(depth, vec3<f32>(projection.xy, receiver), radius, samples);
    }
    // The fade is a multiplier, not a branch: at the far wall the shadow has already
    // left the volume and a hard cut would show as a seam across the ground plane.
    return clamp(visibility * lit_by_distance + (1.0 - lit_by_distance), 0.0, 1.0);
}
