// arp_post.wgsl -- post chain for ARP (owner dev5): AO composite, TAA, the SMAA
// degrade path and the tone operator.
//
// Include chain (SPEC section 14): arp_abi.wgsl, common.wgsl, then this file,
// concatenated in that order. common.wgsl supplies finalize(), linear_to_srgb()
// and the colour-space contract this chain must not drift from.
//
// Entry points:
//   cs_composite      fixed rule min(gtao, dfao) * contact applied to the linear
//                     HDR image, per SPEC section 5.4; writes the internal
//                     "resolved" target
//   cs_taa            reproject with prev_view_proj + depth (there is no motion
//                     vector buffer anywhere in ARP), neighbourhood-clamp the
//                     history sample, blend, write the ping-pong history slot
//   vs_post           fullscreen triangle for the three fragment entries below
//   fs_smaa_edge      edge detect: second-derivative corner strength per axis
//   fs_smaa_weights   blend weights from the edge map (degrade path, TAA off)
//   fs_tone           exposure -> tone operator -> contrast -> encode into the
//                     existing single-sample colour target; applies the SMAA
//                     weights when the ctl block says the SMAA path ran
//
// The composite rule is exactly SPEC section 5.4 and is NOT a parameter:
//
//     occlusion = min(gtao, dfao) * contact
//
// with any disabled (or missing) term equal to 1.0, so the multiplication
// chain simply does not contain it -- the result is byte-identical to that
// term never having run (SPEC section 5.4). The three AO lanes arrive as the
// separate write-only targets of arp_ao.wgsl (machine fact: wgpu on this
// device rejects read-write storage access on rgba16float, so the single
// packed "ao" texture of SPEC section 5.1 cannot be written by three passes);
// the ctl block's lane mask says which lanes actually ran this frame.
//
// Colour chain, one encode total (no double encoding):
//   shading wrote finalize(c, 1u) into hdr, so hdr holds linear light: the
//   display-referred shade result de-encoded by finalize's srgb_target branch.
//   The AO multiply and the tone operator run in that linear space. The last
//   step maps linear -> display with linear_to_srgb() and hands the
//   display-referred result to finalize(c, srgb_target), where srgb_target
//   comes from the ctl block and matches the existing target's format: an
//   unorm target stores the bytes as written (srgb_target 0), an srgb-tagged
//   target re-encodes and needed the pre-linearised value (srgb_target 1).
//   Exactly one encode, on either arm.
//
// Deviations from SPEC section 5.1 that this file depends on (reported for the
// merge): the composite writes its own internal "resolved" texture instead of
// multiplying hdr in place, because hdr cannot be a read-write storage texture
// on this device. Everything else follows the pinned formats: the histories
// hold the pre-tonemap LINEAR result, and smaa_edge / smaa_weights are the
// rgba8unorm render-attachment pair (no storage usage, hence the fragment
// entries), with every neighbour fetch hand-built from textureLoad -- this
// file contains no textureGather.

// ---------------------------------------------------------------------------
// Blocks
// ---------------------------------------------------------------------------

// group 0 binding 5 (the per-pass scratch lane of SPEC section 14's g0 table).
// Sixteen bytes, all u32: everything the CPU had to decide for this frame and
// that is not in the pinned ArpParams block.
struct ArpPostCtl {
    lanes: u32,           // bit0 gtao ran, bit1 dfao ran, bit2 contact ran
    srgb_target: u32,     // passed straight to finalize()
    frames: u32,          // frames present in the history read slot, >= 1
    smaa_active: u32,     // 1 when the SMAA path ran instead of TAA
};

@group(0) @binding(0) var<uniform> arp_post_cam: ArpCamera;
@group(0) @binding(1) var<uniform> arp_post_par: ArpParams;
@group(0) @binding(5) var<uniform> arp_post_ctl: ArpPostCtl;

