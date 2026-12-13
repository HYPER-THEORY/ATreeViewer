// Shared structs, channel math and output conversion for ATreeViewer.
//
// This file declares NO bindings on purpose: background.wgsl, mesh.wgsl,
// voxel.wgsl, voxel_compute.wgsl and debug.wgsl each declare only the
// @group/@binding globals they actually read, and each pipeline gets a layout
// that matches exactly. wgpu-native rejects a draw when a pipeline layout
// declares a bind group that was never set, even if the entry point does not use
// it, so a single fat layout shared by every pass would break the background
// pass.
//
// Binding ABI (must match atreeviewer/render/renderer.py):
//   @group(0) @binding(0)  uniform  FrameUniform   224 bytes
//   @group(1) @binding(0)  storage  DrawParams     128 bytes
//   @group(2) @binding(0)  sampler                 linear, repeat
//   @group(2) @binding(1)  texture_2d<f32>         base color map (RGBA8)
//   @group(2) @binding(2)  texture_2d<f32>         normal map    (RGBA8)
//   @group(2) @binding(3)  storage  Material        256 bytes
//
// voxel_compute.wgsl reuses groups 0 and 2 unchanged. Its merged dispatch replaces the
// single DrawParams of group 1 with four arrays -- the DrawParams rows, the Material rows,
// the job each voxel belongs to and the per job visibility flag -- and then owns group 3
// for that bucket's voxel records, group 4 for the depth cells, colour cells and counters,
// and group 5 for the viewport uniform. The indirect arguments live in
// voxel_resolve.wgsl, which binds screen, cells, colours, counters and arguments as
// group 0 bindings 0..4 of its own single group layout. debug.wgsl reads group 0 plus its
// vertex buffers, and its label entry point adds a sampler and a font atlas on group 1.
//
// Color space: every color produced below is authored in DISPLAY space, that is
// the byte value you want in the final image divided by 255. finalize() turns
// that into whatever the bound target format needs, so the same code is correct
// on rgba8unorm (offscreen, exact bytes) and on a bgra8unorm-srgb canvas.
//
// The Megaplant evaluation is the one exception and it is deliberate: the maps
// are uploaded as rgba8unorm so a texel arrives verbatim, but the reference
// material samples base color with sRGB enabled, so material_eval() linearizes
// the texel, runs the equations in linear space like the reference does, and
// each material channel re-encodes its result back to display before finalize().
// Skipping that step makes a mid grey bark read as roughly twice as bright and
// shifts every roughness and specular value derived from its red lane.

struct FrameUniform {
    view: mat4x4<f32>,
    proj: mat4x4<f32>,
    eye: vec4<f32>,          // xyz camera position, w unused
    light_dir: vec4<f32>,    // xyz unit vector surface -> light, w unused
    light_color: vec4<f32>,  // rgb display-referred, w unused
    ambient: vec4<f32>,      // rgb display-referred, w unused
    channel: u32,            // see CH_* below, mirrors channels.CHANNEL_CODE
    srgb_target: u32,        // 1 when the color attachment format ends in -srgb
    mip: u32,                // texture mip level used by map sampling
    two_sided: u32,          // frame default; shading reads DrawParams.two_sided instead
    alpha_clip: f32,         // fallback threshold when the material has none
    color_mode: u32,         // 0 raw vertex color, 1 semantic (a = NDF anisotropy)
    pad1: f32,
    pad2: f32,
};

/// One draw record, exactly 32 scalar lanes / 128 bytes, packed by
/// ``geometry.pack_draw_params``. The last lane, ``color_a_data``, used to be
/// padding: a 33rd field makes the struct 144 bytes, which no longer fits the
/// ``min_binding_size`` of the storage binding and every mesh pipeline fails to
/// compile. Drop a named field before adding one.
///
/// The lanes are the ABI, not the names. wgpu binds a storage struct by byte
/// offset, so renaming a field is free and reordering two of them silently
/// swaps what the cpu wrote with what the shader reads -- ``py
/// tests/selftest.py`` cannot see that happen, only the pixels can. Each
/// comment below therefore states its lane index, and ``tests/test_render_voxel.py``
/// reads this struct back and pins the order and derived lane of every field
/// against ``geometry.pack_draw_params`` -- including lane 21, which the
/// ``DRAW_SPACE_LANES`` table in that module owns.
struct DrawParams {
    transform: mat4x4<f32>,  // lanes 0..15: object -> world, column major as uploaded by numpy .T
    color: vec4<f32>,        // lanes 16..19: material constant color fallback (display space)
    lod_error: f32,          // lane 20: representation lod error, voxel box size
    space: u32,              // lane 21: 0 = local, 1 = assembly (informational only)
    two_sided: u32,          // lane 22: 1 flips normals toward the viewer, resolved on the cpu
    material_index: i32,     // lane 23: -1 when no material is bound
    has_tangent: u32,        // lane 24: 0 -> vertex_tangent channel paints MISSING_STREAM
    has_color: u32,          // lane 25: 0 -> vertex_color channel paints MISSING_STREAM
    vertex_count: u32,       // lane 26
    index_count: u32,        // lane 27
    node: i32,               // lane 28
    representation_index: i32,  // lane 29
    axis_normal: u32,        // lane 30: 1 when the vertex normal is an axis, not a direction
    color_a_data: u32,       // lane 31: what v.color.a holds, see A_DATA_* below
};

/// What a record's vertex colour A lane holds. Only ``A_DATA_OPACITY`` is an
/// opacity; the other two are payloads the builder spent on something else, so
/// they must never reach the fragment alpha. ``A_DATA_ANISOTROPY`` says the lane
/// carries the normal distribution function's anisotropy, which is the reading
/// under which a low value says something about the stored normal, so the decode
/// below tests the byte only for such a draw. Mirrors ``COLOR_A_*`` in
/// ``render/geometry.py`` lane for lane.
const A_DATA_OPACITY: u32 = 0u;
const A_DATA_COVERAGE: u32 = 1u;
const A_DATA_ANISOTROPY: u32 = 2u;

