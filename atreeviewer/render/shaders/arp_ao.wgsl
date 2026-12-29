// arp_ao.wgsl -- ambient occlusion and contact shadow entries for ARP (owner dev2).
//
// Entry points (all compute, and all single-sample: ARP never touches an MSAA
// attachment, and the one msaa_sample_count probe in render/device.py stays the only
// sample-count question in the repository):
//
//   cs_gtao         GTAO: tangent-plane march over the depth buffer in screen
//                   space, Hi-Z accelerated, writes ao_gtao.r
//   cs_contact      contact shadow: short march along the frustum ray toward the
//                   forward axis, writes ao_contact.r, at frame resolution
//   cs_dfao_build   build the DFAO distance volume from per-draw AABBs, writes
//                   dfao_field (rgba8unorm 3D)
//   cs_dfao_sample  sphere-trace the DFAO volume with the box the receiver's own
//                   draw contributed excluded by identity, writes ao_dfao.r
//   cs_ao_upsample  bilinear-plus-depth bilateral lift of one low-resolution march
//                   back to frame resolution, writes the lane texture the composite
//                   binds
//
// Resolution: advrender/ao.py owns AO_MARCH_SCALE, which says how many times
// smaller than the frame the two screen-space marches run. cs_gtao and
// cs_dfao_sample size themselves from the texture they write
// (textureDimensions of the storage binding), so a scale of 1 is the old one-pass
// route with no upsample and no behaviour change, and any other scale routes
// through cs_ao_upsample. What the composite sees is always one full-resolution
// texture per lane holding one scalar in .r.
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
// Binding 7 of group 3 and binding 3 of group 4 belong to cs_ao_upsample: the
// march target it lifts and the frame-resolution lane it fills.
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

// The eye depth a march position lands on, given the uv it produced and the
// window depth read there. Inverting the march's own projection by hand -- rather
// than taking world back through inv_view_proj and then the view -- is what keeps
// the two ends agreeing: the uv a march produces is an UNJITTERED screen position,
// and inv_view_proj is the inverse of the SHEARED one, so reconstructing a world
// point from a marched texel shifts it by up to half a texel away from the plane
// the march rides on. The stored eye depth and the unjittered uv are exactly the
// pair this inverts.
fn arp_ao_eye_of_uv(cam: ArpCamera, uv: vec2<f32>, window: f32) -> f32 {
    return arp_eye_depth(cam.depth_range.x, arp_ao_far(cam), window);
}

// View-space position of an unjittered screen point at a known eye depth. Only
// the two scale rows of the projection are used, which is the shape
// render/camera_util.perspective emits and what arp_ao_texel_world already assumes;
// a future off-axis projection has to be given a real inverse, and both then read
// the same assumption.
fn arp_ao_view_of_uv(cam: ArpCamera, uv: vec2<f32>, eye: f32) -> vec3<f32> {
    let p00 = max(abs(cam.proj[0][0]), 1.0e-4);
    let p11 = max(abs(cam.proj[1][1]), 1.0e-4);
    return vec3<f32>((uv.x * 2.0 - 1.0) * eye / p00,
        (1.0 - uv.y * 2.0) * eye / p11, -eye);
}

// The frame texel a low-resolution march texel queries.
//
// advrender/ao.py may hand cs_gtao and cs_dfao_sample a target that is a whole
// number of times smaller than the frame, and the answer goes back to full
// resolution through cs_ao_upsample. Which texel of its block a low-res texel
// stands for is the pass's whole quality decision, so it is one function: the
// NEAREST surface in the block (the smallest window depth, which is also what
// skips a block whose only content is sky), so a thin branch keeps its
// occlusion in whichever block it lands in and a foreground leaf's shade is
// never booked against the background behind it.
struct ArpAoBlock {
    coord: vec2i,      // the frame texel queried
    window: f32,       // its window depth
    hit: bool,         // something nearer than the far plane in the block
};

