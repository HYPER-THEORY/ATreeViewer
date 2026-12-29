// arp_ao.wgsl -- ambient occlusion and contact shadow entries for ARP (owner dev2).
//
// Entry points (all compute, and all single-sample: ARP never touches an MSAA
// attachment, and the one msaa_sample_count probe in render/device.py stays the only
// sample-count question in the repository):
//
//   cs_gtao         GTAO: tangent-plane march over the depth buffer in screen
//                   space, Hi-Z accelerated, writes ao_gtao.r
//   cs_contact      contact shadow: short march along the frustum ray toward the
//                   forward axis, writes ao_contact.r
//   cs_dfao_build chain (six dispatches, one pass, task-arp2d):
//                   cs_dfao_init / cs_dfao_seed / cs_dfao_sweep_fwd_ab /
//                   cs_dfao_sweep_fwd_ba / cs_dfao_sweep_bwd_ab / cs_dfao_encode
//                   build the DFAO distance field from the merged streams' own
//                   triangles (mesh sheets and voxel cells) plus the box-only
//                   records, and write dfao_field (rgba8unorm 3D)
//   cs_dfao_sample  sphere-trace the DFAO volume with the box the receiver's own
//                   draw contributed excluded by identity, writes ao_dfao.r
//
// Resolution: every entry runs at frame resolution -- one texel in, one lane value
// out. The crevice either march is paid for is two to eight texels wide, so a lane
// that answers a block once and lifts the answer back loses the contact band it
// exists to draw, which is measured rather than assumed (see the header of
// cs_gtao). What the composite sees is one full-resolution texture per lane holding
// one scalar in .r.
//
// Include chain (SPEC section 14): arp_abi.wgsl, arp_lib_hiz.wgsl, common.wgsl,
// then this file, concatenated in that order by render/advrender/loader.py:
//
//   module_for(device, "arp_ao", ("arp_lib_hiz", "common"))
//
// common.wgsl is in the chain because the contract pins it (and an AO pass must
// never drift from the shared color-space helpers); nothing in this file calls it.
//
// ---------------------------------------------------------------------------
// Dependencies on arp_lib_hiz.wgsl (dev4). This file CALLS the two functions
// below and nothing else from that library; the main agent reconciles the names
// at merge (INTEGRATION: "dev5 arp_ao include list vs dev4 arp_lib_hiz march
// signatures"). Semantics this file assumes:
//
//   fn arp_hiz_min_depth(hiz: texture_2d<f32>, hz: ArpHiZ,
//                        uv: vec2<f32>, level: u32) -> f32
//     Linear eye depth (positive distance from the camera plane, the value
//     arp_eye_depth returns) of the NEAREST geometry inside the 2^level texel
//     square footprint that contains uv. uv is 0..1 screen space. A footprint
//     with no geometry answers with the far-plane eye depth, so a caller that
//     asks "is anything nearer than me" skips empty regions for free.
//
//   fn arp_hiz_max_depth(hiz: texture_2d<f32>, hz: ArpHiZ,
//                        uv: vec2<f32>, level: u32) -> f32
//     Same footprint, FARTHEST geometry; empty answers the far-plane depth.
//
// The pyramid is built by dev4's arp_hiz.wgsl entry point (SPEC section 5 step
// 4) from the ARP depth buffer; this file only reads it.
// ---------------------------------------------------------------------------
// Machine facts this file obeys (SPEC section 0, re-verified in this worktree):
//   * no textureGather anywhere: every neighbour fetch is a textureLoad.
//   * no texture atomics; nothing here needs them.
//   * wgpu on this device rejects read-write storage access on rgba16float, so
//     each AO effect writes its OWN write-only target and carries its scalar in
//     the .r lane. The packed ao.r/.g/.b single texture of SPEC section 5.1 is
//     replaced by ao_gtao / ao_dfao / ao_contact (the composite in
//     arp_post.wgsl applies the same fixed rule; render/advrender/ao.py owns
//     the target key list).
//   * r8unorm cannot carry STORAGE_BINDING on this device (texture creation is
//     refused), so dfao_field is rgba8unorm in 3D and only its .r lane is used.
//   * every sample loop is bounded by the ARP_MAX_SAMPLES / ARP_MAX_STEPS
//     constants from arp_abi.wgsl and breaks on the configured count, because a
//     WGSL loop bound has to be a constant expression.
// ---------------------------------------------------------------------------
// Sampling pattern: every per-frame rotation is arp_r1 (the golden-ratio low
// discrepancy sequence in arp_abi.wgsl) indexed by the camera block's frame
// counter. There is no global RNG and no temporal noise texture: the same camera,
// size and frame index produce the same picture, and TAA converges the residual
// per-pixel noise.
// ---------------------------------------------------------------------------
// Composite rule (SPEC section 5.4, restated because both files must agree):
// a texel's occlusion is min(gtao, dfao) * contact, each absent term being 1.
// It is applied in arp_post.wgsl's cs_composite against these three textures and
// nowhere else -- THIS FILE COMPOSES NOTHING.

@group(0) @binding(0) var<uniform> arp_ao_cam: ArpCamera;
@group(0) @binding(1) var<uniform> arp_ao_par: ArpParams;
@group(0) @binding(3) var<uniform> arp_ao_hz: ArpHiZ;

// group 3: this pass's input textures; group 4: this pass's storage output.
@group(3) @binding(0) var arp_ao_vis: texture_2d<u32>;
@group(3) @binding(1) var arp_ao_depth: texture_depth_2d;
@group(3) @binding(2) var arp_ao_hiz: texture_2d<f32>;

@group(4) @binding(0) var arp_ao_out: texture_storage_2d<rgba16float, write>;

// The far-plane eye depth: the value an empty Hi-Z footprint answers with.
fn arp_ao_far(cam: ArpCamera) -> f32 {
    return max(cam.depth_range.y, cam.depth_range.x + 1.0e-4);
}

fn arp_ao_axis_depth(coord: vec2i, off: vec2i) -> f32 {
    let size = vec2i(i32(arp_ao_cam.screen.x), i32(arp_ao_cam.screen.y));
    let c = clamp(coord + off, vec2i(0, 0), size - vec2i(1, 1));
    return textureLoad(arp_ao_depth, c, 0);
}

// World-space surface normal of a hit texel. The analytic ground plane has a
// constant normal (the shipped assets are Y-up, render/camera_util.DEFAULT_UP);
// every other surface is rebuilt from central differences of the depth buffer,
// because ARP has no normal G-buffer. A neighbour that is sky mirrors the other
// side instead of feeding a far-plane value into the cross product.
fn arp_ao_world_normal(cam: ArpCamera, coord: vec2i, vis: vec4u,
                       depth0: f32) -> vec3<f32> {
    if (arp_is_ground(vis)) {
        return vec3<f32>(0.0, 1.0, 0.0);
    }
    var dl = arp_ao_axis_depth(coord, vec2i(-1, 0));
    var dr = arp_ao_axis_depth(coord, vec2i(1, 0));
    var du = arp_ao_axis_depth(coord, vec2i(0, -1));
    var dv = arp_ao_axis_depth(coord, vec2i(0, 1));
    if (dl >= 1.0 - 1.0e-6) { dl = dr; }
    if (dr >= 1.0 - 1.0e-6) { dr = dl; }
    if (du >= 1.0 - 1.0e-6) { du = dv; }
    if (dv >= 1.0 - 1.0e-6) { dv = du; }
    let pl = arp_world_from_depth(cam, coord + vec2i(-1, 0), dl);
    let pr = arp_world_from_depth(cam, coord + vec2i(1, 0), dr);
    let pu = arp_world_from_depth(cam, coord + vec2i(0, -1), du);
    let pv = arp_world_from_depth(cam, coord + vec2i(0, 1), dv);
    let to_eye = cam.eye.xyz - arp_world_from_depth(cam, coord, depth0);
    var n = cross(pr - pl, pv - pu);
    if (dot(n, n) < 1.0e-14) {
        // Flat or degenerate neighbourhood: face the camera, the only answer
        // that leaves the slice test finite.
        if (dot(to_eye, to_eye) < 1.0e-12) {
            return vec3<f32>(0.0, 0.0, 1.0);
        }
        return normalize(to_eye);
    }
    n = normalize(n);
    if (dot(n, to_eye) < 0.0) {
        n = -n;
    }
    return n;
}

// "Ground Receives AO" (params flag lane 3) is this pass's own decision, not the
// composite's. The plane has no material row and no normal of its own beyond the up
// vector above, so the only place that knows a texel is the analytic plane is here,
// where the visibility id is already loaded: with the flag off a plane texel answers
// "nothing between me and the sky" and the lane stores the identity of the composite
// rule for it, while the plane keeps its shading, its shadow term, and any occlusion it
// casts onto the assets above it. Done here rather than in arp_post.wgsl because the
// composite reads no visibility texture -- binding one to gate a term the producing pass
// could have skipped outright would cost a binding and a second copy of the rule.
fn arp_ao_ground_exempt(par: ArpParams, vis: vec4u) -> bool {
    return par.ground_ao == 0u && arp_is_ground(vis);
}

