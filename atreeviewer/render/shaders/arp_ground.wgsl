// arp_ground.wgsl -- the ARP analytic ground plane's visibility write (owner dev3,
// SPEC 5 step 5 "shading includes the ground plane", SPEC 14 file table).
//
// Reads   g0 b0 ArpCamera, g0 b1 ArpParams (ground.enable), g0 b5 the pass scratch
//         vec4<u32> whose four lanes are the plane payload, bit cast f32:
//           x  plane height in world units, ALREADY carrying ground.offset
//           y  plane half extent in world units (ground.size * scene radius)
//           z  plane centre X
//           w  plane centre Z
//         The scene bounds centre and radius are not in ArpCamera -- the camera block
//         carries the eye and its scene radius but no scene origin -- so the payload
//         arrives through the binding SPEC 14 reserves for per pass constants.
//         raster.py is the only writer of that payload and it derives every lane from
//         ctx.scene_aabb, ctx.scene_radius and params.ground.{size,offset}.
// Writes  the visibility attachment with vec4u(ARP_GROUND_ID, 0u, bitcast(-1), 1u) and
//         the depth attachment with the plane's own window depth.
// Writes  NOTHING else: no colour, no normal, no second buffer.
//
// Why there is no depth texture binding
// ------------------------------------
// The plane has to lose where an asset is in front of it, and the obvious way is to
// textureLoad the scene depth and compare by hand. That was not taken: the depth plane
// is the attachment this pass is also writing, and reading an attachment as a texture
// inside its own pass is the one aliasing case whose in-pass value WebGPU leaves
// implementation defined. Instead the fragment emits the plane's window depth through
// @builtin(frag_depth) and the hardware less-equal test against the plane the
// visibility pass left behind decides coverage. One authority, no aliasing, and
// less-equal is what gives a genuinely coplanar texel to the ground, which is the
// behaviour ground.offset exists to buy.
//
// The consequence that matters for every later pass: because this pass writes the
// plane's depth, a ground texel's depth is the plane's, not the sky's. arp_shade.wgsl
// and the AO and shadow readers therefore unproject the ground with the ordinary
// arp_world_from_depth, exactly as they unproject an asset, and the only ground
// specific thing left is its normal, which is a constant +Y because the plane is
// horizontal. No pass downstream needs the plane payload.
//
// Why the plane is a plane and not a mesh
// ---------------------------------------
// SPEC 5 puts the ground inside ARP only: it is not picked, not boxed, not in any
// debug overlay, and it never enters the shipped pipeline's draw list. Rendering it as
// a real quad would need a node id it does not have and a DrawParams row the renderer
// never packed. A full-screen triangle that solves one ray/plane intersection per
// texel costs one draw for the whole viewport, cannot be picked because nothing
// registers it, and disappears with the pipeline that draws it.
//
// The plane equation is horizontal (world up = +Y, which is the axis the shipped
// camera keeps upright: background.wgsl reads view[1] as world up) and finite: a texel
// whose hit point leaves the square footprint is discarded, so ground.size has a
// visible horizon, which is what its description in params.py promises.
//
// Include chain (SPEC 14): arp_abi.wgsl only.

struct ArpGroundVarying {
    @builtin(position) clip: vec4<f32>,
};

struct ArpGroundOutput {
    @location(0) id: vec4<u32>,
    @builtin(frag_depth) depth: f32,
};

@group(0) @binding(0) var<uniform> arp_camera: ArpCamera;
@group(0) @binding(1) var<uniform> arp_params: ArpParams;
@group(0) @binding(5) var<uniform> arp_scratch: vec4<u32>;

// The horizon is where the ray stops meeting the plane, and a ray that meets it a
// thousand scene radii away has no business writing a texel: the window depth past the
// far plane is out of range and writing it is undefined rather than wrong looking, so
// a hit further than depth_range.y is discarded and the plane simply ends at the far
// clip.

@vertex
fn vs_main(@builtin(vertex_index) vertex_index: u32) -> ArpGroundVarying {
    // The same overcovering triangle background.wgsl uses: three clip positions that
    // cover the viewport with no diagonal seam and no vertex buffer. w = 1 keeps the
    // interpolated position affine in device coordinates, which is what lets the
    // fragment read its own texel index back out of it.
    var corners = array<vec2<f32>, 3>(
        vec2<f32>(-1.0, -1.0),
        vec2<f32>(3.0, -1.0),
        vec2<f32>(-1.0, 3.0)
    );
    var out: ArpGroundVarying;
    out.clip = vec4<f32>(corners[vertex_index], 0.0, 1.0);
    return out;
}

@fragment
fn fs_main(in: ArpGroundVarying) -> ArpGroundOutput {
    var out: ArpGroundOutput;
    if (arp_params.arp_enable == 0u || arp_params.ground_enable == 0u) {
        // raster.py does not encode this pass at all when the plane is off, so the test
        // is here for the case it cannot skip: a frame that turns the ground off has to
        // lose the id as well, and an unused scratch payload must not be able to paint.
        discard;
    }

    let coord = vec2i(floor(in.clip.xy));
    let plane_y = bitcast<f32>(arp_scratch.x);
    let half = bitcast<f32>(arp_scratch.y);
    let centre = vec2<f32>(bitcast<f32>(arp_scratch.z), bitcast<f32>(arp_scratch.w));
    let near_v = arp_camera.depth_range.x;
    let far_v = arp_camera.depth_range.y;
    let eye = arp_camera.eye.xyz;

    // The ray through this texel, from the eye to the near plane point the jittered
    // inverse projection gives back. arp_world_from_depth is the same helper every ARP
    // reprojection uses, so the ground and the shading pass agree on which world point
    // a texel names, jitter included.
    let dir = arp_world_from_depth(arp_camera, coord, 0.0) - eye;
    if (abs(dir.y) < 1.0e-9) {
        discard;  // a horizontal ray never meets a horizontal plane
    }
    let step = (plane_y - eye.y) / dir.y;
    if (step <= 0.0) {
        discard;  // the plane is behind the eye
    }
    let hit = eye + dir * step;
    let distance = length(dir) * step;
    if (distance < near_v || distance > far_v) {
        discard;  // outside the depth range the window can hold
    }
    if (abs(hit.x - centre.x) > half || abs(hit.z - centre.y) > half) {
        discard;  // outside the footprint, which is what leaves the horizon
    }

    let clip = arp_clip(arp_camera, hit);
    if (clip.w <= 1.0e-6) {
        discard;  // the same guard arp_texel takes before it divides
    }
    // The WebGPU depth window this projection writes: near -> 0, far -> 1. Clamped
    // because the reach test above only bounds the distance, and a plane hit just
    // inside far can still land a rounding step past 1.0.
    let window = clamp(clip.z / clip.w, 0.0, 1.0);

    out.id = vec4<u32>(
        ARP_GROUND_ID,
        // The plane has no primitive. arp_shade.wgsl tests arp_is_ground before it
        // reads a primitive id, so this lane is never interpreted; zero keeps a stale
        // read harmless instead of naming draw 0's first triangle.
        0u,
        // Node -1, bit cast into the unsigned attachment: the ground belongs to no
        // node, and ids.unpack_visibility hands the -1 back as "no node".
        bitcast<u32>(-1),
        1u
    );
    out.depth = window;
    return out;
}
