// Background pass: one fullscreen triangle, a sky/ground gradient whose horizon
// tracks the camera instead of staying welded to the top and bottom of the
// window.
//
// Prefixed by common.wgsl at load time (see renderer._read_shader). Only the
// frame uniform is bound, because the srgb_target flag is needed to keep the
// requested byte values exact on an -srgb attachment. The pipeline layout for
// this pass therefore declares group 0 only.
//
// Gradient spec (contract 4.3):
//   sky    #bdc3c7 = (189, 195, 199) / 255 above the world horizon
//   ground #2c3e50 = ( 44,  62,  80) / 255 below it
// The ramp is a linear band anchored to the world: it runs along the screen
// direction of the world up axis and slides up or down as the camera pitches, so
// looking up fills the frame with sky and looking down fills it with ground. See
// fs_main for the derivation. The two quantities that place the band, the screen
// direction of world up and the height of the world horizon, come from column 1
// of the view matrix (world up in camera axes) and the projection.
//
// For a look at camera that keeps world up inside the screen's vertical plane the
// direction is exactly (0, 1), and for a level view the horizon sits at screen
// height zero, so the band collapses to the old ramp: t = (ndc_y + 1) / 2, which
// for a pixel centre at row r of H rows gives t = 1 - (2r + 1) / (2H), constant
// across the width. Written to a non srgb 8 bit attachment that rounds back to the
// literal bytes, which is why the level and empty viewport pixel assertions in
// tests/test_render_channels.py still hold byte for byte. A pitched view moves the
// horizon; a rolled view also tilts the band.

@group(0) @binding(0) var<uniform> Frame: FrameUniform;

const SKY_TOP: vec3<f32> = vec3<f32>(189.0 / 255.0, 195.0 / 255.0, 199.0 / 255.0);
const GROUND_BOTTOM: vec3<f32> = vec3<f32>(44.0 / 255.0, 62.0 / 255.0, 80.0 / 255.0);

struct BgVaryings {
    @builtin(position) position: vec4<f32>,
    @location(0) ndc: vec2<f32>,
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
    //
    // The clip position carries w = 1, so the rasterizer interpolates ndc linearly
    // across the viewport and the fragment gets the pixel centre's device
    // coordinates directly; the gradient is placed per fragment from them.
    let ndc = corners[vertex_index];
    out.position = vec4<f32>(ndc, 0.0, 1.0);
    out.ndc = ndc;
    return out;
}

@fragment
fn fs_main(in: BgVaryings) -> @location(0) vec4<f32> {
    // Column 1 of the view matrix maps the world up axis (0, 1, 0) into camera
    // space: (x, y) is where sky points on the screen, z is how far world up has
    // tilted toward or away from the view axis (the pitch that lifts the horizon).
    let up_cam = Frame.view[1];

    // Screen direction of world up. Normalising only the on screen pair keeps the
    // band a straight line across the viewport, so a level or look at view (zero
    // roll) reads as a purely vertical gradient, and a roll tilts it.
    var dir = vec2<f32>(up_cam.x, up_cam.y);
    let dir_len = length(dir);
    if (dir_len < 1.0e-6) {
        dir = vec2<f32>(0.0, 1.0);
    } else {
        dir = dir / dir_len;
    }

    // Height of the world horizon in device y. The ray through device (0, h) is
    // horizontal when dot(ray, up_cam) = 0, i.e. h = up_cam.z * ky / up_cam.y with
    // ky = proj[1][1] the vertical clip scale (1 / tan(half fov)). A level view has
    // up_cam.z = 0, so h = 0 and the band keeps its centre at screen height zero.
    let ky = Frame.proj[1][1];
    var horizon = 0.0;
    if (ky > 1.0e-6 && abs(up_cam.y) > 1.0e-6) {
        horizon = up_cam.z * ky / up_cam.y;
    }

    // One screen unit of band runs the full sky to ground ramp, matching the level
    // ramp t = (ndc_y + 1) / 2 exactly; shifting by the horizon slides it with pitch.
    let t = clamp(0.5 + 0.5 * (dot(dir, in.ndc) - horizon), 0.0, 1.0);
    let rgb = mix(GROUND_BOTTOM, SKY_TOP, t);
    return finalize(vec4<f32>(rgb, 1.0), Frame.srgb_target);
}