fn arp_ao_block(cam: ArpCamera, out_size: vec2u, gid: vec2u) -> ArpAoBlock {
    var b: ArpAoBlock;
    let full = vec2u(u32(cam.screen.x), u32(cam.screen.y));
    let sx = max(full.x / max(out_size.x, 1u), 1u);
    let sy = max(full.y / max(out_size.y, 1u), 1u);
    let base = min(gid * vec2u(sx, sy), full - vec2u(1u, 1u));
    b.coord = vec2i(i32(base.x), i32(base.y));
    b.window = textureLoad(arp_ao_depth, b.coord, 0);
    b.hit = b.window < 1.0 - 1.0e-6;
    if (sx <= 1u && sy <= 1u) {
        return b;
    }
    // The rest of the block. A scale past two reads only its near corner, which
    // is a coarser answer rather than a wrong one, and the Python side never asks
    // for more than half.
    for (var oy: u32 = 0u; oy < 2u; oy = oy + 1u) {
        for (var ox: u32 = 0u; ox < 2u; ox = ox + 1u) {
            if (ox >= sx && oy >= sy) { continue; }
            if (ox == 0u && oy == 0u) { continue; }
            let c = min(base + vec2u(ox, oy), full - vec2u(1u, 1u));
            let d = textureLoad(arp_ao_depth, vec2i(i32(c.x), i32(c.y)), 0);
            if (d < b.window) {
                b.window = d;
                b.coord = vec2i(i32(c.x), i32(c.y));
            }
        }
    }
    b.hit = b.window < 1.0 - 1.0e-6;
    return b;
}

// cs_gtao's own surface read, entirely in view space.
//
// arp_ao_surface builds a world position and a world normal because cs_dfao_sample
// marches a world hemisphere and cs_contact tests a world rise. cs_gtao needs
// neither: every test it makes is a distance and an angle inside the tangent plane
// at the query point, and a rotation carries both unchanged. Doing the block's
// rebuild in view space costs the entry five 4x4 matrix multiplies less per texel,
// and a cross product of view differences is the view image of the cross product
// arp_ao_world_normal takes, so the normal agrees with the old one by construction
// rather than by luck.
struct ArpAoViewSurface {
    view: vec3<f32>,
    eye: f32,
    normal_v: vec3<f32>,
    uv: vec2<f32>,
    texel: vec2<f32>,     // world units per frame texel, x then y
};

fn arp_ao_uv_of_coord(cam: ArpCamera, coord: vec2i) -> vec2<f32> {
    let size = vec2<f32>(cam.screen.x, cam.screen.y);
    return (vec2<f32>(f32(coord.x), f32(coord.y)) + vec2<f32>(0.5, 0.5))
        / max(size, vec2<f32>(1.0, 1.0));
}

