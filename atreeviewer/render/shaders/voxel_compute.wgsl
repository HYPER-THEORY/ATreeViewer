// Compute voxel backend: a software rasterizer that writes one screen cell per
// pixel, as required by contract 9.2.
//
// Prefixed by common.wgsl at load time (see renderer.read_shader), so
// FrameUniform, DrawParams, Material, Varyings and shade_fragment are already
// declared. Nothing in this file is a second shading implementation: the
// channel dispatch is literally the function the mesh and hardware passes call, which
// is why "both backends show the same channels" holds by construction rather than
// by test. finalize() is deliberately not called here: the cell stores display space
// bytes and the resolve converts them, so the quantizing happens once.
//
// Binding ABI (must match atreeviewer/render/voxel_compute.py):
//   @group(0) @binding(0)  uniform   FrameUniform
//   @group(1) @binding(0)  storage   DrawParams     the representation range being drawn
//   @group(2) @binding(0)  sampler   MapSampler     material maps, same group as
//   @group(2) @binding(1)  texture   BaseColorMap   the fragment stages use, which
//   @group(2) @binding(2)  texture   NormalMap      is why materials_gpu declares
//   @group(2) @binding(3)  storage   Material       FRAGMENT | COMPUTE
//   @group(3) @binding(0)  storage   Voxel[]        112 bytes per voxel
//   @group(4) @binding(0)  storage   atomic u32[]   inverted depth, one per pixel
//   @group(4) @binding(1)  storage   atomic u32[]   packed RGBA8 in display space,
//                                                  one per pixel, publish pass only
//   @group(4) @binding(2)  storage   Counters       voxels/cells written
//   @group(5) @binding(0)  uniform   Screen         viewport size
//
// The read only resolve side of the same buffers lives in voxel_resolve.wgsl, and
// the indirect draw arguments are written there by its finalize entry point.
//
// Algorithm, one workgroup of 64 lanes covering 64 voxels of one material range:
//   1 Each lane sets up the voxel it owns: move the box into view space once (the
//     columns of view*transform give the axes, their lengths the extents) and
//     project the eight corners with proj*view*transform, keeping the screen
//     bounding box and the nearest clip depth. Bail when the box is behind the
//     camera or off screen: this is the cheap reject that keeps an off screen
//     representation at a handful of instructions per voxel. Every lane of the group builds
//     its own record, so the setup is wide (64 lanes busy) and the pixel walk below is
//     wide too, with nothing staged through workgroup memory between them.
//   2 The group then walks the rectangles one voxel at a time, four pixels by
//     two rows per iteration, and shoots the exact camera ray through each
//     pixel. In view space the eye is the origin and the primary axis is -z, so
//     the ray is (ndc.x*tan_x, ndc.y*tan_y, -1) with no rotation multiply and no
//     inverse anywhere, which this wgpu build would have to have anyway. The slab
//     test runs against the view space box with the three origin projections
//     hoisted to the voxel, so the only per pixel work is three direction dots,
//     three reciprocals and the interval widening. Depth comes from the projection
//     rows applied to dir*t, which is the same clip.z/clip.w the vertex stages get.
//   3 Shade once per voxel, not once per pixel. The CPU box expansion repeats
//     every attribute over the eight corners, so a voxel has one normal, one
//     tangent, one colour, one uv and therefore one map lookup and one
//     shade_fragment() result for its whole footprint. The only quantity that
//     varies across the box is the side the two-sided normal flip chooses, and
//     that is a sign test on dot(normal, ray): a one sided material shades once,
//     a two sided one shades twice, and the pixel picks between the packed
//     results. This is bit identical to per pixel shading because the sign of that
//     dot is invariant under the rigid view transform. One exception: an axis voxel's
//     NDF lobe is lit by the mean of the half of the distribution the eye sees, and
//     which half that is depends on the ray, so hardware shading answers it per
//     fragment. This answers it once, for the ray through the footprint centre: the
//     two agree exactly there and differ elsewhere by the angular size of the box, a
//     fraction of a degree for the voxels a tree canopy puts on screen.
//   4 Publish with atomicMax on an inverted depth key, so the nearest voxel wins
//     without a lock and a cell buffer cleared to zero means "nothing here". That
//     is what lets the whole cell buffer be reset with encoder.clear_buffer
//     instead of an upload, and why it only has to be reallocated on resize.
//   5 Then, over the same buckets in a second dispatch, write the colour of the voxel
//     whose key ended up in the cell. One pixel is two locations, and a colour stored
//     after this thread won the cell is not ordered against the colour stored by the
//     thread that later beats it, so one dispatch cannot promise that the shading of a
//     pixel belongs to the geometry the depth of that pixel came from. cs_raster and
//     cs_publish are the two halves of that split and share raster_walk. The split leaves
//     one unordered case: two voxels whose keys are bit identical both match the cell in
//     the publish walk, so the colour that survives is whichever store landed last. Those
//     two voxels sit at the same quantized depth, which is the whole ambiguity the depth
//     test could not answer anyway. The loser is chosen by an atomic store, not by a
//     plain one, because "arbitrary winner" needs the writes to be defined first: two
//     plain stores to one location from two threads of one dispatch are a data race,
//     which WGSL calls undefined rather than merely unspecified.