// View-space rebuild of a hit texel: world and view position, eye depth,
// normals, uv.
struct ArpAoSurface {
    world: vec3<f32>,
    view: vec3<f32>,        // view space; the camera looks down -Z
    eye: f32,               // positive distance from the camera plane
    normal_w: vec3<f32>,
    normal_v: vec3<f32>,
    uv: vec2<f32>,
};

fn arp_ao_surface(cam: ArpCamera, coord: vec2i) -> ArpAoSurface {
    var s: ArpAoSurface;
    let window = textureLoad(arp_ao_depth, coord, 0);
    s.eye = arp_eye_depth(cam.depth_range.x, arp_ao_far(cam), window);
    s.world = arp_world_from_depth(cam, coord, window);
    let view4 = cam.view * vec4<f32>(s.world, 1.0);
    s.view = view4.xyz;
    let vis = textureLoad(arp_ao_vis, coord, 0);
    s.normal_w = arp_ao_world_normal(cam, coord, vis, window);
    let nv = (cam.view * vec4<f32>(s.normal_w, 0.0)).xyz;
    if (dot(nv, nv) < 1.0e-14) {
        s.normal_v = vec3<f32>(0.0, 0.0, 1.0);
    } else {
        s.normal_v = normalize(nv);
    }
    s.uv = (vec2<f32>(f32(coord.x), f32(coord.y)) + vec2<f32>(0.5, 0.5))
        * vec2<f32>(cam.screen.z, cam.screen.w);
    return s;
}

// The texel a march position lands on, clamped to the viewport. The uv a march
// produces is the same convention arp_ao_surface reads a coord with (uv.y = 0 is
// the first depth row), so the inverse is a plain scale. Texel c covers the
// screen span [c, c + 1), so a truncated uv is the containing texel.
fn arp_ao_march_coord(cam: ArpCamera, uv: vec2<f32>) -> vec2i {
    let size = vec2i(i32(cam.screen.x), i32(cam.screen.y));
    return clamp(vec2i(i32(uv.x * cam.screen.x), i32(uv.y * cam.screen.y)),
        vec2i(0, 0), size - vec2i(1, 1));
}

// The window depth at the exact texel a march position lands on. Sky reads as
// 1.0, the same convention arp_ao_world_normal uses for a far neighbour.
fn arp_ao_march_window(cam: ArpCamera, uv: vec2<f32>) -> f32 {
    return textureLoad(arp_ao_depth, arp_ao_march_coord(cam, uv), 0);
}

// The mip whose footprint is at least `texels` wide, clamped to the built chain.
// The answer is ceil(log2(texels)) and nothing else, so it is read off the leading
// zero count of the rounded-up span rather than walked: this sits inside both
// marches, where the walk cost sixteen compares per body to reach a footprint that
// a slice asks for again and again.
fn arp_ao_level_for(texels: f32, hz: ArpHiZ) -> u32 {
    if (texels <= 1.0) {
        return 0u;
    }
    let span = max(ceil(texels), 2.0);
    let levels = max(u32(hz.size.z), 1u);
    return min(32u - countLeadingZeros(u32(span) - 1u), levels - 1u);
}

// World units per screen texel at a given eye depth.
fn arp_ao_texel_world(cam: ArpCamera, eye: f32) -> vec2<f32> {
    let p00 = abs(cam.proj[0][0]);
    let p11 = abs(cam.proj[1][1]);
    let e = max(eye, 1.0e-4);
    return vec2<f32>(
        e / max(p00, 1.0e-4) / cam.screen.x,
        e / max(p11, 1.0e-4) / cam.screen.y
    );
}

// How far out along the tangent plane the first slice step lands, as a fraction
// of gtao_radius. This only drops the first half-step, whose projection is still
// inside the query texel's own footprint and so reads the surface it stands on.
// The self-occlusion that used to be held off by skipping a quarter of the radius
// is now rejected per sample by ARP_GTAO_SLOPE below, which keeps the near-field
// crevice structure that a hard skip threw away together with the speckle.
const ARP_GTAO_MARCH_START: f32 = 0.05;

// Slope of the distance-scaled self-occlusion margin: an occluder found a
// `lateral` distance along the tangent plane must rise above it by at least
// ARP_GTAO_SLOPE * lateral on top of the texel-scale base. A depth-only estimator
// reads this canopy's alpha-clipped petal cards as relief that wobbles by a
// fraction of a texel, and that normal error grows the further the march strays,
// so a shallow apparent horizon at any real distance is the surface's own noise,
// not a neighbour. Demanding a minimum elevation angle (the atan of this slope)
// rejects that widening noise cone while a genuine crevice wall, which rises
// steeply, survives at every distance. Mirrors the slope term of the shadow bias.
const ARP_GTAO_SLOPE: f32 = 0.5;