/// One material row, 256 bytes, sixteen vec4 lanes.
///
/// The lane names are positional, not descriptive: ``leaves_0`` holds four
/// unrelated leaves sliders and the shader reads ``.x``/``.y``/``.z``/``.w`` from
/// it. This mirrors ``MATERIAL_SLOTS`` in ``render/geometry.py`` float for float,
/// and ``tests/test_render_channels.py`` pins both sides by asserting that every
/// slot index there lands on the lane and component named here. Renumbering one
/// side alone therefore fails a test rather than silently tinting the bark.
///
/// ``tail.y`` and ``tail.z`` are unsigned integers carried in float lanes and
/// read with bitcast<u32>, which costs no extra slot; the accessors below are the
/// only places that do it.
struct Material {
    base_color: vec4<f32>,             // f0..f3   display space, a = opacity
    standard: vec4<f32>,               // f4 alpha_clip, f5 metallic, f6 roughness, f7 specular_factor
    base_color_controls: vec4<f32>,    // f8..f10  x saturation, y brightness, z power
    translucency_controls: vec4<f32>,  // f12..f14 x saturation, y intensity, z power
    leaves_0: vec4<f32>,               // f16 normal_strength, f17 roughness_contrast,
                                       // f18 roughness_leaves_strength, f19 roughness_seeds_strength
    leaves_1: vec4<f32>,               // f20 specular_leaves, f21 specular_seeds,
                                       // f22 specular_max, f23 translucency_mask_threshold
    trunk_0: vec4<f32>,                // f24 roughness_strength, f25 roughness_ao,
                                       // f26 specular, f27 specular_ao
    tail: vec4<f32>,                   // f28 ao_strength, f29 flags, f30 model, f31 spare
    reserved: array<vec4<f32>, 8>,     // f32..f63 zeroed padding
};

const MODEL_STANDARD: u32 = 0u;
const MODEL_LEAVES: u32 = 1u;
const MODEL_TRUNK: u32 = 2u;

const FLAG_TWO_SIDED: u32 = 1u;
const FLAG_BASE_COLOR_MAP: u32 = 2u;
const FLAG_NORMAL_MAP: u32 = 4u;

fn mat_flags(mat: Material) -> u32 {
    return bitcast<u32>(mat.tail.y);
}

fn mat_model(mat: Material) -> u32 {
    return bitcast<u32>(mat.tail.z);
}

fn mat_has_base_color_map(mat: Material) -> u32 {
    return (mat_flags(mat) & FLAG_BASE_COLOR_MAP) / FLAG_BASE_COLOR_MAP;
}

fn mat_has_normal_map(mat: Material) -> u32 {
    return (mat_flags(mat) & FLAG_NORMAL_MAP) / FLAG_NORMAL_MAP;
}

// ``FLAG_TWO_SIDED`` is packed for the material record and read back by the cpu side of
// the tests, but no shader branch consults it: the answer a draw shades with is
// ``DrawParams.two_sided``, which ``MaterialEntry.two_sided`` already resolved from the
// table, the older spelling, the name rule and the global fallback in that order. Reading
// the material bit here as well would give two sources of truth for one decision.

fn mat_alpha_clip(mat: Material) -> f32 {
    return mat.standard.x;
}

/// Painted by a diagnostic channel when the stream it reports is absent or unusable.
/// No unit direction encodes to this colour: bytes within one LSB of it would need
/// ``abs(n) >= 0.992`` on all three lanes, and three such lanes cannot be a unit
/// vector -- the closest is 54 levels away, which ``tests/test_render_channels.py``
/// sweeps instead of trusting. The semantic vertex colour mode cannot reach it either
/// because it dims the rgb lanes below 1.0. A raw vertex colour that literally stored
/// (1, 0, 1) would, so the colour names the channel's own answer rather than a rule
/// about the asset: it says "the asset did not answer", not "the asset answered with
/// the flattest thing the viewer could invent".
const MISSING_STREAM: vec3<f32> = vec3<f32>(1.0, 0.0, 1.0);

// Channel codes: keep aligned with atreeviewer/render/channels.py.
const CH_VERTEX_NORMAL: u32 = 0u;
const CH_VERTEX_TANGENT: u32 = 1u;
const CH_VERTEX_COLOR: u32 = 2u;
const CH_UV0: u32 = 3u;
const CH_UV1: u32 = 4u;
const CH_UV2: u32 = 5u;
const CH_UV3: u32 = 6u;
const CH_MATERIAL_ID: u32 = 7u;
const CH_BASE_COLOR: u32 = 8u;
const CH_WORLD_NORMAL: u32 = 9u;
const CH_ROUGHNESS: u32 = 10u;
const CH_METALLIC: u32 = 11u;
const CH_SPECULAR: u32 = 12u;
const CH_SUBSURFACE_COLOR: u32 = 13u;

// The material_id palette, mirrored from channels.material_color so the pixels,
// the editor swatch and the legend agree about which hue is which material. The
// golden angle ramp separates twelve adjacent materials without a lookup table.
const CHANNEL_HUE_START: f32 = 0.46;
const CHANNEL_HUE_STEP: f32 = 0.6180339887498949;
const CHANNEL_HUE_SATURATION: f32 = 0.62;
const CHANNEL_HUE_VALUE: f32 = 0.95;