// Compute inputs (group 3) and outputs (group 4).
@group(3) @binding(0) var arp_post_hdr: texture_2d<f32>;          // linear HDR
@group(3) @binding(1) var arp_post_ao_gtao: texture_2d<f32>;
@group(3) @binding(2) var arp_post_ao_dfao: texture_2d<f32>;
@group(3) @binding(3) var arp_post_ao_contact: texture_2d<f32>;
@group(3) @binding(4) var arp_post_resolved_tex: texture_2d<f32>;
@group(3) @binding(5) var arp_post_depth: texture_depth_2d;
@group(3) @binding(6) var arp_post_history_tex: texture_2d<f32>;
@group(4) @binding(0) var arp_post_resolved: texture_storage_2d<rgba16float, write>;
@group(4) @binding(1) var arp_post_history_out: texture_storage_2d<rgba16float, write>;

// Fragment inputs (group 1; each pipeline binds the subset its entry point
// names, the layouts differ per pass):
//   fs_smaa_edge    b0 = resolved
//   fs_smaa_weights b0 = resolved, b1 = smaa_edge
//   fs_tone         b2 = smaa_weights, b3 = the linear input (history write
//                   slot when TAA ran, resolved otherwise)
@group(1) @binding(0) var arp_post_color_in: texture_2d<f32>;     // resolved
@group(1) @binding(1) var arp_post_edge_in: texture_2d<f32>;      // smaa_edge
@group(1) @binding(2) var arp_post_weight_in: texture_2d<f32>;    // smaa_weights
@group(1) @binding(3) var arp_post_tone_in: texture_2d<f32>;      // linear input

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

// The far-plane window value: what the ARP depth buffer holds where nothing hit.
fn arp_post_is_sky(window: f32) -> bool {
    return window >= 1.0 - 1.0e-6;
}

// Rec.709 luma of a linear colour, for edge detection on the linear image.
fn arp_post_luma(c: vec3<f32>) -> f32 {
    return dot(c, vec3<f32>(0.2126, 0.7152, 0.0722));
}

// textureLoad never clamps coordinates, so every hand-built neighbourhood fetch
// goes through this.
fn arp_post_load_clamped(tex: texture_2d<f32>, c: vec2i, hi: vec2i) -> vec4<f32> {
    return textureLoad(tex, clamp(c, vec2i(0, 0), hi), 0);
}

// ---------------------------------------------------------------------------
// cs_composite -- the fixed AO rule
//
// SPEC section 5.4: occlusion = min(gtao, dfao) * contact, absent terms 1.0.
// Applied once, here, linear-on-linear. A disabled lane is not sampled at all
// (its mask bit is clear), which is what keeps the frame byte-identical to the
// effect never having run: the multiplication chain simply omits the term.
// ---------------------------------------------------------------------------
// The composite's per-texel rule, split from the entry point so the variant below can
// add one test without a second copy of the lane reads. Kept as a plain function rather
// than a uniform branch because a binding an entry point does not reference cannot appear
// in its layout, and the frames that never ask about the sky must not grow a depth binding.
fn arp_post_shaded(coord: vec2i) -> vec4<f32> {
    let hdr = textureLoad(arp_post_hdr, coord, 0);
    var gtao = 1.0;
    var dfao = 1.0;
    var contact = 1.0;
    if ((arp_post_ctl.lanes & 1u) != 0u) {
        gtao = textureLoad(arp_post_ao_gtao, coord, 0).r;
    }
    if ((arp_post_ctl.lanes & 2u) != 0u) {
        dfao = textureLoad(arp_post_ao_dfao, coord, 0).r;
    }
    if ((arp_post_ctl.lanes & 4u) != 0u) {
        contact = textureLoad(arp_post_ao_contact, coord, 0).r;
    }
    // min of the two hemisphere estimates, then the independent ground-contact
    // scale: the rule of SPEC section 5.4 and nothing else.
    let occ = clamp(min(gtao, dfao) * contact, 0.0, 1.0);
    return vec4<f32>(hdr.rgb * occ, hdr.a);
}

@compute @workgroup_size(8, 8, 1)
fn cs_composite(@builtin(global_invocation_id) gid: vec3<u32>) {
    let size = vec2u(u32(arp_post_cam.screen.x), u32(arp_post_cam.screen.y));
    if (gid.x >= size.x || gid.y >= size.y) {
        return;
    }
    let coord = vec2i(i32(gid.x), i32(gid.y));
    textureStore(arp_post_resolved, coord, arp_post_shaded(coord));
}