fn arp_ao_view_surface(cam: ArpCamera, coord: vec2i) -> ArpAoViewSurface {
    var s: ArpAoViewSurface;
    let frame = vec2i(i32(cam.screen.x), i32(cam.screen.y));
    let edge = max(frame - vec2i(1, 1), vec2i(0, 0));
    let per_eye = arp_ao_texel_world(cam, 1.0);
    s.texel = per_eye;
    let window = textureLoad(arp_ao_depth, coord, 0);
    s.uv = arp_ao_uv_of_coord(cam, coord);
    s.eye = arp_ao_eye_of_uv(cam, s.uv, window);
    s.view = arp_ao_view_of_uv(cam, s.uv, s.eye);
    // Central differences of the four neighbours, each mirrored across a far
    // neighbour so a silhouette does not feed the far plane into the cross
    // product -- arp_ao_world_normal's rule, applied to the depths loaded here.
    let lxy = clamp(coord + vec2i(-1, 0), vec2i(0, 0), edge);
    let rxy = clamp(coord + vec2i(1, 0), vec2i(0, 0), edge);
    let uxy = clamp(coord + vec2i(0, -1), vec2i(0, 0), edge);
    let vxy = clamp(coord + vec2i(0, 1), vec2i(0, 0), edge);
    var dl = textureLoad(arp_ao_depth, lxy, 0);
    var dr = textureLoad(arp_ao_depth, rxy, 0);
    var du = textureLoad(arp_ao_depth, uxy, 0);
    var dv = textureLoad(arp_ao_depth, vxy, 0);
    if (dl >= 1.0 - 1.0e-6) { dl = dr; }
    if (dr >= 1.0 - 1.0e-6) { dr = dl; }
    if (du >= 1.0 - 1.0e-6) { du = dv; }
    if (dv >= 1.0 - 1.0e-6) { dv = du; }
    let luv = arp_ao_uv_of_coord(cam, lxy);
    let ruv = arp_ao_uv_of_coord(cam, rxy);
    let uuv = arp_ao_uv_of_coord(cam, uxy);
    let vuv = arp_ao_uv_of_coord(cam, vxy);
    let pl = arp_ao_view_of_uv(cam, luv, arp_ao_eye_of_uv(cam, luv, dl));
    let pr = arp_ao_view_of_uv(cam, ruv, arp_ao_eye_of_uv(cam, ruv, dr));
    let pu = arp_ao_view_of_uv(cam, uuv, arp_ao_eye_of_uv(cam, uuv, du));
    let pv = arp_ao_view_of_uv(cam, vuv, arp_ao_eye_of_uv(cam, vuv, dv));
    var n = cross(pr - pl, pv - pu);
    if (dot(n, n) < 1.0e-14) {
        // Flat or degenerate neighbourhood: face the camera, the same answer
        // arp_ao_world_normal falls back to and the only one that keeps the
        // slice test finite.
        s.normal_v = vec3<f32>(0.0, 0.0, 1.0);
        return s;
    }
    s.normal_v = normalize(n);
    if (s.normal_v.z < 0.0) {
        s.normal_v = -s.normal_v;   // the camera looks down -Z, so +Z is outward
    }
    return s;
}

// The window depth at the exact texel a march position lands on. Sky reads as
// 1.0, the same convention arp_ao_world_normal uses for a far neighbour.
fn arp_ao_march_window(cam: ArpCamera, uv: vec2<f32>) -> f32 {
    return textureLoad(arp_ao_depth, arp_ao_march_coord(cam, uv), 0);
}

// The mip whose footprint is at least `texels` wide, clamped to the built chain.
// The answer is ceil(log2(texels)) and nothing else, so it is read off the leading
// zero count of the rounded-up span rather than walked: this sat inside the march,
// where the walk cost sixteen compares per body to reach a four-tap footprint.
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
// march breaks a slice early once it reads fully occluded (stop on hit); an
// empty footprint costs one compare because the pyramid answers with the far
// plane (skip empty regions).
// ---------------------------------------------------------------------------
@compute @workgroup_size(8, 8, 1)
fn cs_gtao(@builtin(global_invocation_id) gid: vec3<u32>) {
    let cam = arp_ao_cam;
    let par = arp_ao_par;
    let out_size = vec2u(textureDimensions(arp_ao_out));
    if (gid.x >= out_size.x || gid.y >= out_size.y) {
        return;
    }
    let texel = vec2i(i32(gid.x), i32(gid.y));
    let blk = arp_ao_block(cam, out_size, vec2u(gid.x, gid.y));
    // The three answers below are the lane's identity -- no occlusion -- AND a
    // statement that the block has nothing to offer the upsample. Blue is that
    // statement, and a block marked dead is never blended, so a sky texel beside a
    // leaf keeps the sky's answer rather than wearing a leaf's shade.
    if (!blk.hit) {
        textureStore(arp_ao_out, texel, vec4<f32>(1.0, 1.0, 0.0, 1.0));
        return;
    }
    let coord = blk.coord;
    let vis = textureLoad(arp_ao_vis, coord, 0);
    if (!arp_is_hit(vis)) {
        textureStore(arp_ao_out, texel, vec4<f32>(1.0, 1.0, 0.0, 1.0));
        return;
    }
    if (arp_ao_ground_exempt(par, vis)) {
        textureStore(arp_ao_out, texel, vec4<f32>(1.0, 1.0, 0.0, 1.0));
        return;
    }
    let s = arp_ao_view_surface(cam, coord);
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
    let texel_x = max(s.texel.x * s.eye, 1.0e-6);
    let margin_y = s.texel.y * 0.1;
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
            let step_world = (f32(m) + 0.5) / f32(march_steps) * radius;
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
                let e = arp_ao_eye_of_uv(cam, uv, win);
                let sample_view = arp_ao_view_of_uv(cam, uv, e);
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
                let margin = max(margin_y * max(march_eye, 1.0e-4), 1.0e-5);
                if (h <= margin) { continue; }
                let horizon = atan2(h, max(lateral, 1.0e-4)) * (2.0 / 3.14159265);
                let decay = clamp(1.0 - lateral / radius, 0.0, 1.0);
                let w = clamp(horizon * max(par.gtao_scale, 0.0), 0.0, 1.0) * decay;
                if (w > dir_occ) { dir_occ = w; }
                if (dir_occ >= 1.0) { break; }
            }
            if (dir_occ >= 1.0) { break; }
        }
        occ_sum = occ_sum + min(dir_occ, 1.0);
        used = used + 1.0;
    }
    var vis_est = 1.0;
    if (used > 0.0) {
        vis_est = clamp(1.0 - occ_sum / used, 0.0, 1.0);
    }
    let ao = pow(vis_est, max(par.gtao_power, 0.05));
    // Green and blue are the bilateral upsample's two claims about this texel: the
    // eye depth of the surface the march actually queried, and whether the value
    // means anything at all. cs_ao_upsample puts them back at frame resolution and
    // writes the lane with only the red term, so what the composite binds never
    // sees the scratch channels.
    textureStore(arp_ao_out, texel, vec4<f32>(ao, s.eye, 1.0, 1.0));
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
// Writes: dfao_field, an rgba8unorm 3D volume over the scene AABB inflated by
// dfao.range: 1.0 deep inside, 0.0 at dfao.range away (analytic box SDF, union
// by minimum over the draws). The Python side rebuilds only when the asset /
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

