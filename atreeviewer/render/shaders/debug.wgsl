// Debug overlay: one line list and one glyph list over the finished frame.
//
// Prefixed by common.wgsl at load time (see renderer.read_shader), so the shared
// FrameUniform struct and finalize() are already declared. Nothing in this file
// shades geometry: the overlay reports where the model data is, it does not
// decide what is visible.
//
// Binding ABI (must match atreeviewer/render/debug_overlay.py):
//   @group(0) @binding(0)  uniform  FrameUniform   the same buffer every pass reads
//   @group(1) @binding(0)  uniform  OverlayInfo    viewport plus atlas metrics
//   @group(1) @binding(1)  texture  Atlas          r8unorm glyph coverage
//   @group(1) @binding(2)  sampler  AtlasSampler   nearest, clamp to edge
//
// Vertex ABI, sixteen float32 in four 16 byte slots:
//   @location(0) corner  xy pixel offset from the anchor, zw unit quad corner
//   @location(1) anchor  xyz position, w selects the space: 0 screen pixels,
//                        1 world position projected with the camera
//   @location(2) color   display space rgba
//   @location(3) uv      xy atlas uv minimum, zw atlas uv maximum
//
// One buffer carries both layers and the two pipelines read it with different
// topologies, so the overlay costs two draw calls and no per frame rebuild: the
// vertices are in world space, the camera lives in the uniform.

struct OverlayInfo {
    screen: vec2<f32>,  // viewport in pixels
    atlas: vec2<f32>,   // atlas extent in pixels
    cell: vec2<f32>,    // glyph cell in pixels
    pad: vec2<f32>,
};

struct DebugVertex {
    @location(0) corner: vec4<f32>,
    @location(1) anchor: vec4<f32>,
    @location(2) color: vec4<f32>,
    @location(3) uv: vec4<f32>,
};

struct LineOut {
    @builtin(position) pos: vec4<f32>,
    @location(0) color: vec4<f32>,
};

struct LabelOut {
    @builtin(position) pos: vec4<f32>,
    @location(0) uv: vec2<f32>,
    @location(1) color: vec4<f32>,
};

@group(0) @binding(0) var<uniform> Frame: FrameUniform;
@group(1) @binding(0) var<uniform> Overlay: OverlayInfo;
@group(1) @binding(1) var Atlas: texture_2d<f32>;
@group(1) @binding(2) var AtlasSampler: sampler;

/// World or screen anchor to a framebuffer pixel, y down like the readback array.
/// A world point behind the camera returns a sentinel far outside the viewport so
/// the primitive degenerates instead of wrapping around the screen.
fn anchor_pixel(anchor: vec4<f32>) -> vec2<f32> {
    if (anchor.w < 0.5) {
        return anchor.xy;
    }
    let clip = Frame.proj * Frame.view * vec4<f32>(anchor.xyz, 1.0);
    if (clip.w <= 1.0e-6) {
        return vec2<f32>(-1.0e7, -1.0e7);
    }
    let ndc = clip.xy / clip.w;
    return vec2<f32>(
        (ndc.x * 0.5 + 0.5) * Overlay.screen.x,
        (0.5 - ndc.y * 0.5) * Overlay.screen.y
    );
}

fn pixel_to_clip(pixel: vec2<f32>, depth: f32) -> vec4<f32> {
    let ndc = vec2<f32>(
        pixel.x / max(Overlay.screen.x, 1.0) * 2.0 - 1.0,
        1.0 - pixel.y / max(Overlay.screen.y, 1.0) * 2.0
    );
    // w stays 1: the overlay neither tests nor writes depth, so the only clip rule
    // that may reject it is the viewport bound, and a degenerate quad is cheaper
    // to reject than a state change in the middle of a pass.
    return vec4<f32>(ndc * 1.0, clamp(depth, 0.0, 1.0), 1.0);
}

@vertex
fn vs_lines(input: DebugVertex) -> LineOut {
    var out: LineOut;
    out.pos = pixel_to_clip(anchor_pixel(input.anchor), 0.5);
    out.color = input.color;
    return out;
}

@vertex
fn vs_labels(input: DebugVertex) -> LabelOut {
    // corner.xy is the pixel offset of the glyph cell from the label origin, and
    // corner.zw is the unit quad corner that interpolates the atlas uv.
    let origin = anchor_pixel(input.anchor);
    let pixel = origin + input.corner.xy;
    var out: LabelOut;
    out.pos = pixel_to_clip(pixel, 0.5);
    let uv_min = input.uv.xy;
    let uv_max = input.uv.zw;
    out.uv = mix(uv_min, uv_max, input.corner.zw);
    out.color = input.color;
    return out;
}

@fragment
fn fs_lines(input: LineOut) -> @location(0) vec4<f32> {
    // Lines are opaque where they are drawn; the blend state of the pipeline does
    // the compositing, so this stage only has to convert to the target space.
    return finalize(input.color, Frame.srgb_target);
}

@fragment
fn fs_labels(input: LabelOut) -> @location(0) vec4<f32> {
    let coverage = textureSample(Atlas, AtlasSampler, input.uv).r;
    if (coverage <= 0.004) {
        discard;
    }
    var color = input.color;
    color.a = color.a * coverage;
    return finalize(color, Frame.srgb_target);
}
