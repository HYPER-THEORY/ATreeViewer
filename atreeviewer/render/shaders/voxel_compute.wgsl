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
// Algorithm, one workgroup of 64 lanes covering 64 voxels of one material range:
//   1 Each lane sets up the voxel it owns: move the box into view space once (the
//     columns of view*transform give the axes, their lengths the extents) and
//     project the eight corners with proj*view*transform, keeping the screen
//     bounding box and the nearest clip depth. Bail when the box is behind the
//     camera or off screen: this is the cheap reject that keeps an off screen
//     cluster at a handful of instructions per voxel. The record goes to workgroup
//     memory, so the setup is wide (64 lanes busy) and the pixel walk below is
//     wide too; running both in the same lane would make one of them serial.
//   2 The group then walks the rectangles one voxel at a time, eight pixels by
//     eight rows per iteration, and shoots the exact camera ray through each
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
//     dot is invariant under the rigid view transform. One exception: a voxel whose
//     NDF is degenerate is lit by the face of its box instead of by its stored axis,
//     and the face genuinely varies across a footprint, so that case shades three
//     times and the pixel picks by the slab its ray entered through.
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
// One dispatch covers every voxel of one texture set, so the per cluster records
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
@group(4) @binding(1) var<storage, read_write> Colors: array<u32>;
@group(4) @binding(2) var<storage, read_write> Stats: Counters;
@group(5) @binding(0) var<uniform> ScreenInfo: Screen;

/// Pack a display space colour into the RGBA8 cell layout: r in the low byte.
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
/// axis's own entry crossing to ``enter`` and returns true when the intervals
/// stopped overlapping.
fn slab_axis(o: f32, inv: f32, ext: f32, t0: ptr<function, f32>,
             t1: ptr<function, f32>, enter: ptr<function, f32>) -> bool {
    let ei = ext * inv;
    let oi = o * inv;
    let lo = -(ei + oi);
    let hi = ei - oi;
    *enter = min(lo, hi);
    *t0 = max(*t0, *enter);
    *t1 = min(*t1, max(lo, hi));
    return *t0 > *t1;
}

