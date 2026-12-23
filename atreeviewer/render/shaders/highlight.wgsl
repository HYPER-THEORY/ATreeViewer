// Selection highlight pass: the selected node's own representation, tinted.
//
// Prefixed by common.wgsl at load time (see renderer.read_shader). This file
// only declares the bindings, the vertex struct and the two entry points; all
// channel behaviour lives in common.wgsl, shared with mesh.wgsl and voxel.wgsl.
//
// The pipeline that runs this shader forces the depth compare, turns the depth
// write off and blends src_alpha (renderer._pipeline), so the accent tint lands
// on top of the frame even where other geometry occludes the representation.
//
// The flat colour below mirrors channels.ACCENT_RGB (0.0, 229/255, 160/255, the
// accent #00E5A0 of contract 9.2) and channels.HIGHLIGHT_ALPHA (0.75), both in
// display space: finalize() re-encodes them for an srgb target exactly as the
// mesh pass does. The three numbers are literals here because WGSL has no
// include, the same mirror the overlay label colour keeps.
//
// The bindings are the mesh pass's, byte for byte, and so is the vertex
// struct: the highlight pass re-binds the main pipeline's bind groups unchanged
// against the records it redraws. VoxelVertex in voxel.wgsl carries the same
// eight 16 byte slots with the same locations, which is why one shader serves
// mesh and voxel records; the CPU expanded boxes are drawn here even when the
// compute backend owns the voxel pass (decision 4 of the highlight spec).
@group(0) @binding(0) var<uniform> Frame: FrameUniform;
@group(1) @binding(0) var<storage, read> Draw: DrawParams;
@group(2) @binding(0) var MapSampler: sampler;
@group(2) @binding(1) var BaseColorMap: texture_2d<f32>;
@group(2) @binding(2) var NormalMap: texture_2d<f32>;
@group(2) @binding(3) var<storage, read> Mat: Material;

struct HighlightVertex {
    @location(0) position: vec4<f32>,
    @location(1) normal: vec4<f32>,
    @location(2) tangent: vec4<f32>,
    @location(3) color: vec4<f32>,
    @location(4) uv0: vec4<f32>,
    @location(5) uv1: vec4<f32>,
    @location(6) uv2: vec4<f32>,
    @location(7) uv3: vec4<f32>,
};

// Identical to mesh.wgsl's vs_main, including the zero-tangent guard: a record
// with an all zero tangent stream must not hit normalize(), whose result for a
// zero vector is undefined. Every Varyings slot is written because the
// fragment stage runs the shared shade_fragment() over them.
@vertex
fn vs_main(in: HighlightVertex) -> Varyings {
    var out: Varyings;
    let local = vec4<f32>(in.position.xyz, 1.0);
    let world = Draw.transform * local;
    out.world = world.xyz;
    out.normal = (Draw.transform * vec4<f32>(in.normal.xyz, 0.0)).xyz;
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
    let shaded = shade_fragment(in, Frame, Draw, Mat, bc, nm, view_dir, view_dir);
    // Reading only the clipped flag out of shade_fragment is deliberate: the
    // alpha clip rule (material threshold, texture holes, out-of-range lanes)
    // lives in common.wgsl alone, so this pass cannot drift from the main
    // pipeline the way a copied rule would. A punched-out texel gets no tint.
    if (shaded.clipped) {
        discard;
    }
    return finalize(vec4<f32>(0.0, 0.8980392156862745, 0.6274509803921569, 0.75),
                    Frame.srgb_target);
}
