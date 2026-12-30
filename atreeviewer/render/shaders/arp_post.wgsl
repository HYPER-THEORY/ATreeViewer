// arp_post.wgsl -- post chain for ARP (owner dev5): AO composite, TAA, the SMAA
// degrade path and the tone operator.
//
// Include chain (SPEC section 14): arp_abi.wgsl, common.wgsl, then this file,
// concatenated in that order. common.wgsl supplies finalize(), linear_to_srgb()
// and the colour-space contract this chain must not drift from.
//
// Entry points:
//   cs_composite      fixed rule min(gtao, dfao) * contact, applied to the
//                     ambient share of the linear HDR image per SPEC section 5.4
//                     plus the reach rule below; writes the internal "resolved"
//                     target
//   cs_taa            reproject with prev_view_proj + depth (there is no motion
//                     vector buffer anywhere in ARP), neighbourhood-clamp the
//                     history sample, blend, write the ping-pong history slot
//   vs_post           fullscreen triangle for the three fragment entries below
//   fs_smaa_edge      edge detect: second-derivative corner strength per axis
//   fs_smaa_weights   blend weights from the edge map (degrade path, TAA off)
//   fs_tone           exposure -> tone operator -> contrast -> into the existing
//                     single-sample colour target; applies the SMAA weights when
//                     the ctl block says the SMAA path ran
//   fs_tone_bg        fs_tone with the shipped background ramp (contract 4.3) put
//                     under the texels the depth buffer reports as empty, for a
//                     frame whose clear is opaque and therefore shows no gradient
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
//   fs_tone_bg      b2, b3 as fs_tone, plus b4 = the ARP depth for the sky test
@group(1) @binding(0) var arp_post_color_in: texture_2d<f32>;     // resolved
@group(1) @binding(1) var arp_post_edge_in: texture_2d<f32>;      // smaa_edge
@group(1) @binding(2) var arp_post_weight_in: texture_2d<f32>;    // smaa_weights
@group(1) @binding(3) var arp_post_tone_in: texture_2d<f32>;      // linear input
@group(1) @binding(4) var arp_post_bg_depth: texture_depth_2d;    // sky mask source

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

// World position of the scene point the DISPLAY slot coord is meant to show, as
// opposed to the point the jittered raster actually put there.
//
// arp_world_from_depth builds its NDC from coord + 0.5 and runs it through the
// jittered inverse, which is right for every other pass in ARP: their texel holds
// the ray that made it. cs_taa wants the other one. The history is indexed by
// display slots, and a slot is supposed to accumulate one stretch of the picture
// across frames, so the ray has to start from the unjittered centre.
//
// The shear in view_proj is a pure NDC translation, so the jittered matrix sends
// the scene at base texel p to p + jitter.x: a texel r shows base r - jitter, and
// the jittered inverse fed r returns the base at r - jitter. Getting back the
// unjittered centre c + 0.5 therefore means asking for r = c + 0.5 + jitter, which
// is the sign below. It reads as "add the shear you are about to remove" because
// the inverse is doing the removing. Feeding the plain c + 0.5 instead -- what the
// pass did -- returns the point the shear moved on purpose, and the reprojected
// slot comes back a jitter behind, where +-0.5 texel is a whole texel once the
// fetch truncates.
fn arp_post_base_world(cam: ArpCamera, coord: vec2i, depth: f32) -> vec3<f32> {
    let size = vec2<f32>(cam.screen.x, cam.screen.y);
    let centre = vec2<f32>(f32(coord.x) + 0.5, f32(coord.y) + 0.5) + cam.jitter.xy;
    let ndc = vec4<f32>(
        2.0 * centre.x / size.x - 1.0,
        1.0 - 2.0 * centre.y / size.y,
        depth,
        1.0
    );
    let back = cam.inv_view_proj * ndc;
    return back.xyz / back.w;
}

// History colour at a texel CENTRE, resampled by hand.
//
// Four textureLoads and an arithmetic blend, deliberately not a sampled filter:
// the result is bit-stable for one pair of coordinates whatever the device makes
// of a linear sampler, which is what the determinism tier in
// tests/test_advrender_determinism.py asks for. The -0.5 is the whole point of
// taking a centre rather than an index: a reprojection that lands on the slot it
// started from hands back centre = coord + 0.5, whose weights are exactly zero,
// so a still camera gets the plain point sample it always got and only real
// motion costs a tap.
fn arp_post_history_at(tex: texture_2d<f32>, centre: vec2<f32>,
                       size: vec2<f32>) -> vec4<f32> {
    let hi = vec2<f32>(size.x - 1.0, size.y - 1.0);
    let p = clamp(centre - vec2<f32>(0.5, 0.5), vec2<f32>(0.0, 0.0), hi);
    let lo = vec2i(i32(floor(p.x)), i32(floor(p.y)));
    let up = min(lo + vec2i(1, 1), vec2i(i32(hi.x), i32(hi.y)));
    let f = p - vec2<f32>(f32(lo.x), f32(lo.y));
    let a = textureLoad(tex, lo, 0);
    let b = textureLoad(tex, vec2i(up.x, lo.y), 0);
    let c = textureLoad(tex, vec2i(lo.x, up.y), 0);
    let d = textureLoad(tex, up, 0);
    let ab = mix(a, b, f.x);
    let cd = mix(c, d, f.x);
    return mix(ab, cd, f.y);
}

