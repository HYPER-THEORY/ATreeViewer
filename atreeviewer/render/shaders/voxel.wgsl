// Voxel pass: the box expanded cluster produced by render/voxel.py.
//
// Prefixed by common.wgsl at load time (see renderer._read_shader).
//
// Why this is a separate module instead of a second entry point in mesh.wgsl:
// the plan is to replace the CPU box expansion in render/voxel.py with a
// Nanite-style software voxel rasterizer. That replacement changes ONLY how a
// cluster's coverage and its per-texel normal/color/UV are produced. Keeping a
// dedicated module and a dedicated pipeline is the seam: the rasterizer will
// write an RGBA picking/attribute texture and this fragment stage becomes a
// resolve, while Draw.lod_error and Draw.space already live in the same
// DrawParams the rasterizer pass would consume. Nothing outside render/voxel.py
// and this file needs to change.
//
// Today the vertex buffer is CPU expanded, so the layout is identical to the
// mesh pass, including the eight 16 byte vec4 slots described in mesh.wgsl,
// and the shading is delegated to shade_fragment() in common.wgsl. That
// guarantees one voxel cluster and one mesh cluster look the same in every
// channel, which is the property the contract asks to be verifiable.

@group(0) @binding(0) var<uniform> Frame: FrameUniform;
@group(1) @binding(0) var<storage, read> Draw: DrawParams;
@group(2) @binding(0) var MapSampler: sampler;
@group(2) @binding(1) var BaseColorMap: texture_2d<f32>;
@group(2) @binding(2) var NormalMap: texture_2d<f32>;
@group(2) @binding(3) var<storage, read> Mat: Material;

struct VoxelVertex {
    @location(0) position: vec4<f32>,
    @location(1) normal: vec4<f32>,
    @location(2) tangent: vec4<f32>,
    @location(3) color: vec4<f32>,
    @location(4) uv0: vec4<f32>,
    @location(5) uv1: vec4<f32>,
    @location(6) uv2: vec4<f32>,
    @location(7) uv3: vec4<f32>,
};

/// Box edge length in cluster-local units, already multiplied into the CPU
/// expanded positions by voxel.py. Kept as a named accessor because this is the
/// value an automatic LOD selector compares against a screen space error: when
/// voxel screen size stops matching the camera budget, the selection happens in
/// render/renderer.py where DrawParams are packed, not here.
fn voxel_edge() -> f32 {
    return Draw.lod_error;
}

@vertex
fn vs_main(in: VoxelVertex) -> Varyings {
    var out: Varyings;
    // A cluster whose lod_error is 0 was expanded into zero area boxes and will
    // not be visible. That is a data error, reported by core decoding, and is
    // deliberately not patched here: silently inflating voxels would hide it.
    let world = Draw.transform * vec4<f32>(in.position.xyz, 1.0);
    out.world = world.xyz;
    out.normal = (Draw.transform * vec4<f32>(in.normal.xyz, 0.0)).xyz;
    // Voxel attributes carry no tangent in the shipped assets; a zero vector is
    // passed through untouched because normalize() of zero is undefined.
    let tangent_world = (Draw.transform * vec4<f32>(in.tangent.xyz, 0.0)).xyz;
    var tangent_xyz = vec3<f32>(0.0, 0.0, 0.0);
    if (dot(tangent_world, tangent_world) > 1.0e-12) {
        tangent_xyz = normalize(tangent_world);
    }
    out.tangent = vec4<f32>(tangent_xyz, in.tangent.w);
    out.color = in.color;
    out.uv0 = in.uv0.xy;
    // render/geometry.py packs the voxel's own centre, in cluster space, into the
    // uv1 and uv2 lanes of every corner of its box. Those eight corners share it, so
    // what the rasterizer interpolates is a constant rather than a value that has to
    // survive interpolation, and the fragment stage gets the point a face is measured
    // from. It is turned with the box, so the fragment can compare it with world.
    let center_world = Draw.transform * vec4<f32>(in.uv1.xyz, 1.0);
    out.uv1 = center_world.xy;
    out.uv2 = vec2<f32>(center_world.z, 0.0);
    out.uv3 = in.uv3.xy;
    out.clip = Frame.proj * Frame.view * world;
    return out;
}

@fragment
fn fs_main(in: Varyings) -> @location(0) vec4<f32> {
    let level = f32(Frame.mip);
    let bc = textureSampleLevel(BaseColorMap, MapSampler, in.uv0, level);
    let nm = textureSampleLevel(NormalMap, MapSampler, in.uv0, level);
    let eye = Frame.eye.xyz;
    let view_dir = normalize(in.world - eye);
    // The surface a voxel fragment stands on is a box face, and a box face is the
    // plane on which one cluster space coordinate is already at its limit. So the
    // face under a fragment is the box axis along which the fragment sits furthest
    // from its own centre, measured in that axis' own units, and its outward normal
    // is that axis signed by the side the fragment lies on. Nothing here depends on
    // vertex order: render/voxel.py numbers the eight corners so a face pins one
    // axis, but @builtin(vertex_index) is not documented to be the index buffer
    // value and the triples it yields were not constant across a face on this
    // device, and a screen space derivative mixes the two pixel halves of a quad,
    // which for a leaf a few pixels wide is a different plane per quad.
    //
    // The compute backend reaches the same vector from the other direction: its slab
    // test keeps the face a ray enters through, which is the same axis at the same
    // side. One rule expressed in a rasterizer and in a ray is what leaves the two
    // voxel backends one picture (NDF_ISOTROPIC in common.wgsl, section 5.3 of
    // docs/FORMAT.md).
    let model = Draw.transform;
    let mx = model[0].xyz;
    let my = model[1].xyz;
    let mz = model[2].xyz;
    let d = in.world - vec3<f32>(in.uv1.x, in.uv1.y, in.uv2.x);
    // Divide by the squared column length because the coordinate of a world offset on
    // a scaled axis is dot(v, column) / |column|^2, and the face is reached when that
    // coordinate, in cluster units, hits the same half edge on every axis. The half
    // edge is common to the three, so it drops out of the comparison.
    let sx = dot(d, mx) / max(dot(mx, mx), 1.0e-12);
    let sy = dot(d, my) / max(dot(my, my), 1.0e-12);
    let sz = dot(d, mz) / max(dot(mz, mz), 1.0e-12);
    let ux = mx / max(length(mx), 1.0e-6);
    let uy = my / max(length(my), 1.0e-6);
    let uz = mz / max(length(mz), 1.0e-6);
    // The comparisons and their strictness mirror the argmax over the three slab
    // entries in slab_hit(), so a fragment that sits exactly between two faces names
    // the same one there and here.
    let ax = abs(sx);
    let ay = abs(sy);
    let az = abs(sz);
    var face = select(-ux, ux, sx > 0.0);
    if (ay > ax) {
        face = select(-uy, uy, sy > 0.0);
    }
    if (az > max(ax, ay)) {
        face = select(-uz, uz, sz > 0.0);
    }
    let shaded = shade_fragment(in, Frame, Draw, Mat, bc, nm, view_dir, face);
    if (shaded.clipped) {
        discard;
    }
    return finalize(shaded.color, Frame.srgb_target);
}