// Same rule with the empty texels handed back to the attachment's clear value. This is the
// ARP answer to ``renderer.set_background_enabled(False)``, whose shipped mechanism is a
// fragment that never runs: the gradient pass is absent and the discarded fragments keep a
// transparent clear, which is how the canvas shows the widget behind it and how the alpha
// clip test counts clipped pixels. Here the tone pass is the only writer of the target, so
// without this variant every texel is tone mapped and the switch cannot be seen at all.
// Writing the clear's own colour (transparent black) rather than discarding keeps the rule
// in one place: the tone pass maps rgb 0 to black and takes alpha from this lane.
@compute @workgroup_size(8, 8, 1)
fn cs_composite_sky(@builtin(global_invocation_id) gid: vec3<u32>) {
    let size = vec2u(u32(arp_post_cam.screen.x), u32(arp_post_cam.screen.y));
    if (gid.x >= size.x || gid.y >= size.y) {
        return;
    }
    let coord = vec2i(i32(gid.x), i32(gid.y));
    if (arp_post_is_sky(textureLoad(arp_post_depth, coord, 0))) {
        textureStore(arp_post_resolved, coord, vec4<f32>(0.0, 0.0, 0.0, 0.0));
        return;
    }
    textureStore(arp_post_resolved, coord, arp_post_shaded(coord));
}

// ---------------------------------------------------------------------------
// cs_taa -- temporal accumulation without a motion vector buffer
//
// The current resolved texel unprojects through the JITTERED inverse (that is
// where its own ray went), and reprojects through prev_view_proj, which SPEC
// section 3 pins as the PREVIOUS frame's UNJITTERED matrix: the history slots
// are written at current-pixel coordinates, so they are addressed in the
// unjittered grid and the projection lands on the same texel while the camera
// stands still. Sub-pixel differences between frames are exactly the noise the
// blend is here to average. There is no motion vector buffer in ARP, and none
// is needed: geometry cannot move between frames except with the camera, and
// the camera handler decides when a jump invalidates the history.
//
// Blend: w = min(taa.history, 1 - 1/frames), so frame 1 keeps only the current
// image (the frames <= 1 branch never reads history, which is what makes the
// first frame after a clear byte-equal to a cold-start first frame). The
// history sample is pushed into the 3x3 neighbourhood box of the CURRENT image
// -- scaled by taa.clamp around the box centre, so taa.clamp 1.0 is the plain
// box -- which kills the ghost a moved edge would otherwise leave.
// ---------------------------------------------------------------------------
@compute @workgroup_size(8, 8, 1)
fn cs_taa(@builtin(global_invocation_id) gid: vec3<u32>) {
    let cam = arp_post_cam;
    let par = arp_post_par;
    let size = vec2u(u32(cam.screen.x), u32(cam.screen.y));
    if (gid.x >= size.x || gid.y >= size.y) {
        return;
    }
    let coord = vec2i(i32(gid.x), i32(gid.y));
    let cur = textureLoad(arp_post_resolved_tex, coord, 0);
    if (arp_post_ctl.frames <= 1u) {
        textureStore(arp_post_history_out, coord, cur);   // cold start: current only
        return;
    }
    var hist = cur;
    let window = textureLoad(arp_post_depth, coord, 0);
    if (!arp_post_is_sky(window)) {
        let world = arp_world_from_depth(cam, coord, window);
        let prev = cam.prev_view_proj * vec4<f32>(world, 1.0);
        if (abs(prev.w) > 1.0e-5) {
            let u = prev.x / prev.w * 0.5 + 0.5;
            let v = 0.5 - prev.y / prev.w * 0.5;
            if (u >= 0.0 && u < 1.0 && v >= 0.0 && v < 1.0) {
                let pc = vec2i(i32(u * cam.screen.x), i32(v * cam.screen.y));
                let back = textureLoad(arp_post_history_tex, pc, 0);
                // 3x3 neighbourhood box of the current image (9 loads).
                var bmin = cur.rgb;
                var bmax = cur.rgb;
                let hi = vec2i(i32(size.x) - 1, i32(size.y) - 1);
                for (var dy: i32 = -1; dy <= 1; dy = dy + 1) {
                    for (var dx: i32 = -1; dx <= 1; dx = dx + 1) {
                        let nrgb = arp_post_load_clamped(arp_post_resolved_tex,
                            coord + vec2i(dx, dy), hi).rgb;
                        bmin = min(bmin, nrgb);
                        bmax = max(bmax, nrgb);
                    }
                }
                // taa.clamp grows or shrinks the box around its centre before
                // the history sample is cut into it.
                let mid = (bmin + bmax) * 0.5;
                let half = (bmax - bmin) * 0.5 * max(par.taa_clamp, 0.05)
                    + vec3<f32>(1.0e-4);
                hist = vec4<f32>(clamp(back.rgb, mid - half, mid + half), back.a);
            }
        }
    }
    let w = min(par.taa_history, 1.0 - 1.0 / f32(arp_post_ctl.frames));
    let mixed = mix(cur, hist, clamp(w, 0.0, 1.0));
    textureStore(arp_post_history_out, coord, mixed);
}

