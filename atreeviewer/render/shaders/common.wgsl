// Shared structs, channel math and output conversion for ATreeViewer.
//
// This file declares NO bindings on purpose: mesh.wgsl, voxel.wgsl and
// background.wgsl each declare only the @group/@binding globals they actually
// read, and each pipeline gets a layout that matches exactly. wgpu-native
// rejects a draw when a pipeline layout declares a bind group that was never
// set, even if the entry point does not use it, so a single fat layout shared by
// all three passes would break the background pass.
//
// Binding ABI (must match atreeviewer/render/renderer.py):
//   @group(0) @binding(0)  uniform  FrameUniform   224 bytes
//   @group(1) @binding(0)  storage  DrawParams     128 bytes
//   @group(2) @binding(0)  sampler                 linear, repeat
//   @group(2) @binding(1)  texture_2d<f32>         base color map (RGBA8)
//   @group(2) @binding(2)  texture_2d<f32>         normal map    (RGBA8)
//   @group(2) @binding(3)  storage  Material        32 bytes
//
// Color space: every color produced below is authored in DISPLAY space, that is
// the byte value you want in the final image divided by 255. finalize() turns
// that into whatever the bound target format needs, so the same code is correct
// on rgba8unorm (offscreen, exact bytes) and on bgra8unorm-srgb (a screen
// canvas).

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
    pad0: u32,
    pad1: u32,
};

struct Material {
    base_color: vec4<f32>,   // display space, a = opacity
    alpha_clip: f32,         // 0 means "inherit FrameUniform.alpha_clip"
    has_base_color_map: u32,
    has_normal_map: u32,
    flags: u32,              // bit0 two sided
};

// Channel codes: keep aligned with atreeviewer/render/channels.py.
const CH_SHADE: u32 = 0u;
const CH_VERTEX_NORMAL: u32 = 1u;
const CH_VERTEX_TANGENT: u32 = 2u;
const CH_VERTEX_COLOR: u32 = 3u;
const CH_UV0: u32 = 4u;
const CH_UV1: u32 = 5u;
const CH_UV2: u32 = 6u;
const CH_UV3: u32 = 7u;
const CH_BASE_COLOR: u32 = 8u;
const CH_DETAILED_NORMAL: u32 = 9u;

// Per UV set hues so four sets are distinguishable at a glance.
const UV_TINTS: array<vec3<f32>, 4> = array<vec3<f32>, 4>(
    vec3<f32>(1.00, 0.34, 0.34),
    vec3<f32>(0.34, 1.00, 0.34),
    vec3<f32>(0.36, 0.44, 1.00),
    vec3<f32>(1.00, 0.92, 0.30)
);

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
// Lighting and tangent space
// ---------------------------------------------------------------------------

fn lambert(normal_in: vec3<f32>, light_dir: vec3<f32>, light_color: vec3<f32>,
           ambient: vec3<f32>) -> vec3<f32> {
    let ndl = max(dot(normalize(normal_in), normalize(light_dir)), 0.0);
    return ambient + light_color * ndl;
}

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
/// the asset has one, otherwise a deterministic frame, so detailed_normal still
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