struct Voxel {
    center: vec4<f32>,   // xyz representation space centre, w box edge length
    normal: vec4<f32>,   // xyz the stored axis, w unused
    tangent: vec4<f32>,  // xyzw, zero when the asset carries no tangent
    color: vec4<f32>,    // rgba exactly as stored by the decoder
    uv01: vec4<f32>,     // uv0.xy, uv1.xy
    uv23: vec4<f32>,     // uv2.xy, uv3.xy
    // xyz half extent of this box along each representation axis, w unused. The scalar in
    // center.w cannot carry a brick: block_max is stored per axis, so a brick holding a
    // 2x2x1 slab of cells reaches two voxels in x, two in y and one in z. For a voxel
    // unit the three components are center.w halved, which is the number the slab test
    // used before this lane arrived, so cell granularity paints what it always painted.
    // Mirrored by render/geometry.py VOXEL_RECORD_FLOATS.
    extent: vec4<f32>,
};

struct Counters {
    voxels: atomic<u32>,   // voxels that painted at least one cell
    cells: atomic<u32>,    // cells whose depth competition this dispatch won
    // The block stays 16 bytes: the readback copies one aligned vector and the resolve
    // reads the same four words. It used to carry a third counter named ``draws`` that
    // was incremented in the same branch as ``voxels``, so it reported the same number
    // under a name that promised the number of raster dispatches. A bucket is a dispatch
    // and a voxel is not, and nothing downstream needed the distinction.
    //
    // ``published`` is the second half of what those two words cannot say. ``cells`` is
    // written by the claim pass, so a frame whose cells hold a depth and no colour -- the
    // shape a colour publish turned away from reports as a healthy dispatch. Counting the
    // colours here is what lets VoxelComputeRaster witness "a job was taken and nothing
    // was painted" without a per frame blocking read.
    published: atomic<u32>,
    pad2: u32,
};

struct Screen {
    size: vec2<f32>,      // viewport in pixels
    inv_size: vec2<f32>,  // 1/size, precomputed on the cpu
    pad: vec2<f32>,
    // 1 when the colour attachment carries already encoded display values. The
    // raster never reads it -- the packed cell is authored in display space either
    // way, and the shading path takes the same answer from Frame.srgb_target -- but
    // the resolve does, and both modules describe this one buffer, so the lane is
    // declared here too. See render/voxel_compute.py.
    srgb_target: u32,
};

// Eight vertices per expanded box, mirrored by render/voxel.py VERTS_PER_VOXEL.
const VOXELS_PER_BOX: u32 = 8u;

@group(0) @binding(0) var<uniform> Frame: FrameUniform;
// One dispatch covers every voxel of one texture set, so the per representation records
// arrive as arrays indexed by the job rather than as one bound record each.
@group(1) @binding(0) var<storage, read> Params: array<DrawParams>;
@group(1) @binding(1) var<storage, read> Mats: array<Material>;
@group(1) @binding(2) var<storage, read> JobOf: array<u32>;
@group(1) @binding(3) var<storage, read> Visible: array<u32>;
@group(2) @binding(0) var MapSampler: sampler;
@group(2) @binding(1) var BaseColorMap: texture_2d<f32>;
@group(2) @binding(2) var NormalMap: texture_2d<f32>;
@group(2) @binding(3) var<storage, read> Mat: Material;
@group(3) @binding(0) var<storage, read> Voxels: array<Voxel>;
@group(4) @binding(0) var<storage, read_write> Cells: array<atomic<u32>>;
// Atomic because the publish walk writes a pixel from whichever box matches its key, and an
// equal key is matched by every box that reaches it. Two touching bricks at one quantized
// depth are two threads writing one pixel, in one workgroup or two, and neither pairing is
// ordered without an atomic. The resolve side reads the same buffer as a plain
// ``array<u32>`` in ``voxel_resolve.wgsl``; that mix is legal because the two uses are in
// different passes, and it is a plain read there because no second writer is alive to race it.
// See render/voxel_compute.py.
@group(4) @binding(1) var<storage, read_write> Colors: array<atomic<u32>>;
@group(4) @binding(2) var<storage, read_write> Stats: Counters;
@group(5) @binding(0) var<uniform> ScreenInfo: Screen;

/// Pack a display space colour into the RGBA8 cell layout: r in the low byte.
///
/// Display space is not a stylistic choice. The hardware backend writes the same
/// authored colour as a float to the same attachment, so the only quantization it
/// suffers is the attachment's own 8 bit step in the stored (display) domain. A
/// cell that stored the linearized value instead would quantize on the linear grid
/// and be re-encoded by the resolve, which reaches only 183 of the 256 display
/// levels and leaves nothing between pure black and level 13 -- a voxel backend
/// that bands where the hardware one does not. Linearize at the resolve output
/// instead, see ``voxel_resolve.wgsl``.
fn rgba_pack(c: vec4<f32>) -> u32 {
    let r = u32(clamp(c.r, 0.0, 1.0) * 255.0 + 0.5);
    let g = u32(clamp(c.g, 0.0, 1.0) * 255.0 + 0.5);
    let b = u32(clamp(c.b, 0.0, 1.0) * 255.0 + 0.5);
    let a = u32(clamp(c.a, 0.0, 1.0) * 255.0 + 0.5);
    return r | (g << 8u) | (b << 16u) | (a << 24u);
}

/// Reciprocal of one ray direction component. A component of exactly zero has to
/// turn into an infinite slab interval, which is what a ray parallel to the slab
/// needs, so the component is clamped away from zero instead of branching: the
/// resulting +-1e9 keeps the sign of (bound - origin) and the interval arithmetic
/// degenerates to the same accept/reject the branch produced.
fn slab_reciprocal(d: f32) -> f32 {
    return 1.0 / select(d, 1.0e-9, abs(d) < 1.0e-9);
}

