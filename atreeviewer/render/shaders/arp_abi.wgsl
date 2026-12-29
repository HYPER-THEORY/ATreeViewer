// arp_abi.wgsl -- the Advanced Render Pipeline's own ABI (owner dev1).
//
// This file is the ARP mirror of render/advrender/params.py. It is NOT the
// renderer's shared include: the shipped pipeline prepends common.wgsl to every
// mesh, voxel, highlight and background source, and that convention carries the
// shared bind group assumption (group 0 frame, group 1 draw, group 2 material).
// ARP passes have different resource sets per pass, so every ARP source file
// declares its own @group/@binding entries and includes only what it needs:
//
//   arp_abi.wgsl            this file: structs, constants, pure helpers
//   common.wgsl             only the passes that evaluate a material, and then
//                           only for the pure functions -- common.wgsl declares
//                           no bindings of its own, so nothing is inherited
//
// The loader lives in render/advrender/loader.py and concatenates in that order.
//
// Lane numbering: one f32, one u32 or one i32 is one lane; a vec4 or a mat4x4 is
// four or sixteen. Every struct below is a uniform block whose size is a multiple
// of 16 bytes, and the lane of every named ARP parameter is pinned in
// params.py (ARPPARAMS_FLAG_LANES, ARPPARAMS_VECTOR_LANES,
// ARPPARAMS_FLOAT_LANES) and checked field by field against this text by
// tests/test_advrender_abi.py.

// ---------------------------------------------------------------------------
// Constants shared with Python. Change the number in params.py and this file
// together; a test compares them so neither can drift quietly.
// ---------------------------------------------------------------------------

// The analytic ground plane is not a node and has no primitive, so it owns the
// one visibility id no draw can produce. params.GROUND_PLANE_ID is the same value.
const ARP_GROUND_ID: u32 = 4294967295u;

// A visibility texel whose w is 0 was never written by anything: it is sky.
// Cleared to vec4u(0u, 0u, 0u, 0u), so a miss is distinguishable from draw 0.
const ARP_MISS: u32 = 0u;

// shadow.mode
const ARP_SHADOW_PCF: u32 = 0u;
const ARP_SHADOW_PCSS: u32 = 1u;
const ARP_SHADOW_VSM: u32 = 2u;

// tone.operator
const ARP_TONE_REINHARD: u32 = 0u;
const ARP_TONE_ACES: u32 = 1u;
const ARP_TONE_FILMIC: u32 = 2u;
// The identity: the post pass owes this code a branch that applies no curve. The
// number is 3 rather than a reordering because 0, 1 and 2 are already written into
// saved sessions; params.TONE_OPERATOR_CODE is the same table.
const ARP_TONE_NONE: u32 = 3u;

// ArpDraw.flags. Bit names, not lane numbers; the shading and AO passes test a
// bit instead of re-deriving it from the representation.
const ARP_FLAG_VOXEL: u32 = 1u;
const ARP_FLAG_TWO_SIDED: u32 = 2u;
const ARP_FLAG_HAS_TANGENT: u32 = 4u;
const ARP_FLAG_HAS_COLOR: u32 = 8u;
const ARP_FLAG_AXIS_NORMAL: u32 = 16u;

// The largest sample count any per-pixel loop runs unmasked. Every loop in the
// ARP sources is `for (var i: u32 = 0u; i < ARP_MAX_SAMPLES; i = i + 1u)` with a
// break on the configured count, because a WGSL loop bound has to be a constant.
const ARP_MAX_SAMPLES: u32 = 48u;
const ARP_MAX_STEPS: u32 = 48u;

// ---------------------------------------------------------------------------
// Blocks
// ---------------------------------------------------------------------------