/// Mapping formula for the uvN channels, spelled out because the UI shows it:
///
///   scale   = 8 << N                         (uv0 -> 8, uv1 -> 16, uv2 -> 32,
///                                             uv3 -> 64, so the tiling period
///                                             differs per set and halves the
///                                             checker cell each set over)
///   cell_u  = floor(u*scale)
///   cell    = (cell_u + floor(v*scale)) mod 2
///   checker = cell == 0 ? 1.00 : 0.18        (hard edges reveal seams)
///   ramp    = fract(u*scale)                 (per cell brightness gradient)
///   shade   = checker * (0.55 + 0.40*ramp)   (non zero at ramp 0)
///   rgb     = UV_TINTS[N] * shade
///
/// The distinct hue separates the four sets and the checkerboard makes the
/// repeat period and any wrap seam visible. Two properties are deliberate
/// because tests/test_render_channels.py counts cells along one image row:
///
/// * the ramp depends on u only, so the dark/bright boundary along a row is
///   exactly the checker boundary and a row contains exactly ``scale`` cells;
///   ramping with v as well would add a second set of boundaries.
/// * the shade never reaches zero, so the bright and dark cells cannot collide
///   with a black clear value while counting.
fn uv_view(uv_in: vec2<f32>, index: u32) -> vec3<f32> {
    let scale = f32(8u << index);
    let su = uv_in.x * scale;
    let sv = uv_in.y * scale;
    let cu = i32(clamp(floor(su), -1048576.0, 1048576.0));
    let cv = i32(clamp(floor(sv), -1048576.0, 1048576.0));
    // i32 modulo keeps the sign of the dividend, so normalise into {0, 1}.
    let parity = ((cu + cv) % 2 + 2) % 2;
    let checker = select(1.0, 0.18, parity == 1);
    let ramp = fract(su);
    return UV_TINTS[index] * (checker * (0.55 + 0.40 * ramp));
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

/// Shared channel dispatch. mesh.wgsl and voxel.wgsl both call this so a voxel
/// cluster renders identically to a mesh cluster in every channel; only their
/// vertex stages differ.
///
/// bc_sample is the base color map texel and nm_sample the normal map texel.
/// The caller always samples (a 1x1 neutral placeholder texture is bound when a
/// material has no map) and the flags decide whether the value is used.
fn shade_fragment(v: Varyings, frame: FrameUniform, draw: DrawParams,
                  mat: Material, bc_sample: vec4<f32>, nm_sample: vec4<f32>,
                  view_dir: vec3<f32>) -> vec4<f32> {
    let vertex_alpha = select(1.0, v.color.a, draw.has_color > 0u);
    let map_alpha = select(1.0, bc_sample.a, mat.has_base_color_map > 0u);
    let material_alpha = mat.base_color.a;
    let alpha = vertex_alpha * map_alpha * material_alpha;

    let clip = select(frame.alpha_clip, mat.alpha_clip, mat.alpha_clip > 0.0);
    // Only the material channels are clipped: shade lights the maps, base_color
    // and detailed_normal sample them. The attribute channels (vertex_normal,
    // vertex_tangent, vertex_color, uv0..uv3) must ignore the threshold so an
    // alpha clipped asset still shows all of its surface.
    let clipped = frame.channel == CH_SHADE
        || frame.channel == CH_BASE_COLOR
        || frame.channel == CH_DETAILED_NORMAL;
    if (clipped && alpha < clip) {
        discard;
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
    if (two_sided > 0u && dot(normal, view_dir) < 0.0) {
        normal = -normal;
    }

    let light = normalize(frame.light_dir.xyz);
    let lit = lambert(normal, light, frame.light_color.rgb, frame.ambient.rgb);

    var out = vec4<f32>(1.0, 1.0, 1.0, alpha);

    if (frame.channel == CH_SHADE) {
        out = vec4<f32>(lit, alpha);
    } else if (frame.channel == CH_VERTEX_NORMAL) {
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
        let uv_index = frame.channel - CH_UV0;
        out = vec4<f32>(uv_view(uv_for_channel(frame.channel, v), uv_index), alpha);
    } else if (frame.channel == CH_BASE_COLOR) {
        let tint = select(mat.base_color, mat.base_color * bc_sample,
                          mat.has_base_color_map > 0u);
        out = vec4<f32>(tint.rgb, alpha);
    } else {
        // CH_DETAILED_NORMAL: perturb the vertex normal with the normal map and
        // light it. Without a map this collapses to plain lambert shading, so
        // the channel is never blank.
        var shaded = lit;
        if (mat.has_normal_map > 0u) {
            let tsn = decode_normal_map(nm_sample.xy);
            let frame3 = tangent_frame(normal, v.tangent);
            shaded = lambert(normalize(frame3 * tsn), light,
                             frame.light_color.rgb, frame.ambient.rgb);
        }
        out = vec4<f32>(shaded, alpha);
    }
    if (!clipped) {
        // The attribute channels are diagnostics: full opacity, so a partially
        // transparent material still paints every one of its pixels.
        out.a = 1.0;
    }
    return out;
}