/// One axis of the slab test. ``o`` is the ray origin measured from the box centre
/// along the axis, ``inv`` the reciprocal of the ray direction along it, ``ext``
/// the half extent, so the slab is [-ext, ext] and the two crossings are
/// (-ext - o) * inv and (ext - o) * inv. Widens [t0, t1] in place, writes this
/// axis's own crossing and returns true when the intervals stopped overlapping.
fn slab_axis(o: f32, inv: f32, ext: f32, t0: ptr<function, f32>,
             t1: ptr<function, f32>) -> bool {
    let ei = ext * inv;
    let oi = o * inv;
    let lo = -(ei + oi);
    let hi = ei - oi;
    *t0 = max(*t0, min(lo, hi));
    *t1 = min(*t1, max(lo, hi));
    return *t0 > *t1;
}

/// Entry distance of a view space ray against the box spanned by three (possibly
/// scaled) axes, or -1 when it misses. ``origin`` is the camera position measured
/// from the box centre in representation axis units, already projected onto the axes, so
/// the only per ray work is three dots and three reciprocals.
fn slab_hit(origin: vec3<f32>, dir: vec3<f32>, ax0: vec3<f32>, ax1: vec3<f32>,
            ax2: vec3<f32>, ext: vec3<f32>) -> f32 {
    var t0 = 0.0;
    var t1 = 1.0e30;
    if (slab_axis(origin.x, slab_reciprocal(dot(dir, ax0)), ext.x, &t0, &t1)) {
        return -1.0;
    }
    if (slab_axis(origin.y, slab_reciprocal(dot(dir, ax1)), ext.y, &t0, &t1)) {
        return -1.0;
    }
    if (slab_axis(origin.z, slab_reciprocal(dot(dir, ax2)), ext.z, &t0, &t1)) {
        return -1.0;
    }
    // No separate behind the camera test is needed: t0 starts at zero and only ever
    // grows, so an interval that ended entirely behind the ray would have had t0 past t1
    // already, which is the condition the three calls above return on.
    return t0;
}

/// Everything one voxel needs to rasterize: the screen rectangle, the box in view
/// space and the two packed colours. One lane of a subgroup computes it, the
/// subgroup then walks the rectangle from shared memory.
struct Rec {
    rect: vec4<f32>,    // x0, y0, x1, y1
    origin: vec4<f32>,  // xyz camera offset from the box centre, on each axis
    ax0: vec4<f32>,     // xyz view space box axis
    ax1: vec4<f32>,
    ax2: vec4<f32>,
    ext: vec4<f32>,     // xyz half extent along each axis
    nview: vec4<f32>,   // xyz reference normal in view space
    flags: vec4<u32>,   // x front colour, y back colour, z skip, w two sided
    near: vec4<u32>,    // x cell key no hit of this footprint can beat
};

// The workgroup size splits into VOXELS_PER_GROUP subgroups of ROW_LANES lanes.
// One subgroup rasterizes one voxel footprint, TILE_COLS pixels by TILE_ROWS rows
// at a time, so the cell writes of a warp land in adjacent columns of the same row.
// Eight lanes per voxel is the compromise: wide enough to coalesce, narrow enough
// that a tree leaf of six by five pixels costs a couple of iterations instead of a
// full sixty four lane tile. Shared memory holds one paint flag per subgroup and
// nothing else, because the record is built in every lane of the group that uses it.
const VOXELS_PER_GROUP: u32 = 8u;
const ROW_LANES: u32 = 8u;
const TILE_COLS: u32 = 4u;
const TILE_ROWS: u32 = 2u;

var<workgroup> Painted: array<u32, VOXELS_PER_GROUP>;

