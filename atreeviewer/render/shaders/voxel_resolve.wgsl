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
// Both cell arrays are declared atomic by the raster module and plain here, and that mix
// is only legal because the two views never share a usage scope: the raster writes them in
// a compute pass and this module reads them in a render pass. A pixel written by an
// atomicStore and read by a plain load across a pass boundary is the defined case; the
// undefined one would be a plain store racing another plain store inside the dispatch.
//
// Binding ABI (must match atreeviewer/render/voxel_compute.py):
//   resolve layout, group 0:
//     @binding(0) uniform   Screen      viewport size and the sRGB lane below
//     @binding(1) storage   u32[]       inverted depth cells, read only
//     @binding(2) storage   u32[]       packed RGBA8 cells, read only, written atomic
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
    pad: vec2<f32>,
    // Mirrors the raster module: 1 when the attachment encodes sRGB itself, at the
    // byte offset render/voxel_compute.py writes the integer flag.
    srgb_target: u32,
};

struct Counters {
    voxels: u32,
    cells: u32,
    // The tail of the 16 byte block. Word two used to be padding for a counter that
    // repeated word one under a wrong name; it now counts the colours the publish pass
    // stored, which is what its coverage witness reads. Only ``voxels`` is consumed here,
    // and the layout is unchanged either way: see voxel_compute.wgsl.
    published: u32,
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

/// The display -> linear step of common.wgsl, copied rather than prefixed in.
///
/// This module is the half of the backend that binds no atomics and no shading, and
/// that separation is what keeps the indirect argument buffer out of a render
/// pipeline, which wgpu-native rejects. A transfer function is a cheap thing to
/// duplicate; the shading code and the atomic bindings are not. It is the same
/// piecewise curve as ``srgb_to_linear`` in common.wgsl and must keep moving with it:
/// an sRGB attachment re-encodes whatever this returns, so a drifted copy shifts every
/// voxel the compute backend paints.
fn cell_to_linear(c: vec3<f32>) -> vec3<f32> {
    let lo = c / vec3<f32>(12.92);
    let hi = pow(max((c + vec3<f32>(0.055)) / vec3<f32>(1.055), vec3<f32>(0.0)),
                 vec3<f32>(2.4));
    return select(hi, lo, c <= vec3<f32>(0.04045));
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
    // The cell is a display space colour, quantized once by the raster, so it only
    // becomes what the attachment expects here: an sRGB target re-encodes the fragment
    // value, hence the same linearization step finalize() applies on the hardware path,
    // and the bytes that land in the frame are the bytes of the cell. A linear target
    // takes the authored value untouched. Doing it at the output rather than at the
    // pack keeps the 8 bit cell step in the display domain, where it matches the
    // attachment's own step instead of crushing the dark end onto a linear grid.
    let cell = unpack_rgba(ColorCells[idx]);
    let painted = select(cell.rgb, cell_to_linear(cell.rgb), ScreenInfo.srgb_target == 1u);
    out.color = vec4<f32>(painted, cell.a);
    return out;
}
