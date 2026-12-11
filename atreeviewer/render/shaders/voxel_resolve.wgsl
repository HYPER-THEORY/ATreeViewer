// Read only half of the compute voxel backend: turn the cell buffer back into
// colour plus real depth, and publish the indirect draw arguments.
//
// This is a separate module from voxel_compute.wgsl on purpose. The compute side
// needs the shared shading code and therefore the common.wgsl prefix and atomic
// bindings; this side needs neither. Keeping them apart also means the render
// pipeline never has the indirect argument buffer bound as storage, which
// wgpu-native rejects: a buffer used for draw_indirect may not appear in a bind
// group of the same usage scope.
//
// Binding ABI (must match atreeviewer/render/voxel_compute.py):
//   resolve layout, group 0:
//     @binding(0) uniform   Screen      viewport size
//     @binding(1) storage   u32[]       inverted depth cells, read only
//     @binding(2) storage   u32[]       packed RGBA8 cells, read only
//   finalize layout, group 0:
//     @binding(3) storage   Counters    read only
//     @binding(4) storage   u32[]       indirect arguments, read write
//
// Indirect argument layout, the four u32 one draw_indirect reads, and the only four
// the argument buffer holds (voxel_compute.py ARG_BYTES):
//   [0] vertex_count   always 3, one fullscreen triangle
//   [1] instance_count 0 when nothing was rasterized, else 1
//   [2] first_vertex   0
//   [3] base_instance  0
// Turning instance_count into a GPU value is what makes the draw conditional
// without a readback stall: an empty voxel pass costs one zero instance draw.

struct Screen {
    size: vec2<f32>,
    inv_size: vec2<f32>,
    // Mirrors the raster module: 1 when the attachment encodes sRGB itself.
    srgb_target: f32,
    pad: f32,
};

struct Counters {
    voxels: u32,
    cells: u32,
    // The tail of the 16 byte block. There used to be a counter here that the raster
    // incremented in the same branch as ``voxels``; see voxel_compute.wgsl.
    pad: u32,
    pad2: u32,
};

@group(0) @binding(0) var<uniform> ScreenInfo: Screen;
@group(0) @binding(1) var<storage, read> DepthCells: array<u32>;
@group(0) @binding(2) var<storage, read> ColorCells: array<u32>;
@group(0) @binding(3) var<storage, read> Stats: Counters;
@group(0) @binding(4) var<storage, read_write> Args: array<u32>;

struct ResolveIn {
    @builtin(position) pos: vec4<f32>,
};

struct ResolveOut {
    @builtin(frag_depth) depth: f32,
    @location(0) color: vec4<f32>,
};

fn unpack_rgba(packed: u32) -> vec4<f32> {
    return vec4<f32>(
        f32(packed & 255u) / 255.0,
        f32((packed >> 8u) & 255u) / 255.0,
        f32((packed >> 16u) & 255u) / 255.0,
        f32((packed >> 24u) & 255u) / 255.0
    );
}

/// The sRGB decode, written out here instead of prefixed in from common.wgsl: this
/// module is the half of the backend that binds no atomics and no shading, and that
/// separation is what keeps the indirect argument buffer out of a render pipeline,
/// which wgpu-native rejects. A transfer function is a cheap thing to duplicate; the
/// shading code and the atomic bindings are not.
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

/// One workgroup, one thread: publishes the draw arguments for the resolve from
/// what the raster dispatch actually painted.
@compute @workgroup_size(1)
fn cs_finalize() {
    let painted = Stats.voxels > 0u;
    Args[0] = 3u;
    Args[1] = select(0u, 1u, painted);
    Args[2] = 0u;
    Args[3] = 0u;
}

@vertex
fn vs_resolve(@builtin(vertex_index) vi: u32) -> @builtin(position) vec4<f32> {
    // One triangle covering the viewport: (-1,-1), (3,-1), (-1,3). Same trick as
    // background.wgsl, so there is no vertex buffer to bind for this pass.
    var corners = array<vec2<f32>, 3>(
        vec2<f32>(-1.0, -1.0), vec2<f32>(3.0, -1.0), vec2<f32>(-1.0, 3.0)
    );
    return vec4<f32>(corners[vi], 0.0, 1.0);
}

@fragment
fn fs_resolve(input: ResolveIn) -> ResolveOut {
    let w = u32(max(ScreenInfo.size.x, 1.0));
    let x = u32(input.pos.x);
    let y = u32(input.pos.y);
    if (x >= w || y >= u32(max(ScreenInfo.size.y, 1.0))) {
        discard;
    }
    let idx = y * w + x;
    let packed = DepthCells[idx];
    if (packed == 0u) {
        // No voxel covers this pixel: leave the background gradient untouched.
        discard;
    }
    var out: ResolveOut;
    // The cell key is the bit inverted IEEE754 depth, so inverting it again
    // restores the exact [0, 1] value the rasterizer computed. Writing it here
    // keeps the depth buffer meaningful for whatever is drawn after this pass.
    out.depth = bitcast<f32>(0xFFFFFFFFu - packed);
    // The cell holds the bytes the viewer is meant to show, quantized once by the
    // raster. An sRGB target encodes whatever it is handed, so it is handed the decoded
    // value and the bytes that land in the frame are the bytes of the cell. Writing the
    // cell value in directly would encode it a second time, and the quantizing that
    // first pass did was in linear space, where eight bits show.
    let shown = unpack_rgba(ColorCells[idx]);
    var color = shown;
    if (ScreenInfo.srgb_target >= 0.5) {
        color = vec4<f32>(srgb_to_linear(shown.rgb), shown.a);
    }
    out.color = color;
    return out;
}