/// Project, reject and shade one voxel. None of it depends on the pixel: the CPU
/// box expansion repeats every attribute over the eight corners, so one voxel has
/// one normal, one tangent, one colour and one map lookup for its whole footprint.
/// What varies across a box is which of those a pixel shows. For an axis lit voxel
/// it is only the side a two sided material lights, a sign test, so the shading runs
/// twice here at most and the pixel loop picks between two packed colours. For a
/// voxel whose distribution is degenerate the lighting direction itself moves with
/// the ray, so it is taken once, for the centre of the footprint, and the same two
/// packed colours serve: the direction and its antipode are the only two answers a
/// pixel can get.
fn setup_voxel(index: u32, tan_x: f32, tan_y: f32) -> Rec {
    let view = Frame.view;
    let proj = Frame.proj;
    var rec: Rec;
    rec.flags = vec4<u32>(0u, 0u, 1u, 0u);
    // The tail of the padded record array and the representations the frustum test dropped
    // this frame both resolve to a job the cpu marked invisible, so the voxel record
    // is not even read for them.
    let job = JobOf[index];
    if (Visible[job] == 0u) {
        return rec;
    }
    let draw = Params[job];
    let mat = Mats[job];
    let v = Voxels[index];
    // The record's own per axis half extents, not the scalar edge: a brick reaches
    // block_max voxels along each axis and those three numbers differ. At cell
    // granularity they are center.w halved, so this is the same product it was.
    //
    // A unit with no extent in any direction paints nothing, here as in the hardware
    // path: the CPU expansion gives its eight corners the same position, so the mesh
    // triangles it becomes have no area. Flooring this line instead of rejecting on it
    // inflated the box, which made the compute backend show geometry the mesh path
    // refuses to, on data that core decoding already reports as an error.
    //
    // The predicate is the weakest reject that closes the point case, and it is worth
    // naming what it does not close. The expansion paints a box when at least two of its
    // three axes have length (one flat axis leaves the other four faces as a rectangle,
    // two collapsed axes leave every triangle with no area), while this rejects only at
    // zero. So a slab with one zero axis agrees -- both paint the rectangle -- and a box
    // with two zero axes does not: the mesh draws nothing and this walk still owns a
    // one pixel wide hull whose degenerate slab a ray can hit. `any()` would close that
    // class by rejecting the paintable slab too, so neither spelling is the mesh's rule,
    // and `tests/test_render_voxel.py` measures the three classes against the expansion
    // instead of trusting the wording here. It is unreachable through the API for now:
    // `render/voxel.py` refuses a brick with a non-positive extent on any axis and a cell
    // carries the same length on all three.
    let half = v.extent.xyz;
    if (all(half <= vec3<f32>(0.0))) {
        return rec;
    }

    // Everything is done in view space: the eye is the origin and the primary axis
    // is -z, so a ray through a pixel needs no rotation multiply at all. The representation
    // matrix and the basis it implies are the same for every voxel of the dispatch,
    // so one lane builds them per workgroup and this reads them back.
    let mv = view * draw.transform;
    let center = v.center.xyz;
    let box_view = (mv * vec4<f32>(center, 1.0)).xyz;
    // The box is axis aligned in representation space, so it is spanned by the columns of
    // the representation matrix. Normalising those and scaling the extents by their
    // lengths keeps the slab test exact for a rotation with any per axis scale, and
    // it needs no matrix inverse: this wgpu build ships no inverse builtin.
    let ax0 = mv[0].xyz;
    let ax1 = mv[1].xyz;
    let ax2 = mv[2].xyz;
    let len0 = max(length(ax0), 1.0e-6);
    let len1 = max(length(ax1), 1.0e-6);
    let len2 = max(length(ax2), 1.0e-6);
    let axis0 = ax0 / len0;
    let axis1 = ax1 / len1;
    let axis2 = ax2 / len2;
    let ext = vec3<f32>(half.x * len0, half.y * len1, half.z * len2);
    // The camera sits at the view space origin, so its offset from the box centre
    // projected on the axes is constant for the whole footprint.
    let from_center = -box_view;
    // Eye to voxel centre, in world space: shade_fragment()'s lobe rule mixes this
    // direction with the world space axis, so the view space form of it -- from_center
    // above, which is the same line reversed -- would answer for the wrong plane. The
    // hardware fragment stage passes the pixel's own world direction here; a box is
    // small enough that its centre stands for it, which is the one place the two
    // backends resolve a normal differently. See ``Varyings.world`` in common.wgsl.
    let ndf_view = normalize((draw.transform * vec4<f32>(center, 1.0)).xyz - Frame.eye.xyz);

    // The screen rectangle comes from the view space interval hull instead of from
    // projecting eight corners. With the box spanned by three orthonormal axes and
    // half extents e, the range of coordinate k is centre +- sum(|axis_i.k| * e_i),
    // and x / -z over that hull is bounded by the four products of its endpoints.
    // That is two reciprocals and eight multiply accumulates in place of one matrix
    // multiply, eight divides and eight corner reads per voxel.
    // The hull is conservative: for a box rotated relative to the camera the
    // rectangle is a little larger than the projected hexagon, and the slab test in
    // the pixel loop rejects those extra pixels exactly as it rejects the misses
    // inside the true bounds, so the painted result is unchanged.
    let radius = abs(axis0) * ext.x + abs(axis1) * ext.y + abs(axis2) * ext.z;
    // View space looks down -z, so minus z is the distance from the eye.
    let dist_near = -(box_view.z + radius.z);
    let dist_far = -(box_view.z - radius.z);
    // A box that reaches the eye is declined here, and this is the *eye* plane, not the
    // frustum near plane: the quantity is the distance from the camera, not the distance
    // from the near plane, because the hull below divides by it. The two planes accept
    // different sets of boxes, so a count of one is not a receipt for the other, and
    // VoxelComputeRaster.select() reports both apart -- ``eye_ranges`` for this line and
    // ``near_plane_ranges`` for the frustum plane. Neither case is handed to the hardware
    // path either: a range the compute pass took a job for is skipped by the triangle
    // pipeline (``ViewerRenderer._encode_draws``), so a voxel declined here leaves the
    // frame on both backends rather than changing rasterizer. A box that only straddles
    // the near plane is not declined at all; it is projected with a conservative hull and
    // loses the pixels nearer than the near plane to the ``depth < 0.0`` test below,
    // where the hardware rasterizer would clip them. Both are disclosed, not assumed.
    if (dist_near <= 1.0e-6) {
        return rec;
    }
    let clip_near = vec2<f32>(1.0 / dist_near, 1.0 / dist_far);
    let x_edge = vec2<f32>(box_view.x - radius.x, box_view.x + radius.x);
    let y_edge = vec2<f32>(box_view.y - radius.y, box_view.y + radius.y);
    let px_lo = x_edge.x * proj[0].x + proj[3].x;
    let px_hi = x_edge.y * proj[0].x + proj[3].x;
    let py_lo = y_edge.x * proj[1].y + proj[3].y;
    let py_hi = y_edge.y * proj[1].y + proj[3].y;
    let sx0 = px_lo * clip_near.x;
    let sx1 = px_lo * clip_near.y;
    let sx2 = px_hi * clip_near.x;
    let sx3 = px_hi * clip_near.y;
    let sy0 = py_lo * clip_near.x;
    let sy1 = py_lo * clip_near.y;
    let sy2 = py_hi * clip_near.x;
    let sy3 = py_hi * clip_near.y;
    let hx = 0.5 * ScreenInfo.size.x;
    let hy = 0.5 * ScreenInfo.size.y;
    let min_x = (min(min(sx0, sx1), min(sx2, sx3)) + 1.0) * hx;
    let max_x = (max(max(sx0, sx1), max(sx2, sx3)) + 1.0) * hx;
    let min_y = (1.0 - max(max(sy0, sy1), max(sy2, sy3))) * hy;
    let max_y = (1.0 - min(min(sy0, sy1), min(sy2, sy3))) * hy;
    // clip.z / clip.w is linear in 1/distance, so the two hull endpoints give the
    // nearest depth of the whole box.
    let near_depth = min(proj[3].z * clip_near.x, proj[3].z * clip_near.y) - proj[2].z;
    if (near_depth > 1.0) {
        return rec;
    }
    // The key of the nearest depth any hit of this footprint can reach. Clamping the
    // depth keeps a box that starts behind the near plane from claiming a key larger
    // than the biggest real one: the reject below may be conservative, never wrong.
    //
    // "Never wrong" needs the slack on the line above it. The walk reaches the same real
    // depth by a different route -- it computes -proj[2].z + proj[3].z / hit where this
    // computes proj[3].z / dist_near - proj[2].z, and for a box face parallel to the image
    // plane hit and dist_near are the same distance -- and the two roundings disagree. The
    // walk comes out nearer, so a tight hull key rejects the record that really owns the
    // pixel: the claim pass stores the depth (it won the cell), the publish pass is then
    // turned away by its own bound, and the cell holds a depth with no colour, which the
    // resolve draws as nothing. cache/probe_band.py counts exactly those pixels: 1 ulp and every
    // owner of the 2x2x2 and 4x4x2 fixtures, 3334963 owners at worst 2 ulps across the voxel
    // representations of assets A to D seen down an axis, and none at all at the camera the viewer fits
    // -- measured on an NVIDIA GeForce RTX 4060 Laptop GPU.
    //
    // 256 ulps of the tightest spacing a depth in [0, 1] can have, so at least 256 ulps
    // and 128 times the measured overshoot everywhere. A wider band can only cost pixel
    // work, never change a painted result: the exact key tests in raster_walk still decide
    // which record wins a cell and which one publishes to it.
    let guard_depth = near_depth - 256.0 * 5.9604645e-8;
    let near_key = 0xFFFFFFFFu - bitcast<u32>(clamp(guard_depth, 0.0, 1.0));
    let w = u32(max(ScreenInfo.size.x, 1.0));
    let h = u32(max(ScreenInfo.size.y, 1.0));
    let x0 = max(i32(floor(min_x)), 0);
    let y0 = max(i32(floor(min_y)), 0);
    let x1 = min(i32(ceil(max_x)), i32(w) - 1);
    let y1 = min(i32(ceil(max_y)), i32(h) - 1);
    if (x1 < x0 || y1 < y0) {
        return rec;
    }

    let model = draw.transform;
    var vary: Varyings;
    // shade_fragment() reads the interpolated attributes and nothing else: no
    // channel looks at the world position or the clip coordinate, so a voxel that
    // carries one normal, one tangent, one colour and one uv over its whole
    // footprint needs no vary beyond those.
    let normal_world = (model * vec4<f32>(v.normal.xyz, 0.0)).xyz;
    vary.normal = normal_world;
    // The same rule ``voxel.wgsl``'s vertex stage applies: normalize a tangent that has
    // length, pass a zero one through untouched because normalize() of zero is undefined.
    // Skipping it here leaves a tangent scaled by the instance matrix on the varying, so
    // the ``tangent`` channel and every tangent frame built from it disagree between the
    // two backends as soon as that matrix is not a pure rotation.
    let tangent_world = (model * vec4<f32>(v.tangent.xyz, 0.0)).xyz;
    var tangent_xyz = vec3<f32>(0.0, 0.0, 0.0);
    if (dot(tangent_world, tangent_world) > 1.0e-12) {
        tangent_xyz = normalize(tangent_world);
    }
    vary.tangent = vec4<f32>(tangent_xyz, v.tangent.w);
    vary.color = v.color;
    vary.uv0 = v.uv01.xy;
    vary.uv1 = v.uv01.zw;
    vary.uv2 = v.uv23.xy;
    vary.uv3 = v.uv23.zw;
    // Only the material channels read a texel: shade_fragment() samples bc and nm in
    // material_eval() alone, which the group test below selects, so on a vertex channel
    // the samples cannot change the result and their latency is pure cost.
    var bc = vec4<f32>(0.5);
    var nm = vec4<f32>(0.5);
    if (is_material_channel(Frame.channel)) {
        let level = f32(Frame.mip);
        bc = textureSampleLevel(BaseColorMap, MapSampler, vary.uv0, level);
        nm = textureSampleLevel(NormalMap, MapSampler, vary.uv0, level);
    }
    // The reference direction shade_fragment() will light against, including its
    // degenerate normal fallback, so that the probes and the pixel side test agree.
    var nref = normal_world;
    if (dot(normal_world, normal_world) < 1.0e-12) {
        nref = vec3<f32>(0.0, 0.0, 1.0);
    }
    let nview0 = mat3x3<f32>(view[0].xyz, view[1].xyz, view[2].xyz);
    let ocx = dot(from_center, axis0);
    let ocy = dot(from_center, axis1);
    let ocz = dot(from_center, axis2);
    // An axis voxel is lit by the mean of the half of its lobe the eye sees, which
    // shade_fragment() takes from the stored axis and the anisotropy byte alone
    // (ndf_visible_normal() in common.wgsl, docs/FORMAT.md 5.1).
    // The direction shade_fragment() lights along, before the eye turn it applies to an
    // axis. An axis is an axis here too: the lobe mean it paints is taken inside
    // shade_fragment() from ndf_view above, the same call and the same arithmetic the
    // hardware fragment stage makes, so a voxel of a representation disagrees between the two
    // backends only by the angular size of the box it covers.
    let lit = nref;
    let nview = nview0 * lit;
    // dot(normal, ray) over this footprint: the ray through a pixel is
    // (ndc.x*tan_x, ndc.y*tan_y, -1), so the sign is a linear function of ndc and
    // its range over the rectangle is base +- span. A footprint that keeps one side
    // for every ray needs one shading pass and no per pixel test at all, which is
    // the case for the overwhelming majority of sub pixel tree leaves; only a
    // footprint whose normal is nearly edge on to the camera needs both.
    // ``shade_fragment()`` reads the same answer out of the same record, and for the same
    // reason: the row is what the material resolved, including the global fallback for a
    // table that declared nothing. Falling back to ``Frame.two_sided`` here would let the
    // viewer override an asset in one backend's footprint classification while the other
    // backend's fragment stage refused to.
    let two_sided = draw.two_sided;
    var flip = 0u;
    // An axis has no settled side, so it is turned toward the eye by shade_fragment()
    // whatever the material says, and the pixel's answer is it or its antipode,
    // whichever way the sign of the same dot puts it. So the footprint is classified
    // against both.
    if (two_sided > 0u || draw.axis_normal > 0u) {
        let gx = nview.x * tan_x;
        let gy = nview.y * tan_y;
        // The two brackets are the midpoints of the ndc ranges the walk below visits,
        // and ndc.y runs the other way from the row index: the raster loop builds its
        // ray with ``1 - (py + 0.5) * 2 / height``, rows counting downward. Written the
        // x way, the y term is the negation of the value the pixels actually take, so
        // the bracket sits off by twice gy times that midpoint. It vanished on the
        // centred fixtures, which is how it survived: on a shipped representation it misread
        // the side of every footprint above or below the horizon, and the two backends
        // then painted antipodal normals on the same leaf. Measured on asset D representation 1
        // at its fit camera: 6.6% of covered pixels, every one of them a sign flip.
        let mid_x = f32(x0 + x1 + 1) * ScreenInfo.inv_size.x - 1.0;
        let mid_y = 1.0 - f32(y0 + y1 + 1) * ScreenInfo.inv_size.y;
        let base = gx * mid_x + gy * mid_y - nview.z;
        let span = abs(gx) * f32(x1 - x0) * ScreenInfo.inv_size.x
                 + abs(gy) * f32(y1 - y0) * ScreenInfo.inv_size.y;
        if (base - span > 0.0) {
            flip = 0u;
        } else if (base + span < 0.0) {
            flip = 2u;
        } else {
            flip = 1u;
        }
    }
    // The direction shade_fragment() is asked through. Only the sign of its dot with
    // the pixel's ray matters, and passing the lighting direction itself makes that dot
    // exactly +-1, the sign the footprint was classified by: a stored axis has no
    // meaningful side, so it is settled by the eye. The lobe mean does not depend on
    // this argument at all, only on ndf_view, which is why one probe per side is enough.
    let front_dir = lit;
    let probe = select(front_dir, -front_dir, flip == 2u);
    var packed_front = 0u;
    var packed_back = 0u;
    let front = shade_fragment(vary, Frame, draw, mat, bc, nm, probe, ndf_view);
    if (front.clipped) {
        // Nothing about the alpha depends on the normal, so if one side clips the
        // whole footprint does.
        return rec;
    }
    // No finalize() here on purpose: the cell holds the authored display value and
    // the resolve does the linearization against the attachment it actually draws
    // into. A color that went through finalize() here would be quantized once on the
    // way into the cell and once again on the way out, and the step into the cell
    // would be the linear one -- a coarser ladder than the attachment's own, which is
    // where dark leaves band.
    packed_front = rgba_pack(front.color);
    packed_back = packed_front;
    if (flip == 1u) {
        // The sign genuinely changes inside this footprint, so the other side has to
        // be shaded as well and picked per pixel.
        let back = shade_fragment(vary, Frame, draw, mat, bc, nm, -front_dir, ndf_view);
        packed_back = rgba_pack(back.color);
    }

    rec.rect = vec4<f32>(f32(x0), f32(y0), f32(x1), f32(y1));
    rec.origin = vec4<f32>(ocx, ocy, ocz, 0.0);
    rec.ax0 = vec4<f32>(axis0, tan_x);
    rec.ax1 = vec4<f32>(axis1, tan_y);
    rec.ax2 = vec4<f32>(axis2, 0.0);
    rec.ext = vec4<f32>(ext, 0.0);
    rec.nview = vec4<f32>(nview, 0.0);
    rec.near = vec4<u32>(near_key, 0u, 0u, 0u);
    rec.flags = vec4<u32>(packed_front, packed_back, 0u, flip);
    return rec;
}