// ---------------------------------------------------------------------------
// cs_gtao -- GTAO
//
// Reads: visibility, depth, the Hi-Z pyramid. Writes: ao_gtao.r (1.0 for sky and
// for pixels with no occluder). For gtao_samples directions around a per-pixel
// per-frame R1 rotation, the pixel's tangent plane is marched out to
// gtao_radius * scene radius in screen space; each sample asks the pyramid for
// the NEAREST geometry inside a footprint that grows with the march as a skip
// test, then reads the exact depth of the texel it landed on. A surface that
// pokes in front of the tangent plane at its own lateral offset is an occluder;
// its horizon angle, decayed linearly with distance and raised by gtao_scale, is
// the max over the slice. Measuring the offset in front of the plane at the
// occluder's own position is what keeps a tilted surface from occluding itself.
// The slice mean is the hemisphere estimate; gtao_power is the final exponent,
// so the value is monotone in both knobs: a bigger radius only ever admits more
// (and nearer-weighted) occluders, and the exponent acts on a [0,1] base. The
// slice starts just past the query texel (ARP_GTAO_MARCH_START) and rejects a
// sample whose apparent horizon is shallower than ARP_GTAO_SLOPE * lateral: a
// depth-only estimator cannot tell an occluder from the surface it stands on, and
// this alpha-card canopy's own relief wobbles enough to book itself as shadow. The
// slope margin scales with how far the march has strayed because that normal error
// grows with distance, so it drops the petal speckle without the hard near-field
// skip that used to erase the crevice structure the product needs to carry. The
// march terminates a slice once it is saturated -- scale_cap bounds every
// remaining tap and the slice keeps a max, so a slice at the cap cannot move.
// It used to stop on the next step's decay instead; that bound is not a bound
// (see the note at the break). An empty footprint costs one compare because the
// pyramid answers with the far plane (skip empty regions).
// ---------------------------------------------------------------------------
@compute @workgroup_size(8, 8, 1)
fn cs_gtao(@builtin(global_invocation_id) gid: vec3<u32>) {
    let cam = arp_ao_cam;
    let par = arp_ao_par;
    let out_size = vec2u(textureDimensions(arp_ao_out));
    if (gid.x >= out_size.x || gid.y >= out_size.y) {
        return;
    }
    let coord = vec2i(i32(gid.x), i32(gid.y));
    let vis = textureLoad(arp_ao_vis, coord, 0);
    if (!arp_is_hit(vis)) {
        // Sky: nothing to shade and nothing to march over.
        textureStore(arp_ao_out, coord, vec4<f32>(1.0, 1.0, 1.0, 1.0));
        return;
    }
    if (arp_ao_ground_exempt(par, vis)) {
        textureStore(arp_ao_out, coord, vec4<f32>(1.0, 1.0, 1.0, 1.0));
        return;
    }
    let s = arp_ao_surface(cam, coord);
    let scene_r = max(cam.eye.w, 1.0e-4);
    let radius = max(par.gtao_radius * scene_r, 1.0e-5);
    let rot = arp_r1(u32(cam.jitter.z), arp_hash2(f32(coord.x), f32(coord.y)));
    let samples = min(max(par.gtao_samples, 1u), ARP_MAX_SAMPLES);
    let march_steps = 8u;
    // Every march is a projection of a point on the tangent plane, and the two
    // sides of a slice are the same point on the other side of it: the projected
    // clip position is linear in the march offset, so one multiply per slice gives
    // both sides as C0 +/- step * C1 instead of sixteen. The texel width at the
    // query depth, the pyramid's depth and the units of the self-occlusion margin
    // are per-texel constants too, so they leave the inner loop with it.
    let c0 = cam.proj * vec4<f32>(s.view, 1.0);
    let texel_x = max(arp_ao_texel_world(cam, s.eye).x, 1.0e-6);
    // The most any single tap can ever be worth: horizon is at most 1, the scale
    // clamp caps the product at min(gtao_scale, 1), and decay is at most 1. A slice
    // that has already reached it cannot be raised by any later tap.
    let scale_cap = min(max(par.gtao_scale, 0.0), 1.0);
    let march_start = radius * ARP_GTAO_MARCH_START;
    var occ_sum = 0.0;
    var used = 0.0;
    for (var k: u32 = 0u; k < ARP_MAX_SAMPLES; k = k + 1u) {
        if (k >= samples) { break; }
        let ang = (rot + arp_r1(k, 0.37)) * 6.28318530718;
        let dir = arp_unit_angle(ang);
        var dz = 0.0;
        if (abs(s.normal_v.z) > 0.05) {
            dz = -(s.normal_v.x * dir.x + s.normal_v.y * dir.y) / s.normal_v.z;
        }
        let v3 = vec3<f32>(dir.x, dir.y, dz);
        let c1 = cam.proj * vec4<f32>(v3, 0.0);
        var dir_occ = 0.0;
        for (var m: u32 = 0u; m < ARP_MAX_STEPS; m = m + 1u) {
            if (m >= march_steps) { break; }
            let step_world = march_start + (f32(m) + 0.5) / f32(march_steps)
                * (radius - march_start);
            let level = arp_ao_level_for(max(step_world / texel_x, 1.0),
                arp_ao_hz);
            for (var side: u32 = 0u; side < 2u; side = side + 1u) {
                let sign = select(-1.0, 1.0, side == 0u);
                let sw = sign * step_world;
                let march_eye = s.eye - sw * dz;
                if (march_eye <= cam.depth_range.x) { continue; }
                let clip = c0 + sw * c1;
                if (abs(clip.w) < 1.0e-5) { continue; }
                let uv = vec2<f32>(
                    clip.x / clip.w * 0.5 + 0.5,
                    0.5 - clip.y / clip.w * 0.5
                );
                if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0) { continue; }
                // The pyramid answers with the NEAREST depth of the footprint the
                // march covers, which is a skip test only: on a slanted surface
                // the nearest texel of that footprint is the near edge of the very
                // plane the march rides on, so treating it as the occluder depth
                // makes every tilted pixel occlude itself. The occluder depth is
                // read at the exact texel instead.
                let block_eye = arp_hiz_min_depth(arp_ao_hiz, arp_ao_hz, uv, level);
                // Empty footprint, or nothing in it nearer than the plane: skip.
                if (block_eye >= march_eye) { continue; }
                let mc = arp_ao_march_coord(cam, uv);
                let win = textureLoad(arp_ao_depth, mc, 0);
                if (win >= 1.0 - 1.0e-6) { continue; }   // sky: no occluder
                let sample_view = (cam.view
                    * vec4<f32>(arp_world_from_depth(cam, mc, win), 1.0)).xyz;
                // The offset to the surface found at the march texel, split in the
                // tangent plane's own basis: h is how far it pokes out of the
                // plane, lateral is how far along the plane it sits. Measuring the
                // horizon and the falloff in that basis is what keeps a tilted
                // surface from occluding itself (h is 0 for a coplanar neighbour)
                // and keeps the decay in world distance rather than in the
                // screen-parallax distance a depth gap alone produces.
                let dv = sample_view - s.view;
                let h = dot(dv, s.normal_v);
                let lateral = length(dv - h * s.normal_v);
                // Self-occlusion margin: an occluder must clear the plane by a
                // texel-scale base (the depth/normal read error at the query texel)
                // plus ARP_GTAO_SLOPE * lateral (the same error cone as it widens
                // with the march distance). A petal card's own relief stays under
                // this line and is rejected; a crevice wall rises above it.
                let margin = 0.1 * max(arp_ao_texel_world(cam, march_eye).y, 1.0e-5)
                    + ARP_GTAO_SLOPE * lateral;
                if (h <= margin) { continue; }
                let horizon = atan2(h, max(lateral, 1.0e-4)) * (2.0 / 3.14159265);
                let decay = clamp(1.0 - lateral / radius, 0.0, 1.0);
                let w = clamp(horizon * max(par.gtao_scale, 0.0), 0.0, 1.0) * decay;
                if (w > dir_occ) { dir_occ = w; }
            }
            // Saturated, not merely hit: no later step can top scale_cap. The bound
            // this break used to test -- the next step's decay, 1 - step / radius --
            // is not a bound. lateral is the in-plane distance to the surface found
            // at the march texel, and a wall leaning over the query point is found
            // late along the march while standing close along the plane, so a later
            // step books a decay larger than an earlier step's ceiling promised. The
            // march distance bounds the screen offset, not the lateral offset, and
            // the term is measured in the latter.
            if (dir_occ >= scale_cap) {
                break;
            }
        }
        occ_sum = occ_sum + min(dir_occ, 1.0);
        used = used + 1.0;
    }
    var vis_est = 1.0;
    if (used > 0.0) {
        vis_est = clamp(1.0 - occ_sum / used, 0.0, 1.0);
    }
    let ao = pow(vis_est, max(par.gtao_power, 0.05));
    textureStore(arp_ao_out, coord, vec4<f32>(ao, 1.0, 1.0, 1.0));
}

// ---------------------------------------------------------------------------
// cs_contact -- contact shadow along the frustum ray
//
// Reads: visibility, depth, the Hi-Z pyramid. Writes: ao_contact.r. From the
// surface the march runs toward the forward axis -- the screen-space image of
// the frustum rays converging on the eye plane -- for contact_length scene
// radii, starting contact_min_distance out, in contact_steps steps. At each
// step the ray sits at (surface eye depth - travelled). The pyramid's block min
// only says whether the step's footprint can hold a hit at all; the hit itself
// is the depth of the exact texel the step lands on, nearer than the ray by
// more than contact_thickness and standing contact_thickness out of the
// sample's own plane. The march stops on the first hit, and the hit is shaped
// by contact.power over the normalized distance, so short gaps darken fully
// while the far end of the range fades out. This is the occlusion the hemisphere
// estimate cannot see: what sits in the crevice itself, not what the half-space
// above the surface hides.
// ---------------------------------------------------------------------------
@compute @workgroup_size(8, 8, 1)
fn cs_contact(@builtin(global_invocation_id) gid: vec3<u32>) {
    let cam = arp_ao_cam;
    let par = arp_ao_par;
    let size = vec2u(u32(cam.screen.x), u32(cam.screen.y));
    if (gid.x >= size.x || gid.y >= size.y) {
        return;
    }
    let coord = vec2i(i32(gid.x), i32(gid.y));
    let vis = textureLoad(arp_ao_vis, coord, 0);
    if (!arp_is_hit(vis)) {
        textureStore(arp_ao_out, coord, vec4<f32>(1.0, 1.0, 1.0, 1.0));
        return;
    }
    if (arp_ao_ground_exempt(par, vis)) {
        textureStore(arp_ao_out, coord, vec4<f32>(1.0, 1.0, 1.0, 1.0));
        return;
    }
    let s = arp_ao_surface(cam, coord);
    let scene_r = max(cam.eye.w, 1.0e-4);
    let length_max = max(par.contact_length * scene_r, 1.0e-4);
    let start = clamp(par.contact_min_distance * scene_r, 0.0, length_max * 0.5);
    let thickness = max(par.contact_thickness * scene_r, 1.0e-5);
    let steps = min(max(par.contact_steps, 1u), ARP_MAX_STEPS);
    let lateral_len = length(s.view.xy);
    var drift = vec2<f32>(0.0, 0.0);
    if (lateral_len > 1.0e-5) {
        drift = -s.view.xy / lateral_len;   // toward the forward axis
    }
    let texel = max(arp_ao_texel_world(cam, s.eye).x, 1.0e-6);
    let step_world = (length_max - start) / f32(max(steps, 1u));
    var occ = 0.0;
    for (var m: u32 = 0u; m < ARP_MAX_STEPS; m = m + 1u) {
        if (m >= steps) { break; }
        let travelled = start + (f32(m) + 0.5) * step_world;
        let ray_eye = s.eye - travelled;
        if (ray_eye <= cam.depth_range.x) { break; }
        // The march point rides the frustum ray through the surface toward the
        // eye plane: inward by travelled, and shallower by travelled.
        let march = vec3<f32>((s.view.xy + drift * travelled) * (ray_eye / s.eye),
            -ray_eye);
        let clip = cam.proj * vec4<f32>(march, 1.0);
        if (abs(clip.w) < 1.0e-5) { continue; }
        let uv = vec2<f32>(
            clip.x / clip.w * 0.5 + 0.5,
            0.5 - clip.y / clip.w * 0.5
        );
        if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0) { continue; }
        let level = arp_ao_level_for(step_world / texel, arp_ao_hz);
        // The block min is a skip test and nothing more, for the reason cs_gtao states at its
        // own use of it: a footprint over a surface that recedes across it -- the analytic
        // ground plane away from the camera -- holds the near edge of that same surface, which
        // is arbitrarily nearer than the ray. Taking it for the occluder makes every tilted
        // texel shadow itself. Skipped only when no texel of the block can be near enough to
        // hit, which the min answers conservatively.
        let block_eye = arp_hiz_min_depth(arp_ao_hiz, arp_ao_hz, uv, level);
        if (block_eye >= ray_eye - thickness) { continue; }   // empty or behind
        let win = arp_ao_march_window(cam, uv);
        if (win >= 1.0 - 1.0e-6) { continue; }   // sky: no occluder
        let scene_eye = arp_eye_depth(cam.depth_range.x, arp_ao_far(cam), win);
        if (scene_eye >= ray_eye - thickness) { continue; }   // the ray passes over it
        // And the surface found there has to stand out of the sample's own plane. A coplanar
        // neighbour is the sample's surface continued, not an occluder: the depth buffer cannot
        // tell a crevice from the far side of the same sheet without this, and a sheet is the
        // one thing in the frame that fills the whole march.
        let mc = arp_ao_march_coord(cam, uv);
        let rise = dot(arp_world_from_depth(cam, mc, win) - s.world, s.normal_w);
        if (rise <= thickness) { continue; }
        let t = clamp(travelled / length_max, 0.0, 1.0);
        occ = pow(max(1.0 - t, 0.0), max(par.contact_power, 0.01));
        break;   // hit and stop: the first occluder along the ray is the contact
    }
    let ao = clamp(1.0 - occ, 0.0, 1.0);
    textureStore(arp_ao_out, coord, vec4<f32>(ao, 1.0, 1.0, 1.0));
}

