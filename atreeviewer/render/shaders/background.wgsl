// Background pass: one fullscreen triangle, a sky/ground gradient whose value at a
// pixel is the elevation of that pixel's world space view ray above the world horizon.
//
// Prefixed by common.wgsl at load time (see renderer._read_shader). Only the
// frame uniform is bound, because the srgb_target flag is needed to keep the
// requested byte values exact on an -srgb attachment. The pipeline layout for
// this pass therefore declares group 0 only.
//
// Gradient spec (contract 4.3):
//   sky    #bdc3c7 = (189, 195, 199) / 255 toward the zenith
//   ground #2c3e50 = ( 44,  62,  80) / 255 toward the nadir
// This is the ramp ImprovedAOBaker's preview draws: t = 0.5 + 0.5 * dot(normalize(ray), up),
// an angle rather than a screen position, so orbiting swings the gradient around the
// horizon, looking down pushes the frame toward the ground colour, looking up toward the
// sky colour, roll swings it sideways, and the field of view sets how far apart the rows
// are. atreeviewer/render/background.py is the CPU twin of every number here.
//
// What that costs against the device-space band this replaces: no finite frustum puts a
// frame edge at the zenith, so the two endpoint colours are the constants of the mix
// rather than bytes a level view shows. At the identity pose of a renderer that was never
// given a camera, a 90 by 90 degree frustum, the centre column reads (168, 175, 182) at the
// top row, the arithmetic midpoint (116, 128, 139) where the ray is horizontal, and
// (65, 82, 97) at the bottom. The ramp also runs across the width now, dipping toward the
// corners, because a corner ray is longer in the horizontal plane and so lower in the sky
// than the centre ray at the same row.
//
// Multisampling. This pass draws over the whole viewport, so coverage never changes and
// the only inputs a per sample evaluation moves are in.position.xy and the interpolated
// in.ndc. Both come back to the pixel centre: the noise floors there on purpose, and the
// ramp arrives there to first order, because the four standard sample offsets average to
// the centre and the varying is affine in the device location -- what survives is the
// curvature of the elevation map across one pixel, quantified at the dither line. Nothing
// here reads a sample index, which is what lets a driver run this stage once per pixel at
// all (WebGPU 23.2.10), and the two outcomes then agree.
//
// The flooring costs nothing where there is no multisampling, because at one sample per
// pixel the location already is the centre and an integer plus a half is exact in float32:
// measured on a 1280x800 viewport, the flooring leaves zero of 24000 pixels different from
// hashing the raw location on a linear attachment and two, one LSB each, on an sRGB one --
// tie rounding in the hash rather than a different dither, and inside the one LSB the
// contract's own worst row already measures.

@group(0) @binding(0) var<uniform> Frame: FrameUniform;

const SKY_TOP: vec3<f32> = vec3<f32>(189.0 / 255.0, 195.0 / 255.0, 199.0 / 255.0);
const GROUND_BOTTOM: vec3<f32> = vec3<f32>(44.0 / 255.0, 62.0 / 255.0, 80.0 / 255.0);

// Dither (contract 10.40). An 8 bit target holds about fifty of these ramp's levels per
// column, so the analytic ramp posterises into bands one byte tall and twenty rows wide.
// Interleaved gradient noise, one step peak to peak, moves each pixel half a step off the
// analytic value, which is what the store needs in order to alternate between the two
// bytes a band boundary used to pick for a whole run of rows. The coefficients are the
// same three numbers atreeviewer/render/background.py carries; that module is the CPU
// twin of this function, byte for byte, and a gate compares them.
//
// The noise is a per PIXEL function. A pixel is the unit the contract quantizes to, so an
// offset that varied inside a pixel would not be dither of that size, and on a
// multisampled attachment it would not survive the resolve either -- see ign_noise.
const IGN_A: f32 = 0.06711056;
const IGN_B: f32 = 0.00583715;
const IGN_SCALE: f32 = 52.9829189;
const DITHER_STEP: f32 = 1.0;

fn ign_noise(pixel: vec2<f32>) -> f32 {
    // Position only: no frame counter and no seed, so two renders of one camera are
    // byte identical and a frame comparison still means something.
    //
    // The caller hands in @builtin(position), whose x and y are the location this
    // invocation ran at: the pixel centre with one sample per pixel, but one of the four
    // sample offsets when a pass draws into a multisampled attachment and the driver
    // shades per sample (WebGPU 23.2.10 lets it collapse that case to one invocation per
    // pixel instead, which is why the loss is a hazard rather than a certainty).
    // IGN decorrelates well inside a pixel, so hashing the raw location gives a
    // pixel's samples four unrelated offsets and the resolve averages them back toward
    // zero: the dither disappears and 10.40's banding returns on four pixels in five,
    // measured. Flooring to the pixel origin and stepping back to the centre makes the
    // four samples one value again, so the average is exactly that value, and it is the
    // (column + 0.5, row + 0.5) atreeviewer/render/background.py:dither_offsets hashes --
    // bit for bit, because an integer plus a half is exact in float32.
    let centre = floor(pixel) + vec2<f32>(0.5, 0.5);
    let s = fract(dot(centre, vec2<f32>(IGN_A, IGN_B)));
    return fract(IGN_SCALE * s);
}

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
    // Column 1 of the view matrix is the world up axis (0, 1, 0) in camera space. The
    // view rotation is orthonormal, so an angle to world up can be measured in camera
    // space directly and no inverse is needed (this naga build refuses inverse() anyway).
    let up_cam = Frame.view[1].xyz;

    // The camera space ray through device (x, y). clip_x = proj[0][0] * cam_x with
    // clip_w = 1 puts cam_x at x / proj[0][0], and clip_w = -cam_z means the ray runs to
    // depth -1, so the direction is (x / px, y / py, -1). Multiplying through by the
    // positive px * py gives the same normalised ray without a division.
    let px = Frame.proj[0][0];
    let py = Frame.proj[1][1];
    let ray = vec3<f32>(in.ndc.x * py, in.ndc.y * px, -px * py);

    // cos of the angle between the ray and world up, which is the ray's sine of
    // elevation: 1 at the zenith, 0 on the horizon, -1 at the nadir. The max keeps a
    // degenerate projection off undefined behaviour instead of painting NaN.
    let elev = dot(ray, up_cam) / max(length(ray), 1.0e-6);
    let t = clamp(0.5 + 0.5 * elev, 0.0, 1.0);
    let rgb = mix(GROUND_BOTTOM, SKY_TOP, t);
    // Added in display referred space, before finalize's linear conversion, so one step
    // here is one step of the byte the user sees on either kind of attachment.
    //
    // The ramp above is evaluated where the invocation ran, which on a multisampled
    // attachment is a sample offset rather than the pixel centre, and the noise is not:
    // ign_noise floors its argument back to the centre. That asymmetry is the cheapest
    // correct one. The clip position carries w = 1, so in.ndc is affine in the device
    // location and the four standard sample offsets average back to that centre, which
    // leaves only the curvature of the elevation map inside a pixel. Measured on a
    // 1280x800 viewport whose stage is forced to shade per sample, against the same pass
    // at one sample: 15 pixels of 24000 move on a linear attachment and 48 on an sRGB one,
    // every one of them a single LSB, never the two the contract accepts. Flooring the ray
    // too would need the viewport size, which FrameUniform does not carry, and would buy
    // nothing a resolve average does not give.
    let dither = (ign_noise(in.position.xy) - 0.5) / 255.0 * DITHER_STEP;
    return finalize(vec4<f32>(rgb + vec3<f32>(dither), 1.0), Frame.srgb_target);
}