// One lane group of ROW_LANES lanes rasterizes one voxel footprint, and a workgroup
// of sixty four lanes therefore owns VOXELS_PER_GROUP records.
//
// Both halves of that split were measured against the alternatives. Owning more than one
// record per lane group in turn is worse: eight footprints per group cut the dispatch from
// 11 261 workgroups to 1 408 and the raster pass from 0.39 ms to 0.97 ms, because the pass
// is bound by the latency of a footprint walk rather than by launch cost, so serializing
// eight of them per group removes the concurrency the machine was using. Widening the
// group is worse the other way too: sixteen lanes costs 0.037 ms and thirty two 0.200 ms
// at the same dispatch, because a tree leaf covers a handful of pixels and the extra lanes
// idle through the whole walk. Eight lanes over four columns and two rows is the measured
// optimum, and workgroup size on its own changes nothing between 32 and 256 lanes.
// The walk runs twice per frame over the same records, and the split is not about
// work: it is about the fact that a pixel is two locations. The claim pass writes the
// depth key, the publish pass writes the color of the voxel whose key ended up in the
// cell. One pass cannot do both, because the order in which two threads reach a pixel
// is settled by their atomicMax and nothing else: a color stored by the thread that won
// the cell can still land after the color stored by the thread that later beat it, and
// the pixel then shows the shading of a voxel the depth test rejected. The silhouette
// is right and what it hides is wrong, which on a canopy reads as a branch wearing a
// leaf's color. Everything after that split rests on the memory ordering of the dispatch
// boundary: the publish pass is written to read cells no claim thread can still touch, so
// it needs no atomic to know who won. That is a dependence, not a guarantee -- WebGPU
// states visibility at a pass boundary, and two dispatches inside one pass are ordered by
// the implementation rather than by the specification. Contract 10.75 records what the
// device here does, what the spec says, and what would have to change if the two ever
// disagreed on another backend. The one write the publish pass does take atomically is
// the colour, because two workgroups can match one cell with an equal key, and there the
// ordering of the boundary is no help at all: the race is between them, not across it.
//
// ``mode`` picks the half: 0u claims cells and counts what it won, 1u paints them and
// counts the colours it stored. Both counts reach the same 16 byte block, one atomic per
// workgroup.
// The claim pass cannot skip the shading either, because an alpha clipped material has
// to reject the whole footprint before the depth test, and the clip answer comes out of
// shade_fragment(). What it does skip is the second shade of an edge on footprint and
// the per pixel side test, both of which only decide a color.
fn raster_walk(mode: u32, gid_x: u32, lane: u32) -> u32 {
    // The merged record array is padded to a whole workgroup, so its length is the
    // exact dispatch bound and the pad entries resolve to the invisible sentinel job.
    let voxels = arrayLength(&Voxels);
    // ndc.x = proj.00 * view.x / -view.z in the column vector convention, hence the
    // two reciprocals; the third view space component of a ray is the constant -1.
    let tan_x = 1.0 / max(abs(Frame.proj[0].x), 1.0e-6);
    let tan_y = 1.0 / max(abs(Frame.proj[1].y), 1.0e-6);
    // Intra subgroup position: four columns of pixels, two rows of them. A tree leaf
    // covers a handful of pixels, so the shape of the group step decides how many of
    // the sixty four lanes have something to do on every iteration.
    let cx = lane % TILE_COLS;
    let cy = (lane / TILE_COLS) % TILE_ROWS;
    // ``gid.x`` is the global lane index, so the record number is the quotient:
    // subtracting the lane instead would step the array sixty four records per
    // workgroup while the dispatch only advances it by eight.
    let voxel = gid_x / ROW_LANES;
    // Every lane of the group builds its own record. The seven lanes that used to wait
    // for a leader were stepping through its instructions masked off anyway, so building
    // the record redundantly costs no warp time, and it drops the nine kilobytes of
    // shared staging per workgroup along with the round trip through them.
    var r: Rec;
    r.flags = vec4<u32>(0u, 0u, 1u, 0u);
    if (voxel < voxels) {
        r = setup_voxel(voxel, tan_x, tan_y);
    }
    var covered = 0u;
    if (r.flags.z == 0u) {
        // clip.z and clip.w as linear functions of the view space hit point, so the
        // depth of the point comes from two dots instead of a matrix multiply.
        let proj_z = vec3<f32>(Frame.proj[0].z, Frame.proj[1].z, Frame.proj[2].z);
        let proj_w = vec3<f32>(Frame.proj[0].w, Frame.proj[1].w, Frame.proj[2].w);
        let proj_zw = Frame.proj[3].z;
        let proj_ww = Frame.proj[3].w;
        let w = u32(max(ScreenInfo.size.x, 1.0));
        let inv_x = ScreenInfo.inv_size.x;
        let inv_y = ScreenInfo.inv_size.y;
        let x0 = i32(r.rect.x);
        let y0 = i32(r.rect.y);
        let x1 = i32(r.rect.z);
        let y1 = i32(r.rect.w);
        let axis0 = r.ax0.xyz;
        let axis1 = r.ax1.xyz;
        let axis2 = r.ax2.xyz;
        let ext = r.ext.xyz;
        let origin = r.origin.xyz;
        let step_x = i32(TILE_COLS);
        let step_y = i32(TILE_ROWS);
        let px0 = x0 + i32(cx);
        let py0 = y0 + i32(cy);
        for (var py = py0; py <= y1; py = py + step_y) {
            for (var px = px0; px <= x1; px = px + step_x) {
                let idx = u32(py) * w + u32(px);
                // Read the cell before the ray. No hit of this footprint can be nearer
                // than the bound ``r.near.x`` carries, so a cell whose key already beats
                // it cannot be won here, and the ray, the
                // slab test and its three divisions are skipped for it. In a canopy
                // where nine records of ten lose the pixel is usually claimed before
                // the walk reaches it: this is the depth reject of the pre-test moved
                // ahead of the intersection instead of behind it.
                let current = atomicLoad(&Cells[idx]);
                // The hull reject is ``>=`` for the claim pass and strict for the publish
                // pass. A cell that already holds this footprint's nearest key cannot be won
                // again by it, which is what the claim pass is asking. Holding that key is
                // exactly what the publish pass is looking for, so the tie has to fall through
                // there. The tie is the smaller half of the problem: the walk's own key can
                // also land a ulp or two *past* the hull, which is what the band on
                // ``near_key`` in setup_voxel is for. Without that band the reject is not
                // conservative but simply wrong for a box face parallel to the image plane,
                // and it eats the owner of every pixel that box covers.
                if (current > r.near.x || (mode == 0u && current == r.near.x)) {
                    continue;
                }
                let ndc = vec2<f32>(
                    (f32(px) + 0.5) * inv_x * 2.0 - 1.0,
                    1.0 - (f32(py) + 0.5) * inv_y * 2.0
                );
                // One ray per pixel centre, unnormalised on purpose: t is then measured
                // in units of the view space depth, which keeps the entry test free of a
                // normalize().
                let dir = vec3<f32>(ndc.x * r.ax0.w, ndc.y * r.ax1.w, -1.0);
                let hit = slab_hit(origin, dir, axis0, axis1, axis2, ext);
                if (hit < 0.0) {
                    continue;
                }
                // The depth is the same clip.z / clip.w the vertex stages divide, so
                // what lands in the cell is directly comparable with the hardware path
                // in the shared depth buffer.
                let cz = dot(proj_z, dir) * hit + proj_zw;
                let cw = dot(proj_w, dir) * hit + proj_ww;
                if (cw <= 1.0e-6) {
                    continue;
                }
                let depth = cz / cw;
                if (depth < 0.0 || depth > 1.0) {
                    continue;
                }
                let key = 0xFFFFFFFFu - bitcast<u32>(depth);
                if (mode == 0u) {
                    if (current != 0u && current >= key) {
                        continue;
                    }
                    if (atomicMax(&Cells[idx], key) < key) {
                        covered = covered + 1u;
                    }
                } else if (current == key) {
                    // dot(normal, hit - eye) keeps its sign when both vectors move to view
                    // space and the unnormalised ray replaces hit - eye, so the side costs
                    // one dot.
                    var painted = r.flags.x;
                    if (r.flags.w == 1u && dot(r.nview.xyz, dir) < 0.0) {
                        painted = r.flags.y;
                    }
                    // The one store this half of the walk makes, and it is atomic because
                    // the test above is satisfied by every box whose key equals the cell's.
                    // Two touching bricks at one quantized depth are two threads writing
                    // one pixel, in one workgroup or two, and WGSL calls two plain stores to
                    // one location inside one dispatch a data race with undefined behaviour
                    // -- not a harmless last-writer-wins. The winner is still whichever
                    // store lands last, because the key carries no box index to settle a tie
                    // with, but the outcome is now one the memory model describes.
                    atomicStore(&Colors[idx], painted);
                    // Counted next to the store, not after the walk: the claim count says a
                    // cell was won, and only this line says a colour landed in it, which is
                    // what the coverage witness has to be able to tell apart.
                    covered = covered + 1u;
                }
            }
        }
    }
    return covered;
}