// ---------------------------------------------------------------------------
// The shipped background ramp, for the entry point that has to carry it
//
// background.wgsl owns this gradient and atreeviewer/render/background.py is its byte
// exact CPU twin. The numbers are restated here rather than shared because the include
// chain (SPEC section 14) prefixes arp_abi.wgsl and common.wgsl only: a helper in
// background.wgsl is not visible to an ARP pass, and one moved into common.wgsl would put
// the shipped display path's background spec inside the file every other shader compiles.
// The restatement is pinned, not trusted: the acceptance tier compares an ARP frame's
// empty texels against background.expected_bytes for the same camera, so a coefficient
// edited here and not there fails a test.
//
// Contract 4.3 again, in the shipped file's words: t = 0.5 + 0.5 * dot(normalize(ray), up)
// is the elevation of the pixel's world space view ray, so orbiting swings the gradient
// around the horizon instead of pasting a band on the top of the frame.
// ---------------------------------------------------------------------------
const ARP_BG_SKY_TOP: vec3<f32> = vec3<f32>(189.0 / 255.0, 195.0 / 255.0, 199.0 / 255.0);
const ARP_BG_GROUND_BOTTOM: vec3<f32> = vec3<f32>(44.0 / 255.0, 62.0 / 255.0, 80.0 / 255.0);
const ARP_BG_IGN_A: f32 = 0.06711056;
const ARP_BG_IGN_B: f32 = 0.00583715;
const ARP_BG_IGN_SCALE: f32 = 52.9829189;
const ARP_BG_DITHER_STEP: f32 = 1.0;

fn arp_post_background(frag: vec2<f32>) -> vec3<f32> {
    // Device position to normalized device coordinates, the way arp_world_from_depth
    // does it: the builtin is already the pixel centre, and the y axis flips.
    let size = vec2<f32>(arp_post_cam.screen.x, arp_post_cam.screen.y);
    let ndc = vec2<f32>(2.0 * frag.x / size.x - 1.0, 1.0 - 2.0 * frag.y / size.y);

    // The two lines below are background.wgsl:fs_main, matrix for matrix. Column 1 of
    // the view matrix is world up in camera space, and the camera space ray through
    // device (x, y) is (x / px, y / py, -1) scaled by the positive px * py. The block's
    // view and proj are the unjittered shipped pair (abi.pack_camera folds the jitter
    // into view_proj alone), so the ramp sits where the shipped frame puts it even while
    // the accumulation walks the geometry by half a texel.
    let up_cam = arp_post_cam.view[1].xyz;
    let px = arp_post_cam.proj[0][0];
    let py = arp_post_cam.proj[1][1];
    let ray = vec3<f32>(ndc.x * py, ndc.y * px, -px * py);
    let elev = dot(ray, up_cam) / max(length(ray), 1.0e-6);
    let t = clamp(0.5 + 0.5 * elev, 0.0, 1.0);

    // Interleaved gradient noise, floored to the pixel origin exactly as the shipped
    // ign_noise does, and added in display referred space: the caller hands the result
    // straight to finalize(), which is where an 8 bit step here stays one byte on either
    // kind of attachment. Behind the tone curve it would be a fraction of a step and the
    // banding contract 10.40 exists to remove would return.
    let centre = floor(frag) + vec2<f32>(0.5, 0.5);
    let s = fract(dot(centre, vec2<f32>(ARP_BG_IGN_A, ARP_BG_IGN_B)));
    let dither = (fract(ARP_BG_IGN_SCALE * s) - 0.5) / 255.0 * ARP_BG_DITHER_STEP;
    return mix(ARP_BG_GROUND_BOTTOM, ARP_BG_SKY_TOP, t) + vec3<f32>(dither);
}