// ---------------------------------------------------------------------------
// Fullscreen triangle
// ---------------------------------------------------------------------------
struct ArpPostVsOut {
    @builtin(position) pos: vec4<f32>,
};

@vertex
fn vs_post(@builtin(vertex_index) vi: u32) -> ArpPostVsOut {
    var o: ArpPostVsOut;
    let x = select(-1.0, 3.0, vi == 1u);
    let y = select(-1.0, 3.0, vi == 2u);
    o.pos = vec4<f32>(x, y, 0.0, 1.0);
    return o;
}

// ---------------------------------------------------------------------------
// fs_smaa_edge -- edge detect (the degrade path taken when taa.enable is off)
//
// Corner strength per axis, hand-built from five textureLoads (no gather): a
// texel whose value sits sharply off the line drawn by its neighbours, measured
// by the second derivative, is a corner ALONG that axis. Normalised by the
// local luma range so the fixed smaa.threshold reads the same on a dark and on
// a bright image; the dominant axis is flagged in .b/.a so the weight pass
// never blurs along both axes at once.
//
// Output: r = corner strength along x, g = along y, b = 1 when x dominates,
// a = 1 when y dominates. Written into the rgba8unorm smaa_edge attachment.
// ---------------------------------------------------------------------------
@fragment
fn fs_smaa_edge(@builtin(position) frag: vec4<f32>) -> @location(0) vec4<f32> {
    let par = arp_post_par;
    let size = vec2i(i32(arp_post_cam.screen.x), i32(arp_post_cam.screen.y));
    let hi = size - vec2i(1, 1);
    let coord = vec2i(i32(frag.x), i32(frag.y));
    let c = arp_post_load_clamped(arp_post_color_in, coord, hi);
    let l = arp_post_load_clamped(arp_post_color_in, coord + vec2i(-1, 0), hi);
    let r = arp_post_load_clamped(arp_post_color_in, coord + vec2i(1, 0), hi);
    let u = arp_post_load_clamped(arp_post_color_in, coord + vec2i(0, -1), hi);
    let d = arp_post_load_clamped(arp_post_color_in, coord + vec2i(0, 1), hi);
    let lc = arp_post_luma(c.rgb);
    let lx = arp_post_luma(l.rgb) + arp_post_luma(r.rgb);
    let ly = arp_post_luma(u.rgb) + arp_post_luma(d.rgb);
    let h2x = abs(2.0 * lc - lx);
    let h2y = abs(2.0 * lc - ly);
    let local_max = max(max(abs(lc), abs(lx) * 0.5), abs(ly) * 0.5) + 1.0e-4;
    let gate = max(par.smaa_threshold * (0.25 * local_max + 0.02), 0.002);
    let sx = clamp((h2x - gate) / max(h2x, 1.0e-4), 0.0, 1.0);
    let sy = clamp((h2y - gate) / max(h2y, 1.0e-4), 0.0, 1.0);
    if (h2x >= h2y) {
        return vec4<f32>(sx, 0.0, 1.0, 0.0);
    }
    return vec4<f32>(0.0, sy, 0.0, 1.0);
}