// ---------------------------------------------------------------------------
// cs_dfao_build -- distance field volume
//
// Reads: a storage array of AABB pairs, laid out by render/advrender/ao.py as
//   boxes[0] = (scene aabb min xyz, 0), boxes[1] = (scene aabb max xyz, 0),
//   then two vec4 per draw: (min xyz, 0), (max xyz, 0).
// The scratch uniform carries the box count in .x, the volume edge in .y and the
// length of the ownership table in .z.
// Writes: dfao_field, an rgba8unorm 3D volume over the scene AABB itself -- the
// range scales what a cell MEANS (1.0 deep inside, 0.0 at dfao.range away) and never
// how wide a cell is, because a knob that lengthens the reach must not coarsen the
// grid the reach is measured on (see arp_ao_field_lo). Analytic box SDF, union by
// minimum over the draws. The Python side rebuilds only when the asset /
// representation signature, dfao.resolution or dfao.range move (SPEC section
// 5.3) and counts every rebuild in stats().
//
// This is the "from voxels or bounding boxes" side of DFAO: a voxel draw enters
// the table through its box bounds and through its cells' exposed faces for the fill
// lane, so a coarse representation keeps a coarse but stable field, and the field
// itself is what lets a surface see an occluder
// the depth buffer cannot -- behind it, off screen.
//
// The field is a MINIMUM over the whole table, so it cannot tell whose box a
// point is inside of. That is why cs_dfao_sample excludes the box the receiver's
// own draw contributed -- by the draw id, which the visibility buffer already
// carries -- rather than asking the field to know it. See that entry's header.
// ---------------------------------------------------------------------------
@group(3) @binding(3) var<storage, read> arp_ao_boxes: array<vec4<f32>>;
// The ownership table: one u32 per draw record, holding the index that record's
// box took in arp_ao_boxes, or ARP_AO_NO_BOX for a record that reaches the table
// with nothing of its own. render/advrender/ao.py writes it in the same pass that
// folds duplicates and applies the ceiling, so the index named here is the index
// the walk below reads.
@group(3) @binding(6) var<storage, read> arp_ao_owners: array<u32>;
@group(0) @binding(5) var<uniform> arp_ao_scratch: vec4<u32>;

// The ownership grid: where the cells start, how big one is, and the box indices
// each cell can be occluded by. advrender/ao.py writes it beside the box table, from
// the same inflation the volume uses, and retires it with the table.
struct ArpAoCells {
    lo: vec3<f32>,      // near corner of the grid
    size: vec3<f32>,    // one cell's edge
    grid: u32,          // cells per axis
    total: u32,         // listing length
    pad: vec2<f32>,
};
@group(3) @binding(8) var<uniform> arp_ao_cells_ctl: ArpAoCells;
@group(3) @binding(9) var<storage, read> arp_ao_cells: array<u32>;
@group(4) @binding(1) var arp_ao_field: texture_storage_3d<rgba8unorm, write>;

// The build chain's own inputs (task-arp2d). The field is built from the geometry the
// merged ARP streams already carry, so the seed entry reads those streams directly:
// one row per record with triangles (the same index_base/vertex_base/index_count/
// params_row facts the raster's draw_indexed uses), and one lo/hi pair per record that
// has a box but no triangles (the analytic ground). advrender/ao.py uploads both beside
// the box table and retires them with it. Binding numbers stay clear of the sample
// entry's group 3 (0,1,2,3,4,5,6,8,9) and group 4 (0,1,2): each entry gets its own
// pipeline layout, but the module's @group/@binding namespace is shared.
@group(3) @binding(7) var<storage, read> arp_ao_seed_vtx: array<vec4<f32>>;
@group(3) @binding(10) var<storage, read> arp_ao_seed_idx: array<u32>;
@group(3) @binding(11) var<storage, read> arp_ao_seed_rows: array<vec4<u32>>;
@group(3) @binding(12) var<storage, read> arp_ao_seed_params: array<vec4<f32>>;
@group(3) @binding(13) var<storage, read> arp_ao_seed_boxes: array<vec4<f32>>;
// The two working distance layers the chamfer sweeps ping-pong between, in world
// units. Two TEXTURES, not one texture with a doubled depth: a dispatch that sampled
// and storage-wrote the same subresource would be a hazard the validator rejects,
// and the sweep is exactly that dispatch. rgba16float keeps the cell edge sums exact
// enough that the chamfer never invents clearance the geometry does not have.
@group(4) @binding(3) var arp_ao_dist_a: texture_storage_3d<rgba16float, write>;
@group(4) @binding(4) var arp_ao_dist_b: texture_storage_3d<rgba16float, write>;
@group(4) @binding(5) var arp_ao_dist_a_tex: texture_3d<f32>;
@group(4) @binding(6) var arp_ao_dist_b_tex: texture_3d<f32>;

// Box ceiling, shared by spelling with MAX_BOXES in render/advrender/ao.py
// (tests.test_advrender_ao.test_the_box_ceiling_is_the_same_on_both_sides reads
// both files and fails on drift). ao.py never uploads more than this many
// pairs, and the clamp keeps a mis-set scratch count off the buffer.
const ARP_AO_MAX_BOXES: u32 = 512u;

// The answer the ownership table hands back when a draw reaches the shader with
// no box of its own: a row with no usable bounds, a row whose box the ceiling
// evicted, and -- because the table is one row per draw record and no record
// carries it -- the analytic ground's visibility id, which is the one id no draw
// can produce (ARP_GROUND_ID in arp_abi.wgsl is the same word). It excludes
// nothing, which is the only honest reading of "this texel belongs to no box".
const ARP_AO_NO_BOX: u32 = 4294967295u;

// Ownership walks one ray may pay for before the march stops trusting the field
// along it. Two is enough because a walk is not a point answer: it proves
// an empty span ahead of the ray (the march's span_open lane), so the ray that
// pays for one walk rarely needs another. Measured on the shipped canopy, the
// second walk moves the estimate by 0.002 of visibility and the third by less.
const ARP_AO_SELF_GUARDS: u32 = 2u;

// Outside: Euclidean distance to the box. Inside: negative depth into it.
fn arp_ao_box_distance(p: vec3<f32>, lo: vec3<f32>, hi: vec3<f32>) -> f32 {
    let q = max(max(lo - p, p - hi), vec3<f32>(0.0));
    let inside = min(max(lo - p, p - hi), vec3<f32>(0.0));
    return length(q) + min(max(inside.x, max(inside.y, inside.z)), 0.0);
}

// How much of its own box one row's geometry actually covers, in [0, 1]. A box
// says what a draw reaches, not what it fills: a diagonal branch inside a cube of
// air, a flower cluster whose convex hull is mostly sky, a two-triangle sprite.
// render/advrender/sources.py measures the fraction off a mesh row's triangles and a
// voxel row's exposed cell faces, and
// render/advrender/ao.py uploads it in the pad lane of the row's low corner, which
// the table left unused, so the box keeps its two vec4 slots and its ABI. A row
// that reaches the table through ao.py always has an answer: the fraction is
// written for every kept row, and the absence of any measurable geometry -- the analytic
// ground, a released source, a row that fails the lattice or the cell ceiling, a
// bounds-only test fixture -- answers 1.0, a closed
// box, which is what the march below assumed before this lane existed.
fn arp_ao_box_fill(index: u32) -> f32 {
    return clamp(arp_ao_boxes[2u + index * 2u].w, 0.0, 1.0);
}

// The box the receiver belongs to, from the draw id the visibility texel carries.
//
// This is a lookup and not a geometric question, and the difference is the whole
// defect. Every box in the table is one draw record's WORLD AABB, and the raster
// writes that record's position in the merged draw table into lane x of every
// texel it paints (arp_mesh.wgsl, arp_abi.wgsl's ArpDraw), so the table says
// exactly whose box whose -- and a march that asks it cannot be wrong about the
// one case the acceptance suite forbids. A body's surface sits ON its own box:
// each of a cube's six faces is a plane of its own AABB, so the containment test
// this replaces ("is the receiver strictly inside this box, clear of every face")
// answered false for the box that owns the point, the walk then named that box an
// occluder, and a lone body dimmed itself by its own bounding volume -- 33093
// texels of a single cube, which is the shape of the law in
// tests/test_advrender_acceptance.py::test_the_dfao_group_darkens_the_picture_monotonically.
// The same test was wrong the other way too: it exempted a NEIGHBOUR's box merely
// because it happened to swallow the receiver, and the shipped canopy's per-draw
// boxes overlap so heavily that this cancelled most of the term at the first tap.
fn arp_ao_own_box(draw_id: u32) -> u32 {
    if (draw_id >= arp_ao_scratch.z) {
        return ARP_AO_NO_BOX;
    }
    return arp_ao_owners[draw_id];
}