// group 0 of every ARP pass that transforms or unprojects geometry. 96 lanes.
//
// prev_view_proj is the matrix that put the history on screen, so cs_taa wants the
// previous frame's UNJITTERED proj * view product, not the previous frame's view_proj
// lane. It is this block's only reader in the whole pipeline and the history it
// reprojects belongs to the post stage, so post.py keeps that matrix beside the history
// and writes it into a private copy of this block for the TAA pass
// (post.py:_taa_camera_bytes); the shared block carries only what the caller packed.
// A caller that fills this lane with the reversed product turns the temporal pass into a
// copy of the current frame and nothing downstream shows it; post.py records the
// measurement that proved it.
//
// jitter.xy and jitter.z are the only lanes here that change from one frame to the next
// with nothing else moved, so the host fills them only while a temporal pass is in the
// route. With taa.enable off the route holds the single-sample SMAA-lite pass, nothing
// averages the samples, and an un-averaged shear of view_proj translates every triangle in
// the frame: ids.temporal_sampling answers (0, 0) and index 0 for that case, which leaves
// view_proj equal to the plain proj * view product and freezes the arp_r1 rotation that
// cs_gtao and cs_dfao_sample drive off jitter.z. A frame with taa.enable on keeps the
// Halton sequence untouched. advrender/ids.py is the owner of that decision.
struct ArpCamera {
    view: mat4x4<f32>,            // 0..15   world -> view
    proj: mat4x4<f32>,            // 16..31  view -> clip
    view_proj: mat4x4<f32>,       // 32..47   the projected frame, jittered by taa.jitter
    inv_view_proj: mat4x4<f32>,   // 48..63   inverse of the jittered view_proj
    prev_view_proj: mat4x4<f32>,  // 64..79   previous unjittered proj * view; cs_taa reads post.py's copy
    eye: vec4<f32>,               // 80..83   xyz camera position, w scene radius
    screen: vec4<f32>,            // 84..87   width, height, 1/width, 1/height
    jitter: vec4<f32>,            // 88..91   jitter x, jitter y (texels), frame index, 0
    depth_range: vec4<f32>,       // 92..95   near, far, world units per texel at the focus plane, aspect
};

// group 0 of every ARP pass. 64 lanes, the lane map lives in params.py. A pass
// that only needs a handful of these still binds the whole block: one buffer,
// one upload per frame.
struct ArpParams {
    // ``enable`` is a reserved word in WGSL, so the master switch is the one field
    // whose shader name is not the parameter key with dots turned into underscores.
    // params.py keeps the key as ``enable`` (``arp enable true`` reads well from a
    // terminal) and records the exception in WGSL_FIELD_OVERRIDES; the ABI test
    // compares the two through params.wgsl_field(), so the exception cannot drift.
    arp_enable: u32,              // 0
    ground_enable: u32,           // 1
    ground_shadow: u32,           // 2
    ground_ao: u32,               // 3
    shadow_enable: u32,           // 4
    shadow_samples: u32,          // 5
    contact_enable: u32,          // 6
    contact_steps: u32,           // 7
    gtao_enable: u32,             // 8
    gtao_samples: u32,            // 9
    dfao_enable: u32,             // 10
    dfao_resolution: u32,         // 11
    dfao_steps: u32,              // 12
    taa_enable: u32,              // 13
    tone_operator: u32,           // 14
    shadow_mode: u32,             // 15
    shadow_resolution: u32,       // 16
    reserved_17: u32,             // 17
    reserved_18: u32,             // 18
    reserved_19: u32,             // 19
    ground_color: vec4<f32>,      // 20..23 rgb display referred, w unused
    light_dir: vec4<f32>,         // 24..27 unit surface -> light, normalised when packed
    light_color: vec4<f32>,       // 28..31 rgb display referred, w unused
    light_ambient: vec4<f32>,     // 32..35 rgb display referred, w unused
    ground_size: f32,             // 36
    ground_offset: f32,           // 37
    light_intensity: f32,         // 38
    light_ambient_intensity: f32, // 39
    shadow_radius: f32,           // 40
    shadow_bias: f32,             // 41
    shadow_normal_bias: f32,      // 42
    shadow_blocker: f32,          // 43
    shadow_vsm_min_variance: f32, // 44
    shadow_vsm_max_variance: f32, // 45
    shadow_vsm_blur: f32,         // 46
    shadow_extent: f32,           // 47
    contact_length: f32,          // 48
    contact_thickness: f32,       // 49
    contact_power: f32,           // 50
    contact_min_distance: f32,    // 51
    gtao_radius: f32,             // 52
    gtao_scale: f32,              // 53
    gtao_power: f32,              // 54
    dfao_range: f32,              // 55
    dfao_power: f32,              // 56
    taa_history: f32,             // 57
    taa_clamp: f32,               // 58
    taa_jitter: f32,              // 59
    smaa_threshold: f32,          // 60
    tone_exposure: f32,           // 61
    tone_white: f32,              // 62
    tone_contrast: f32,           // 63
};