// ---------------------------------------------------------------------------
// cs_composite -- the fixed AO rule, and how far that rule is allowed to reach
//
// SPEC section 5.4: occlusion = min(gtao, dfao) * contact, absent terms 1.0.
// Computed once, here, linear-on-linear. A disabled lane is not sampled at all
// (its mask bit is clear), which is what keeps the frame byte-identical to the
// effect never having run: the multiplication chain simply omits the term.
//
// What the term may darken is the other half of the rule and SPEC 5.4 does not
// state it. Occlusion measures how much of the sky a surface can see, so it
// attenuates the light that arrives FROM the sky; the lamp is untouched by what
// hangs above the surface. arp_shade_light writes
//
//     hdr = albedo * (ndl * radiance + ambient)
//
// into one rgba16float buffer, so the split it made is gone by the time this
// pass runs. The composite cannot recover THIS texel's ambient part -- that
// needs the normal, which never reaches a post pass -- but it can take the
// ambient part of the rig, whose two vectors are pinned ArpParams fields the
// shading pass multiplied by. With m = ndl the share is
//
//     share(m) = amb / (amb + m * radiance)
//
// and isotropic normals make max(m, 0) uniform on [-1, 1], so averaging share
// over that population gives the closed form below per channel. Unweighted,
// because the term shades surfaces rather than conserving frame energy: a dark
// texel counts as much as a bright one. The two limits are why this is an
// estimator and not a dial -- with no ambient there is nothing to occlude and
// the reach is 0, with no direct light the shading IS the ambient and it is 1.
//
// Applying it as 1 - (1 - occ) * reach keeps every law the composite is pinned
// to: it is the exact identity at occ 1, so a neutral lane, a zeroed
// dfao.range and a lone body that occludes nothing all stay byte-identical; it
// is strictly increasing in occ, so min(gtao, dfao) still equals the per-texel
// minimum of the separately-run images and the term stays monotonic in every AO
// knob; it never exceeds 1, so occlusion cannot brighten a texel; and it never
// falls below 1 - reach, so no surface goes to black -- the deepest occlusion
// keeps the direct light the rig supplies.
//
// Per channel rather than one scalar of the luminance ratio because the sky fill
// here is cool and the lamp is warm: taking the cool part away leaves warm direct
// light behind, which reads as a shaded surface, while scaling the whole colour
// toward zero is a neutral-density filter and turns lilac blossom black-purple.
// ---------------------------------------------------------------------------

// Mean ambient share of the shading over an unoriented surface population.
fn arp_post_reach_scalar(amb: f32, rad: f32) -> f32 {
    if (amb <= 0.0) {
        return 0.0;                      // no sky term: occlusion has no purchase
    }
    if (rad <= 0.0) {
        return 1.0;                      // the shading IS the sky term
    }
    return clamp(0.5 + 0.5 * (amb / rad) * log(1.0 + rad / amb), 0.0, 1.0);
}