// UV checkerboard, shared with channels.py under the same two names, which
// contract 9.2 freezes: UV_TILE_N is the number of checker cells per UV period
// and UV_DARK the dimmed lane value. tests/test_render_channels.py reads both
// out of this file and asserts they equal the Python constants, so the spelling
// and the value are ABI. One scale for all four sets.
const UV_TILE_N: f32 = 8.0;
const UV_DARK: f32 = 0.35;

struct Varyings {
    @builtin(position) clip: vec4<f32>,
    @location(0) world: vec3<f32>,
    @location(1) normal: vec3<f32>,
    @location(2) tangent: vec4<f32>,
    @location(3) color: vec4<f32>,
    @location(4) uv0: vec2<f32>,
    @location(5) uv1: vec2<f32>,
    @location(6) uv2: vec2<f32>,
    @location(7) uv3: vec2<f32>,
};

// ---------------------------------------------------------------------------
// Output conversion
// ---------------------------------------------------------------------------

fn srgb_to_linear_scalar(v: f32) -> f32 {
    if (v <= 0.04045) {
        return v / 12.92;
    }
    return pow((v + 0.055) / 1.055, 2.4);
}

fn srgb_to_linear(c: vec3<f32>) -> vec3<f32> {
    return vec3<f32>(
        srgb_to_linear_scalar(c.x),
        srgb_to_linear_scalar(c.y),
        srgb_to_linear_scalar(c.z)
    );
}

fn linear_to_srgb_scalar(v: f32) -> f32 {
    let x = clamp(v, 0.0, 1.0);
    if (x <= 0.0031308) {
        return x * 12.92;
    }
    return 1.055 * pow(x, 1.0 / 2.4) - 0.055;
}

/// The inverse of srgb_to_linear(): the material channels are evaluated in linear
/// space and re-encoded here so the viewer's display space contract still holds.
fn linear_to_srgb(c: vec3<f32>) -> vec3<f32> {
    return vec3<f32>(
        linear_to_srgb_scalar(c.x),
        linear_to_srgb_scalar(c.y),
        linear_to_srgb_scalar(c.z)
    );
}

/// Turn a display-referred color into what must be written to the attachment so
/// that the resulting bytes equal the requested color.
fn finalize(c: vec4<f32>, srgb_target: u32) -> vec4<f32> {
    let clamped = vec4<f32>(clamp(c.rgb, vec3<f32>(0.0), vec3<f32>(1.0)), clamp(c.a, 0.0, 1.0));
    if (srgb_target == 1u) {
        return vec4<f32>(srgb_to_linear(clamped.rgb), clamped.a);
    }
    return clamped;
}

// ---------------------------------------------------------------------------
// Tangent space
// ---------------------------------------------------------------------------

/// Pick the most stable axis to build an orthonormal tangent from a normal.
fn ortho_axis(n: vec3<f32>) -> vec3<f32> {
    let a = abs(n);
    if (a.x <= a.y && a.x <= a.z) {
        return vec3<f32>(1.0, 0.0, 0.0);
    }
    if (a.y <= a.z) {
        return vec3<f32>(0.0, 1.0, 0.0);
    }
    return vec3<f32>(0.0, 0.0, 1.0);
}

/// Tangent -> world columns for a normal map. Uses the interpolated tangent when
/// the asset has one, otherwise a deterministic frame, so world_normal still
/// produces a visible perturbation without tangent data. A zero tangent (the
/// padding value for assets without tangents) always takes the fallback branch.
fn tangent_frame(in_normal: vec3<f32>, in_tangent: vec4<f32>) -> mat3x3<f32> {
    let n = normalize(in_normal);
    var t = vec3<f32>(0.0, 0.0, 0.0);
    t = in_tangent.xyz;
    if (dot(t, t) < 1.0e-8) {
        t = cross(n, ortho_axis(n));
    }
    let across = t - n * dot(n, t);
    if (dot(across, across) < 1.0e-12) {
        // A tangent parallel to the normal has no component across it, so the
        // Gram-Schmidt step collapses. Normalizing that would hand back a NaN column and
        // every channel that reads the frame would go with it; rebuilding from an axis
        // keeps the frame finite and merely drops the asset's rotation hint.
        t = normalize(cross(n, ortho_axis(n)));
    } else {
        t = normalize(across);
    }
    let handed = select(-1.0, 1.0, in_tangent.w >= 0.0);
    let b = cross(n, t) * handed;
    return mat3x3<f32>(t, b, n);
}

/// Contract 5.3: normal map RG carries XY, Z is rebuilt, BA ignored. Result is
/// in tangent space with +Z along the interpolated vertex normal.
fn decode_normal_map(sample_xy: vec2<f32>) -> vec3<f32> {
    let xy = clamp(sample_xy * 2.0 - 1.0, vec2<f32>(-1.0), vec2<f32>(1.0));
    let z = sqrt(max(0.0, 1.0 - dot(xy, xy)));
    return vec3<f32>(xy.x, xy.y, z);
}

// ---------------------------------------------------------------------------
// UV visualization
// ---------------------------------------------------------------------------