// Distance from p to the nearest box other than the receiver's own, and how much of
// that box is geometry. stop_at is the caller's "close enough to be a hit" threshold,
// so the walk can end at the first box that clears it rather than finding the true
// minimum, and the answer is a radius: every point within it of p is outside all of
// the boxes that a ray from p may legitimately be occluded by.
//
// The walk is also the only place that names a box, so it reports that box's hull fill
// through out_fill. The field cannot answer this: it stores one saturated minimum over
// the union, and the box that wins the minimum is not the box that wins the walk -- the
// receiver's own volume is usually the deeper of the two -- so a density read off the
// volume would apply the receiver's own to somebody else's occluder.
//
// It scans the cells' listing rather than the whole table. A box is listed for a cell
// when its AABB inflated by the range touches that cell, so every box that can be
// within the range of a probe in the cell is in the list, and a box that is not in the
// list cannot decide a hit: a hit is booked at ``stop_at``, a tenth of the range, and
// the march ends at the range. The listing keeps table order, so the walk visits the
// same boxes in the same sequence as the scan it replaces and stops at the same one.
fn arp_ao_cell_listing(p: vec3<f32>) -> vec2<u32> {
    // A grid edge below one is read as one cell, which is the whole table in table
    // order -- the walk as it ran before the grid existed, and the answer the Python
    // side falls back to when it cannot build one.
    let grid = max(arp_ao_cells_ctl.grid, 1u);
    let last = vec3i(i32(grid)) - vec3i(1, 1, 1);
    let c = clamp(vec3i(floor((p - arp_ao_cells_ctl.lo)
        / max(arp_ao_cells_ctl.size, vec3<f32>(1.0e-6)))), vec3i(0, 0, 0), last);
    let cell = u32(c.x) + grid * (u32(c.y) + grid * u32(c.z));
    let header = grid * grid * grid;
    return vec2<u32>(arp_ao_cells[cell] + header + 1u,
        arp_ao_cells[cell + 1u] + header + 1u);
}

fn arp_ao_open_distance(p: vec3<f32>, own_box: u32, stop_at: f32,
                        out_fill: ptr<function, f32>) -> f32 {
    var best = 1.0e6;
    var best_fill = 1.0;
    let count = min(arp_ao_scratch.x, ARP_AO_MAX_BOXES);
    let span = arp_ao_cell_listing(p);
    for (var i: u32 = 0u; i < ARP_AO_MAX_BOXES; i = i + 1u) {
        if (span.x + i >= span.y) { break; }
        let index = arp_ao_cells[span.x + i];
        if (index >= count) { continue; }
        if (index == own_box) {
            continue;   // the volume the receiver's own draw contributed
        }
        let b_lo = arp_ao_boxes[2u + index * 2u].xyz;
        let b_hi = arp_ao_boxes[3u + index * 2u].xyz;
        let d = arp_ao_box_distance(p, b_lo, b_hi);
        if (d < best) {
            best = d;
            best_fill = arp_ao_box_fill(index);
        }
        if (best < stop_at) { break; }
    }
    *out_fill = best_fill;
    return best;
}

// The volume's extent: the scene's own axis-aligned box, and nothing else.
//
// This used to be the scene box inflated by dfao.range, which made the voxel a
// function of the reach the caller was asking to LENGTHEN: at the shipped
// dfao.resolution 64 a tier D frame went 209.6326, 209.4763, 209.4898, 209.3698,
// 209.1514 over the range domain 0, 0.12, 0.25, 0.5, 1.0 -- brighter at 0.25 than at
// 0.12, because a cell five times wider cannot see the brick that the narrow query
// proved, and the trilinear read between two samples OVERSTATES the clearance, so the
// sphere trace walks straight past a thin occluder it can never jump when the grid is
// fine. Inflating the box also spent cells on air the march cannot reach from a surface
// inside it, so the coupled extent was worse in both directions.
//
// Coverage is what the inflation was for, and it is still complete: every box lies
// inside this volume by construction (the scene box is their union's bounds). A probe
// outside it is not read from the field at all -- arp_ao_field_outside floors its
// clearance at the distance to the volume face, which holds for any occluder inside
// the box, so the march crawls out of the shell it is in, takes the ownership walk the
// thin clearance asks for, and the walk is exact. A probe inside the box reads a cell
// whose centre is within half a diagonal of it. Either way the field can cost the march
// a tap but cannot book a hit that is not there or hide one that is, and that is the
// property this lane has to keep while its knobs move.
fn arp_ao_field_lo() -> vec3<f32> {
    return arp_ao_boxes[0].xyz;
}

fn arp_ao_field_hi() -> vec3<f32> {
    return arp_ao_boxes[1].xyz;
}

// ---------------------------------------------------------------------------
// The DFAO field build chain -- task-arp2d.
//
// What the field stores changed, and with it how the volume is made. The shipped
// cs_dfao_build wrote one saturated value per cell: the minimum over every record's
// WORLD AABB of an analytic box SDF, encoded as clamp(1 - best/range_w). That answered
// "how deep inside some hull am I", and for the shipped canopy -- 146 overlapping leaf
// hulls under one per cent filled -- the answer was 0 nearly everywhere a surface
// texel could stand. cs_dfao_sample read that as "something solid is here" at the very
// first tap of every ray, the ownership walk found a foreign hull within step_floor of
// nearly every probe, and the hit booked fill * weight(lift) with the march distance
// carrying no share: one flat coat over the whole canopy (measured: lane mean 0.7582,
// std 0.0548), faces losing more than crevice walls.
//
// The chain below builds the quantity the march actually wants: DISTANCE TO THE
// NEAREST SURFACE. The merged streams already carry true geometry as triangles -- mesh
// rows as their staged triangles, voxel rows as the per-cell box soup the raster draws
// (12 triangles a cell) -- so the seed rasterizes those, cell by cell, onto the same
// res^3 grid over the same scene box cs_dfao_build used; a record with a box but no
// triangles (the analytic ground) seeds its box. Four chamfer sweeps then measure the
// cell-graph distance to the nearest seeded cell in world units, and the last pass
// encodes shade = clamp(1 - d/range_w, 0, 1) into the same rgba8unorm volume the
// sample entry has always read. NOTHING in cs_dfao_sample moves: it still decodes
// clearance = (1 - shade) * range_w, still walks when that falls under step_floor, and
// still books open_fill * tap_weight at the march distance it stopped on. What changes
// is WHEN the walk fires: no longer everywhere inside the receiver's own hull, but
// only where true geometry -- its own sheet included -- is within step_floor of the
// probe. The own-box exclusion by draw id stays exactly as it was, so the walk still
// books a foreign hull; what it books now carries a real march distance, and a ray
// with no foreign geometry within reach books nothing at all.
//
// The chain is six dispatches in ONE pass labelled "arp_dfao_build", in this order:
//
//   cs_dfao_init        every cell of layer A reads FAR (the air answer)
//   cs_dfao_seed        per record: its triangles stamp 0 into every cell their world
//                       AABB overlaps; then one workgroup for the box-only records.
//                       Writes are idempotent, so overlapping stamps race harmlessly.
//   cs_dfao_sweep_fwd_ab   forward chamfer, A -> B
//   cs_dfao_sweep_fwd_ba   forward chamfer, B -> A
//   cs_dfao_sweep_bwd_ab   backward chamfer, A -> B
//   cs_dfao_encode      backward chamfer B -> (field): the last sweep IS the encode
//
// Why chamfer and not a per-cell SDF evaluation: the surface is no longer a closed
// form. A cell's distance to a triangle soup is a point-primitive query the shipped
// per-cell loop cannot afford over 262k cells, while a 13-neighbour chamfer sweep
// reaches every cell in four passes and -- with the neighbour weights taken as the
// EXACT world length of the cell offset -- never under-reports a distance: every
// graph path is a polyline between cell centres, and a polyline is never shorter than
// its chord. The residual is the path's detour around the chord, at worst about 8 per
// cent for directions between two axes; the march already steps at 0.8 * clearance,
// which eats that margin, and an OVER-report can only cost the march a tap while an
// UNDER-report could book nothing -- the safe side is the one this has.
//
// Why the seed marks whole cells and not voxels of the surface: a cell is the smallest
// thing the field can answer in, and the trilinear read between cell centres is the
// coarser of the two errors anyway. Marking every cell a triangle's AABB touches puts
// the zero set within half a cell of the true surface, on every axis, from both sides
// -- which is what lets a leaf card (a two-triangle sheet whose world box is the same
// one the old field read as solid) still carve a thin shell instead of filling its
// hull. The distance the march then reads near a sheet is the distance to that shell,
// exact to within the cell the sheet lies in; the tap weight's own kernel is wider
// than that at every shipped resolution.
//
// Boundaries: out-of-range neighbour reads are SKIPPED, never read as zero -- a
// texture load past the edge returns zero, which reads as "solid at the wall" and
// would girdle the volume with phantom contact.
// ---------------------------------------------------------------------------