fn arp_post_ambient_reach() -> vec3<f32> {
    let par = arp_post_par;
    let rad = srgb_to_linear(par.light_color.rgb) * max(par.light_intensity, 0.0);
    let amb = srgb_to_linear(par.light_ambient.rgb)
        * max(par.light_ambient_intensity, 0.0);
    return vec3<f32>(arp_post_reach_scalar(amb.r, rad.r),
                     arp_post_reach_scalar(amb.g, rad.g),
                     arp_post_reach_scalar(amb.b, rad.b));
}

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
    // The term reaches the ambient share of the colour only, so the sunlit part
    // of a texel survives an occluded sky and no multiply can empty a pixel.
    let scale = clamp(vec3<f32>(1.0)
                      - (vec3<f32>(1.0) - vec3<f32>(occ)) * arp_post_ambient_reach(),
                      vec3<f32>(0.0), vec3<f32>(1.0));
    return vec4<f32>(hdr.rgb * scale, hdr.a);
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
// The history is indexed by DISPLAY slots, so it accumulates the picture the way
// a slot sees it rather than the way a moving sample sees it. Texel c of frame t
// carries the scene at base position c - jitter_t, and history slot q written by
// frame t-1 carries the accumulation for base position q. The two describe the
// same stretch of the image only when the read lands on q = c moved by real camera
// motion and by nothing else -- the jitter is not motion, it is the sample offset
// this pass exists to average away. Two consequences, and the pass was wrong on
// both of them until this rewrite.
//
//   * The ray starts at the unjittered centre (arp_post_base_world), not at
//     coord + 0.5. Feeding the jittered centre asks for the point the shear moved
//     on purpose; the reprojected slot comes back a jitter behind, an integer
//     +-1 texel error whose sign changes every frame. Measured on the 160x160
//     stripe rig in cache/dev5/p5_tune.py, whose CPU twin reproduces this pass to
//     0.0007 mean abs against the GPU history: shipped index 0.0641 error against
//     the area-filtered truth and 0.0581 of that history moving per frame at
//     frame 48, fixed index 0.0013 and 0.0012. Raw aliasing on the same subject is
//     0.0243, so the shipped pass was not merely weak, it was worse than not
//     running.
//   * prev_view_proj stays the PREVIOUS frame's UNJITTERED matrix, which is what
//     advrender/post.py records in _prev_base and what SPEC section 3 pins. With
//     the ray un-jittered that product is the exact one, and for a still camera it
//     returns c. The argument that used to be made here -- that a sheared previous
//     matrix puts the sample outside the neighbourhood box, so the unjittered one
//     is what "holds" -- was a description of the first bullet, not a reason.
//
// There is no motion vector buffer in ARP and none is needed: geometry cannot
// move between frames except with the camera, and the camera handler decides when
// a jump invalidates the history.
//
// The fetch is arp_post_history_at, so a slow orbit does not snap the whole
// accumulation a texel at a time; on a still camera its weights are zero.
//
// Blend while the window fills: w = min(taa.history, 1 - 1/frames), so frame 1
// keeps only the current image (the frames <= 1 branch never reads history, which
// is what makes the first frame after a clear byte-equal to a cold-start first
// frame). The window is the host's own convergence target, spelled below.
//
// Once the window is full on a texel whose reprojection landed back on its own
// slot, the history is handed on UNTOUCHED -- unclamped, because the guard below is
// built from the current jittered sample and would drag the stored value a little
// further every frame. That is what lets a still camera produce a still image; the
// paragraph on the ceiling after the guard says what it was measured against.
//
// Guard: the history sample is cut by the 3x3 neighbourhood box of the CURRENT
// image, and taa.clamp is the SLACK added to that box in units of its own half
// width -- 0.0 is the bare box, larger trusts the history further past an edge.
// It used to be the factor the box was shrunk BY, and that ordering is the reason
// the picture read as flat. A converged history is the AREA filtered colour, and
// for a hard edge that colour sits inside the plain box but outside any box taken
// toward its centre, so a clamp below 1.0 does not reject ghosts: it overwrites
// the accumulation with the local mean of the current frame, hardest in exactly
// the flat and steep regions the pass was added for. Measured on the rig above,
// the shrinking box at the shipped 0.35 leaves 0.0557 against the area truth and
// the bare box at 1.0 leaves 0.0013. tests/test_advrender_taa_history.py keeps the
// guard's ladder monotone in the slack direction.
//
// The min() used to be the whole story: an exponential average with a deliberate
// ceiling, so the weight stopped growing at 1 - 1/frames == taa.history and the
// fresh sample kept 1 - taa.history of the resolved image for as long as TAA ran.
// That ceiling is still what lets a moving edge leave the history, and it is kept
// for every frame of a moving view -- but it also meant a STILL camera never
// settled. Measured over 11 consecutive pairs of one static view at 1280x720 with
// the shipped shear, the tail was 1.54 LSB at taa.history 0.85 and 1.40 at 0.98:
// widening taa.clamp from 0.35 to 2.0 moved it by 0.01, so the residual is not the
// neighbourhood guard rejecting a good sample, it is a schedule that re-injects a
// fresh jittered sample forever, into a box that itself changes with every phase.
// A frozen texel is the honest answer to "how many samples are in the history":
// after the window there are `span` of them and no more, and re-drawing the same
// camera cannot add information the jitter did not sample.
//
// Two locks hold the freeze to a still view. A camera push moves ctx.scene_revision
// and advrender/pipeline.py treats any camera_revision change as a history reset, so
// a moving view restarts at one sample and never reaches the window; and the
// reprojection round trip below has to land inside ARP_TAA_STILL_TEXELS, which
// catches any motion the revision counters missed. taa.history 0.0 asks for a frame
// that is always fresh, so it is exempt from the freeze.
// ---------------------------------------------------------------------------
// How far the reprojection round trip has to be short of a texel to count as "the
// same world point". A still camera sends coord + 0.5 + jitter through the frame's
// sheared inverse -- which cancels that shear and returns the ray behind
// coord + 0.5 -- and sends the ray back through the unjittered previous matrix, so
// it comes out at coord + 0.5 again: one float32 matrix applied and undone, and what
// is left is rounding. tests/test_advrender_taa_history.py pins the travel inside
// this number for a still camera and outside it for an orbit.
const ARP_TAA_STILL_TEXELS: f32 = 0.05;
// post.py's FRAMES_CAP: past this the host stops counting samples at all, so a
// caller who asks for a history that never saturates never gets a frozen frame.
const ARP_TAA_FRAMES_CAP: f32 = 4096.0;
// The reprojection never landed (sky, clipped, outside the window), so the freeze
// has no business trusting this texel's history.
const ARP_TAA_UNREACHED: f32 = 1.0e9;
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
    let window = textureLoad(arp_post_depth, coord, 0);
    // This frame's coverage of the slot. The composite's own alpha is not it: the
    // shading pass clears the HDR attachment to (0, 0, 0, 1), so an empty texel is
    // OPAQUE black there, and only cs_composite_sky -- the background-off variant
    // -- rewrites the empties to zero. Depth is the one signal both paths agree on,
    // and the alpha lane below is this stage's coverage history, not a colour.
    // ``arp_post_is_sky`` is true for the FAR plane, so the covered share is the
    // select's FALSE arm; read the other way round this hands the ramp to every
    // silhouette and the accumulation to every empty.
    let covered = select(1.0, 0.0, arp_post_is_sky(window));
    if (arp_post_ctl.frames <= 1u) {
        // Cold start: the current image, with the coverage lane spelled right.
        textureStore(arp_post_history_out, coord, vec4<f32>(cur.rgb, covered));
        return;
    }
    // The history is indexed by display slots, so a texel this frame's raster left
    // empty has no world point to reproject and its own slot IS the anchor: read the
    // accumulation where it lives. It used to fall back to the current sample, which
    // at such a texel is opaque black -- the tone pass owns the ramp, not the
    // composite -- so one empty frame wiped the whole window, and the mix below then
    // averaged BLACK into every alpha-tested leaf edge instead of averaging the
    // coverage. Measured on the tier D cherry at 1280x720 (cache/mine/frame_probe.py):
    // 1.3% of the frame alternated between the ramp and pure black with a period of
    // exactly two frames, all of it on leaf silhouettes, and no value of taa.history
    // or taa.clamp removed it, because it is not the schedule -- it is the colour.
    var hist = textureLoad(arp_post_history_tex, coord, 0);
    var travel = 0.0;   // a texel with nothing to reproject has not travelled
    if (!arp_post_is_sky(window)) {
        travel = ARP_TAA_UNREACHED;   // until the reprojection lands somewhere
        let world = arp_post_base_world(cam, coord, window);
        let prev = cam.prev_view_proj * vec4<f32>(world, 1.0);
        if (abs(prev.w) > 1.0e-5) {
            let u = prev.x / prev.w * 0.5 + 0.5;
            let v = 0.5 - prev.y / prev.w * 0.5;
            if (u >= 0.0 && u < 1.0 && v >= 0.0 && v < 1.0) {
                let screen = vec2<f32>(cam.screen.x, cam.screen.y);
                // The shear arp_post_base_world adds back to the texel cancels the one
                // folded into inv_view_proj, so the world point it returns is the one
                // behind the UNJITTERED centre -- and prev_view_proj is unjittered too,
                // so for a still camera the round trip lands on coord + 0.5. That is the
                // coordinate which gives the bilinear fetch zero weights, which is what
                // makes the history an exact read; the travel below measures the same
                // landing point, so it is rounding and nothing else for a still view.
                let back_at = vec2<f32>(u * screen.x, v * screen.y);
                travel = length(back_at
                    - vec2<f32>(f32(coord.x) + 0.5, f32(coord.y) + 0.5));
                let back = arp_post_history_at(arp_post_history_tex, back_at, screen);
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
                // The box, plus taa.clamp of slack around it, plus a floor. The
                // floor is what keeps a flat neighbourhood from being a box of zero
                // width that not even a float16 round trip survives, and it is the
                // only guard against a degenerate box now: half used to be the bare
                // 1.0e-4 whenever the multiplier was small, which is a box no
                // history sample escapes rather than an epsilon. The abs(mid) term
                // is 1/100 of the local colour, so a bright surface gets the same
                // tolerance a dark one does in relative steps and neither gets a
                // licence to ghost. params.py publishes 0.05 as taa.clamp's minimum
                // and the max() keeps that promise here; tests/
                // test_advrender_params.py ties the two numbers together.
                let mid = (bmin + bmax) * 0.5;
                let extent = (bmax - bmin) * 0.5;
                let half = extent + extent * max(par.taa_clamp, 0.05)
                    + abs(mid) * 0.01 + vec3<f32>(1.0e-4);
                hist = vec4<f32>(clamp(back.rgb, mid - half, mid + half), back.a);
            }
        }
    }
    // The accumulation window in frames, spelled the way post.py counts it down in
    // encode(): 1 / (1 - taa.history) samples, floored at 8, uncapped once the
    // caller asks for a history that never saturates.
    var span = max(8.0, floor(1.0 / max(1.0e-3, 1.0 - min(par.taa_history, 0.999)))
                   + 1.0);
    if (par.taa_history >= 0.999) {
        span = ARP_TAA_FRAMES_CAP;
    }
    let frames = f32(arp_post_ctl.frames);
    var frozen = textureLoad(arp_post_history_tex, coord, 0);
    if (par.taa_history > 0.0 && frames >= span
        && (travel <= ARP_TAA_STILL_TEXELS || frozen.a <= 0.0)) {
        // The freeze hands the history on untouched -- except that it must not
        // lock sky coverage in. A texel the depth plane calls sky IS sky this
        // frame, but the jitter walk puts quad edges over such a texel on some
        // phases, and the coverage those phases accumulated is exactly what this
        // branch used to freeze forever: a sky texel skips the reprojection, so
        // its ``travel`` is 0.0 and the still-band test passes every frame, and
        // ``fs_tone_bg`` then mixes the ramp toward the frozen dark alpha for as
        // long as the camera stands still -- the dev7d wisp (cache/dev7d: painted
        // sky 540/129 at the converged frame, frozen coverage mean 0.407). F1, the
        // dev7d ruling, hard zero and not a decay: when the window is sky the
        // frozen copy is handed on with ``a = 0`` instead of the accumulated
        // share, so the display is the ramp, which is where the depth says the
        // texel belongs. The hand-on keeps the slot's rgb and the zero sticks:
        // every later freeze hands the same (rgb, 0) on whether the window is sky
        // or covered, so the slot's picture stops changing at its first frozen
        // sky frame and the still contracts keep their byte-lock -- one move per
        // texel, no oscillation. The zero deliberately does NOT extend to slots
        // whose stored coverage is merely below 1.0: on the cherry the canopy is
        // alpha-tested foliage whose silhouette band flips sky/covered with the
        // jitter phases, and committing every slot that ever saw a sky phase
        // dissolves the foliage into the ramp (cache/dev7e/streaks2/arp5f2: the
        // converged canopy eaten to fragments). Canopy texels keep the existing
        // path; only what the depth calls sky this frame is handed on zeroed.
        // The travel test also relaxes for a slot whose coverage is already 0 --
        // the commit owns that slot's display, and sending it through the blend
        // on a frame whose far-depth round trip wobbled past the band would
        // refill it to a fresh-weighted share and oscillate the picture back and
        // forth for the rest of the settle (cache/dev7e: 4-20 texels a pair,
        // steps to 99 LSB).
        frozen.a = select(frozen.a, 0.0, arp_post_is_sky(window));
        textureStore(arp_post_history_out, coord, frozen);
        return;
    }
    // min(taa.history, 1 - 1/min(frames, span)) is the old schedule wherever the
    // freeze above did not take: 1 - 1/frames while the window fills and
    // taa.history from the frame that fills it. Spelled here as the share the fresh
    // sample gets, because the coverage weighting below wants it that way round.
    let fresh = 1.0 - min(par.taa_history, 1.0 - 1.0 / min(frames, span));
    // Coverage weighting: the alpha lane of the history is the share of the window
    // this slot was covered at all (see ``covered`` above), and the colour is the
    // mean of the covered samples. Where the slot is covered on both frames -- every
    // interior texel of every material -- the two weights sum to one and this reduces
    // to the plain mix(cur.rgb, hist.rgb, 1 - fresh) term for term; only a partially
    // covered slot, which in this scene means an alpha-tested edge, takes the other
    // branch, and what it stops doing is averaging in the black of an empty sample.
    let aw = covered * fresh;
    let ah = clamp(hist.a, 0.0, 1.0) * (1.0 - fresh);
    let cover = aw + ah;
    var rgb = cur.rgb;
    if (cover > 0.0) {
        rgb = (cur.rgb * aw + hist.rgb * ah) / cover;
    }
    textureStore(arp_post_history_out, coord, vec4<f32>(rgb, cover));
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
// by the second derivative, is a corner ALONG that axis. Normalised by the local
// luma LEVEL -- not by the local range, which is what a contrast gate would be and
// is what fs_smaa_weights below goes on to measure -- so the fixed
// smaa.threshold reads the same on a dark and on a bright image; the dominant
// axis is flagged in .b/.a so the weight pass never blurs along both at once.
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
// arp_post_smaa_weight, shared by the two axes so one rule decides both.
// ---------------------------------------------------------------------------
fn arp_post_smaa_weight(strength: f32, centre: f32, a: f32, b: f32,
                        threshold: f32) -> f32 {
    let span = max(max(a, b), centre) - min(min(a, b), centre);
    let step = abs(a - b);
    let contrast = min(step / max(span, 1.0e-4), 1.0);
    if (contrast <= threshold) {
        return 0.0;
    }
    let dev = abs(centre - (a + b) * 0.5);
    let corner = clamp(dev * 2.0 / max(step, 1.0e-4), 0.0, 1.0);
    return clamp(strength, 0.0, 1.0) * 0.5 * corner;
}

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
        let w = arp_post_smaa_weight(e.r, lc, arp_post_luma(l.rgb),
                                     arp_post_luma(r.rgb), par.smaa_threshold);
        return vec4<f32>(w, 0.0, 0.0, 0.0);
    }
    let u = arp_post_load_clamped(arp_post_color_in, coord + vec2i(0, -1), hi);
    let d = arp_post_load_clamped(arp_post_color_in, coord + vec2i(0, 1), hi);
    let w = arp_post_smaa_weight(e.g, lc, arp_post_luma(u.rgb),
                                 arp_post_luma(d.rgb), par.smaa_threshold);
    return vec4<f32>(0.0, w, 0.0, 0.0);
}