/// Mapping formula for the uvN channels, fixed by decision 11 and spelled out
/// because the UI shows it:
///
///   cell_u  = floor(u * UV_TILE_N)
///   cell    = (cell_u + floor(v * UV_TILE_N)) mod 2
///   checker = cell == 0 ? 1.00 : UV_DARK
///   clipped = any lane outside [0, 1] ? 1 : 0
///   rgb     = vec3(u, v, clipped) * checker
///
/// Red is uv.x, green is uv.y, and the checkerboard makes the repeat period, any wrap
/// seam and stretched regions readable. Blue is a saturation flag, not a value: the
/// frame buffer holds eight bits per lane, so a coordinate beyond 1.0 cannot be painted
/// brighter than 1.0 and u = 1.0 would be indistinguishable from u = 1.3. Setting blue
/// says "this lane is clipped, the coordinate is larger than the ramp can show" and
/// leaves every in range texel at zero, which is what the uv tests assert. UV1..UV3 use
/// the identical formula with the same constant: a set is told apart by its own data,
/// never by a hue, which is why the four sets of an asset that repeats one UV map
/// render the same. ``tests/test_render_channels.py`` evaluates this expression
/// per texel against the plane fixture and reads the two constants out of this
/// file, so the names and the values are both ABI.
fn uv_view(uv_in: vec2<f32>) -> vec3<f32> {
    let su = uv_in.x * UV_TILE_N;
    let sv = uv_in.y * UV_TILE_N;
    let cu = i32(clamp(floor(su), -1048576.0, 1048576.0));
    let cv = i32(clamp(floor(sv), -1048576.0, 1048576.0));
    // i32 modulo keeps the sign of the dividend, so normalise into {0, 1}.
    let parity = ((cu + cv) % 2 + 2) % 2;
    let checker = select(1.0, UV_DARK, parity == 1);
    let clipped = select(0.0, 1.0,
        uv_in.x > 1.0 || uv_in.y > 1.0 || uv_in.x < 0.0 || uv_in.y < 0.0);
    return vec3<f32>(uv_in.x, uv_in.y, clipped) * checker;
}

fn uv_for_channel(channel: u32, v: Varyings) -> vec2<f32> {
    if (channel == CH_UV0) {
        return v.uv0;
    }
    if (channel == CH_UV1) {
        return v.uv1;
    }
    if (channel == CH_UV2) {
        return v.uv2;
    }
    return v.uv3;
}

// ---------------------------------------------------------------------------
// Megaplant surface evaluation
//
// A port of the two reference evaluations,
//   ARP/Source/Arctic/Materials/Megaplant_Leaves/MegaplantLeavesCommon.slang
//   ARP/Source/Arctic/Materials/Megaplant_Trunk/MegaplantTrunkCommon.slang
// kept equation for equation, including the odd literals, because the point of
// the material channels is that they read the same numbers the reference render
// puts in the GBuffer. Where the two differ in spirit that is noted, and nothing
// is clamped "for safety" that the reference leaves open: an unclamped normal
// lerp and an unclamped specular top are visible features, not bugs.
// ---------------------------------------------------------------------------

/// Rec. 709 luminance weights, the same triple in both reference files.
const MP_LUMA: vec3<f32> = vec3<f32>(0.21263900, 0.71516865, 0.07219232);
/// The roughness gain the reference material multiplies the colour's red lane by.
/// Not 2.1: the value is a float32 literal from the material graph.
const MP_ROUGHNESS_GAIN: f32 = 2.0999999;

/// Power with the reference's guard: a negative base to a fractional exponent is a
/// NaN in WGSL and a clamped result in the material graph, so the base is floored.
fn mp_pow(x: f32, e: f32) -> f32 {
    return pow(max(x, 0.0), e);
}

fn mp_pow3(x: vec3<f32>, e: f32) -> vec3<f32> {
    return pow(max(x, vec3<f32>(0.0)), vec3<f32>(e));
}

/// The GBuffer inputs one material produces, before any channel picks a field.
struct MegaplantSurface {
    tangent_normal: vec3<f32>,  // tangent space, deliberately not normalized
    base_color: vec3<f32>,      // linear
    specular: f32,              // dielectric F0 multiplier
    roughness: f32,
    subsurface_color: vec3<f32>,  // linear; zero for the trunk, which has none
    metallic: f32,
    ao: f32,
};

/// "Normal Strength": 1 as authored, 0 flat, above 1 exaggerates. The reference
/// lerp is unclamped, and clamping here would quietly cap the slider. Its decoder
/// is the contract 5.3 one: an 8 bit texel puts ``xy`` inside [-1, 1] anyway, so
/// the reference's unclamped subtract and the clamped decode are the same value.
fn mp_tangent_normal(normal_translucency: vec4<f32>, strength: f32) -> vec3<f32> {
    let decoded = decode_normal_map(normal_translucency.rg);
    return mix(decoded, vec3<f32>(0.0, 0.0, 1.0), 1.0 - strength);
}

/// x saturation, y brightness, z power, applied to a linear base colour.
fn mp_base_color(linear: vec3<f32>, controls: vec3<f32>) -> vec3<f32> {
    let luma = dot(linear, MP_LUMA);
    let saturated = mix(linear, vec3<f32>(luma), 1.0 - controls.x);
    return mp_pow3(saturated * controls.y, controls.z);
}

/// Translucency is a threshold test, not a smooth blend: above it the leaf values
/// apply, below them the seed values do. The epsilon is the reference's, so a texel
/// sitting exactly on the threshold picks the leaf branch rather than flickering.
fn mp_leaves_mask(translucency: f32, threshold: f32) -> f32 {
    if (abs(translucency - threshold) > 0.00001) {
        return select(0.0, 1.0, translucency >= threshold);
    }
    return 1.0;
}