const ARP_AO_DIST_FAR: f32 = 1.0e4;

// The forward chamfer's 13 neighbours: every offset with dx < 0, or dx == 0 with
// dy < 0, or dx == dy == 0 with dz < 0. The backward sweep walks the negation.
var<private> ARP_AO_SWEEP_OFF: array<vec3<i32>, 13> = array<vec3<i32>, 13>(
    vec3<i32>(-1, -1, -1), vec3<i32>(-1, -1, 0), vec3<i32>(-1, -1, 1),
    vec3<i32>(-1, 0, -1), vec3<i32>(-1, 0, 0), vec3<i32>(-1, 0, 1),
    vec3<i32>(-1, 1, -1), vec3<i32>(-1, 1, 0), vec3<i32>(-1, 1, 1),
    vec3<i32>(0, -1, -1), vec3<i32>(0, -1, 0), vec3<i32>(0, -1, 1),
    vec3<i32>(0, 0, -1));

// One cell's edge on each axis -- the same map arp_ao_field_uv and
// arp_ao_voxel_edge read, so the grid the sweeps measure on cannot drift from
// the grid the sample reads through.
fn arp_ao_build_cell() -> vec3<f32> {
    let res = max(arp_ao_scratch.y, 1u);
    return (arp_ao_field_hi() - arp_ao_field_lo()) / vec3<f32>(f32(res));
}

// The cells a world-space AABB covers, seeded with 0. A degenerate or inverted
// pair covers nothing, and the loops below simply do not run.
fn arp_ao_seed_cells(lo: vec3<f32>, hi: vec3<f32>) {
    let res = arp_ao_scratch.y;
    let f_lo = arp_ao_field_lo();
    let cell = arp_ao_build_cell();
    let last = vec3<i32>(i32(res) - 1i);
    let c0 = clamp(vec3<i32>(floor((lo - f_lo) / cell)), vec3<i32>(0i), last);
    let c1 = clamp(vec3<i32>(floor((hi - f_lo) / cell)), vec3<i32>(0i), last);
    for (var z = c0.z; z <= c1.z; z++) {
        for (var y = c0.y; y <= c1.y; y++) {
            for (var x = c0.x; x <= c1.x; x++) {
                textureStore(arp_ao_dist_a, vec3<i32>(x, y, z),
                    vec4<f32>(0.0, 0.0, 0.0, 1.0));
            }
        }
    }
}

@compute @workgroup_size(4, 4, 4)
fn cs_dfao_init(@builtin(global_invocation_id) gid: vec3<u32>) {
    let res = arp_ao_scratch.y;
    if (gid.x >= res || gid.y >= res || gid.z >= res) {
        return;
    }
    textureStore(arp_ao_dist_a, vec3<i32>(gid),
        vec4<f32>(ARP_AO_DIST_FAR, 0.0, 0.0, 1.0));
}

// One workgroup per record with triangles, one more for the box-only records
// (the row count in the dispatch extent is the rows table's length). Threads
// stride the record's triangles; each triangle is taken through its draw's
// model -- the same arp_row_transform reading the raster uses -- and stamps the
// cells its world AABB covers. Every read is guarded against a table that names
// a shorter stream: a stale row skips its triangles instead of trapping the
// pass, which is the fidelity rule (a note, never a lost frame).
@compute @workgroup_size(64, 1, 1)
fn cs_dfao_seed(@builtin(global_invocation_id) gid: vec3<u32>,
                @builtin(local_invocation_id) lid: vec3<u32>,
                @builtin(workgroup_id) wid: vec3<u32>) {
    let n_rows = arrayLength(&arp_ao_seed_rows);
    let n_vtx = arrayLength(&arp_ao_seed_vtx);
    if (wid.x < n_rows) {
        let row = arp_ao_seed_rows[wid.x];
        let i_base = row.x;
        let v_base = row.y;
        let n_tri = row.z / 3u;
        let n_idx = arrayLength(&arp_ao_seed_idx);
        var m = mat4x4<f32>();
        let n_par = arrayLength(&arp_ao_seed_params) / 8u;
        if (row.w < n_par) {
            let base = row.w * 8u;
            m = mat4x4<f32>(arp_ao_seed_params[base], arp_ao_seed_params[base + 1u],
                arp_ao_seed_params[base + 2u], arp_ao_seed_params[base + 3u]);
        }
        for (var ti = lid.x; ti < n_tri; ti += 64u) {
            let i0 = i_base + ti * 3u;
            if (i0 + 2u >= n_idx) { break; }
            let v0 = v_base + arp_ao_seed_idx[i0];
            let v1 = v_base + arp_ao_seed_idx[i0 + 1u];
            let v2 = v_base + arp_ao_seed_idx[i0 + 2u];
            // The merged stream is eight vec4 lanes a record, position first -- the
            // exact walk arp_mesh.wgsl makes: (vertex_base + index) * 8u. An index
            // past the stream skips its triangle instead of trapping the pass.
            if (v0 * 8u >= n_vtx || v1 * 8u >= n_vtx || v2 * 8u >= n_vtx) { continue; }
            let w0 = (m * vec4<f32>(arp_ao_seed_vtx[v0 * 8u].xyz, 1.0)).xyz;
            let w1 = (m * vec4<f32>(arp_ao_seed_vtx[v1 * 8u].xyz, 1.0)).xyz;
            let w2 = (m * vec4<f32>(arp_ao_seed_vtx[v2 * 8u].xyz, 1.0)).xyz;
            arp_ao_seed_cells(min(min(w0, w1), w2), max(max(w0, w1), w2));
        }
        return;
    }
    // The geometry-less records: their box is all the field will ever know.
    let n_boxes = arrayLength(&arp_ao_seed_boxes) / 2u;
    for (var bi = lid.x; bi < n_boxes; bi += 64u) {
        arp_ao_seed_cells(arp_ao_seed_boxes[bi * 2u].xyz,
            arp_ao_seed_boxes[bi * 2u + 1u].xyz);
    }
}

// One chamfer pass. `flip` +1 walks the offsets as listed (forward); -1 walks
// their negation (backward). `read_z` is the layer the pass reads; the caller
// stores into the other layer. Out-of-range neighbours are skipped, not read.
// WGSL opaque handles cannot be function parameters, so the two textures get
// two copies of this loop -- each reads its own binding and nothing else.
fn arp_ao_swept_a(gid: vec3<u32>, flip: i32) -> f32 {
    let res = arp_ao_scratch.y;
    let cell = arp_ao_build_cell();
    let me = vec3<i32>(gid);
    var d = textureLoad(arp_ao_dist_a_tex, me, 0).r;
    for (var j: u32 = 0u; j < 13u; j = j + 1u) {
        let q = me + flip * ARP_AO_SWEEP_OFF[j];
        if (q.x < 0 || q.y < 0 || q.z < 0
                || q.x >= i32(res) || q.y >= i32(res) || q.z >= i32(res)) {
            continue;
        }
        let dn = textureLoad(arp_ao_dist_a_tex, q, 0).r;
        d = min(d, dn + length(vec3<f32>(flip * ARP_AO_SWEEP_OFF[j]) * cell));
    }
    return d;
}

fn arp_ao_swept_b(gid: vec3<u32>, flip: i32) -> f32 {
    let res = arp_ao_scratch.y;
    let cell = arp_ao_build_cell();
    let me = vec3<i32>(gid);
    var d = textureLoad(arp_ao_dist_b_tex, me, 0).r;
    for (var j: u32 = 0u; j < 13u; j = j + 1u) {
        let q = me + flip * ARP_AO_SWEEP_OFF[j];
        if (q.x < 0 || q.y < 0 || q.z < 0
                || q.x >= i32(res) || q.y >= i32(res) || q.z >= i32(res)) {
            continue;
        }
        let dn = textureLoad(arp_ao_dist_b_tex, q, 0).r;
        d = min(d, dn + length(vec3<f32>(flip * ARP_AO_SWEEP_OFF[j]) * cell));
    }
    return d;
}

fn arp_ao_sweep_extent(gid: vec3<u32>) -> bool {
    let res = arp_ao_scratch.y;
    return gid.x < res && gid.y < res && gid.z < res;
}

@compute @workgroup_size(4, 4, 4)
fn cs_dfao_sweep_fwd_ab(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (!arp_ao_sweep_extent(gid)) { return; }
    let d = arp_ao_swept_a(gid, 1);
    textureStore(arp_ao_dist_b, vec3<i32>(gid),
        vec4<f32>(d, 0.0, 0.0, 1.0));
}

@compute @workgroup_size(4, 4, 4)
fn cs_dfao_sweep_fwd_ba(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (!arp_ao_sweep_extent(gid)) { return; }
    let d = arp_ao_swept_b(gid, 1);
    textureStore(arp_ao_dist_a, vec3<i32>(gid),
        vec4<f32>(d, 0.0, 0.0, 1.0));
}