@compute @workgroup_size(4, 4, 4)
fn cs_dfao_build(@builtin(global_invocation_id) gid: vec3<u32>) {
    let res = arp_ao_scratch.y;
    if (gid.x >= res || gid.y >= res || gid.z >= res) {
        return;
    }
    let par = arp_ao_par;
    let scene_r = max(arp_ao_cam.eye.w, 1.0e-4);
    let range_w = max(par.dfao_range * scene_r, 1.0e-4);
    let lo = arp_ao_boxes[0].xyz - vec3<f32>(range_w);
    let hi = arp_ao_boxes[1].xyz + vec3<f32>(range_w);
    let cell = (hi - lo) / vec3<f32>(f32(res));
    let p = lo + (vec3<f32>(f32(gid.x), f32(gid.y), f32(gid.z))
        + vec3<f32>(0.5, 0.5, 0.5)) * cell;
    var best = 1.0e6;
    let count = min(arp_ao_scratch.x, ARP_AO_MAX_BOXES);
    for (var i: u32 = 0u; i < ARP_AO_MAX_BOXES; i = i + 1u) {
        if (i >= count) { break; }
        let b_lo = arp_ao_boxes[2u + i * 2u].xyz;
        let b_hi = arp_ao_boxes[3u + i * 2u].xyz;
        let d = arp_ao_box_distance(p, b_lo, b_hi);
        if (d < best) { best = d; }
        // Inside any box the field is already saturated, and a deeper box cannot
        // make shade exceed 1.0, so the walk stops at the first one that swallows
        // the texel. The stored value is a saturation level, not a distance, so
        // this loses nothing the sample pass can use.
        if (best <= 0.0) { break; }
    }
    let shade = clamp(1.0 - best / range_w, 0.0, 1.0);
    textureStore(arp_ao_field, vec3i(i32(gid.x), i32(gid.y), i32(gid.z)),
        vec4<f32>(shade, 0.0, 0.0, 1.0));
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
    let scene_r = max(arp_ao_cam.eye.w, 1.0e-4);
    let range_w = max(par.dfao_range * scene_r, 1.0e-4);
    let lo = arp_ao_boxes[0].xyz - vec3<f32>(range_w);
    let hi = arp_ao_boxes[1].xyz + vec3<f32>(range_w);
    return (world - lo) / max(hi - lo, vec3<f32>(1.0e-5));
}

