// Compute voxel backend: a software rasterizer that writes one screen cell per
// pixel, as required by contract 9.2.
//
// Prefixed by common.wgsl at load time (see renderer.read_shader), so
// FrameUniform, DrawParams, Material, Varyings, shade_fragment and finalize are
// already declared. Nothing in this file is a second shading implementation: the
// channel dispatch is literally the function the mesh and hardware passes call, which
// is why "both backends show the same channels" holds by construction rather than
// by test.
//
// Binding ABI (must match atreeviewer/render/voxel_compute.py):
//   @group(0) @binding(0)  uniform   FrameUniform
//   @group(1) @binding(0)  storage   DrawParams     the cluster range being drawn
//   @group(2) @binding(0)  sampler   MapSampler     material maps, same group as
//   @group(2) @binding(1)  texture   BaseColorMap   the fragment stages use, which
//   @group(2) @binding(2)  texture   NormalMap      is why materials_gpu declares
//   @group(2) @binding(3)  storage   Material       FRAGMENT | COMPUTE
//   @group(3) @binding(0)  storage   Voxel[]        96 bytes per voxel
//   @group(4) @binding(0)  storage   atomic u32[]   inverted depth, one per pixel
//   @group(4) @binding(1)  storage   u32[]          packed RGBA8, one per pixel
//   @group(4) @binding(2)  storage   Counters       voxels/cells/draws written
//   @group(5) @binding(0)  uniform   Screen         viewport size
//
// The read only resolve side of the same buffers lives in voxel_resolve.wgsl, and
// the indirect draw arguments are written there by its finalize entry point.
//
// Algorithm, one thread per voxel of one material range:
//   1 Project the eight box corners with proj*view*transform, keep their screen
//     bounding box and the nearest clip depth, and bail when the box is behind the
//     camera or off screen. This is the cheap reject that keeps an off screen
//     cluster at a handful of instructions per voxel.
//   2 Walk the pixels of that rectangle and shoot the exact camera ray through
//     each one. The ray is built analytically from the view rotation transpose and
//     the two projection diagonals, because this wgpu build has no inverse()
//     builtin, and the box is tested in world space against the model matrix
//     columns so no world to cluster space transform is needed either.
//   3 Shade the hit with shade_fragment() from the voxel's own attributes. Every
//     per voxel attribute is constant across the cluster, which is what the CPU
//     box expansion produces by repeating each attribute over eight corners, so a
//     covered pixel comes out bit identical to the hardware backend. Only the
//     silhouette can differ, and only where the two coverage rules disagree.
//   4 Publish with atomicMax on an inverted depth key, so the nearest voxel wins
//     without a lock and a cell buffer cleared to zero means "nothing here". That
//     is what lets the whole cell buffer be reset with encoder.clear_buffer
//     instead of an upload, and why it only has to be reallocated on resize.

struct Voxel {
    center: vec4<f32>,   // xyz cluster space centre, w box edge length
    normal: vec4<f32>,   // xyz decoded per voxel normal, w unused
    tangent: vec4<f32>,  // xyzw, zero when the asset carries no tangent
    color: vec4<f32>,    // rgba exactly as stored by the decoder
    uv01: vec4<f32>,     // uv0.xy, uv1.xy
    uv23: vec4<f32>,     // uv2.xy, uv3.xy
};

struct Counters {
    voxels: atomic<u32>,   // voxels that painted at least one cell
    cells: atomic<u32>,    // cells whose depth competition this dispatch won
    draws: atomic<u32>,    // raster dispatches that produced coverage
    pad: u32,
};

struct Screen {
    size: vec2<f32>,      // viewport in pixels
    inv_size: vec2<f32>,  // 1/size, precomputed on the cpu
    pad: vec2<f32>,
};

// Eight vertices per expanded box, mirrored by render/voxel.py VERTS_PER_VOXEL.
const VOXELS_PER_BOX: u32 = 8u;

@group(0) @binding(0) var<uniform> Frame: FrameUniform;
@group(1) @binding(0) var<storage, read> Draw: DrawParams;
@group(2) @binding(0) var MapSampler: sampler;
@group(2) @binding(1) var BaseColorMap: texture_2d<f32>;
@group(2) @binding(2) var NormalMap: texture_2d<f32>;
@group(2) @binding(3) var<storage, read> Mat: Material;
@group(3) @binding(0) var<storage, read> Voxels: array<Voxel>;
@group(4) @binding(0) var<storage, read_write> Cells: array<atomic<u32>>;
@group(4) @binding(1) var<storage, read_write> Colors: array<u32>;
@group(4) @binding(2) var<storage, read_write> Stats: Counters;
@group(5) @binding(0) var<uniform> ScreenInfo: Screen;