/// MegaplantLeavesCommon.evalMegaplantLeavesSurface.
/// ``color_alpha`` and ``normal_translucency`` are linear texels; the B lane of the
/// normal map is the translucency mask, not a normal Z.
fn eval_megaplant_leaves(color_alpha: vec4<f32>, normal_translucency: vec4<f32>,
                         mat: Material) -> MegaplantSurface {
    var s: MegaplantSurface;
    let translucency = normal_translucency.b;

    s.tangent_normal = mp_tangent_normal(normal_translucency, mat.leaves_0.x);
    s.base_color = mp_base_color(color_alpha.rgb, mat.base_color_controls.xyz);

    // Subsurface color: the base colour tinted by the translucency channel, then
    // given its own saturation and power pass through Translucency Controls.
    let tc = mat.translucency_controls.xyz;
    let sss = s.base_color * (translucency * tc.y);
    let sss_luma = dot(sss, MP_LUMA);
    s.subsurface_color = mp_pow3(mix(sss, vec3<f32>(sss_luma), 1.0 - tc.x), tc.z);

    let mask = mp_leaves_mask(translucency, mat.leaves_1.w / 255.0);
    let roughness_color = color_alpha.r * MP_ROUGHNESS_GAIN;
    let roughness = mix(
        roughness_color * mat.leaves_0.w,   // Roughness Seeds Strength
        roughness_color * mat.leaves_0.z,   // Roughness Leaves Strength
        mask);
    s.roughness = clamp(mp_pow(roughness, mat.leaves_0.y), 0.0, 1.0);

    // The leaves/seeds sliders are offsets in [-1, 1] on (1 - Color.R), and the
    // result is floored at zero but only capped by Specular Max, which the authored
    // instance sets to 0.55. min(max(...)) rather than a clamp to 1.
    let specular_base = 1.0 - color_alpha.r;
    let specular = mix(
        specular_base + mix(-1.0, 1.0, mat.leaves_1.y),   // Specular Seeds
        specular_base + mix(-1.0, 1.0, mat.leaves_1.x),   // Specular Leaves
        mask);
    s.specular = min(max(specular, 0.0), mat.leaves_1.z);

    // Foliage is a dielectric: the reference writes metallic 0 and ao 1.
    s.metallic = 0.0;
    s.ao = 1.0;
    return s;
}

/// MegaplantTrunkCommon.evalMegaplantTrunkSurface.
/// Here the B lane of the normal map is ambient occlusion, which feeds roughness,
/// specular and the GBuffer AO, and there is no subsurface term at all.
fn eval_megaplant_trunk(color: vec4<f32>, normal_ao: vec4<f32>,
                        mat: Material) -> MegaplantSurface {
    var s: MegaplantSurface;
    s.tangent_normal = mp_tangent_normal(normal_ao, mat.leaves_0.x);

    let roughness_color = color.r * MP_ROUGHNESS_GAIN * mat.trunk_0.x;
    let roughness_ao = (1.0 - normal_ao.b) * mat.trunk_0.y;
    s.roughness = clamp(
        mp_pow(roughness_color + roughness_ao, mat.leaves_0.y), 0.0, 1.0);

    // Specular blends from (1 - Color.R) towards the AO channel, then halves: the
    // reference's 0.5 is the dielectric F0 a default-lit surface starts from.
    let specular_base = clamp(
        mix(1.0 - color.r, normal_ao.b, mat.trunk_0.w), 0.0, 1.0) * 0.5;
    s.specular = specular_base * mat.trunk_0.z;

    s.base_color = mp_base_color(color.rgb, mat.base_color_controls.xyz);
    s.ao = clamp(normal_ao.b * mat.tail.x, 0.0, 1.0);
    s.subsurface_color = vec3<f32>(0.0);
    s.metallic = 0.0;
    return s;
}

/// The standard model, expressed as the same output struct: the constant colour
/// times the map, the sliders taken verbatim, no AO and no subsurface. It has no
/// reference material behind it, so unlike the two Megaplant models it stays in the
/// viewer's own conventions.
fn eval_standard(color_alpha: vec4<f32>, normal_map: vec4<f32>,
                 mat: Material) -> MegaplantSurface {
    var s: MegaplantSurface;
    // ``color_alpha`` is already the linear texel when a map exists, so only the
    // constant has to be brought into linear space; multiplying the display space
    // value would leave the result in neither.
    let linear_base = srgb_to_linear(mat.base_color.rgb);
    var tint = linear_base;
    if (mat_has_base_color_map(mat) > 0u) {
        tint = linear_base * color_alpha.rgb;
    }
    s.base_color = tint;
    if (mat_has_normal_map(mat) > 0u) {
        s.tangent_normal = decode_normal_map(normal_map.xy);
    } else {
        s.tangent_normal = vec3<f32>(0.0, 0.0, 1.0);
    }
    s.roughness = mat.standard.z;
    s.specular = mat.standard.w;
    s.metallic = mat.standard.y;
    s.subsurface_color = vec3<f32>(0.0);
    s.ao = 1.0;
    return s;
}

/// One dispatch over the shading models, in linear space on linear texels.
///
/// Everything below works in linear colour: the surface fields are documented that
/// way and every material channel re-encodes with ``linear_to_srgb`` before it is
/// written.  So the authored ``base_color`` has to be decoded on its way in as well,
/// map or no map.  Skipping that was visible: a material with no texture put a
/// display space number into a linear field, the re-encode brightened it, and the
/// base color channel no longer returned the colour the table holds (0.5 came back as
/// 0.73), which is what the voxel material split test measures.
fn material_eval(bc_texel: vec4<f32>, nm_texel: vec4<f32>,
                 mat: Material) -> MegaplantSurface {
    // A missing map reads the neutral placeholder, so the flags decide whether the
    // texel means anything; without one the leaves model evaluates the constant
    // colour at zero translucency, which is flat but never blank.
    var color = vec4<f32>(srgb_to_linear(mat.base_color.rgb), mat.base_color.a);
    if (mat_has_base_color_map(mat) > 0u) {
        color = vec4<f32>(srgb_to_linear(bc_texel.rgb), bc_texel.a);
    }
    var aux = vec4<f32>(0.5, 0.5, 0.0, 1.0);
    if (mat_has_normal_map(mat) > 0u) {
        aux = nm_texel;
    }
    let model = mat_model(mat);
    if (model == MODEL_LEAVES) {
        return eval_megaplant_leaves(color, aux, mat);
    }
    if (model == MODEL_TRUNK) {
        return eval_megaplant_trunk(color, aux, mat);
    }
    return eval_standard(color, nm_texel, mat);
}

