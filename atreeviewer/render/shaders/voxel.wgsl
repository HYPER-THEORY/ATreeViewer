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
    // A cluster that ships no second uv set carries the lattice surface plane in this
    // slot instead of texture coordinates, so the same vector the normal lane gets is
    // applied here and the fragment stage sees a world direction. Where the slot holds
    // a real uv1 the w lane is the zero padding of pack_vertices, and the stored axis
    // lights the voxel as it does below the anisotropy knee.
    let plane_world = (Draw.transform * vec4<f32>(in.uv1.xyz, 0.0)).xyz;
    out.voxel_plane = vec4<f32>(plane_world, in.uv1.w);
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
    // anisotropy byte, in shade_fragment(): the stored axis while the distribution is
    // isotropic, and once it is degenerate the normal of the sheet its voxels lie in,
    // which the pack shipped alongside them. The stored axis of a degenerate voxel is
    // only a line through the surface, and the surface it lies in is what the channel
    // has to show.
    //
    // The rule before this one derived that direction from the view vector per
    // fragment, which made the answer the direction the box happened to face the eye:
    // right enough head on to pass a single view's check, and a field that rotated
    // whenever the camera did. The packed fit is read from the geometry alone, so it
    // cannot move with the camera and a flat leaf is one colour instead of a gradient
    // that follows the eye. Thirty four degrees from the mesh's own normal on the
    // shipped asset, measured through a ring of cameras, against forty nine for the
    // lattice on its own and twenty five for the view derived rule -- which swung
    // nineteen degrees across the same ring, and is why a single view proves nothing.
    // See docs/CONTRACT.md 10.59.
    let shaded = shade_fragment(in, Frame, Draw, Mat, bc, nm, view_dir);
    if (shaded.clipped) {
        discard;
    }
    return finalize(shaded.color, Frame.srgb_target);
}