const CORNERS: array<vec3<f32>, 8> = array<vec3<f32>, 8>(
    vec3<f32>(-0.5, -0.5, -0.5), vec3<f32>(0.5, -0.5, -0.5),
    vec3<f32>(0.5, 0.5, -0.5), vec3<f32>(-0.5, 0.5, -0.5),
    vec3<f32>(-0.5, -0.5, 0.5), vec3<f32>(0.5, -0.5, 0.5),
    vec3<f32>(0.5, 0.5, 0.5), vec3<f32>(-0.5, 0.5, 0.5)
);

/// Pack a display space colour into the RGBA8 cell layout: r in the low byte.
fn rgba_pack(c: vec4<f32>) -> u32 {
    let r = u32(clamp(c.r, 0.0, 1.0) * 255.0 + 0.5);
    let g = u32(clamp(c.g, 0.0, 1.0) * 255.0 + 0.5);
    let b = u32(clamp(c.b, 0.0, 1.0) * 255.0 + 0.5);
    let a = u32(clamp(c.a, 0.0, 1.0) * 255.0 + 0.5);
    return r | (g << 8u) | (b << 16u) | (a << 24u);
}

/// One axis of the slab test: entry and exit distance along ``d`` for the span
/// ``[lo, hi]``. ``miss`` is set when the ray is parallel to the slab and outside
/// it, ``empty`` when the intervals stop overlapping.
fn slab_axis(o: f32, d: f32, lo: f32, hi: f32, t0: ptr<function, f32>,
             t1: ptr<function, f32>) -> bool {
    if (abs(d) < 1.0e-9) {
        if (o < lo || o > hi) {
            return true;
        }
        return false;
    }
    var a = (lo - o) / d;
    var b = (hi - o) / d;
    if (a > b) {
        let s = a;
        a = b;
        b = s;
    }
    *t0 = max(*t0, a);
    *t1 = min(*t1, b);
    return *t0 > *t1;
}

/// Ray against a box spanned by three (possibly scaled) axes. Returns true when
/// the ray misses, having widened [t0, t1] in place. ``origin_along`` is the ray
/// origin projected on the axis and measured from the box centre, ``dir_along``
/// the direction projected on it, so the slab itself is always [-ext, ext].
fn slab_hit(origin: vec3<f32>, dir: vec3<f32>, ax0: vec3<f32>, ax1: vec3<f32>,
            ax2: vec3<f32>, ext: vec3<f32>) -> f32 {
    var t0 = 0.0;
    var t1 = 1.0e30;
    if (slab_axis(dot(origin, ax0), dot(dir, ax0), -ext.x, ext.x, &t0, &t1)) {
        return -1.0;
    }
    if (slab_axis(dot(origin, ax1), dot(dir, ax1), -ext.y, ext.y, &t0, &t1)) {
        return -1.0;
    }
    if (slab_axis(dot(origin, ax2), dot(dir, ax2), -ext.z, ext.z, &t0, &t1)) {
        return -1.0;
    }
    if (t1 < 0.0) {
        return -1.0;
    }
    return t0;
}