// group 0 of the passes that read a shadow map. 32 lanes.
struct ArpShadow {
    light_view_proj: mat4x4<f32>, // 0..15  scene world -> shadow map clip
    texel: vec4<f32>,             // 16..19 1/res, 1/res, res, 0
    fade: vec4<f32>,              // 20..23 near, far of the fade to no shadow, in light space depth
    bias: vec4<f32>,              // 24..27 constant bias, slope scale, normal bias, texel world size
    spare: vec4<f32>,             // 28..31 all zero: a cascade count and a per cascade table would live here
};

// group 0 of the min-max Hi-Z passes. 8 lanes.
struct ArpHiZ {
    size: vec4<f32>,              // 0..3 width, height, mip count, 0
    texel: vec4<f32>,              // 4..7 1/width, 1/height, 0, 0
};

// One entry of the merged draw table, 16 lanes / 64 bytes, in a storage array so
// the shading pass can reach it from a visibility texel's draw id. The record
// counts a merged buffer: arp_vertices holds every visible geometry once, so
// several ranges of one geometry share a vertex_base.
struct ArpDraw {
    vertex_base: u32,             // first attribute record of this geometry in arp_vertices
    index_base: u32,              // first index of this range in arp_indices
    index_count: u32,             // indices in this range
    flags: u32,                   // ARP_FLAG_* bits
    node: i32,                    // node id, -1 when the record has none
    representation: u32,          // representation index on that node
    material: u32,                // row in the material table: renderer's _Draw.material_index
                                  // (an int). _Draw.material_row is a numpy block, not this.
    prim_base: u32,               // index_base / 3u
    prim_count: u32,              // index_count / 3u
    first_index: u32,             // first index inside the source geometry's own buffer
    params_row: u32,              // row of this range's DrawParams inside arp_draw_params, i.e.
                                  // the enumerate() position in the merged set. _Draw.params_row
                                  // is the (32,) float32 block itself, so it is copied into
                                  // arp_draw_params and its index goes here -- not the reverse.
    color_a_data: u32,            // A_DATA_* from common.wgsl, copied so the pass does not re-read it
    spare_0: u32,
    spare_1: u32,
    spare_2: u32,
    spare_3: u32,
};

// ---------------------------------------------------------------------------
// Pure helpers. Nothing here names a binding: a pass that uses one passes its own
// texture or buffer in as an argument, so the same function serves a raster entry
// point and a compute entry point.
// ---------------------------------------------------------------------------

// Lane index of an ArpDraw record for a draw id, in u32 words.
fn arp_draw_word(draw_id: u32) -> u32 {
    return draw_id * 16u;
}

// One sample of the visibility buffer. w is 0 for sky, and the caller must not
// read x or y in that case: a cleared texel would name draw 0, primitive 0.
fn arp_visible(vis: texture_2d<u32>, coord: vec2i) -> vec4u {
    return textureLoad(vis, coord, 0);
}

fn arp_is_ground(vis: vec4u) -> bool {
    return vis.w > 0u && vis.x == ARP_GROUND_ID;
}

fn arp_is_hit(vis: vec4u) -> bool {
    return vis.w > 0u;
}

// World position of a texel, from its linear-window depth. The ARP depth
// attachment is depth32float with the same WebGPU window this projection
// produces, so ndc.z is the stored value directly.
fn arp_world_from_depth(cam: ArpCamera, coord: vec2i, depth: f32) -> vec3<f32> {
    let size = vec2<f32>(cam.screen.x, cam.screen.y);
    let ndc = vec4<f32>(
        2.0 * (f32(coord.x) + 0.5) / size.x - 1.0,
        1.0 - 2.0 * (f32(coord.y) + 0.5) / size.y,
        depth,
        1.0
    );
    let back = cam.inv_view_proj * ndc;
    return back.xyz / back.w;
}

// Clip position of a world point, through the jittered projection. The
// visibility raster writes this and the reprojection reads the unjittered
// previous frame matrix, so the two agree on one matrix per call.
fn arp_clip(cam: ArpCamera, world: vec3<f32>) -> vec4<f32> {
    return cam.view_proj * vec4<f32>(world, 1.0);
}