// The edge of one voxel of the field, in world units. cs_dfao_build lays
// arp_ao_scratch.y^3 cells over the scene AABB inflated by range_w, which is the
// same lo/hi map arp_ao_field_uv reads, so the two cannot disagree about where a
// cell is. The mean of the three cell edges is taken because the kernel is
// isotropic and the volume is not: a flat wide scene has a coarse x and a fine
// y, and what bounds localisation is the length the grid actually spends.
fn arp_ao_voxel_edge(range_w: f32) -> f32 {
    let res = max(arp_ao_scratch.y, 1u);
    let lo = arp_ao_boxes[0].xyz - vec3<f32>(range_w);
    let hi = arp_ao_boxes[1].xyz + vec3<f32>(range_w);
    let cell = (hi - lo) / vec3<f32>(f32(res));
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
// The anchor tap now books 0.4832 / 0.6394 / 0.7853 at 32 / 64 / 128 voxels
// (tier D bake: range_w 0.6470, lift 0.0970, voxel 0.1114 / 0.0557 / 0.0278),
// rising toward the old 0.85 as the field sharpens. That ordering is the row's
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
    let texel = vec2i(i32(gid.x), i32(gid.y));
    // The same block rule cs_gtao uses: the field is a world-space quantity, so a
    // quarter of the probes miss nothing that a whole one would have found, and the
    // nearest surface of the block is the one whose own volume has to be excluded.
    let blk = arp_ao_block(cam, out_size, vec2u(gid.x, gid.y));
    if (!blk.hit) {
        textureStore(arp_ao_dfao_out, texel, vec4<f32>(1.0, 1.0, 0.0, 1.0));
        return;
    }
    let coord = blk.coord;
    let vis = textureLoad(arp_ao_vis, coord, 0);
    if (!arp_is_hit(vis)) {
        textureStore(arp_ao_dfao_out, texel, vec4<f32>(1.0, 1.0, 0.0, 1.0));
        return;
    }
    if (arp_ao_ground_exempt(par, vis)) {
        textureStore(arp_ao_dfao_out, texel, vec4<f32>(1.0, 1.0, 0.0, 1.0));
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
    let voxel = arp_ao_voxel_edge(range_w);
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
            if (uvw.x < 0.0 || uvw.x > 1.0 || uvw.y < 0.0 || uvw.y > 1.0
                || uvw.z < 0.0 || uvw.z > 1.0) {
                break;
            }
            let shade = textureSampleLevel(arp_ao_field_tex, arp_ao_samp, uvw, 0.0).r;
            var clearance = (1.0 - shade) * range_w;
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
    // Green and blue carry the block through cs_ao_upsample, exactly as cs_gtao's
    // do, and the composite still sees a red-only lane.
    textureStore(arp_ao_dfao_out, texel, vec4<f32>(ao, s.eye, 1.0, 1.0));
}

// ---------------------------------------------------------------------------
// cs_ao_upsample -- put a low-resolution march back at frame resolution
//
// Reads: visibility, depth, one lane's march target. Writes: that lane's frame
// resolution texture, which is what arp_post.wgsl binds.
//
// Both screen-space marches can answer a 2x2 block of texel once instead of four
// times, but the composite reads one value per texel and the crevice this lane
// exists for is two texels wide, so the answer has to come back up. Nearest or
// bilinear would smear a foreground leaf's shade across the sky behind it and
// brighten the leaf's own edge, so the weights here are the ones the march itself
// used: a block counts for a texel only while the surface the block queried is the
// surface the texel is standing on. Blue is that claim from the march's side (0 for
// sky, the analytic plane when the plane is exempt, and for anything the march
// refused to answer for), and the depth comparison is made against the texel's own
// eye depth at frame resolution. A texel whose whole neighbourhood is refused
// stores the identity, not a guess: an upsample that cannot prove where its value
// came from is an AO term applied to the wrong surface, which is the failure this
// lane has spent two rounds learning to name.
// ---------------------------------------------------------------------------
@group(3) @binding(7) var arp_ao_lane_src: texture_2d<f32>;
@group(4) @binding(3) var arp_ao_up_out: texture_storage_2d<rgba16float, write>;

@compute @workgroup_size(8, 8, 1)
fn cs_ao_upsample(@builtin(global_invocation_id) gid: vec3<u32>) {
    let cam = arp_ao_cam;
    let par = arp_ao_par;
    let size = vec2u(u32(cam.screen.x), u32(cam.screen.y));
    if (gid.x >= size.x || gid.y >= size.y) {
        return;
    }
    let coord = vec2i(i32(gid.x), i32(gid.y));
    let vis = textureLoad(arp_ao_vis, coord, 0);
    if (!arp_is_hit(vis) || arp_ao_ground_exempt(par, vis)) {
        textureStore(arp_ao_up_out, coord, vec4<f32>(1.0, 1.0, 1.0, 1.0));
        return;
    }
    let window = textureLoad(arp_ao_depth, coord, 0);
    let eye = arp_ao_eye_of_uv(cam, arp_ao_uv_of_coord(cam, coord), window);
    let src = vec2u(textureDimensions(arp_ao_lane_src));
    if (src.x == size.x && src.y == size.y) {
        // The march ran at frame resolution: nothing to interpolate, and reading
        // the lane straight through keeps the one-pass route exactly the old pass.
        let only = textureLoad(arp_ao_lane_src, coord, 0);
        textureStore(arp_ao_up_out, coord, vec4<f32>(only.r, 1.0, 1.0, 1.0));
        return;
    }
    let scene_r = max(cam.eye.w, 1.0e-4);
    // A block is the texel's surface while it agrees to within a few percent of
    // the texel's own depth, which is the same tolerance the march's self-occlusion
    // margin works inside, and a floor a scene radius away so an exempt or empty
    // neighbourhood cannot be argued into agreement by a far plane.
    let tol = max(0.04 * eye, 0.01 * scene_r);
    // Where the texel's own centre falls on the block grid, and the fraction left
    // toward the next one. Interpolating at the centre is what keeps the lifted field
    // from leaning: a floor(x / 2) window hands every texel its own block plus the one
    // down and to the right, which moves the whole AO pattern half a block.
    let fx = (f32(coord.x) + 0.5) * f32(src.x) / f32(size.x) - 0.5;
    let fy = (f32(coord.y) + 0.5) * f32(src.y) / f32(size.y) - 0.5;
    let ix = i32(floor(fx));
    let iy = i32(floor(fy));
    let tx = fx - f32(ix);
    let ty = fy - f32(iy);
    let last_x = i32(max(src.x, 1u)) - 1;
    let last_y = i32(max(src.y, 1u)) - 1;
    var sum = 0.0;
    var weight = 0.0;
    for (var oy: i32 = 0; oy < 2; oy = oy + 1) {
        // select(f, t, e) is t while e holds, so the tap at the lower index carries
        // the distance to the upper one and the tap above carries the distance itself.
        let wy = select(1.0 - ty, ty, oy == 1);
        let sy = clamp(iy + oy, 0, last_y);
        for (var ox: i32 = 0; ox < 2; ox = ox + 1) {
            let wx = select(1.0 - tx, tx, ox == 1);
            let bw = wx * wy;
            if (bw <= 0.0) { continue; }
            let tap = textureLoad(arp_ao_lane_src,
                vec2i(clamp(ix + ox, 0, last_x), sy), 0);
            if (tap.b <= 0.0) { continue; }
            let near = abs(tap.g - eye) / tol;
            if (near >= 1.0) { continue; }
            let w = bw * (1.0 - near);
            sum = sum + w * tap.r;
            weight = weight + w;
        }
    }
    var ao = 1.0;
    if (weight > 0.0) {
        ao = clamp(sum / weight, 0.0, 1.0);
    }
    textureStore(arp_ao_up_out, coord, vec4<f32>(ao, 1.0, 1.0, 1.0));
}