@compute @workgroup_size(64)
fn cs_raster(@builtin(global_invocation_id) gid: vec3<u32>) {
    let index = gid.x;
    // The vertex buffer of a voxel cluster is the CPU expanded boxes, eight
    // vertices per voxel, and that count is what DrawParams carries.
    let voxels = Draw.vertex_count / VOXELS_PER_BOX;
    if (index >= voxels) {
        return;
    }
    let v = Voxels[index];
    let side = max(v.center.w, 1.0e-6);
    let half = side * 0.5;
    let model = Draw.transform;
    let vp = Frame.proj * Frame.view * model;
    let view_proj = Frame.proj * Frame.view;
    let center = v.center.xyz;
    let box_center = (model * vec4<f32>(center, 1.0)).xyz;
    // The box is axis aligned in cluster space, so in world space it is spanned by
    // the model matrix columns. Normalising those and scaling the extents by their
    // lengths keeps the slab test exact for a rotation with any per axis scale, and
    // it needs no matrix inverse: this wgpu build ships no inverse builtin at all,
    // so every ray here is built analytically from the camera instead.
    let ax0 = model[0].xyz;
    let ax1 = model[1].xyz;
    let ax2 = model[2].xyz;
    let len0 = max(length(ax0), 1.0e-6);
    let len1 = max(length(ax1), 1.0e-6);
    let len2 = max(length(ax2), 1.0e-6);
    let axis0 = ax0 / len0;
    let axis1 = ax1 / len1;
    let axis2 = ax2 / len2;
    let ext = vec3<f32>(half * len0, half * len1, half * len2);

    var min_x = 1.0e30;
    var min_y = 1.0e30;
    var max_x = -1.0e30;
    var max_y = -1.0e30;
    var near_depth = 1.0e30;
    var behind = 0u;
    for (var c = 0u; c < 8u; c = c + 1u) {
        let local = center + CORNERS[c] * side;
        let clip = vp * vec4<f32>(local, 1.0);
        if (clip.w <= 1.0e-6) {
            behind = behind + 1u;
            continue;
        }
        let px = (0.5 * clip.x / clip.w + 0.5) * ScreenInfo.size.x;
        let py = (0.5 - 0.5 * clip.y / clip.w) * ScreenInfo.size.y;
        min_x = min(min_x, px);
        min_y = min(min_y, py);
        max_x = max(max_x, px);
        max_y = max(max_y, py);
        near_depth = min(near_depth, clip.z / clip.w);
    }
    // A box that straddles the near plane is not worth the clipping a proper
    // polygon rasterizer would need; the hardware path draws those today, so this
    // backend reports them through the coverage difference instead of guessing.
    if (behind > 0u || near_depth > 1.0) {
        return;
    }
    let w = u32(max(ScreenInfo.size.x, 1.0));
    let h = u32(max(ScreenInfo.size.y, 1.0));
    let x0 = max(i32(floor(min_x)), 0);
    let y0 = max(i32(floor(min_y)), 0);
    let x1 = min(i32(ceil(max_x)), i32(w) - 1);
    let y1 = min(i32(ceil(max_y)), i32(h) - 1);
    if (x1 < x0 || y1 < y0) {
        return;
    }

    // Camera to world: the view matrix maps world -> camera, so its rotation block
    // transposed maps a view space direction back to world. ndc.x = proj.00 *
    // view.x / -view.z in the column vector convention, hence the two reciprocals.
    let rt = transpose(mat3x3<f32>(
        Frame.view[0].xyz, Frame.view[1].xyz, Frame.view[2].xyz));
    let tan_x = 1.0 / max(abs(Frame.proj[0].x), 1.0e-6);
    let tan_y = 1.0 / max(abs(Frame.proj[1].y), 1.0e-6);
    let eye = Frame.eye.xyz;
    let from_center = eye - box_center;
    let level = f32(Frame.mip);
    var covered = 0u;
    for (var py = y0; py <= y1; py = py + 1) {
        for (var px = x0; px <= x1; px = px + 1) {
            let ndc = vec2<f32>(
                (f32(px) + 0.5) * ScreenInfo.inv_size.x * 2.0 - 1.0,
                1.0 - (f32(py) + 0.5) * ScreenInfo.inv_size.y * 2.0
            );
            // One ray per pixel centre, unnormalised on purpose: t is then measured
            // in units of the view space depth, which keeps the entry test free of a
            // normalize() and of a division by a direction component that can be 0.
            let dir = rt * vec3<f32>(ndc.x * tan_x, ndc.y * tan_y, -1.0);
            let t = slab_hit(from_center, dir, axis0, axis1, axis2, ext);
            if (t < 0.0) {
                continue;
            }
            // The depth comes from the same view projection the vertex stages use, so
            // what lands in the cell is directly comparable with the hardware path in
            // the shared depth buffer.
            let hit = eye + dir * t;
            let clip = view_proj * vec4<f32>(hit, 1.0);
            if (clip.w <= 1.0e-6) {
                continue;
            }
            let depth = clip.z / clip.w;
            if (depth < 0.0 || depth > 1.0) {
                continue;
            }
            let key = 0xFFFFFFFFu - bitcast<u32>(depth);
            let idx = u32(py) * w + u32(px);
            let current = atomicLoad(&Cells[idx]);
            if (current != 0u && current >= key) {
                continue;
            }
            var vary: Varyings;
            vary.clip = clip;
            // hit is already world space, which is what Varyings.world carries.
            vary.world = hit;
            vary.normal = (model * vec4<f32>(v.normal.xyz, 0.0)).xyz;
            let tangent_world = (model * vec4<f32>(v.tangent.xyz, 0.0)).xyz;
            vary.tangent = vec4<f32>(tangent_world, v.tangent.w);
            vary.color = v.color;
            vary.uv0 = v.uv01.xy;
            vary.uv1 = v.uv01.zw;
            vary.uv2 = v.uv23.xy;
            vary.uv3 = v.uv23.zw;
            let bc = textureSampleLevel(BaseColorMap, MapSampler, vary.uv0, level);
            let nm = textureSampleLevel(NormalMap, MapSampler, vary.uv0, level);
            let view_dir = normalize(hit - eye);
            let shaded = shade_fragment(vary, Frame, Draw, Mat, bc, nm, view_dir);
            if (shaded.clipped) {
                continue;
            }
            let painted = finalize(shaded.color, Frame.srgb_target);
            let old = atomicMax(&Cells[idx], key);
            if (old < key) {
                Colors[idx] = rgba_pack(painted);
                covered = covered + 1u;
            }
        }
    }
    if (covered > 0u) {
        atomicAdd(&Stats.voxels, 1u);
        atomicAdd(&Stats.cells, covered);
        atomicAdd(&Stats.draws, 1u);
    }
}