/// Shared channel dispatch. mesh.wgsl, voxel.wgsl and voxel_compute.wgsl all
/// reach the same colour through this function so a voxel representation renders
/// identically no matter which backend drew it; only the way the varyings are
/// produced differs.
///
/// bc_sample is the base color map texel and nm_sample the normal map texel.
/// The caller always samples (a 1x1 neutral placeholder texture is bound when a
/// material has no map) and the flags decide whether the value is used.
///
/// The fourteen channels split in two, and the alpha and clip rules key on that
/// split rather than on which channel happens to read a map:
///
///   vertex channels     vertex_normal, vertex_tangent, vertex_color, uv0..uv3,
///                       material_id    diagnostics, full opacity, never clipped
///   material channels   base_color, world_normal, roughness, metallic, specular,
///                       subsurface_color   the evaluated surface
///
/// A Megaplant material discards nothing: the reference writes opacity 1 and lets
/// the silhouette live in a channel the debug view is not drawing, so a leaf quad
/// stays a full quad. Only the standard model honours alpha_clip, which is the
/// frozen ``set_alpha_clip`` API and keeps working.
///
/// The result carries a ``clipped`` flag instead of calling ``discard`` here
/// because a compute entry point has no discard: every stage that wants the
/// shared shading must be able to read the decision and act on it itself.
struct Shaded {
    color: vec4<f32>,   // display space, alpha premade by the channel rules
    clipped: bool,      // true when the alpha clip rejected this texel
};

fn is_material_channel(channel: u32) -> bool {
    return channel >= CH_BASE_COLOR;
}

fn is_attribute_channel(channel: u32) -> bool {
    return channel <= CH_MATERIAL_ID;
}

/// Hue to RGB for the material_id ramp. Kept in sync with the hand rolled
/// equivalent in channels.material_color; see the note there for the mapping.
fn hsv_to_rgb(hue: f32, saturation: f32, value: f32) -> vec3<f32> {
    let sector = hue * 6.0;
    let position = sector - floor(sector);
    let chroma = value * saturation;
    let floor_v = value - chroma;
    let rising = chroma * position;
    let falling = chroma - rising;
    switch (u32(floor(sector)) % 6u) {
        case 0u: { return vec3<f32>(value, floor_v + rising, floor_v); }
        case 1u: { return vec3<f32>(floor_v + falling, value, floor_v); }
        case 2u: { return vec3<f32>(floor_v, value, floor_v + rising); }
        case 3u: { return vec3<f32>(floor_v, floor_v + falling, value); }
        case 4u: { return vec3<f32>(floor_v + rising, floor_v, value); }
        default: { return vec3<f32>(value, floor_v, floor_v + falling); }
    }
}

/// The deterministic colour of one material index, mirroring
/// ``channels.material_color`` lane for lane.
fn material_id_color(index: i32) -> vec3<f32> {
    let slot = select(f32(index), 0.0, index < 0);
    let hue = fract(CHANNEL_HUE_START + slot * CHANNEL_HUE_STEP);
    return hsv_to_rgb(hue, CHANNEL_HUE_SATURATION, CHANNEL_HUE_VALUE);
}

/// The normal a voxel's stored distribution presents to the eye.
///
/// The builder keeps two statements per voxel: the principal axis of the SGGX
/// tensor, and in the colour's alpha how flat the distribution is around it.
/// `SGGX::fitIsotropic` (Builder/SGGX.cpp 141-173) finds the most isotropic eigen
/// pair, collapses it to one scale X, and keeps the leftover axis with its scale Y
/// as the stored normal; Builder/Representation.cpp 563-573 writes
/// a = 0.5 * X / Y when X <= Y and a = 1 - 0.5 * Y / X when X > Y. Both branches
/// invert to the same ratio t = Y / X, so the byte is a scale ratio and nothing
/// more: t > 1 pulls the normals together on the axis, t = 1 is a sphere, t < 1
/// spreads them in the plane through it. See docs/FORMAT.md 5.1 and 5.3.
///
/// What a normal channel can show for such a record is the mean of the half of it
/// the eye sees. That mean is proportional to Sigma . to_eye, whose only
/// direction-free form is the expression below, with
/// Sigma = X^2 (I + (t^2 - 1) A A^T). It is exact in the three cases the byte names:
/// a patch, where the answer is the axis and the term is quadratic in A, so the sign
/// of an eigenvector stays irrelevant; a sphere, where it is the direction the eye
/// looks along; and a tube, where it is the perpendicular through the axis that
/// faces the eye. Against UE's own visible normal sampler, SGGX_DvisSample, it stays
/// within 2.5 degrees for every byte at or above 0.5 and every viewing angle, and
/// 12.9 degrees at its worst, which is a sharp lobe seen across its own axis.
///
/// The taper this replaced fitted the branch picture rather than the record: mixing
/// the axis toward that perpendicular by saturate((a - 0.5) * 2) stood 81 degrees off
/// the sampled mean at a = 0.5 and 10 to 14 off it at a = 0.9, on a byte distribution
/// that is bimodal (0.47 of one representation below 0.1, 0.31 above 0.9, 0.03 between 0.2
/// and 0.5), so the taper governed pixels the asset barely contains and invented a
/// continuum the record does not state.
///
/// The other candidate read the surface the voxels were cut from and scored better
/// against it, which is the reason it is not here: a voxel view graded on the mesh it
/// was sampled from stops being a voxel view as soon as the mesh is not resident.
/// This rule answers from the record alone. docs/CONTRACT.md 10.57 to 10.66.
///
/// ``ndf_view`` runs from the eye into the scene, and it is a separate argument
/// rather than ``view_dir`` because the compute backend hands ``shade_fragment()`` a
/// probe along the normal itself: that stands in for the camera wherever only the
/// sign of a dot matters, but a direction measured *across* the axis needs the real
/// one or the whole rule collapses onto its degenerate branch.
fn ndf_visible_normal(axis: vec3<f32>, ndf_view: vec3<f32>, aniso: f32) -> vec3<f32> {
    let to_eye = -ndf_view;
    // t = Y / X from the two branch encodings, and with it the ellipsoid extent
    // along the stored axis. The clamp only stands in for the perfectly sharp lobe
    // a byte of 0 names, where the answer is the axis itself.
    let t = select(0.5 / max(aniso, 1.0e-4), 2.0 * (1.0 - aniso), aniso > 0.5);
    let n = to_eye + ((t * t - 1.0) * dot(axis, to_eye)) * axis;
    let len = length(n);
    if (len < 1.0e-6) {
        // A perfectly flat lobe seen straight down its axis: every direction in the
        // plane is visible and none of them is the mean, so the axis is the stable
        // answer rather than a division by nothing.
        return axis;
    }
    return n / len;
}