// Screen texel of a world point. A point behind the camera mirrors through the projection
// and lands inside the frame anyway, so this alone cannot say the point is visible: test
// arp_in_front first. The divide guard is there so a point exactly on the eye plane
// returns a finite, enormous texel coordinate rather than a NaN.
fn arp_texel(cam: ArpCamera, world: vec3<f32>) -> vec2<f32> {
    let clip = cam.view_proj * vec4<f32>(world, 1.0);
    let inv = select(1.0, 1.0 / clip.w, abs(clip.w) > 1.0e-6);
    return vec2<f32>(
        (clip.x * inv * 0.5 + 0.5) * cam.screen.x,
        (0.5 - clip.y * inv * 0.5) * cam.screen.y
    );
}

// Whether a world point is on the visible side of the projection, which is the test a
// caller has to make before it trusts arp_texel. View space z is the third component of
// view * world, and this pipeline projects with a [0, 1] window looking down -z.
fn arp_in_front(cam: ArpCamera, world: vec3<f32>) -> bool {
    let clip = cam.view_proj * vec4<f32>(world, 1.0);
    return clip.w > 1.0e-6;
}

// The normalised device depth of a world point, which is what a shadow compare
// needs. Kept separate from arp_clip so a pass that only compares depth does not
// carry the perspective divide twice.
fn arp_ndc_depth(proj: mat4x4<f32>, view: mat4x4<f32>, world: vec3<f32>) -> f32 {
    let clip = proj * view * vec4<f32>(world, 1.0);
    let inv = select(1.0, 1.0 / clip.w, abs(clip.w) > 1.0e-6);
    return clip.z * inv;
}

// A stable, finite hash of a texel and a frame index. Every sampling pattern in
// ARP starts from this instead of a global RNG, which is what makes a frame
// reproducible: same camera, same size, same frame index, same picture.
//
// Integer mixing, deliberately not the sin-based hash: sin(x * 127.1) * 43758.5453
// loses most of its entropy at f32 precision past x around 4e4 (measured: 2400 screen
// texels produced 803 distinct values), and the same expression evaluated in Python
// double differs from the shader by up to 1.0, so a Python mirror of a sampling
// pattern could never reproduce a frame. Every operation here is exact in u32, the
// final value is a 24 bit integer divided by 2^24, which f32 represents exactly, and
// the whole thing replicates in Python with & 0xffffffff masks.
fn arp_hash2(x: f32, y: f32) -> f32 {
    var h: u32 = bitcast<u32>(x) * 0x27d4eb2fu + bitcast<u32>(y) * 0x9e3779b9u;
    h = h ^ (h >> 16u);
    h = h * 0x7feb352du;
    h = h ^ (h >> 15u);
    h = h * 0x846ca68bu;
    h = h ^ (h >> 16u);
    return f32(h >> 8u) * 5.96046448e-8;
}

fn arp_hash3(x: f32, y: f32, z: f32) -> f32 {
    var h: u32 = bitcast<u32>(x) * 0x27d4eb2fu + bitcast<u32>(y) * 0x9e3779b9u
        + bitcast<u32>(z) * 0x85ebca6bu;
    h = h ^ (h >> 16u);
    h = h * 0x7feb352du;
    h = h ^ (h >> 15u);
    h = h * 0x846ca68bu;
    h = h ^ (h >> 16u);
    return f32(h >> 8u) * 5.96046448e-8;
}

// R1 (golden ratio) low discrepancy sequence: the per frame rotation both GTAO
// and the contact march use, so a pass that converges under TAA needs no random
// texture. Deterministic by construction.
fn arp_r1(index: u32, offset: f32) -> f32 {
    let v = f32(index) * 0.6180339887 + offset;
    return v - floor(v);
}

// A direction on the unit circle from one low discrepancy number.
fn arp_unit_angle(t: f32) -> vec2<f32> {
    let a = t * 6.28318530718;
    return vec2<f32>(cos(a), sin(a));
}

// Linear eye depth of a stored window depth, so a march can step in world units
// rather than in a nonlinear buffer value. Both ends are the projection the
// camera block was packed from.
fn arp_eye_depth(near_v: f32, far_v: f32, window: f32) -> f32 {
    let span = max(far_v - near_v, 1.0e-6);
    let z = clamp(window, 0.0, 1.0);
    return near_v * far_v / max(far_v - z * span, 1.0e-6);
}