@compute @workgroup_size(4, 4, 4)
fn cs_dfao_sweep_bwd_ab(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (!arp_ao_sweep_extent(gid)) { return; }
    let d = arp_ao_swept_a(gid, -1);
    textureStore(arp_ao_dist_b, vec3<i32>(gid),
        vec4<f32>(d, 0.0, 0.0, 1.0));
}

// The last chamfer pass and the encode in one dispatch: the value this cell
// sweeps to from layer B IS the field's clearance, and the field's encoding is
// the shipped one -- shade = clamp(1 - d/range_w), alpha 1 -- so cs_dfao_sample
// reads the new field through the old decode untouched.
@compute @workgroup_size(4, 4, 4)
fn cs_dfao_encode(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (!arp_ao_sweep_extent(gid)) { return; }
    let d = arp_ao_swept_b(gid, -1);
    let scene_r = max(arp_ao_cam.eye.w, 1.0e-4);
    let range_w = max(arp_ao_par.dfao_range * scene_r, 1.0e-4);
    let shade = clamp(1.0 - d / range_w, 0.0, 1.0);
    textureStore(arp_ao_field, vec3<i32>(gid), vec4<f32>(shade, 0.0, 0.0, 1.0));
}

// ---------------------------------------------------------------------------
// cs_dfao_sample -- DFAO
//
// Reads: visibility, depth, dfao_field, plus the boxes buffer for the same
// world-to-volume map cs_dfao_build used and the ownership table that says which
// of those boxes the receiver's own draw put there.
// Writes: ao_dfao.r. dfao_steps rays go over the surface hemisphere -- the same
// R1 sequence, no RNG -- sphere-traced through the field: a texel value is
// remaining clearance in world units, so the trace step IS the distance field,
// which is how the volume skips its own empty regions. A trace that shrinks
// below the step floor is a hit; its weight is arp_ao_tap_weight -- the solid
// angle a field cell subtends at the shaded point, gated by the query's own
// reach -- and dfao.power is the final exponent.
//
// Self-occlusion, and why neither the field nor a geometric guess can answer it.
// Every box in the table is a draw's WORLD AABB, so the shaded point sits inside
// the box of the very surface it belongs to -- usually inside dozens more, because
// the shipped canopy's boxes overlap heavily. The field is a minimum over the
// union, so it reads as much inside as outside: every ray found its own volume at
// the first tap and the whole frame came out at one flat 0.15 of ambient with no
// structure at all. No lift escapes that: the march starts inside its own box, and
// a lift big enough to clear it (every box of the shipped canopy is longer end to
// end than dfao.range) is a lift past the whole query, which only washes the term
// out.
//
// So the exclusion is by identity. When the field says a tap is solid, the ray
// walks the box table for the nearest box that is not the one its own draw
// contributed (arp_ao_own_box, from the visibility texel's draw id) and only that
// counts as a hit. Identity is necessary but not sufficient, and the second half of
// the answer is the fill lane. A box that swallows a probe is only an occluder if
// there is something there to occlude, and for a canopy drawn as 146 leaf placements
// whose cells fill under one per cent of the volume their boxes bound there is mostly
// not: the boxes of a branch and of the flowers around it overlap for a body far
// smaller than any of them, so the union is a solid the
// shader believes and the frame shows a branch's footprint as a hard-edged
// parallelogram on the ground and the canopy at one flat dark purple. Each row now
// carries the fraction of its own box its surface actually covers, and a ray is
// scored with that fraction in both places it matters:
//
//   * the hit keeps its shape -- solid, near, heavy -- but is worth only fill of it.
//     A closed box leaves the walk and the march around it untouched, so every law
//     written against box-shaped fixtures still measures the same arithmetic; the
//     distance factor fill multiplies is arp_ao_tap_weight's, and it is bounded by
//     the weight the shipped range falloff already granted that same tap. A hull
//     that is mostly air is allowed to say "blocked" at only
//     that fraction of its strength, which is what the term was always meant to report: the
//     fraction of the hemisphere a body covers, not whether a bounding volume reaches.
//
// The reach of a box is deliberately left at dfao.range. Narrowing it to the fill
// instead -- a cloud may only occlude as far as its material extends -- was measured
// and rejected: the field stores one saturated minimum over the union, so a per-box
// reach has to be paid for in the clearance lane the march steps by, and the estimate
// it leaves (d / fill) lets the trace jump clean over the thin shell it now trusts.
// Integrating the field along a ray that never touched anything -- the other candidate,
// and the one that makes a silhouette impossible -- was measured too, and it is wrong
// here for the same reason the shipped hit rule is wrong for a hull: a big box close to
// a surface reads as more blocked than a surface inside it. The lid law of
// tests/test_advrender_ao.py states the constraint: a slab that hangs beside a face is
// not allowed to darken that face at all, so no term may score a near miss. Only a
// touch, weighted by how much of the toucher is geometry.
//
// The exclusion has to be identity because containment gets both ends wrong:
// a body's surface lies on its own box, so "strictly inside" never recognised the
// receiver's own volume, while "inside at all" exempts a neighbour's box that
// merely overlaps it. The walk also answers for the taps after it -- it proved a
// stretch of clear air, and a box distance is 1-Lipschitz -- which is what keeps
// the walk count at ARP_AO_SELF_GUARDS per ray instead of one per tap. The field
// still decides where the walks happen and how far each one reaches, so
// dfao.resolution and dfao.steps stay load-bearing -- and resolution now carries
// a second weight, because the voxel it sets is the width of the tap kernel.
// ---------------------------------------------------------------------------
@group(3) @binding(4) var arp_ao_field_tex: texture_3d<f32>;
@group(3) @binding(5) var arp_ao_samp: sampler;
@group(4) @binding(2) var arp_ao_dfao_out: texture_storage_2d<rgba16float, write>;

fn arp_ao_field_uv(par: ArpParams, world: vec3<f32>) -> vec3<f32> {
    let lo = arp_ao_field_lo();
    let hi = arp_ao_field_hi();
    return (world - lo) / max(hi - lo, vec3<f32>(1.0e-5));
}

// How far a probe sits OUTSIDE the field volume, in world units, 0.0 when it is
// inside. The volume is the scene box and every box lies within it, so any path
// from an outside probe to occluder geometry has to cross that box face first:
// this length is a floor on the probe's real clearance that holds whatever the
// sampler answers. It is what lets the field stop padding itself against range
// while range keeps a monotone reach.
fn arp_ao_field_outside(uvw: vec3<f32>) -> f32 {
    let over = max(max(vec3<f32>(0.0), -uvw), uvw - vec3<f32>(1.0));
    let span = arp_ao_field_hi() - arp_ao_field_lo();
    return length(over * span);
}

// The edge of one voxel of the field, in world units. cs_dfao_build lays
// arp_ao_scratch.y^3 cells over the scene AABB, which is the same lo/hi map
// arp_ao_field_uv reads, so the two cannot disagree about where a cell is. The mean
// of the three cell edges is taken because the kernel is isotropic and the volume is
// not: a flat wide scene has a coarse x and a fine y, and what bounds localisation is
// the length the grid actually spends. range_w is deliberately NOT an argument: the
// grid is the scene's, and a knob that widens the reach must not coarsen it.
fn arp_ao_voxel_edge() -> f32 {
    let res = max(arp_ao_scratch.y, 1u);
    let cell = (arp_ao_field_hi() - arp_ao_field_lo()) / vec3<f32>(f32(res));
    return max((cell.x + cell.y + cell.z) / 3.0, 1.0e-5);
}