@compute @workgroup_size(64)
fn cs_raster(@builtin(global_invocation_id) gid: vec3<u32>,
             @builtin(local_invocation_id) lid: vec3<u32>) {
    let lane = lid.x;
    let lead = lane % ROW_LANES;
    let sub = lane / ROW_LANES;
    if (lead == 0u) {
        Painted[sub] = 0u;
    }
    workgroupBarrier();
    // Deliberately not an early return: a barrier inside divergent control flow is
    // undefined behaviour, and the trailing barrier needs every lane of the group to
    // reach it.
    let covered = raster_walk(0u, gid.x, lane);
    if (covered != 0u) {
        Painted[sub] = 1u;
        atomicAdd(&Stats.cells, covered);
    }
    workgroupBarrier();
    if (lead == 0u && Painted[sub] != 0u) {
        atomicAdd(&Stats.voxels, 1u);
    }
}

/// The publishing half of the pass, over the same buckets with the same bind groups
/// and the same workgroup counts: whatever a claim dispatch left in a cell, this one
/// colors. It counts its own colours because the claim count does not say a colour landed,
/// and the coverage witness has to be able to tell a painted frame from a claimed one.
@compute @workgroup_size(64)
fn cs_publish(@builtin(global_invocation_id) gid: vec3<u32>,
              @builtin(local_invocation_id) lid: vec3<u32>) {
    // One atomic per workgroup for the whole dispatch, the shape the claim pass already
    // uses. A per pixel atomic here would tax every published pixel for a number a frame
    // reads once.
    let painted = raster_walk(1u, gid.x, lid.x);
    if (painted != 0u) {
        atomicAdd(&Stats.published, painted);
    }
}
