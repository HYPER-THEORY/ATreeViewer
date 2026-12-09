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
    out.uv1 = in.uv1.xy;
    out.uv2 = in.uv2.xy;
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
    // Which normal a voxel of this cluster is lit by is decided by its own
    // anisotropy byte, in shade_fragment(): the stored axis while the distribution
    // is isotropic, and once it is degenerate the direction in the plane at right
    // angles to that axis which faces this fragment's eye. The stored axis of a
    // degenerate voxel is only a line through the surface, and the surface it lies
    // in is what the channel has to show.
    //
    // The rule before this one took the box axis most perpendicular to the stored
    // axis, because over the whole canopy that measured twelve degrees closer to the
    // mesh's own average normal than the box face did. It was wrong anyway, and the
    // number was why it survived: a branch is degenerate from end to end and shares
    // one stored axis, so one perpendicular axis made the whole branch a single
    // colour where the mesh path paints it as a gradient. An average angle cannot
    // see a field that does not vary, and the channel is a picture of a field. That
    // is also why the view direction is a per fragment quantity here and not a per
    // vertex one: the answer has to move across the box. See docs/CONTRACT.md 10.57.
    let shaded = shade_fragment(in, Frame, Draw, Mat, bc, nm, view_dir);
    if (shaded.clipped) {
        discard;
    }
    return finalize(shaded.color, Frame.srgb_target);
}