// arp_ao_tap_weight -- what one DFAO hit is worth, by how far away it is.
//
// A tap is not a binary blocker. A body one cell across takes light off the
// shaded point in proportion to the solid angle it subtends there, which falls
// with the square of its distance: g(t) = s^2 / (s^2 + t^2), s the extent the
// tap is credited with and t the distance the march stopped on. That is a
// statement about the tap rather than about the query, which is the model the
// ruling asked for: the weight before it was 1 - t / range_w, a straight line
// off dfao.range that let a tap at the far wall keep a third of a contact's
// authority and left dfao.resolution able to say nothing at all about the
// picture.
//
// s = max(voxel, near), and that max is what makes the row bite. The first
// version of this kernel anchored the ratio on the lift -- (k^2 + n^2) /
// (k^2 + t^2) -- which is exactly 1 at t = n for EVERY voxel the row can pick:
// numerator and denominator are the same number at the anchor, so the voxel
// cancelled itself out precisely where the shipped canopy's occlusion is
// decided. Measured on tier D, that kernel booked 0.8500 at 32, 64 and 128
// voxels alike -- 0.85 is just the lift's own reach, 1 - lift / range_w -- and
// dfao.resolution reached the frame only through the field's contents, which
// flip the binary "clearance >= step_floor" verdict on 0.069 per cent of reads;
// 32 against 128 moved 3 texels of 560x560 by one LSB with gtao off, 64 against 128
// moved 0, and all three pairs moved 0 at the shipped defaults.
// Crediting the tap with the WIDER of the cell and the lift breaks that
// cancellation without inventing a knob: the cell is the extent the field can
// resolve (cs_dfao_build lays a res^3 grid over the volume, so two hits inside
// one cell are the same measurement), the lift is the extent the march proves
// solid at its first tap, and a blocker is at least as big as the larger of the
// two. The voxel stays in the denominator, so localisation still narrows the
// kernel and a coarse cell still spreads its weight down the ray.
//
// The anchor tap now books 0.5539 / 0.7498 / 0.8225 at 32 / 64 / 128 voxels
// (tier D bake: range_w 0.6470, lift 0.0970, voxel 0.0710 / 0.0355 / 0.0177 --
// the scene box is res 23.4 at the lift, so every published arm sits fine side
// of the dip), rising toward the old 0.85 as the field sharpens. That ordering is the row's
// story rather than an accident: a coarse cell cannot prove a contact that
// narrow, so it keeps its occlusion broad and soft, while a fine cell spends
// its authority on the contact and takes it back from the far wall. Both
// degenerate voxels are the anchored law to the digit -- k -> 0 leaves
// max(k, n) = n, and a cell wider than the whole query leaves the reach factor
// alone -- so the change is confined to the band where the two scales meet.
//
// What the anchor used to guarantee survives, by the same inequality:
// max(k, n)^2 <= k^2 + n^2, so the ratio is at most 1 for every tap the march
// can stop on. The kernel can still only take authority away from a far tap and
// never hand one more, and no picture comes out darker than the shipped
// arithmetic at the same dfao.range. The near guard is untouched -- a wall at
// or inside the lift takes no tap -- the product stays clamped to 0..1, it is
// strictly falling in t, and it is exactly 0 at the wall because cs_dfao_build
// defines the volume to read fully open at range_w and the march breaks there,
// which is what leaves no step along the volume's edge. fill stays the other
// factor, so a sparse hull still does not paint its bounding volume, and the box
// walk still skips the box this texel's own draw contributed.
//
// render/advrender/ao.py mirrors both entries as dfao_voxel_edge and
// dfao_tap_weight for the device-free laws in tests/test_advrender_ao.py, which
// pin the entries by text so a drift cannot leave the mirror describing a march
// the GPU no longer runs. Both halves are mirrored at this head: the voxel entry
// is unchanged and the tap entry below carries the anchored max(k, n)^2
// numerator, and ao.py's copy was transcribed from the kernel independently
// rather than pasted from it, so the agreement case fails if either half moves
// on its own.
fn arp_ao_tap_weight(t: f32, voxel: f32, range_w: f32, near: f32) -> f32 {
    if (near >= range_w) {
        return 0.0;
    }
    let k2 = voxel * voxel;
    let solid = max(voxel, near);
    let reach = max(1.0 - t / range_w, 0.0);
    return clamp(reach * solid * solid / max(k2 + t * t, 1.0e-9), 0.0, 1.0);
}

// Cosine-weighted hemisphere direction from two low discrepancy numbers; the
// tangent frame uses common.wgsl's stable-axis picker, so it is deterministic.
fn arp_ao_hemisphere_dir(n: vec3<f32>, t1: f32, t2: f32) -> vec3<f32> {
    let up = ortho_axis(n);
    let tx = normalize(cross(n, up));
    let ty = cross(n, tx);
    let r = sqrt(max(t1, 0.0));
    let a = t2 * 6.28318530718;
    let h = sqrt(max(1.0 - r * r, 0.0));
    return normalize(tx * (cos(a) * r) + ty * (sin(a) * r) + n * h);
}

@compute @workgroup_size(8, 8, 1)
fn cs_dfao_sample(@builtin(global_invocation_id) gid: vec3<u32>) {
    let cam = arp_ao_cam;
    let par = arp_ao_par;
    let out_size = vec2u(textureDimensions(arp_ao_dfao_out));
    if (gid.x >= out_size.x || gid.y >= out_size.y) {
        return;
    }
    let coord = vec2i(i32(gid.x), i32(gid.y));
    let vis = textureLoad(arp_ao_vis, coord, 0);
    if (!arp_is_hit(vis)) {
        textureStore(arp_ao_dfao_out, coord, vec4<f32>(1.0, 1.0, 1.0, 1.0));
        return;
    }
    if (arp_ao_ground_exempt(par, vis)) {
        textureStore(arp_ao_dfao_out, coord, vec4<f32>(1.0, 1.0, 1.0, 1.0));
        return;
    }
    let own_box = arp_ao_own_box(vis.x);
    let s = arp_ao_surface(cam, coord);
    let scene_r = max(cam.eye.w, 1.0e-4);
    let range_w = max(par.dfao_range * scene_r, 1.0e-4);
    let rot = arp_r1(u32(cam.jitter.z), arp_hash2(f32(coord.x) + 17.0, f32(coord.y) + 3.0));
    let rays = min(max(par.dfao_steps, 1u), ARP_MAX_SAMPLES);
    let step_floor = max(range_w * 0.1, 1.0e-4);
    // The lift is where the query's authority starts, so it floors the extent the
    // tap kernel credits; the voxel is the field's own width and the kernel takes
    // the wider of the two, which is what lets dfao.resolution reach the contact.
    // Both are per-frame constants.
    let lift = step_floor * 1.5;
    let voxel = arp_ao_voxel_edge();
    var occ_sum = 0.0;
    var used = 0.0;
    for (var k: u32 = 0u; k < ARP_MAX_SAMPLES; k = k + 1u) {
        if (k >= rays) { break; }
        let dir = arp_ao_hemisphere_dir(s.normal_w,
            arp_r1(k + 1u, rot), arp_r1(k + 7u, rot * 0.5));
        // Lift the origin off the surface so the field cannot read the sheet the
        // sample sits on; the owned-box exclusion below is what handles the volume.
        var t = lift;
        var hit = 0.0;
        var guards = 0u;
        var span_at = -1.0;      // march distance of the last ownership walk
        var span_open = 0.0;     // how clear it proved the way onward
        for (var m: u32 = 0u; m < ARP_MAX_STEPS; m = m + 1u) {
            if (m >= 12u) { break; }   // sphere trace budget: 12 taps per ray
            if (t >= range_w) { break; }
            let probe = s.world + dir * t;
            let uvw = arp_ao_field_uv(par, probe);
            // No bounds rejection here on purpose: breaking would call every ray that
            // left the scene box clean, which is exactly what a reach the box cannot
            // contain must not do. What bounds those taps instead is the distance to
            // the volume's own face -- and that bound is arithmetic, so it is worth
            // asking BEFORE the field is read.
            //
            // Every box cs_dfao_build wrote lies inside the volume, so a probe outside
            // it is at least arp_ao_field_outside away from every one of them. At or
            // above the floor that settles the tap without a read: the trilinear sample
            // of a clamped border cell can only understate the clearance out there (the
            // min below exists precisely because it cannot be trusted there), and the
            // ownership walk cannot contradict a bound that holds for its whole table.
            // Below the floor the field is asked exactly as it was.
            let outside = arp_ao_field_outside(uvw);
            var clearance = outside;
            if (outside < step_floor) {
                let shade = textureSampleLevel(arp_ao_field_tex, arp_ao_samp, uvw, 0.0).r;
                clearance = (1.0 - shade) * range_w;
                if (outside > 0.0) {
                    clearance = min(clearance, outside);
                }
            }
            if (span_at >= 0.0) {
                // A box distance is 1-Lipschitz, so the span a walk cleared at
                // span_at is still clear (shorter by the distance travelled) here.
                // Without the carry the march would be sent back to the walk at
                // every tap, because the field is saturated -- it stores "inside
                // something", and the receiver stays inside its own volume for the
                // whole stretch, so the field alone cannot say where the clear
                // air ends.
                clearance = max(clearance, span_open - (t - span_at));
            }
            if (clearance >= step_floor) {
                t = t + max(step_floor, clearance * 0.8);
                continue;   // the field is empty here, and it bounds every box
            }
            // Something solid is here. Whose? The field cannot say, so the walk
            // over the table says it: the nearest box that is not the one this
            // texel's own draw contributed, and no hit if that box is still
            // further than the floor.
            if (guards >= ARP_AO_SELF_GUARDS) {
                break;   // spent: this ray is inside its own volume, stop paying
            }
            guards = guards + 1u;
            span_at = t;
            var open_fill = 1.0;
            span_open = arp_ao_open_distance(probe, own_box, step_floor, &open_fill);
            if (span_open < step_floor) {
                // A foreign box does fill this tap, so the ray is blocked. How much
                // of a block it is -- the whole hemisphere or the tenth of it that has
                // petals in it -- is the box's own answer, and for a closed box that
                // answer is 1.0. What the tap is worth from here is the other
                // factor's business: arp_ao_tap_weight scores the distance, and it
                // moves for a closed box and a sparse hull alike.
                hit = open_fill * arp_ao_tap_weight(t, voxel, range_w, lift);
                break;   // hit and stop
            }
        }
        occ_sum = occ_sum + hit;
        used = used + 1.0;
    }
    var vis_est = 1.0;
    if (used > 0.0) {
        vis_est = clamp(1.0 - occ_sum / used, 0.0, 1.0);
    }
    let ao = pow(vis_est, max(par.dfao_power, 0.05));
    textureStore(arp_ao_dfao_out, coord, vec4<f32>(ao, 1.0, 1.0, 1.0));
}
