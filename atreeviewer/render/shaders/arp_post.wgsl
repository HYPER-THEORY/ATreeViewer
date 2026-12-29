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
//                     target, and its cs_composite_sky variant additionally leaves
//                     an empty texel's alpha at 0 for the two consumers of that lane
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
//                     under the texels the accumulation reports as empty, for a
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
// Thirty-two bytes: everything the CPU had to decide for this frame and that is
// not in the pinned ArpParams block. The four tail lanes pad the struct to a
// multiple of 16, which is what a uniform binding has to be.
struct ArpPostCtl {
    lanes: u32,           // bit0 gtao ran, bit1 dfao ran, bit2 contact ran
    srgb_target: u32,     // passed straight to finalize()
    frames: u32,          // frames present in the history read slot, >= 1
    smaa_active: u32,     // 1 when the SMAA path ran instead of TAA
    blend: f32,           // cs_taa's history weight, scheduled by post.py
    static_grid: u32,     // 1 when post.py proved the camera and params unmoved
    pad2: u32,
    pad3: u32,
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
//   fs_tone_bg      b2, b3 as fs_tone; the background gate is the accumulated
//                   coverage in b3's alpha, so this entry reads no depth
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

// Same rule with the empty texels' coverage lane forced to zero. This is the ARP answer to
// ``renderer.set_background_enabled(False)``, whose shipped mechanism is a fragment that never
// runs: the gradient pass is absent and the discarded fragments keep a transparent clear, which
// is how the canvas shows the widget behind it and how the alpha clip test counts clipped
// pixels. Here the tone pass is the only writer of the target, so without this variant every
// texel is tone mapped and the switch cannot be seen at all.
//
// What the variant changes is the lane and nothing else: the colour stays what the composite
// rule produced, which for an empty texel is the HDR attachment's own clear multiplied by that
// texel's ambient reach. Overwriting it with a literal would make the pass disagree with the
// rule the CPU twin of the composite asserts texel by texel, and the disagreement is invisible
// only on a chain that always clears to black.
//
// The same lane is also the coverage the whole post chain averages, which is why advrender/
// post.py picks this variant whenever a depth view exists and not only for a transparent
// clear: cs_taa weights its four taps by it, and fs_tone_bg mixes the gradient by the average
// it accumulates into. A frame with an opaque clear and an alpha of 1 at its empty texels
// would have no background to draw, however correct its gradient formula is.
@compute @workgroup_size(8, 8, 1)
fn cs_composite_sky(@builtin(global_invocation_id) gid: vec3<u32>) {
    let size = vec2u(u32(arp_post_cam.screen.x), u32(arp_post_cam.screen.y));
    if (gid.x >= size.x || gid.y >= size.y) {
        return;
    }
    let coord = vec2i(i32(gid.x), i32(gid.y));
    let shaded = arp_post_shaded(coord);
    if (arp_post_is_sky(textureLoad(arp_post_depth, coord, 0))) {
        textureStore(arp_post_resolved, coord, vec4<f32>(shaded.rgb, 0.0));
        return;
    }
    textureStore(arp_post_resolved, coord, shaded);
}

// One tap of cs_taa's canonical resample: the bilinear weight times the tap's own
// coverage, with the colour premultiplied by it so the caller can divide the sum of
// the colours by the sum of the coverages. A texel that carries NO sample is dropped
// outright rather than averaged: advrender/raster.py's HDR_CLEAR is (0, 0, 0, 1), and
// an alpha clipped quad leaves exactly that -- the clip discards the fragment in
// arp_shade.wgsl while the visibility raster has already written the quad's depth, so
// the texel reads as covered and black. Blending four of the neighbourhood's colours
// across such a texel paints the clear into every texel that touches it, which is a
// speck count the pass has no business adding; skipping it costs an interpolated
// sample on the texels beside an unresolved one. A surface that is genuinely black in
// linear light is skipped by the same test and keeps its own aligned colour instead of
// a neighbour's, which is the cheaper of the two errors.
fn arp_post_tap(tex: texture_2d<f32>, c: vec2i, hi: vec2i, w: f32) -> vec4<f32> {
    let t = arp_post_load_clamped(tex, c, hi);
    let live = select(0.0, 1.0, max(t.r, max(t.g, t.b)) > 0.0);
    let cover = t.a * w * live;
    return vec4<f32>(t.rgb * cover, cover);
}

// The one-dimensional Catmull-Rom weights for a fractional offset f in [0, 1), taken
// over the four integer positions floor(g) - 1 .. floor(g) + 2. The kernel is
// interpolating and symmetric, so its centroid is the requested position for EVERY
// fractional weight -- the property the bilinear pair had and the nearest texel does
// not -- and its negative outer lobes are what a bilinear pair cannot have: measured
// on the tier D cherry, the accumulated frame at the shipped jitter holds 0.55 of the
// AA-inert edge energy with the bilinear resample and recovers a third of the loss
// with this one, because a bilinear read of an already-integrated texel grid
// convolves the pixel footprint with a second kernel of up to half a texel of extra
// variance, and the accumulation averages every phase of that convolution into one
// picture. At f == 0 the weights are (0, 1, 0, 0): the aligned texel carries the
// whole weight and the read is byte for byte what the bilinear read was.
fn arp_post_cr_w(f: f32) -> vec4<f32> {
    let f2 = f * f;
    let f3 = f2 * f;
    return vec4<f32>(-0.5 * f3 + f2 - 0.5 * f,
                     1.5 * f3 - 2.5 * f2 + 1.0,
                     -1.5 * f3 + 2.0 * f2 + 0.5 * f,
                     0.5 * f3 - 0.5 * f2);
}

// The guard box a history sample has to pass, spelled once so the static read and the
// reprojected read are cut into the same box. The neighbourhood shrunk toward its own mid
// by taa.clamp, then widened only far enough to hold the current sample: see the
// taa.clamp paragraph in cs_taa for why each of the two halves is needed.
fn arp_post_clamp_history(back: vec4<f32>, cur: vec4<f32>, bmin: vec3<f32>,
    bmax: vec3<f32>, half: vec3<f32>) -> vec4<f32> {
    let mid = (bmin + bmax) * 0.5;
    return vec4<f32>(clamp(back.rgb, min(mid - half, cur.rgb),
        max(mid + half, cur.rgb)), back.a);
}
// ---------------------------------------------------------------------------
// cs_taa -- temporal accumulation without a motion vector buffer
//
// The thread runs on the UNJITTERED grid: it accumulates the scene point the
// camera would put at `coord` with no shear, and writes it back at `coord`, so a
// scene point keeps one history slot and the displayed frame carries no shear
// either. That costs one offset: the resolved image was rasterised through the
// jittered view_proj, so the point at canonical coord is the texel at
// coord + jitter, and the current sample is resampled there from the four texels
// that straddle it, weighted by their coverage.
// From that sample the pass unprojects through the JITTERED inverse -- that is
// where its own ray went -- and reprojects through prev_view_proj, which SPEC
// section 3 pins as the PREVIOUS frame's UNJITTERED matrix: a canonical address
// in the previous frame, which is exactly how the history slots are addressed.
// With the camera standing still the two agree to the texel, so what a still
// frame accumulates is one picture instead of a sequence of translations of it.
// Sub-pixel differences between frames are still what the blend is here to
// average: the four taps sit at different fractional distances from the canonical
// position as the shear moves, which is a spread of one texel around the point the
// slot stands for, and that is the sample spread a temporal AA is for. There is no
// motion vector buffer in ARP, and none is
// needed: geometry cannot move between frames except with the camera, and the
// camera handler decides when a jump invalidates the history.
//
// The lane is filled for THIS pass by advrender/post.py's _taa_camera_bytes, from
// the matrix the stage recorded when it wrote the read slot, so the temporal pass
// no longer depends on a caller having kept the record straight. Two things follow
// for whoever reads the block next:
//
//   * arp_abi.wgsl documents prev_view_proj as "the previous frame's view_proj,
//     jitter included". For this pass that is the other reading, and it is the
//     unjittered one measured here that holds: with the previous frame's shear in
//     the lane the reprojected texel sits up to taa.jitter texels from the 3x3
//     neighbourhood box that gates it, and the box pulls the sample back toward the
//     current image. Unjittered, the reach is the one texel the resample straddles
//     and the box keeps it.
//   * A lane that is not a previous projection at all is invisible from outside.
//     The reprojection either lands inside the window or it does not, and both the
//     reject branch and a successful blend of a history that equals the current
//     image end at "the frame is the current image". Detected by arithmetic, not by
//     looking: with the lane holding view * proj instead of proj * view, the frames
//     at taa.history 0.0 and taa.history 0.98 moved 0.2% of their texels against
//     each other on the tier D cherry, which is two blend weights that cannot agree
//     unless neither blended with anything but the current image.
//
// Blend: the weight arrives in ArpPostCtl.blend, scheduled by advrender/post.py's
// blend_weight(), so the numbers the history tests band are numbers a CPU can
// reproduce instead of a formula only the GPU runs. What the pass guarantees is the
// shape: frame 1 keeps only the current image (the frames <= 1 branch never reads
// history, which is what makes the first frame after a clear byte-equal to a
// cold-start first frame), and the history sample is pushed into the 3x3
// neighbourhood box of the CURRENT image -- scaled by taa.clamp about the current
// sample and intersected with the box, so taa.clamp 1.0 is the plain box and the
// frame is always inside its own guard -- which kills the ghost a moved edge would
// otherwise leave without cutting the frame off the blend.
//
// While the picture moves that weight is min(taa.history, 1 - 1/frames): an
// exponential average with a deliberate ceiling, so it stops growing at
// 1 - 1/frames == taa.history and the fresh sample keeps 1 - taa.history of the
// resolved image forever after. convergence_frames reaching zero on the host means
// that schedule has saturated, not that the frame has stopped moving; with no motion
// vectors, a bounded fresh share is what lets a moving edge leave the history at all.
// On a frame the host can prove is the last frame's camera and the last frame's
// parameters there are no moving edges, and the ceiling is dropped for the estimator
// the jitter sequence exists to feed: a fresh share of 1/frames, the plain mean of
// the samples so far, which is what finally makes a still image stop moving.
//
// The alpha lane of the slot is the same average applied to coverage, and it is a
// contract rather than a side effect: advrender/post.py hands the tone pass this slot,
// and fs_tone_bg reads the background strength out of it. A texel of a still frame
// therefore states the fraction of itself the samples so far found empty, which is the
// one quantity the sheared depth cannot state about the canonical grid.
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
    let hi = vec2i(i32(size.x) - 1, i32(size.y) - 1);
    // Canonical addressing. The history slot of a scene point has to stay put, so
    // this thread accumulates the point the UNJITTERED camera puts at `coord` and
    // writes it back at `coord`. The resolved image carries the shear in its
    // view_proj, which moved that scene point to coord + jitter, so the sample is
    // RESAMPLED at coord + jitter. Two lanes leave the resample, and they want two
    // filters:
    //
    //   * the COVERAGE lane keeps the four straddling texels weighted by distance
    //     and by their own coverage. A fraction is what the lane means -- a texel
    //     half over the sky is half sky -- and only a non-negative kernel can state
    //     one, which is why the sharpened colour filter below must not touch it.
    //   * the COLOUR goes through the Catmull-Rom kernel (arp_post_cr_w). The
    //     bilinear pair the colour used to share with the coverage is an
    //     interpolating filter with no negative lobes, and the resolved image is
    //     already the integrated texel grid: reading it bilinearly convolves the
    //     pixel footprint with a second kernel of up to a quarter texel of extra
    //     variance, and the accumulation then averages every phase of that
    //     convolution into one picture, which is where the softness the owner
    //     photographs comes from. Catmull-Rom keeps the centroid the bilinear had
    //     -- the still-frame stability depends on nothing walking -- and pays for
    //     the detail with twelve more texture loads and a small overshoot at hard
    //     steps, which the empty-tap skip below keeps out of the sky.
    // With taa.jitter at zero the offset is zero, the centre weight is 1 and the
    // read is the aligned texel, byte for byte, exactly as the bilinear read was.
    let g = vec2<f32>(coord) + cam.jitter.xy;
    let p0 = vec2i(i32(floor(g.x)), i32(floor(g.y)));
    let fr = g - vec2<f32>(p0);
    let src = clamp(vec2i(i32(round(g.x)), i32(round(g.y))), vec2i(0, 0), hi);
    var acc = vec4<f32>(0.0);
    acc = acc + arp_post_tap(arp_post_resolved_tex, p0, hi,
        (1.0 - fr.x) * (1.0 - fr.y));
    acc = acc + arp_post_tap(arp_post_resolved_tex, p0 + vec2i(1, 0), hi,
        fr.x * (1.0 - fr.y));
    acc = acc + arp_post_tap(arp_post_resolved_tex, p0 + vec2i(0, 1), hi,
        (1.0 - fr.x) * fr.y);
    acc = acc + arp_post_tap(arp_post_resolved_tex, p0 + vec2i(1, 1), hi,
        fr.x * fr.y);
    let wxv = arp_post_cr_w(fr.x);
    let wyv = arp_post_cr_w(fr.y);
    var wx = array<f32, 4>(wxv.x, wxv.y, wxv.z, wxv.w);
    var wy = array<f32, 4>(wyv.x, wyv.y, wyv.z, wyv.w);
    var cr_rgb = vec3<f32>(0.0);
    var cr_w = 0.0;
    for (var j: i32 = 0; j < 4; j = j + 1) {
        for (var i: i32 = 0; i < 4; i = i + 1) {
            let t = arp_post_load_clamped(arp_post_resolved_tex,
                p0 + vec2i(i - 1, j - 1), hi);
            if (max(t.r, max(t.g, t.b)) > 0.0) {
                let w = wx[i] * wy[j];
                cr_rgb = cr_rgb + t.rgb * w;
                cr_w = cr_w + w;
            }
        }
    }
    var cur = vec4<f32>(cr_rgb / max(cr_w, 1.0e-4), acc.a);
    if (acc.a <= 1.0e-4 || cr_w <= 1.0e-4) {
        // Nothing around the canonical position carries a sample. The aligned
        // texel is the honest answer, and it is the same read this pass made
        // before the resample existed.
        cur = textureLoad(arp_post_resolved_tex, clamp(coord, vec2i(0, 0), hi), 0);
    }
    if (arp_post_ctl.frames <= 1u) {
        textureStore(arp_post_history_out, coord, cur);   // cold start: current only
        return;
    }
    var hist = cur;
    // Where the neighbourhood box is cut, and what is allowed into it. Both choices are the
    // same claim -- the bounds a history sample is cut against have to be the bounds the
    // NEXT frame cuts it against, or the cut chases the picture it exists to smooth.
    //
    // A moving frame cuts the box around `src`: that texel is where the current sample was
    // gathered from and where the reprojection starts, so the box and the sample agree. A
    // frame the host proved still has a better anchor available. `src` is
    // round(coord + jitter), and the shear crosses a rounding boundary as the sequence
    // walks, so a src-centred box steps a whole texel sideways on a picture that is not
    // moving at all -- and because the output IS the box-clamped history, the step drags
    // the accumulated image with it whatever the weight says. Measured on the tier D cherry
    // with the weight pinned at 1.0, where no fresh sample can reach the output at all: a
    // src-centred box still moved the frame by 0.79 LSB per pair, which is the whole
    // temporal floor of the shipped schedule, so the drag was the floor and not the weight.
    let box_at = select(src, coord, arp_post_ctl.static_grid != 0u);
    // The 9 loads of the current image around that anchor, min and max per channel. They are
    // NOT seeded with cur: cur is a weighted mean of four texels inside this window, so it
    // already sits between the extremes, and letting it into the box would move both the mid
    // and the width of the band with the shear -- the same motion the anchor removes. The
    // widen step below is what protects a sample the coverage renormalisation pushed out.
    let centre = arp_post_load_clamped(arp_post_resolved_tex, box_at, hi).rgb;
    var bmin = centre;
    var bmax = centre;
    for (var dy: i32 = -1; dy <= 1; dy = dy + 1) {
        for (var dx: i32 = -1; dx <= 1; dx = dx + 1) {
            let nrgb = arp_post_load_clamped(arp_post_resolved_tex,
                box_at + vec2i(dx, dy), hi).rgb;
            bmin = min(bmin, nrgb);
            bmax = max(bmax, nrgb);
        }
    }
    // taa.clamp shrinks the neighbourhood box toward its own mid, and the shrunken box
    // is then widened only as far as the current sample, which keeps the two properties
    // the guard needs and which the shipped spelling had neither of.
    //
    // Scaled about the mid rather than about cur, because a band centred on this frame's own
    // sample moves whenever the sample moves. cur is a different blend of the same texels on
    // every frame of a static shot, so a cur-centred band walked with it and pulled the
    // accumulated image back onto the current frame whatever the weight said. Measured, tier
    // D cherry fitted at 1280x720, twelve sampled frames of a static camera: cur-centred, the
    // temporal floor sat at 0.99 LSB with taa.history 0.85, which is a fresh share of 3.1 per
    // cent, and at 0.99 again with the weight at 0.0 -- a blend weight that changes nothing
    // cannot be a blend. Mid-centred, the same series reads 0.0049 at taa.jitter 0.0, where
    // cur is constant, and see the temporal line for the shipped jitter.
    //
    // Widened to hold cur, because a saturated step puts the current sample AT a box end
    // and a box that does not contain the frame's own value has no fixed point: shrinking
    // to taa.clamp 0.35 cut cur off its own box and every converged edge texel landed 28
    // per cent into its neighbour. Measured on the same cherry with every AO term, the
    // shadow map and the jitter off, so one frozen sample is the whole input, the frame at
    // taa.history 0.0 carries 4.4591 of edge energy and the frame at the default 0.85
    // carried 3.0595 -- 31 per cent of a picture no filter was asked to touch.
    //
    // Both anchors of the knob survive: taa.clamp 1.0 makes half the whole neighbourhood
    // range, so the guard IS the plain box and only a history sample outside the local
    // neighbourhood is cut, and a tight setting still refuses a stale sample -- it refuses it
    // toward the local neighbourhood instead of toward wherever this frame's resample happened
    // to land. The 0.05 is a guard on the
    // width of that box, not a floor the parameter is allowed to disagree with: half would
    // otherwise be the bare 1.0e-4 the line ends with, which is a box no history sample
    // survives rather than an error. params.py publishes 0.05 as taa.clamp's minimum, so no
    // value the CLI accepts reaches this max() at all, and the row's bottom stop is the
    // tightest box this pass can be asked for.
    let half = (bmax - bmin) * 0.5 * max(par.taa_clamp, 0.05) + vec3<f32>(1.0e-4);
    if (arp_post_ctl.static_grid != 0u) {
        // The host proved this frame is the previous frame's camera with the previous
        // frame's parameters, so the canonical grid did not move and a scene point sits
        // in the slot it was in last frame: this thread's own coordinate. Skipping the
        // trip is not an optimisation, it is the other half of the settling fix. The
        // world point a reprojection starts from comes from the depth of the ROUNDED
        // texel `src`, which stands at canonical coord + (src - coord - jitter), up to
        // half a texel off the position this thread represents, so the round trip lands
        // on `coord` or on a neighbour depending on where the frame's shear happens to
        // sit -- and a neighbour's history is a different scene point at every edge.
        // That was the floor under the temporal line: eleven pairs of a static shot
        // sitting at ~1.0 LSB from the first to the last, while the weight says 3.1 per
        // cent of a fresh sample should reach the picture at all. The box still applies,
        // so a sample written before the camera stopped has to pass it to be used.
        hist = arp_post_clamp_history(
            textureLoad(arp_post_history_tex, coord, 0), cur, bmin, bmax, half);
    } else {
        let window = textureLoad(arp_post_depth, src, 0);
        if (!arp_post_is_sky(window)) {
            let world = arp_world_from_depth(cam, src, window);
            let prev = cam.prev_view_proj * vec4<f32>(world, 1.0);
            if (abs(prev.w) > 1.0e-5) {
                let u = prev.x / prev.w * 0.5 + 0.5;
                let v = 0.5 - prev.y / prev.w * 0.5;
                if (u >= 0.0 && u < 1.0 && v >= 0.0 && v < 1.0) {
                    // Texel centres land on u * width - 0.5, which for a still camera
                    // is the integer the thread started from: the value sits exactly on
                    // the .5 boundary that i32() truncates. Truncating there is not a
                    // rounding choice, it is a coin flip resolved by float error, and
                    // half the frame stepped one texel up and left.
                    let pc = clamp(vec2i(i32(round(u * cam.screen.x - 0.5)),
                                         i32(round(v * cam.screen.y - 0.5))),
                                   vec2i(0, 0), hi);
                    hist = arp_post_clamp_history(
                        textureLoad(arp_post_history_tex, pc, 0), cur, bmin, bmax, half);
                }
            }
        }
    }
    let mixed = mix(cur, hist, clamp(arp_post_ctl.blend, 0.0, 1.0));
    // The alpha lane is kept as the accumulation left it, which makes it the frame's
    // canonical COVERAGE: cur.a is the bilinear mass of the four taps this thread gathered
    // (arp_post_tap weights each one by its own alpha and drops an uncovered sample), and
    // mix carries that average forward exactly as it carries the colour. The lane used to
    // hold the blend weight instead, on the theory that the tone pass could use it as the
    // background mask; it cannot, because a weight says how much of the history was kept
    // and nothing about whether a surface is there. Written that way it was 0.9775 at the
    // shipped default for every texel in the frame, sky included, which both destroyed the
    // plain tone pass's documented promise that an empty texel leaves at byte 0 and left
    // fs_tone_bg no choice but to re-derive emptiness from the depth. See that entry point.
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
    return arp_post_tone_body(frag);
}