// ---------------------------------------------------------------------------
// fs_smaa_weights -- blend weights
//
// The corner gets its weight from the step the neighbour pair actually straddles:
// the pair's luma gap normalised by the luma span of the same triple. A texel on
// a smooth ramp has a gap that is half its own span (the middle of a linear
// transition), a texel on a silhouette edge has the whole span between its two
// neighbours, so smaa.threshold -- which params.py pins to [0, 1] -- reads as a
// contrast gate: 1.0 (the top of the range) never blends anything, the default
// 0.08 softens real steps and leaves flat and ramped interiors alone.
// Weight capped at 0.5 per texel; the edge pass already picked the single axis.
// ---------------------------------------------------------------------------
@fragment
fn fs_smaa_weights(@builtin(position) frag: vec4<f32>) -> @location(0) vec4<f32> {
    let par = arp_post_par;
    let size = vec2i(i32(arp_post_cam.screen.x), i32(arp_post_cam.screen.y));
    let hi = size - vec2i(1, 1);
    let coord = vec2i(i32(frag.x), i32(frag.y));
    let e = arp_post_load_clamped(arp_post_edge_in, coord, hi);
    if (e.b + e.a < 0.5) {
        return vec4<f32>(0.0, 0.0, 0.0, 0.0);   // nothing flagged here
    }
    let c = arp_post_load_clamped(arp_post_color_in, coord, hi);
    let lc = arp_post_luma(c.rgb);
    if (e.b > 0.5) {
        let l = arp_post_load_clamped(arp_post_color_in, coord + vec2i(-1, 0), hi);
        let r = arp_post_load_clamped(arp_post_color_in, coord + vec2i(1, 0), hi);
        let ll = arp_post_luma(l.rgb);
        let lr = arp_post_luma(r.rgb);
        let span = max(max(ll, lr), lc) - min(min(ll, lr), lc);
        let contrast = min(abs(ll - lr) / max(span, 1.0e-4), 1.0);
        let w = e.r * select(0.0, 0.5, contrast > par.smaa_threshold);
        return vec4<f32>(w, 0.0, 0.0, 0.0);
    }
    let u = arp_post_load_clamped(arp_post_color_in, coord + vec2i(0, -1), hi);
    let d = arp_post_load_clamped(arp_post_color_in, coord + vec2i(0, 1), hi);
    let lu = arp_post_luma(u.rgb);
    let ld = arp_post_luma(d.rgb);
    let span = max(max(lu, ld), lc) - min(min(lu, ld), lc);
    let contrast = min(abs(lu - ld) / max(span, 1.0e-4), 1.0);
    let w = e.g * select(0.0, 0.5, contrast > par.smaa_threshold);
    return vec4<f32>(0.0, w, 0.0, 0.0);
}

// ---------------------------------------------------------------------------
// fs_tone -- tone map, optional SMAA apply, single display encode
//
// Input is the LINEAR image: the history write slot when TAA ran, resolved
// otherwise (the Python side binds the right texture; the ctl flag only says
// whether to apply the corner weights first). With ctl.smaa_active set the
// blend is applied from four textureLoads of the same linear image -- hand
// built, no gather. Then exposure, the operator picked by the tone_operator
// flag lane and normalised to tone.white, the contrast pivot and the one and
// only display encode. The attachment is the existing single-sample colour
// target: ARP never adds an offscreen final copy and never touches an MSAA
// attachment.
//
// Operators, all monotone; reinhard and filmic map exactly tone.white to
// display 1.0, the fitted ACES curve reaches 1 a little earlier (clamped):
//   reinhard 0: extended curve x(1 + x/W^2)/(1 + x). Strictly below 1 for
//              every x < W, so nothing under the white point can clip to 255.
//   aces     1: the Narkowicz fit on x/W, clamped to [0,1].
//   filmic   2: Hable shoulder normalised so white lands on 1.
// ---------------------------------------------------------------------------
fn arp_post_reinhard(x: f32, white: f32) -> f32 {
    let w2 = max(white * white, 1.0e-4);
    return clamp(x * (1.0 + x / w2) / (1.0 + max(x, 0.0)), 0.0, 1.0);
}

