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
// voxel_compute.wgsl reuses groups 0 and 2 unchanged and owns group 3 for the
// voxel records, the cluster records, the screen cells and the indirect
// arguments. debug.wgsl reads group 0 plus its vertex buffers, and its label
// entry point adds a sampler and a font atlas on group 1.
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
    two_sided: u32,          // 1 flips normals toward the viewer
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
struct DrawParams {
    transform: mat4x4<f32>,  // object -> world, column major as uploaded by numpy .T
    color: vec4<f32>,        // material constant color fallback (display space)
    lod_error: f32,          // cluster lod error, voxel box size
    space: u32,              // 0 = part, 1 = assembly (informational only)
    two_sided: u32,          // per draw override of FrameUniform.two_sided
    material_index: i32,     // -1 when no material is bound
    has_tangent: u32,        // 0 -> vertex_tangent channel is undefined
    has_color: u32,          // 0 -> vertex_color channel is undefined
    vertex_count: u32,
    index_count: u32,
    node: i32,
    cluster: i32,
    axis_normal: u32,        // 1 when the vertex normal is an axis, not a direction
    color_a_data: u32,       // what v.color.a holds, see A_DATA_* below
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

fn mat_is_two_sided(mat: Material) -> bool {
    return (mat_flags(mat) & FLAG_TWO_SIDED) != 0u;
}

fn mat_alpha_clip(mat: Material) -> f32 {
    return mat.standard.x;
}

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
    /// A voxel cluster's lattice surface plane: xyz is the direction its
    /// neighbourhood varies least along, which is the normal of the sheet the voxels
    /// lie in, and w is one where the fit found a sheet to read. A mesh writes zero,
    /// and so does a voxel cluster that ships a second uv set, because the uv1 slot
    /// the plane rides in belongs to the texture coordinates there.
    @location(8) voxel_plane: vec4<f32>,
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
    t = normalize(t - n * dot(n, t));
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
///   rgb     = vec3(u, v, 0.0) * checker
///
/// Red is uv.x, green is uv.y, blue stays zero, and the checkerboard makes the
/// repeat period, any wrap seam and stretched regions readable. UV1..UV3 use the
/// identical formula with the same constant: a set is told apart by its own data,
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
    return vec3<f32>(uv_in.x, uv_in.y, 0.0) * checker;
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
/// reach the same colour through this function so a voxel cluster renders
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

/// Anisotropy below this and the voxel's stored NDF axis is the surface normal;
/// above it the axis lies in the surface plane and something else has to say
/// which way the surface faces. Calibrated on asset A against the area weighted
/// mean of the mesh normals around each voxel -- the sum the builder reduced to
/// make this axis, so the only target that answers the question -- and bucketed by
/// decile of the byte: the axis averages 2 to 13 degrees below 0.21 and 80 to 89
/// above, unsigned, and the jump happens between 0.106 and 0.212 with no bucket in
/// between, which is why the crossover is where it is rather than at the
/// alpha_clip default. The value itself barely matters: scoring the visible pixels
/// against the mesh image at the same zoom gave 41.2 degrees at 0.30 and 41.8 at
/// 0.21. Which rule sits above it matters enormously -- lighting every voxel by
/// its stored axis moves that median to 75.1, and lighting every voxel by its box
/// face, below the crossover as well, to 62.0. What matters is that the two cases
/// are not the same question.
/// Above the knee the direction comes from three sources, tried in the order the
/// container can answer them: the mesh the cluster was sampled from, which knows
/// which way it faces; the sheet fitted through the voxel's own neighbourhood; and
/// the frame axis at right angles to the stored one. Each was measured against the
/// mesh representation of the same node through a ring of cameras rather than from
/// one view, because a single view flatters any rule that leans on the eye. Lighting
/// every thin voxel by its stored axis measures 88 degrees of median disagreement;
/// the frame axis alone, 49.8 with 23 degrees of swing as the tree turns; with the
/// mesh transfer in front of it, 8.2 and 3.0. See docs/FORMAT.md section 5.3 and
/// docs/CONTRACT.md 10.58, 10.61 and 10.62 for the current ring readings.
const NDF_ISOTROPIC: f32 = 0.21;

/// The direction a degenerate voxel is lit by, when the container has one to offer:
/// packed by ``render/voxel.surface_planes`` and carried in the uv1 slot, holding the
/// normal of the mesh the cluster was sampled from where that reaches, the normal of
/// the sheet its own voxels lie in otherwise. Nothing in it depends on where the
/// camera is, which is the property the rule this replaced did not have.
///
/// That rule derived the direction from the view vector at each fragment, so its error
/// equalled the angle between the eye and the surface: correct face on, and a field
/// that rotated as the camera orbited. Measured on the shipped asset by rendering the
/// mesh and the voxel representation of one node against each other through a ring of
/// cameras, the displayed normal sat 25 degrees from the mesh's at best and swung 19
/// degrees over a full turn, which is exactly what looking wrong after a rotation
/// means. The lane below measures 8.2 degrees from the mesh with 3.0 of swing on the
/// same asset, against 48.6 and 77.5 for the same scene with no mesh to ask, and a
/// flat leaf comes out one colour because one voxel neighbourhood is one answer. The
/// first pair is the ring the test prints; the 25 and 19 above are what an earlier
/// helper reported, one that folded the alpha lane into every direction it compared and
/// so divided each angle by about two (docs/CONTRACT.md 10.60).
///
/// w says two things at once, which is why it is graded rather than a flag: at the bottom the
/// lane holds nothing (a cluster whose lattice could not be read, or one that ships a second
/// uv set, so the slot is a texture coordinate and not ours), in the middle the direction below
/// is a lattice fit or a box frame axis whose side means as much as an eigenvector's does, and
/// at the top one face of the source surface holds the voxel's neighbourhood, which is the only
/// case in which the mesh's side is the surface's side. ``shade_fragment`` reads the top step and
/// only turns the lower ones toward the eye. A solid voxel keeps its stored axis as its direction,
/// and w tells whether ``voxel.signed_axes`` was able to give that axis the mesh's side too. A
/// leaf modelled as two sheets about seven tenths of a voxel apart ties the two sides of the
/// neighbourhood, and a voxel that claimed the top step there was trusting a coin toss: held at
/// the top step whatever the balance said, it kept whichever side the nearest triangle happened to
/// be on and left the shader to draw it unturned, which put 0.139 of the pixels in the opposite
/// hemisphere from the mesh's own drawing against 0.115 here and needed a 1.4 degree rotation of
/// the whole field to line up instead of 1.0. See docs/CONTRACT.md 10.59, 10.60, 10.61 and 10.62.
///
/// The steps are 0.0, 0.5 and 1.0 and the tests sit between them, not on them. This lane is an
/// interpolated varying on the hardware backend, and fixed point barycentrics do not sum to
/// exactly one, so a constant written as 0.5 reaches a fragment as 0.5 plus or minus an ulp: a
/// test written against 0.5 split the thin voxels between the two branches depending on where in
/// the box a pixel fell, which showed as 14.3 per cent of the pixels taking a different branch
/// per backend and the hardware/compute disagreement rising from 10 to 90 degrees. A comparison
/// with margin cannot be crossed by that jitter. NDF_ISOTROPIC above is placed the same way.
///
/// The byte test is made only for a draw whose A lane carries the anisotropy. An asset built
/// with ``voxel_ndf`` off spends the same byte on coverage, where a low value means an empty
/// part of the cell and says nothing at all about the stored normal.
fn voxel_surface_normal(v: Varyings, fallback: vec3<f32>, anisotropy: bool) -> vec3<f32> {
    if ((anisotropy && v.color.a < NDF_ISOTROPIC) || v.voxel_plane.w < 0.25) {
        return fallback;
    }
    let p = v.voxel_plane.xyz;
    if (dot(p, p) < 1.0e-12) {
        return fallback;
    }
    return normalize(p);
}

fn shade_fragment(v: Varyings, frame: FrameUniform, draw: DrawParams,
                  mat: Material, bc_sample: vec4<f32>, nm_sample: vec4<f32>,
                  view_dir: vec3<f32>) -> Shaded {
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
    if (dot(normal, normal) < 1.0e-12) {
        // Degenerate or missing normal: pick a stable direction instead of
        // letting normalize() produce a NaN that would poison every channel.
        normal = vec3<f32>(0.0, 0.0, 1.0);
    } else {
        normal = normalize(normal);
    }
    let two_sided = select(frame.two_sided, draw.two_sided, draw.two_sided > 0u);
    var axis = draw.axis_normal > 0u;
    var shading_normal = normal;
    // A voxel whose distribution is close to isotropic stores an axis that really
    // is the surface normal, and the rules below are about that axis. A voxel whose
    // distribution is degenerate stores an axis that lies in the surface plane, so
    // its own direction lights a leaf edge on; the normal of the sheet its voxels
    // lie in speaks instead, and the pack ships it alongside the voxels. See
    // NDF_ISOTROPIC above for where the two cases divide.
    //
    // Whether the pack can vouch for this direction's *side*. The plane lane's fourth
    // component carries the answer (TRUST_MESH and TRUST_LATTICE in render/voxel.py): a direction
    // copied off the source mesh carries the side of whichever face of it held the neighbourhood,
    // and one the lattice fitted or the box frame supplied carries an eigenvector's, which means
    // nothing until something settles it. Where the two faces of a leaf tie, nothing was settled.
    let settled = v.voxel_plane.w >= 0.75;
    if (axis) {
        let surface = voxel_surface_normal(v, normal, draw.color_a_data == A_DATA_ANISOTROPY);
        normal = surface;
        shading_normal = surface;
    }
    // view_dir runs from the eye into the scene, so a front facing normal has a
    // negative dot with it. Two sided means "turn the away facing ones around",
    // which is the opposite test: reading dot < 0 here flipped every normal that
    // already faced the viewer, and world_normal made that visible.
    //
    // A voxel whose side nobody settled is turned toward the eye whatever the material says,
    // because the eye is the only thing in the frame that can pick between two antipodes of an
    // axis (docs/FORMAT.md section 5, voxel_ndf). Reading such a sign as surface orientation put
    // a third of every voxel leaf in the opposite hemisphere from the same leaf drawn as a mesh.
    //
    // A settled one is not: one face of the surface holds its neighbourhood, the mesh keeps that
    // side across a rotation, and so the voxel keeps it too and the two can be compared. This used
    // to turn every voxel and push the turned value back into ``normal``, which made a
    // camera-dependent quantity out of the thing the attribute channels exist to show -- measured
    // on the shipped asset against its own two sided leaf material, 36.9 degrees of median
    // disagreement with 73.8 of swing as the tree turned, against the 8.2 and 3.0 the ring test
    // prints for the same frames unturned. See docs/CONTRACT.md 10.59, 10.60 and 10.61.
    let arbitrary = axis && !settled;
    if ((two_sided > 0u || arbitrary) && dot(normal, view_dir) > 0.0) {
        shading_normal = -normal;
    }
    if (arbitrary) {
        normal = shading_normal;
    }

    var out = vec4<f32>(1.0, 1.0, 1.0, alpha);

    if (frame.channel == CH_VERTEX_NORMAL) {
        // The stored attribute, before the two sided turn: an asset whose normals
        // point away from the camera has to read that way here, or the channel
        // cannot tell a bad bake apart from a double sided material. A voxel reads the
        // same way: its direction is the source mesh's, and a channel that turned with
        // the eye could never be compared against the mesh it was sampled from.
        out = vec4<f32>(normal * 0.5 + 0.5, alpha);
    } else if (frame.channel == CH_VERTEX_TANGENT) {
        var tangent = v.tangent;
        if (draw.has_tangent == 0u) {
            tangent = vec4<f32>(0.0, 0.0, 0.0, 1.0);
        }
        out = vec4<f32>(tangent.xyz * 0.5 + 0.5, alpha);
    } else if (frame.channel == CH_VERTEX_COLOR) {
        if (draw.has_color == 0u) {
            out = vec4<f32>(vec3<f32>(0.0), alpha);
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
            let frame3 = tangent_frame(shading_normal, v.tangent);
            let perturbed = frame3 * surf.tangent_normal;
            var world = normalize(perturbed);
            if (length(perturbed) < 1.0e-8) {
                world = shading_normal;
            }
            out = vec4<f32>(world * 0.5 + 0.5, alpha);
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