// The tone pass for a frame that has to show the shipped background. An ARP frame has one
// writer of the colour target, so the gradient pass that the shipped pipeline runs over the
// whole viewport is not merely missing here, it is unrecoverable from the attachment: every
// texel was tone mapped, including the ones that hold nothing. This entry maps the empty
// ones instead of tonemapping them, and it is selected by the Python side only when the
// caller's clear is opaque -- with the background switched off the clear stays transparent
// and the zero cs_composite_sky leaves in an empty texel's alpha survives to the attachment,
// which is the whole meaning of that switch behind this branch.
//
// How much background a texel shows is the accumulated coverage in its alpha, not a fresh
// depth test. The depth is the same one cs_composite_sky reads, and it was the only gate
// here until the picture said otherwise: it is measured on the SHEARED grid, so as the
// jitter walks it re-asks a silhouette texel the same question and gets the opposite answer,
// and a gate that returns either the whole ramp or none of it turns that flip into a hard
// pop behind the accumulation that smoothed everything else. Measured on the tier D cherry
// with every other term of a still shot frozen -- the history pinned byte for byte, so no
// fresh sample could reach the output -- the shipped frame still moved 0.39 to 0.71 LSB per
// pair, entirely at the canopy silhouette and in the gaps between leaves: the only per-frame
// input left to the pass was this depth read. The same freeze on the entry point below
// moves nothing at all, 0.0000 across fifteen pairs.
//
// cs_taa resamples the sheared image onto the canonical grid and averages, so the lane says
// the same thing every frame of a still shot and says it as a fraction, which anti-aliases
// an edge against the sky instead of switching it.
//
// And it does not ghost, which is the failure the depth test was written to prevent. A texel
// the camera has just uncovered never brings its neighbour's coverage here: the history read
// happens INSIDE cs_taa, and the reprojected branch only takes one when arp_post_is_sky
// reports the texel it reprojected from as covered. Where the depth is empty the branch
// leaves hist at cur, so mixed -- colour and coverage alike -- is this frame's answer and
// the ramp arrives the frame the surface left. The still branch reads its own slot with no
// depth test, but a frame the host proved still has no texel that just got uncovered; the
// only thing crossing it is the shear, and the coverage average is the correction for that.
// On a frame with no accumulation at all the lane is binary -- cs_composite_sky writes 0
// into an empty texel and the shading writes 1 -- so 1 - cover reproduces the depth gate
// texel for texel, which is what keeps the background cases byte-identical with taa off.
@fragment
fn fs_tone_bg(@builtin(position) frag: vec4<f32>) -> @location(0) vec4<f32> {
    let body = arp_post_tone_body(frag);
    let sky = clamp(1.0 - body.a, 0.0, 1.0);
    if (sky <= 0.0) {
        return body;
    }
    let ramp = finalize(vec4<f32>(arp_post_background(frag.xy), 1.0),
                        arp_post_ctl.srgb_target);
    // Opaque either way, as it was when the branch returned the ramp or the body outright:
    // a frame that paints its own background has nothing left for a compositor to blend,
    // and the acceptance case that reads the ramp's texels asks that they leave at 255.
    return vec4<f32>(mix(body.rgb, ramp.rgb, sky), 1.0);
}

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
