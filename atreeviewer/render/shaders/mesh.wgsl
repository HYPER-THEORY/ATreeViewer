// Mesh pass: indexed triangles with interleaved static vertices.
//
// Prefixed by common.wgsl at load time (see renderer._read_shader). This file
// only declares the bindings and the two entry points; all channel behaviour
// lives in common.wgsl so voxel.wgsl stays in sync.
//
// Vertex layout, stride 128 bytes, eight 16 byte slots. Three component
// vectors still occupy a whole slot because wgpu requires every vertex
// attribute offset to be a multiple of 16 for the float32x3 formats, so the
// shader reads them as vec4 and takes .xyz:
//   0  location 0  position  vec4<f32>   xyz used,  w unused
//  16  location 1  normal    vec4<f32>   xyz used,  w unused
//  32  location 2  tangent   vec4<f32>   xyz direction, w sign of bitangent
//  48  location 3  color     vec4<f32>   display space, 0 when absent
//  64  location 4  uv0       vec4<f32>   only xy used, zero padded
//  80  location 5  uv1       vec4<f32>
//  96  location 6  uv2       vec4<f32>
// 112  location 7  uv3       vec4<f32>
@group(0) @binding(0) var<uniform> Frame: FrameUniform;
@group(1) @binding(0) var<storage, read> Draw: DrawParams;
@group(2) @binding(0) var MapSampler: sampler;
@group(2) @binding(1) var BaseColorMap: texture_2d<f32>;
@group(2) @binding(2) var NormalMap: texture_2d<f32>;
@group(2) @binding(3) var<storage, read> Mat: Material;

struct MeshVertex {
    @location(0) position: vec4<f32>,
    @location(1) normal: vec4<f32>,
    @location(2) tangent: vec4<f32>,
    @location(3) color: vec4<f32>,
    @location(4) uv0: vec4<f32>,
    @location(5) uv1: vec4<f32>,
    @location(6) uv2: vec4<f32>,
    @location(7) uv3: vec4<f32>,
};

@vertex
fn vs_main(in: MeshVertex) -> Varyings {
    var out: Varyings;
    let local = vec4<f32>(in.position.xyz, 1.0);
    let world = Draw.transform * local;
    out.world = world.xyz;
    // Normals stay unnormalized here; the fragment stage normalizes once. The
    // matrix has no non uniform scale in this viewer, so the upper 3x3 is a
    // valid normal transform.
    out.normal = (Draw.transform * vec4<f32>(in.normal.xyz, 0.0)).xyz;
    // Assets without a tangent stream carry all zero tangents. normalize() of a
    // zero vector is undefined in WGSL, so the length is tested first and the
    // zero is passed through, which is what tangent_frame() expects.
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
    let shaded = shade_fragment(in, Frame, Draw, Mat, bc, nm, view_dir,
                                vec3<f32>(0.0));
    if (shaded.clipped) {
        discard;
    }
    return finalize(shaded.color, Frame.srgb_target);
}