fn arp_post_aces(x: f32) -> f32 {
    let num = x * (2.51 * x + 0.03);
    let den = x * (2.43 * x + 0.59) + 0.14;
    return clamp(num / max(den, 1.0e-4), 0.0, 1.0);
}

fn arp_post_filmic_raw(x: f32) -> f32 {
    // Hable: A shoulder strength, B mid bias, C linear amplification, D knee,
    // E knee floor, F knee shoulder.
    let a = 0.15;
    let b = 0.50;
    let c = 0.10;
    let d = 0.20;
    let e = 0.02;
    let f = 0.30;
    return (x * (a * x + c * b) + d * e) / (x * (a * x + b) + d * f);
}

fn arp_post_filmic(x: f32, white: f32) -> f32 {
    let w = max(white, 0.05);
    let full = max(arp_post_filmic_raw(w) - arp_post_filmic_raw(0.0), 1.0e-4);
    return clamp((arp_post_filmic_raw(min(x, w)) - arp_post_filmic_raw(0.0)) / full,
        0.0, 1.0);
}

fn arp_post_tone_scalar(x: f32, op: u32, white: f32) -> f32 {
    let v = max(x, 0.0);
    if (op == ARP_TONE_ACES) {
        return arp_post_aces(v / max(white, 0.05));
    }
    if (op == ARP_TONE_FILMIC) {
        return arp_post_filmic(v, white);
    }
    return arp_post_reinhard(v, white);
}

@fragment
fn fs_tone(@builtin(position) frag: vec4<f32>) -> @location(0) vec4<f32> {
    let ctl = arp_post_ctl;
    let par = arp_post_par;
    let size = vec2i(i32(arp_post_cam.screen.x), i32(arp_post_cam.screen.y));
    let hi = size - vec2i(1, 1);
    let coord = vec2i(i32(frag.x), i32(frag.y));
    var lin = textureLoad(arp_post_tone_in, clamp(coord, vec2i(0, 0), hi), 0);
    if (ctl.smaa_active == 1u) {
        let w = textureLoad(arp_post_weight_in, clamp(coord, vec2i(0, 0), hi), 0);
        if (w.r + w.g > 0.0) {
            let hl = arp_post_load_clamped(arp_post_tone_in, coord + vec2i(-1, 0), hi).rgb;
            let hr = arp_post_load_clamped(arp_post_tone_in, coord + vec2i(1, 0), hi).rgb;
            let hu = arp_post_load_clamped(arp_post_tone_in, coord + vec2i(0, -1), hi).rgb;
            let hd = arp_post_load_clamped(arp_post_tone_in, coord + vec2i(0, 1), hi).rgb;
            let mixed = mix(lin.rgb, (hl + hr) * 0.5, clamp(w.r, 0.0, 1.0));
            lin = vec4<f32>(mix(mixed, (hu + hd) * 0.5, clamp(w.g, 0.0, 1.0)), lin.a);
        }
    }
    let exposure = max(par.tone_exposure, 0.0);
    let white = max(par.tone_white, 0.05);
    let op = par.tone_operator;
    var tone = vec3<f32>(
        arp_post_tone_scalar(lin.r * exposure, op, white),
        arp_post_tone_scalar(lin.g * exposure, op, white),
        arp_post_tone_scalar(lin.b * exposure, op, white)
    );
    let k = clamp(par.tone_contrast, 0.0, 2.0);
    tone = clamp((tone - vec3<f32>(0.5)) * k + vec3<f32>(0.5),
        vec3<f32>(0.0), vec3<f32>(1.0));
    let display = linear_to_srgb(tone);
    return finalize(vec4<f32>(display, clamp(lin.a, 0.0, 1.0)), ctl.srgb_target);
}
