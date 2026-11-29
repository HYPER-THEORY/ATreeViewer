// Background pass: one fullscreen triangle, vertical gradient.
//
// Prefixed by common.wgsl at load time (see renderer._read_shader). Only the
// frame uniform is bound, because the srgb_target flag is needed to keep the
// requested byte values exact on an -srgb attachment. The pipeline layout for
// this pass therefore declares group 0 only.
//
// Gradient spec (contract 4.3):
//   top of the image    #bdc3c7 = (189, 195, 199) / 255
//   bottom of the image #2c3e50 = ( 44,  62,  80) / 255
// Interpolation is linear in normalized device y, t = (ndc_y + 1) / 2, which for
// a pixel centre at row r of H rows gives t = 1 - (2r + 1) / (2H). Written to a
// non srgb 8 bit attachment this rounds back to the literal bytes, which is what
// the pixel assertions in tests/test_render_channels.py rely on.

@group(0) @binding(0) var<uniform> Frame: FrameUniform;

const SKY_TOP: vec3<f32> = vec3<f32>(189.0 / 255.0, 195.0 / 255.0, 199.0 / 255.0);
const GROUND_BOTTOM: vec3<f32> = vec3<f32>(44.0 / 255.0, 62.0 / 255.0, 80.0 / 255.0);

struct BgVaryings {
    @builtin(position) position: vec4<f32>,
    @location(0) t: f32,
};

@vertex
fn vs_main(@builtin(vertex_index) vertex_index: u32) -> BgVaryings {
    // Overcovers the whole viewport with a single triangle, so no vertex buffer
    // is needed and there is no diagonal seam from a quad split.
    var corners = array<vec2<f32>, 3>(
        vec2<f32>(-1.0, -1.0),
        vec2<f32>(3.0, -1.0),
        vec2<f32>(-1.0, 3.0)
    );
    var out: BgVaryings;
    // draw(3) supplies indices 0, 1, 2, so the mask has to be the identity. An
    // expression such as vertex_index & 2u would collapse two corners onto the
    // same vertex and produce a zero area triangle that covers nothing.
    let ndc = corners[vertex_index];
    out.position = vec4<f32>(ndc, 0.0, 1.0);
    out.t = 0.5 * (ndc.y + 1.0);
    return out;
}

@fragment
fn fs_main(in: BgVaryings) -> @location(0) vec4<f32> {
    let t = clamp(in.t, 0.0, 1.0);
    let rgb = mix(GROUND_BOTTOM, SKY_TOP, t);
    return finalize(vec4<f32>(rgb, 1.0), Frame.srgb_target);
}