// ---------------------------------------------------------------------------
// fs_tone -- tone map, optional SMAA apply, single display encode
//
// Input is the LINEAR image: the history write slot when TAA ran, resolved
// otherwise (the Python side binds the right texture; the ctl flag only says
// whether to apply the corner weights first). With ctl.smaa_active set the
// blend is applied from four textureLoads of the same linear image -- hand
// built, no gather. Then exposure, the operator picked by the tone_operator flag lane and
// normalised to tone.white, the one and only display encode, and the contrast pivot last
// of all -- last, because a pivot only means the middle of the domain it is written in and
// the domain a person sees is the encoded one (see ARP_TONE_PIVOT). The attachment is
// the existing single-sample colour target: ARP never adds an offscreen final copy and
// never touches an MSAA attachment.
//
// Operators, the three curves monotone, and all three map exactly tone.white to display
// 1.0 -- that agreement is the point of the normalisation below and of the arp_post_aces
// divisor, because a white point only three of the four reachable settings honour
// is not a white point:
//   none     3: no curve at all. max(x, 0) back out, so the frame is the light rig's own
//              and the only thing between it and the ceiling is tone.exposure. The three
//              properties above are what a curve owes, and an identity is not a curve.
//   reinhard 0: extended curve x(1 + x/W^2)/(1 + x). Strictly below 1 for
//              every x < W, so nothing under the white point can clip to 255.
//   aces     1: the Narkowicz fit on x/W, divided by the fit's own value at 1.
//   filmic   2: Hable shoulder normalised so white lands on 1.
// ---------------------------------------------------------------------------
fn arp_post_reinhard(x: f32, white: f32) -> f32 {
    let w2 = max(white * white, 1.0e-4);
    return clamp(x * (1.0 + x / w2) / (1.0 + max(x, 0.0)), 0.0, 1.0);
}