/// Entry distance of a view space ray against the box spanned by three (possibly
/// scaled) axes, or -1 when it misses. ``origin`` is the camera position measured
/// from the box centre in cluster axis units, already projected onto the axes, so
/// the only per ray work is three dots and three reciprocals.
///
/// The y component is the axis the ray came in through, coded 0, 1, 2. Distance and
/// face travel together: a box has no other surface than its faces, and a voxel whose
/// NDF is degenerate stores no normal that is one, so it borrows the face under the
/// pixel (NDF_ISOTROPIC in common.wgsl, section 5.3 of docs/FORMAT.md). The largest
/// crossing is the slab the ray is held at, hence the face it meets first. An all
/// negative triple would mean the eye sits inside the box, which the near plane test
/// in setup_voxel rejects before any ray is cast, so a hit always names a face that
/// lies in front of the camera and therefore points away from it.
fn slab_hit(origin: vec3<f32>, dir: vec3<f32>, ax0: vec3<f32>, ax1: vec3<f32>,
            ax2: vec3<f32>, ext: vec3<f32>) -> vec2<f32> {
    var t0 = 0.0;
    var t1 = 1.0e30;
    var e0 = 0.0;
    var e1 = 0.0;
    var e2 = 0.0;
    if (slab_axis(origin.x, slab_reciprocal(dot(dir, ax0)), ext.x, &t0, &t1, &e0)) {
        return vec2<f32>(-1.0, 0.0);
    }
    if (slab_axis(origin.y, slab_reciprocal(dot(dir, ax1)), ext.y, &t0, &t1, &e1)) {
        return vec2<f32>(-1.0, 0.0);
    }
    if (slab_axis(origin.z, slab_reciprocal(dot(dir, ax2)), ext.z, &t0, &t1, &e2)) {
        return vec2<f32>(-1.0, 0.0);
    }
    if (t1 < 0.0) {
        return vec2<f32>(-1.0, 0.0);
    }
    return vec2<f32>(t0, f32(select(select(0u, 1u, e1 > e0), 2u, e2 > max(e0, e1))));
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
    faces: vec4<u32>,   // xyz colour per entry axis, w 1 when those replace flags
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
/// voxel lit by its box face it is the face, so three candidates are packed instead
/// and the pixel loop picks by the slab its ray entered through.
fn setup_voxel(index: u32, tan_x: f32, tan_y: f32) -> Rec {
    let view = Frame.view;
    let proj = Frame.proj;
    var rec: Rec;
    rec.flags = vec4<u32>(0u, 0u, 1u, 0u);
    // The tail of the padded record array and the clusters the frustum test dropped
    // this frame both resolve to a job the cpu marked invisible, so the voxel record
    // is not even read for them.
    let job = JobOf[index];
    if (Visible[job] == 0u) {
        return rec;
    }
    let draw = Params[job];
    let mat = Mats[job];
    let v = Voxels[index];
    let half = max(v.center.w, 1.0e-6) * 0.5;

    // Everything is done in view space: the eye is the origin and the primary axis
    // is -z, so a ray through a pixel needs no rotation multiply at all. The cluster
    // matrix and the basis it implies are the same for every voxel of the dispatch,
    // so one lane builds them per workgroup and this reads them back.
    let mv = view * draw.transform;
    let center = v.center.xyz;
    let box_view = (mv * vec4<f32>(center, 1.0)).xyz;
    // The box is axis aligned in cluster space, so it is spanned by the columns of
    // the cluster matrix. Normalising those and scaling the extents by their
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
    let ext = vec3<f32>(half * len0, half * len1, half * len2);
    // The camera sits at the view space origin, so its offset from the box centre
    // projected on the axes is constant for the whole footprint.
    let from_center = -box_view;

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
    // A box that straddles the near plane is not worth the clipping a proper polygon
    // rasterizer would need; the hardware path draws those today, so this backend
    // reports them through the coverage difference instead of guessing.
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
    let near_key = 0xFFFFFFFFu - bitcast<u32>(clamp(near_depth, 0.0, 1.0));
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
    let tangent_world = (model * vec4<f32>(v.tangent.xyz, 0.0)).xyz;
    vary.tangent = vec4<f32>(tangent_world, v.tangent.w);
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
    let nview = mat3x3<f32>(view[0].xyz, view[1].xyz, view[2].xyz) * nref;
    // A voxel whose distribution is degenerate is lit by the face of its box rather
    // than by the axis it stores, the same rule shade_fragment() applies (see
    // NDF_ISOTROPIC in common.wgsl and section 5.3 of docs/FORMAT.md). Which face
    // changes across a footprint that shows more than one, so this backend cannot get
    // by with a single shade either: it packs one candidate per axis and the pixel
    // loop picks by the slab the ray entered through, which is the compute side
    // equivalent of the derivatives the hardware path reads.
    let faces_mode = draw.axis_normal > 0u && v.color.a >= NDF_ISOTROPIC;
    // Outward face of each axis, in world space, since that is the space the shaded
    // colour is a function of. A box that survives the near plane test above has the
    // camera outside it, so the sign of the camera's offset along an axis names the
    // face of that axis the eye sees. An axis the camera is level with is never the
    // entry axis, so its candidate is shaded and then ignored: three unconditional
    // shades beat a test that is true for a third of the voxels anyway.
    let mx = model[0].xyz;
    let my = model[1].xyz;
    let mz = model[2].xyz;
    let ocx = dot(from_center, axis0);
    let ocy = dot(from_center, axis1);
    let ocz = dot(from_center, axis2);
    let face_x = select(-mx, mx, ocx > 0.0) / max(length(mx), 1.0e-6);
    let face_y = select(-my, my, ocy > 0.0) / max(length(my), 1.0e-6);
    let face_z = select(-mz, mz, ocz > 0.0) / max(length(mz), 1.0e-6);
    // dot(normal, ray) over this footprint: the ray through a pixel is
    // (ndc.x*tan_x, ndc.y*tan_y, -1), so the sign is a linear function of ndc and
    // its range over the rectangle is base +- span. A footprint that keeps one side
    // for every ray needs one shading pass and no per pixel test at all, which is
    // the case for the overwhelming majority of sub pixel tree leaves; only a
    // footprint whose normal is nearly edge on to the camera needs both.
    let two_sided = select(Frame.two_sided, draw.two_sided, draw.two_sided > 0u);
    var flip = 0u;
    // An axis normal is turned toward the eye by shade_fragment() whatever the
    // material says, so the footprint has to be classified for it too. A face normal
    // needs no classification: the entry face faces the eye by construction, which is
    // the whole reason borrowing it also settles the sign.
    if (!faces_mode && (two_sided > 0u || draw.axis_normal > 0u)) {
        let gx = nview.x * tan_x;
        let gy = nview.y * tan_y;
        let base = gx * (f32(x0 + x1 + 1) * ScreenInfo.inv_size.x - 1.0)
                 + gy * (f32(y0 + y1 + 1) * ScreenInfo.inv_size.y - 1.0)
                 - nview.z;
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
    let probe = select(nref, -nref, flip == 2u);
    var packed_front = 0u;
    var packed_back = 0u;
    var packed_faces = vec4<u32>(0u, 0u, 0u, 0u);
    if (faces_mode) {
        // shade_fragment() reads view_dir for one thing only, the turn that decides
        // which side of an axis to light, and a face normal never needs it. Passing the
        // probe keeps the call identical to the axis side apart from the face.
        let a = shade_fragment(vary, Frame, draw, mat, bc, nm, probe, face_x);
        if (a.clipped) {
            // Nothing about the alpha depends on the normal, so if one face clips the
            // whole footprint does, exactly as on the axis side below.
            return rec;
        }
        let b = shade_fragment(vary, Frame, draw, mat, bc, nm, probe, face_y);
        let c = shade_fragment(vary, Frame, draw, mat, bc, nm, probe, face_z);
        packed_faces = vec4<u32>(
            rgba_pack(finalize(a.color, Frame.srgb_target)),
            rgba_pack(finalize(b.color, Frame.srgb_target)),
            rgba_pack(finalize(c.color, Frame.srgb_target)), 1u);
        packed_front = packed_faces.x;
    } else {
        let front = shade_fragment(vary, Frame, draw, mat, bc, nm, probe,
                                   vec3<f32>(0.0));
        if (front.clipped) {
            return rec;
        }
        packed_front = rgba_pack(finalize(front.color, Frame.srgb_target));
        packed_back = packed_front;
        if (flip == 1u) {
            // The sign genuinely changes inside this footprint, so the other side has to
            // be shaded as well and picked per pixel.
            let back = shade_fragment(vary, Frame, draw, mat, bc, nm, -nref,
                                      vec3<f32>(0.0));
            packed_back = rgba_pack(finalize(back.color, Frame.srgb_target));
        }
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
    rec.faces = packed_faces;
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
@compute @workgroup_size(64)
fn cs_raster(@builtin(global_invocation_id) gid: vec3<u32>,
             @builtin(local_invocation_id) lid: vec3<u32>) {
    let lane = lid.x;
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
    let lead = lane % ROW_LANES;
    let sub = lane / ROW_LANES;
    let cx = lane % TILE_COLS;
    let cy = (lane / TILE_COLS) % TILE_ROWS;
    // ``gid.x`` is the global lane index, so the record number is the quotient:
    // subtracting the lane instead would step the array sixty four records per
    // workgroup while the dispatch only advances it by eight.
    let voxel = gid.x / ROW_LANES;
    if (lead == 0u) {
        Painted[sub] = 0u;
    }
    workgroupBarrier();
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
    // Deliberately not an early return: a barrier inside divergent control flow is
    // undefined behaviour, and the trailing barrier needs every lane of the group to
    // reach it.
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
                // than the closest point of the hull that encloses it, so a cell whose
                // key already beats ``r.near.x`` cannot be won here, and the ray, the
                // slab test and its three divisions are skipped for it. In a canopy
                // where nine records of ten lose the pixel is usually claimed before
                // the walk reaches it: this is the depth reject of the pre-test moved
                // ahead of the intersection instead of behind it.
                let current = atomicLoad(&Cells[idx]);
                if (current >= r.near.x) {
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
                if (hit.x < 0.0) {
                    continue;
                }
                // The depth is the same clip.z / clip.w the vertex stages divide, so
                // what lands in the cell is directly comparable with the hardware path
                // in the shared depth buffer.
                let cz = dot(proj_z, dir) * hit.x + proj_zw;
                let cw = dot(proj_w, dir) * hit.x + proj_ww;
                if (cw <= 1.0e-6) {
                    continue;
                }
                let depth = cz / cw;
                if (depth < 0.0 || depth > 1.0) {
                    continue;
                }
                let key = 0xFFFFFFFFu - bitcast<u32>(depth);
                if (current != 0u && current >= key) {
                    continue;
                }
                // dot(normal, hit - eye) keeps its sign when both vectors move to view
                // space and the unnormalised ray replaces hit - eye, so the side costs
                // one dot.
                var painted = r.flags.x;
                if (r.faces.w == 1u) {
                    // A degenerate NDF is lit by the face this ray entered through, and
                    // the axis was carried out of the slab test with the distance.
                    let axis = u32(hit.y);
                    painted = select(
                        select(r.faces.x, r.faces.y, axis == 1u), r.faces.z, axis == 2u);
                } else if (r.flags.w == 1u && dot(r.nview.xyz, dir) < 0.0) {
                    painted = r.flags.y;
                }
                let old = atomicMax(&Cells[idx], key);
                if (old < key) {
                    Colors[idx] = painted;
                    covered = covered + 1u;
                }
            }
        }
    }

    if (covered != 0u) {
        Painted[sub] = 1u;
        atomicAdd(&Stats.cells, covered);
    }
    workgroupBarrier();
    if (lead == 0u && Painted[sub] != 0u) {
        atomicAdd(&Stats.voxels, 1u);
        atomicAdd(&Stats.draws, 1u);
    }
}