fn shade_fragment(v: Varyings, frame: FrameUniform, draw: DrawParams,
                  mat: Material, bc_sample: vec4<f32>, nm_sample: vec4<f32>,
                  view_dir: vec3<f32>, ndf_view: vec3<f32>) -> Shaded {
    let model = mat_model(mat);
    let megaplant = model == MODEL_LEAVES || model == MODEL_TRUNK;
    let material_channel = is_material_channel(frame.channel);

    // A mesh's color.a is opacity. A voxel's is whatever the builder spent the byte
    // on, the NDF anisotropy where the asset set voxel_ndf and coverage where it did
    // not; either way its median over the shipped assets is 0.329 against a default
    // alpha_clip of 0.333, so reading it here discarded half of every voxel surface
    // in the material channels -- and discarded the trustworthy normals first, a low
    // anisotropy being the case where the stored axis is the surface normal.
    // See docs/FORMAT.md section 5.2.
    let vertex_alpha = select(
        1.0, v.color.a, draw.has_color > 0u && draw.color_a_data == A_DATA_OPACITY
    );
    let map_alpha = select(1.0, bc_sample.a, mat_has_base_color_map(mat) > 0u);
    var alpha = vertex_alpha * mat.base_color.a;
    if (material_channel) {
        alpha *= map_alpha;
    }
    if (megaplant) {
        // The evaluated surface ignores the silhouette channel entirely, so the
        // debug view must not fade with it either.
        alpha = 1.0;
    }

    // A material threshold of 0.0 is a legal user value meaning "discard nothing",
    // so only a negative record inherits the frame threshold. Reading 0.0 as unset
    // here silently turned that request back into the frame default.
    let clip = select(frame.alpha_clip, mat_alpha_clip(mat), mat_alpha_clip(mat) >= 0.0);
    if (material_channel && !megaplant && alpha < clip) {
        return Shaded(vec4<f32>(0.0, 0.0, 0.0, alpha), true);
    }

    var normal = v.normal;
    // A zero length normal is missing data, not a direction. Shading needs a finite
    // vector to survive (normalize() of zero is a NaN that poisons every channel), so
    // the block below substitutes a stable direction. The diagnostic channels must not
    // inherit that substitution: an asset with a broken bake would read as a surface
    // facing +Z everywhere, which is the opposite of what the channel is for.
    let normal_degenerate = dot(normal, normal) < 1.0e-12;
    if (normal_degenerate) {
        normal = vec3<f32>(0.0, 0.0, 1.0);
    } else {
        normal = normalize(normal);
    }
    // The draw answers this on its own. ``MaterialLibrary.sync`` already folded the
    // global fallback into every row that declared nothing, and a row that declared
    // single sided kept that answer (contract 9.5), so falling back to ``frame.two_sided``
    // here would let ``set_two_sided`` override an asset at the one place the CPU decided
    // it could not -- and it would do it only for the shading normal, because the pipeline
    // is still selected from ``draw.two_sided``. Culling and flipping then disagree, and a
    // bad normal bake stops looking different from a two sided material, which is the whole
    // point of 10.54's ``vertex_normal``.
    let two_sided = draw.two_sided;
    let axis = draw.axis_normal > 0u;
    var shading_normal = normal;
    // The byte says whether the stored axis is the distribution's one direction or
    // the axis it turns around, and both readings end in the same place: the mean of
    // the half of the distribution the eye sees. ndf_visible_normal() is that mean,
    // and it is quadratic in the axis, so an eigenvector whose sign is solver noise
    // (docs/FORMAT.md 5.1) answers the same whichever way it was written -- the
    // property 10.54 had to reach for the camera to get.
    //
    // Only a draw whose A lane carries the anisotropy has a byte to read: an asset
    // built with ``voxel_ndf`` off spends it on coverage, where a low value means an
    // almost empty cell and says nothing about the axis (10.63). Such a voxel keeps
    // its axis, turned below, because turning it is the only thing the frame knows.
    let lobe = axis && draw.has_color > 0u && draw.color_a_data == A_DATA_ANISOTROPY;
    // view_dir runs from the eye into the scene, so a front facing normal has a
    // negative dot with it. Two sided means "turn the away facing ones around",
    // which is the opposite test: reading dot < 0 here flipped every normal that
    // already faced the viewer, and world_normal made that visible.
    if ((two_sided > 0u || axis) && dot(normal, view_dir) > 0.0) {
        shading_normal = -normal;
    }
    if (axis || two_sided > 0u) {
        // The attribute channels show the normal this surface presents to the camera
        // rather than the bytes it was baked with, in the two cases where the two
        // differ for a reason the viewer cannot act on: a voxel, whose axis sign is
        // solver noise, and a two sided material, whose back faces shade as if turned
        // already. Anywhere else the stored sign is the only answer such a channel
        // can give, and a bad bake stays visible as one.
        normal = shading_normal;
        if (lobe) {
            // The distribution's answer is the shading normal too: a normal map on a
            // spread voxel is painted on the mean of its lobe, not on the axis.
            normal = ndf_visible_normal(shading_normal, ndf_view, v.color.a);
            shading_normal = normal;
        }
    }

    var out = vec4<f32>(1.0, 1.0, 1.0, alpha);

    if (frame.channel == CH_VERTEX_NORMAL) {
        // The normal as presented, after the block above: for a single sided mesh draw
        // nothing was turned, so this is still the stored attribute and an asset whose
        // normals point away from the camera reads that way here. A voxel is turned and
        // spread, because its attribute is an axis whose sign the solver chose; the
        // turn is what lets the same leaf read the same in both representations.
        // A vector with no length was never a direction, so it is shown as missing
        // rather than as the +Z stand-in the lighting path uses to stay finite.
        if (normal_degenerate) {
            out = vec4<f32>(MISSING_STREAM, alpha);
        } else {
            out = vec4<f32>(normal * 0.5 + 0.5, alpha);
        }
    } else if (frame.channel == CH_VERTEX_TANGENT) {
        if (draw.has_tangent == 0u) {
            // The lie the colour branch below used to tell, one lane over. A draw with no
            // tangent stream varies a zero vector (``mesh.wgsl`` passes it through because
            // ``tangent_frame`` expects exactly that), and zero * 0.5 + 0.5 is mid gray --
            // the same grey an asset that really stored zero tangents paints. The channel
            // answers "what did the asset say", and for an unbound stream the answer is
            // nothing, not a direction.
            out = vec4<f32>(MISSING_STREAM, alpha);
        } else {
            out = vec4<f32>(v.tangent.xyz * 0.5 + 0.5, alpha);
        }
    } else if (frame.channel == CH_VERTEX_COLOR) {
        if (draw.has_color == 0u) {
            // No colour stream at all. Black would be indistinguishable from an
            // asset that really stored (0,0,0).
            out = vec4<f32>(MISSING_STREAM, alpha);
        } else if (frame.color_mode == 0u) {
            // raw: the stored RGBA, nothing derived.
            out = vec4<f32>(v.color.rgb, alpha);
        } else {
            // semantic: the color is dimmed and the a channel, which the voxel
            // builder stores as the NDF anisotropy, is drawn in its own blue
            // lane so the two values cannot be confused.
            out = vec4<f32>(v.color.rgb * vec3<f32>(0.6, 0.6, 0.15)
                            + vec3<f32>(0.0, 0.0, v.color.a), alpha);
        }
    } else if (frame.channel >= CH_UV0 && frame.channel <= CH_UV3) {
        out = vec4<f32>(uv_view(uv_for_channel(frame.channel, v)), alpha);
    } else if (frame.channel == CH_MATERIAL_ID) {
        // An unbound draw has no material index; the ramp starts at hue 0 for it so
        // the difference from material 0 is the shape, not the colour.
        out = vec4<f32>(material_id_color(draw.material_index), alpha);
    } else {
        let surf = material_eval(bc_sample, nm_sample, mat);
        if (frame.channel == CH_BASE_COLOR) {
            out = vec4<f32>(linear_to_srgb(surf.base_color), alpha);
        } else if (frame.channel == CH_WORLD_NORMAL) {
            // The material's own normal: the evaluated tangent-space vector through
            // the same tangent frame the reference uses, so a leaves material shows
            // the unclamped Normal Strength exaggeration rather than the plain
            // vertex normal. Without a map the tangent normal is (0,0,1) and this
            // collapses to the shading normal, which is the honest answer.
            if (normal_degenerate) {
                // Every step below starts from the vertex normal, so with no vertex
                // normal there is no world normal to report; the +Z the lighting path
                // substituted is not an answer about the asset.
                out = vec4<f32>(MISSING_STREAM, alpha);
            } else {
                let frame3 = tangent_frame(shading_normal, v.tangent);
                let perturbed = frame3 * surf.tangent_normal;
                // Test before the normalize, not after: normalizing a zero length
                // vector is the NaN this branch exists to keep out of the channel, and
                // by the time the length of a normalized vector is measured it is 1.0.
                var world = shading_normal;
                if (length(perturbed) >= 1.0e-8) {
                    world = normalize(perturbed);
                }
                out = vec4<f32>(world * 0.5 + 0.5, alpha);
            }
        } else if (frame.channel == CH_ROUGHNESS) {
            out = vec4<f32>(vec3<f32>(surf.roughness), alpha);
        } else if (frame.channel == CH_METALLIC) {
            out = vec4<f32>(vec3<f32>(surf.metallic), alpha);
        } else if (frame.channel == CH_SPECULAR) {
            out = vec4<f32>(vec3<f32>(surf.specular), alpha);
        } else {
            // CH_SUBSURFACE_COLOR: zero for a trunk, which has no subsurface term,
            // and for the standard model, so both read black instead of falling back
            // to the base colour and pretending to have one.
            out = vec4<f32>(linear_to_srgb(surf.subsurface_color), alpha);
        }
    }
    if (is_attribute_channel(frame.channel)) {
        // The attribute channels are diagnostics: full opacity, so a partially
        // transparent material still paints every one of its pixels.
        out.a = 1.0;
    }
    return Shaded(out, false);
}