fn arp_post_aces_raw(x: f32) -> f32 {
    let num = x * (2.51 * x + 0.03);
    let den = x * (2.43 * x + 0.59) + 0.14;
    return num / max(den, 1.0e-4);
}

// The Narkowicz fit of the ACES output transform, divided by its own value at the
// white point x = 1. The raw fit answers 0.80380 at x = 1 and does not reach 1.0
// before x = 7.24, so un-normalised it capped every aces frame at display byte 205
// whatever the image held and turned tone.white into a brightness dial instead of
// the white point the other two operators implement. Dividing by the fit at 1
// costs one constant and makes "tone.white is the radiance that shows as display
// white" true for all three. tests/test_advrender_post.py pins the agreement.
fn arp_post_aces(x: f32) -> f32 {
    return clamp(arp_post_aces_raw(x) / arp_post_aces_raw(1.0), 0.0, 1.0);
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

// ``none`` is the escape, not a fourth curve, so it is tested first: a caller who asks
// for the identity gets clamped linear radiance with the exposure already multiplied in
// and NO shoulder and no white-point division, which is the only reading under which a
// ``none`` frame can serve as the baseline for a curve. Falling through to the reinhard
// tail -- what this function did -- hands that caller a curve anyway, and their baseline
// is not a baseline. With white unused, tone.white is a dead row on this arm; the floor
// in the ACES branch is untouched by it.
fn arp_post_tone_scalar(x: f32, op: u32, white: f32) -> f32 {
    let v = max(x, 0.0);
    if (op == ARP_TONE_NONE) {
        return v * white;
    }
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
    return finalize(arp_post_tone_body(frag), arp_post_ctl.srgb_target);
}

// The tone pass for a frame that has to show the shipped background. An ARP frame has one
// writer of the colour target, so the gradient pass that the shipped pipeline runs over the
// whole viewport is not merely missing here, it is unrecoverable from the attachment: every
// texel was tone mapped, including the ones that hold nothing. This entry maps the empty
// ones instead of tonemapping them, and it is selected by the Python side only when the
// caller's clear is opaque -- with the background switched off the clear stays transparent
// and cs_composite_sky's write of (0, 0, 0, 0) survives to the attachment, which is the
// whole meaning of that switch behind this branch.
//
// Two coverage sources, chosen by whether a history exists, and the comment that used to
// be here ("the sky test is the depth window ... the history slots average alpha across
// frames, so a texel the camera just uncovered would be read as geometry for a frame")
// argued for the depth on the one case where the depth is the moving part. With the
// temporal pass running, the depth IS this frame's jittered sample while the colour comes
// from the window, and pairing them made every alpha-tested leaf edge alternate between
// the ramp and the tone-mapped history -- the period-two black flicker cs_taa's coverage
// lane exists to stop. A frame with no history (``frames <= 1``, which is the whole
// spatial path and the frame right after any clear) has no accumulated coverage to ask,
// so the depth decides there exactly as it did, and an uncovered texel's colour in the
// input is the HDR clear rather than a picture, so it is not blended.
@fragment
fn fs_tone_bg(@builtin(position) frag: vec4<f32>) -> @location(0) vec4<f32> {
    let size = vec2i(i32(arp_post_cam.screen.x), i32(arp_post_cam.screen.y));
    let coord = clamp(vec2i(i32(frag.x), i32(frag.y)), vec2i(0, 0), size - vec2i(1, 1));
    let shown = arp_post_tone_body(frag);
    if (arp_post_ctl.frames <= 1u) {
        if (arp_post_is_sky(textureLoad(arp_post_bg_depth, coord, 0))) {
            return finalize(vec4<f32>(arp_post_background(frag.xy), 1.0),
                            arp_post_ctl.srgb_target);
        }
        return finalize(shown, arp_post_ctl.srgb_target);
    }
    // An opaque clear means the window is opaque: whatever the accumulation did not
    // cover, the ramp shows through, and the blend is in display-referred space because
    // arp_post_background returns display-referred values and shown came out of
    // linear_to_srgb. Both terms bypass the tone curve by the same rule, which is the
    // only way the ramp keeps the byte values tests/test_advrender_acceptance.py pins.
    let ramp = arp_post_background(frag.xy);
    return finalize(vec4<f32>(mix(ramp, shown.rgb, clamp(shown.a, 0.0, 1.0)), 1.0),
                    arp_post_ctl.srgb_target);
}

// The tone arithmetic up to but not including the display encode: returns the
// display-referred colour in .rgb and the frame's coverage in .a -- the geometry's own
// alpha, averaged across the same SMAA neighbourhood as the colour when that pass is
// active. fs_tone hands both straight to finalize, so the byte a widget composites against
// is the coverage; fs_tone_bg spends .a on the ramp blend and publishes an opaque window.
// Splitting here rather than there is what keeps the two entries one curve.

// The contrast pivot, in the DISPLAY domain, and that placement is the whole defect D3.
// This used to run on the tone value BEFORE linear_to_srgb, where 0.5 is not the middle of
// anything a person sees: linear 0.5 encodes to display 0.735, byte 187, so a k of 2.0
// pushed every texel under linear 0.25 -- most of a canopy and all of the shadowed ground
// -- onto the black end of the ramp, and because the clamp bites the three channels at
// different radii the survivors went red-leaning: texels whose red led blue by more than
// ten codes were 0.38% of the frame and the worst lead was 60, against 0.09% and 18 once
// the pivot moved. Encoded 0.5 IS the perceptual middle (linear 0.2140), which is where a
// contrast control belongs. k = 1.0 is skipped rather than computed so the default frame
// keeps the byte values it had before this moved.
const ARP_TONE_PIVOT: f32 = 0.5;

fn arp_post_tone_body(frag: vec4<f32>) -> vec4<f32> {
    let ctl = arp_post_ctl;
    let par = arp_post_par;
    let size = vec2i(i32(arp_post_cam.screen.x), i32(arp_post_cam.screen.y));
    let hi = size - vec2i(1, 1);
    let coord = vec2i(i32(frag.x), i32(frag.y));
    var lin = textureLoad(arp_post_tone_in, clamp(coord, vec2i(0, 0), hi), 0);
    if (ctl.smaa_active == 1u) {
        let w = textureLoad(arp_post_weight_in, clamp(coord, vec2i(0, 0), hi), 0);
        if (w.r + w.g > 0.0) {
            // Four lanes, not three. The ARP targets are single-sample by declaration
            // (``renderer.ARP_TARGET_SAMPLES``), so the alpha this texel holds is the coverage
            // the geometry wrote -- 0 or 1, with nothing between -- and the pass that turns a
            // staircase into an edge is this one. Smoothing ``.rgb`` and carrying ``lin.a``
            // across antialiased colour into a hard mask: the tone entry hands that byte to
            // ``finalize`` on a transparent window, ``rendercanvas`` builds a
            // ``Format_RGBA8888`` image from the readback, and the widget behind the canvas
            // shows through a boundary that is sharper than the picture in front of it. The
            // temporal arm does not have this shape because ``cs_taa`` averages the coverage
            // lane along with the colour. Mixing the whole ``vec4`` leaves the three colour
            // lanes byte for byte what the pair-wise arithmetic above produced, and puts the
            // coverage through the same two weights.
            let hl = arp_post_load_clamped(arp_post_tone_in, coord + vec2i(-1, 0), hi);
            let hr = arp_post_load_clamped(arp_post_tone_in, coord + vec2i(1, 0), hi);
            let hu = arp_post_load_clamped(arp_post_tone_in, coord + vec2i(0, -1), hi);
            let hd = arp_post_load_clamped(arp_post_tone_in, coord + vec2i(0, 1), hi);
            lin = mix(mix(lin, (hl + hr) * 0.5, clamp(w.r, 0.0, 1.0)),
                      (hu + hd) * 0.5, clamp(w.g, 0.0, 1.0));
        }
    }
    let exposure = max(par.tone_exposure, 0.0);
    let white = max(par.tone_white, 0.05);
    let op = par.tone_operator;
    let tone = vec3<f32>(
        arp_post_tone_scalar(lin.r * exposure, op, white),
        arp_post_tone_scalar(lin.g * exposure, op, white),
        arp_post_tone_scalar(lin.b * exposure, op, white)
    );
    let display = linear_to_srgb(tone);
    let k = clamp(par.tone_contrast, 0.0, 2.0);
    var contrasted = display;
    if (k != 1.0) {
        contrasted = clamp((display - vec3<f32>(ARP_TONE_PIVOT)) * k
                           + vec3<f32>(ARP_TONE_PIVOT),
                           vec3<f32>(0.0), vec3<f32>(1.0));
    }
    return vec4<f32>(contrasted, clamp(lin.a, 0.0, 1.0));
}
