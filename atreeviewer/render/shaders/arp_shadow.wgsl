// arp_shadow.wgsl -- the ARP shadow prepass, moment blur and probe (owner dev4).
//
// Include chain, fixed by SPEC section 14: arp_abi.wgsl, arp_lib_shadow_paint.wgsl, this
// file. The library contributes no bindings, so every @group/@binding below belongs to
// this pass alone and no other pass can collide with it.
//
// What it reads:
//   group 0   the ArpShadow block (dev4 packs it), the merged ArpDraw table and the
//             per pipeline scratch vec4, exactly as SPEC section 14 numbers them.
//   group 2   the draw's own material group, borrowed from the shipped library exactly as
//             arp_shade.wgsl binds it, for the alpha cutout and nothing else.
//   group 3   the shadow attachments themselves plus dev2's merged DrawParams rows,
//             which are the object -> world transforms the geometry needs.
//   group 4   the probe's storage output.
// What it writes:
//   shadow_depth (depth32float) for pcf and pcss, and shadow_moments (rg16float)
//   alongside it for vsm; the blur writes the moment pair again into the blurred
//   target; the probe writes an r32float field that nothing in a frame reads.
//
// The geometry is the SAME geometry the visibility pass rasterises: dev2's
// ArpDrawSet merged vertex buffer, merged index buffer and ArpDraw table, drawn range
// by range with the same DrawParams row that shading reads. One shadow caster list,
// one visibility list, so a shadow can never disagree with what is on screen -- the
// user's stated trade-off for ARP, recorded here so a reader finds it in the source.
// The cost is that a draw the visibility pass dropped (an unusable geometry buffer)
// also casts nothing, which is the right way for that failure to show.
//
// Alpha cutout IS applied here, and that is the whole reason group 2 exists. An earlier
// version of this file bound no material and said so: every leaf card cast its full
// rectangular silhouette, and a canopy of cards at any useful map resolution arrived on the
// floor as one black blob with hard edges and no sky holes, which is what a shadow of an
// opaque box looks like. See arp_shadow_clipped() for the rule and for the one case it cannot
// match -- a material row that declares no threshold of its own.
//
// The cutout is the second half of the story, not the first. The shipped tier D asset
// has has_vertex_colors off, so its leaf cards carry no vertex opacity -- but its
// foliage row IS a Megaplant row WITH a base color atlas (T_Yoshino_Cherry_01_Foliage_CA),
// and that atlas carries the silhouette in its alpha lane: measured over the shipped
// texture, 99.55% of texels sit at alpha <= 0.05 or >= 0.95 and 33.35% of the atlas is
// margin, alpha 0. The shading path renders that margin as opaque (see
// arp_shadow_clipped below for why the shadow path may not), which is what made the
// canopy read as a solid sheet of card rectangles: the blob was a rectangle union, not
// a leaf union. See the margin law at ARP_SHADOW_MARGIN_CLIP.
//
// Three modes, three variants, no runtime mode branch in the painting passes.
// shadow.py rewrites two module constants in this source before it compiles:
//
//   const ARP_SHADOW_FILTER: u32 = 0u | 1u | 2u;   // params.SHADOW_MODE_CODE
//   const ARP_SHADOW_TAPS: u32 = 4u | 8u | 16u | 32u;
//
// and picks the entry point that matches: pcf and pcss draw into a depth attachment
// with no colour target at all (fs_shadow_depth returns nothing, the fixed function
// depth test writes the map, so no frag_depth and no depth-clip-control feature is
// needed), and vsm draws the same triangles into a depth attachment plus an rg16float
// colour attachment through fs_shadow_moments. The blur pair only exists in the vsm
// variant. A pipeline cache keyed on (filter, taps) therefore holds one compiled
// variant per setting, and a slider that changes only a radius costs no compile.
//
// Why the blur is a render pass and not a compute pass: rg16float cannot be a storage
// texture under naga (SPEC section 0), so the moment map can be attached and sampled
// but never textureStore'd. Two fullscreen triangles, one per axis, is the separable
// blur that constraint allows.
//
// Why the probe exists: a depth32float texture cannot be copied to a buffer -- the
// format has no COPY_SRC in WebGPU -- so nothing downstream can read shadow_depth back
// on the CPU. The probe is that reader: one compute entry that evaluates the variant's
// filter over the map and stores a scalar into an r32float texture which CAN be
// copied. tests/test_advrender_shadow.py uses it for the analytic shadow direction and
// light leak assertions, and a frame that does not build the probe pipeline never pays
// for it.

// The merged vertex record, identical to mesh.wgsl's MeshVertex: eight 16 byte slots,
// stride 128, xyz of a vec4 for the three component attributes. Named apart because
// this file is compiled without common.wgsl in its chain and must not look like it
// shares that file's declarations.
struct ArpShadowVertex {
    @location(0) position: vec4<f32>,
    @location(1) normal: vec4<f32>,
    @location(2) tangent: vec4<f32>,
    @location(3) color: vec4<f32>,
    @location(4) uv0: vec4<f32>,
    @location(5) uv1: vec4<f32>,
    @location(6) uv2: vec4<f32>,
    @location(7) uv3: vec4<f32>,
};

struct ArpShadowVaryings {
    @builtin(position) position: vec4<f32>,
    @location(0) world: vec3<f32>,
    @location(1) normal: vec3<f32>,
    // The two lanes the cutout needs. ``alpha`` is the vertex colour A slot, which
    // ``ArpDraw.color_a_data`` says whether this record spends on opacity, and ``uv`` is the
    // stream's own uv0 -- the coordinate arp_shade.wgsl samples the base color map with, so
    // the same texel of the same leaf is what decides here and on screen.
    //
    // Both interpolate to the value the shading pass would read at the same surface point.
    // arp_shade.wgsl rebuilds its varyings from barycentrics of the unprojected world point,
    // and this pass lets the rasteriser interpolate: the light transform this file is drawn
    // with is the affine orthographic one ids.ortho_light_view_proj packs, and barycentric
    // coordinates are invariant under an affine map. A perspective light volume would break
    // that identity (interpolation is projective, not affine), which is a limit to state
    // before anyone reaches for one, not after.
    @location(2) alpha: f32,
    @location(3) uv: vec2<f32>,
};

struct ArpShadowBlurVaryings {
    @builtin(position) position: vec4<f32>,
    @location(0) uv: vec2<f32>,
};

@group(0) @binding(2) var<uniform> ArpShadowBlock: ArpShadow;
@group(0) @binding(4) var<storage, read> ArpDraws: array<ArpDraw>;
@group(0) @binding(5) var<uniform> ArpScratch: vec4<u32>;

// ---------------------------------------------------------------------------
// Group 2: the draw's own material, read for the cutout and nothing else
// ---------------------------------------------------------------------------
// The four slots materials_gpu.bind_group_layout builds, under names of this pass: the
// shipped group is bound per record exactly as arp_shade.wgsl binds it, which is what lets
// a leaf card lose the same holes in the map that it loses on screen. Only two of the four
// are read. The normal map is here because the group is the shipped one and a bind group
// cannot be bound a field at a time, and the sampler is here for the same reason: it is the
// object the library built, not one this pass picked.
//
// One Material record read as far as this pass needs, the way ArpShadowParamsRow mirrors a
// DrawParams row: the three lanes it reads by name and the rest as opaque vec4s, so the
// struct is the full 256 bytes and a record that changed width fails the binding instead of
// shifting base_color into alpha_clip. Lane numbers are common.wgsl's.
struct ArpShadowMaterial {
    base_color: vec4<f32>,           // f0..f3, lane 3 is the material's own opacity
    standard: vec4<f32>,             // f4 alpha_clip, f5 metallic, f6 roughness, f7 specular
    unread: array<vec4<f32>, 5>,     // f8..f27 controls and the two Megaplant blocks
    tail: vec4<f32>,                 // f28 ao_strength, f29 flags, f30 model, f31 spare
    reserved: array<vec4<f32>, 8>,   // f32..f63
};

// Four codes this pass has to know by number, because the file compiles without the regular
// library in its chain (SPEC 14) and the alternative is a literal inline. tests/
// test_advrender_shadow.py compares each one against the Python and the regular shader side
// it mirrors, which is the only thing that keeps a mirror honest across two files.
const ARP_SHADOW_A_DATA_OPACITY: u32 = 0u;      // common.wgsl A_DATA_OPACITY
const ARP_SHADOW_MODEL_LEAVES: u32 = 1u;        // common.wgsl MODEL_LEAVES
const ARP_SHADOW_MODEL_TRUNK: u32 = 2u;         // common.wgsl MODEL_TRUNK
const ARP_SHADOW_FLAG_BASE_COLOR_MAP: u32 = 2u; // common.wgsl FLAG_BASE_COLOR_MAP

// The margin law for Megaplant rows. A Megaplant row shades with alpha forced to 1 and
// ignores its alpha_clip lane by definition, so the only silhouette the reference asset's
// leaf cards have is the alpha lane of their base color atlas -- and that lane is a
// cutout mask: measured over the shipped T_Yoshino_Cherry_01_Foliage_CA, 99.55% of texels
// sit at alpha <= 0.05 or >= 0.95, 33.35% of the atlas is margin at alpha 0, and the
// partial band in between is 0.45%. On screen that margin renders opaque (the shading
// path never clips a Megaplant row), so the map is free to follow the atlas alone: the
// margin's holes in the map are holes the card genuinely has, plus a band the eye reads
// as edge. The number mirrors materials_gpu.DEFAULT_ALPHA_CLIP -- the same atlas played
// through the standard-material path would cut at exactly this threshold -- but it is NOT
// a second copy of the user knob: the shadow pass binds no frame block (a row's own
// alpha_clip still governs the standard rows below), so the constant is the one place the
// Megaplant margin threshold lives, and tests/test_advrender_shadow.py compares it
// against the Python constant to keep the mirror honest.
const ARP_SHADOW_MARGIN_CLIP: f32 = 0.333;

@group(2) @binding(0) var ShadowMapSampler: sampler;
@group(2) @binding(1) var ShadowBaseColorMap: texture_2d<f32>;
@group(2) @binding(2) var ShadowNormalMap: texture_2d<f32>;
@group(2) @binding(3) var<storage, read> ShadowMaterial: ArpShadowMaterial;

// Group 3 is this pass's inputs. 0 and 1 are the two maps, 2 is the blur's source (a
// view of either map, which is why the blur needs its own slot rather than reusing
// one), and 3 is dev2's merged DrawParams array -- the object -> world transforms the
// visibility pass also uses, so one cast list means one transform list. The row struct
// below mirrors only the matrix prefix and the record length; the remaining 64 bytes
// are held as opaque lanes so a stride change in geometry.pack_draw_params shows up as
// a size mismatch rather than as a silently wrong transform.
// One DrawParams row read as far as this pass needs: the object -> world matrix, in
// the four consecutive vec4 columns a WGSL mat4x4 occupies, plus the rest of the 128
// byte record held as opaque lanes so the array stride stays right. A partial struct
// without the tail would silently read row n+1's data as row n's, which is why the
// tail is here even though nothing reads it.
struct ArpShadowMatrix {
    c0: vec4<f32>,
    c1: vec4<f32>,
    c2: vec4<f32>,
    c3: vec4<f32>,
};

struct ArpShadowParamsRow {
    transform: ArpShadowMatrix,
    tail: array<u32, 16>,
};

@group(3) @binding(0) var ShadowDepthMap: texture_depth_2d;
@group(3) @binding(1) var ShadowMomentMap: texture_2d<f32>;
@group(3) @binding(2) var ShadowBlurSource: texture_2d<f32>;
@group(3) @binding(3) var<storage, read> ArpDrawParams: array<ArpShadowParamsRow>;

@group(4) @binding(0) var ShadowProbeOut: texture_storage_2d<r32float, write>;

// The two variant constants. shadow.py REWRITES the right hand side of each line
// before it compiles -- `set_variant_constants()` in that module -- so the source on
// disk stays a complete, compilable, pcf/16 tap module for the editor and the static
// tests, and every compiled module carries exactly one definition of each name. That
// is compile time specialisation without an include of its own and without WGSL
// `override`, which is the mechanism an editor would otherwise have to guess at.
const ARP_SHADOW_FILTER: u32 = ARP_SHADOW_PCF;
const ARP_SHADOW_TAPS: u32 = 16u;

// ---------------------------------------------------------------------------
// Geometry pass
// ---------------------------------------------------------------------------

// The material's cutout, decided per model class, because the two classes do not agree
// on where their silhouette lives.
//
// A standard row decides the way shade_fragment decides it and no other way: alpha is the
// material opacity, times the base color map's alpha when the material declares a map,
// times the vertex colour A lane when the record declares the lane is opacity rather than
// coverage or anisotropy; the threshold is the row's own when the row states one (0.0
// included, which is a legal "cut nothing"), and the frame's when the row is silent.
//
// A Megaplant row is the class the single-rule version got wrong by omission. The shading
// path forces such a row's alpha to 1 and ignores its alpha_clip lane by definition, so
// "mirror the shading rule" degenerated to "cut nothing" -- which is exactly what shipped,
// and what made the tier D canopy's shadow map a sheet: the leaf cards are full quads and
// every quad wrote its rectangle, so the ground blob was a rectangle union and every
// receiver under the near wall answered the floor. The silhouette such a row actually has
// is the alpha lane of its base color atlas (see ARP_SHADOW_MARGIN_CLIP for the
// measurement), so the map now follows that lane: texels at or above the margin clip
// stand, texels at zero are cut, and the thin partial band in between is dithered --
// arp_hash3 over the fragment's world position decides cut vs stand with expected kept
// coverage a, which is stochastic transparency at the raster: exact for the binary alpha
// the shipped atlas measures, unbiased in expectation for soft edges, and smoothed on the
// receiving end by the same PCF/PCSS/VSM kernels that already integrate the map. The
// dither needs no new binding, no uniform lane and no map format change, which is why it
// lives here rather than in the map's stored data.
//
// A Megaplant row WITHOUT a declared base color map keeps the old answer -- cut nothing.
// It has no atlas lane to follow, its silhouette is its geometry, and cutting it would be
// a guess this pass has no measurement to back.
//
// The one place the standard rule still cannot agree with shade_fragment is the silent
// threshold: this pass binds no frame block, so a silent standard row is answered here as
// "cut nothing" rather than as the frame threshold. That is the conservative direction --
// a shadow can end up a shade denser than the holes on screen, never a shade lighter,
// which is the failure a bias too small to bridge one texel also produces and the one
// shadow.bias exists to move. The stage cannot see that row -- the frame context carries
// no material table, so nothing on the Python side reads a threshold this pass binds
// blind -- and it does not claim to. What advrender/shadow.py does report is the case it
// can see: a caster row that carries no material group at all, which arrives here as the
// stand-in row and is named in notes().
//
// Returns true for a fragment that stands on the part of the card the material cuts away.
fn arp_shadow_clipped(in: ArpShadowVaryings) -> bool {
    let record = ArpDraws[ArpScratch.x];
    let model = bitcast<u32>(ShadowMaterial.tail.z);
    let flags = bitcast<u32>(ShadowMaterial.tail.y);
    let has_map = (flags & ARP_SHADOW_FLAG_BASE_COLOR_MAP) != 0u;

    // Level 0 rather than the frame's mip, for both classes: the prepass has no frame
    // block to read a bias from, and the unblurred texel is the hole as the artist cut
    // it. A mip level chosen for the camera would also be a mip chosen for a surface the
    // light sees at an entirely different rate.
    if (model == ARP_SHADOW_MODEL_LEAVES || model == ARP_SHADOW_MODEL_TRUNK) {
        if (!has_map) {
            return false;
        }
        let a = textureSampleLevel(ShadowBaseColorMap, ShadowMapSampler, in.uv, 0.0).a;
        if (a >= ARP_SHADOW_MARGIN_CLIP) {
            return false;
        }
        if (a <= 0.0) {
            return true;
        }
        // The partial band, dithered. The hash is over the world position, so the same
        // leaf point answers the same way from every texel it lands on, and two cards
        // sharing a point share the decision instead of double-counting coverage.
        return arp_hash3(in.world.x, in.world.y, in.world.z) > a;
    }

    var alpha = ShadowMaterial.base_color.a;
    if (has_map) {
        alpha *= textureSampleLevel(ShadowBaseColorMap, ShadowMapSampler, in.uv, 0.0).a;
    }
    if ((record.flags & ARP_FLAG_HAS_COLOR) != 0u
        && record.color_a_data == ARP_SHADOW_A_DATA_OPACITY) {
        alpha *= in.alpha;
    }
    let clip = ShadowMaterial.standard.x;
    if (clip < 0.0) {
        return false;
    }
    return alpha < clip;
}

// Scratch lane 0 is the index of this draw's ArpDraw record, which is why every draw
// gets its own bind group and no per draw uniform is needed.
@vertex
fn vs_shadow_geometry(in: ArpShadowVertex) -> ArpShadowVaryings {
    let record = ArpDraws[ArpScratch.x];
    let row = ArpDrawParams[record.params_row].transform;
    let transform = mat4x4<f32>(row.c0, row.c1, row.c2, row.c3);
    let world = transform * vec4<f32>(in.position.xyz, 1.0);
    var out: ArpShadowVaryings;
    out.world = world.xyz;
    out.normal = (transform * vec4<f32>(in.normal.xyz, 0.0)).xyz;
    out.alpha = in.color.a;
    out.uv = in.uv0.xy;
    // @builtin(position) written by a vertex stage is the clip position, so the fixed
    // function clip and depth test run on the light projection directly. An
    // orthographic volume leaves w at 1, which is what makes the interpolated
    // position.z in the fragment stage the window depth with no divide to undo.
    out.position = ArpShadowBlock.light_view_proj * world;
    return out;
}

// pcf and pcss: the map is the depth buffer and nothing else. Returning nothing is
// legal here because the pipeline that runs this entry point has no colour target;
// the depth attachment gets what the rasteriser already computed.
@fragment
fn fs_shadow_depth(in: ArpShadowVaryings) {
    // The cut first: a fragment that stands in a hole the material cuts away writes no depth,
    // so the light reaches the floor through it. This is the whole reason the prepass binds a
    // material group; without it a leaf card casts a rectangle.
    if (arp_shadow_clipped(in)) {
        discard;
    }
    // A fragment stage with no output still has to exist for wgpu to accept a
    // pipeline with a fragment state, and the arguments above keep the varyings
    // readable for a future pass that wants to write something here.
    _ = in;
}

// vsm: the same triangles, this time recording (d, d*d) into the moment map. The
// depth attachment is still written, so the depth test is what discards the farther
// of two overlapping casters and the moments are the nearest surface's.
@fragment
fn fs_shadow_moments(in: ArpShadowVaryings) -> @location(0) vec2<f32> {
    // The same cut as the depth pass, or the two filters of one frame disagree about which
    // fragments exist and switching shadow.filter changes the silhouette as well as the softness.
    if (arp_shadow_clipped(in)) {
        discard;
    }
    return arp_shadow_moments_of(in.position.z);
}

// ---------------------------------------------------------------------------
// Separable moment blur (vsm variant only)
// ---------------------------------------------------------------------------

// A fullscreen triangle, no vertex buffer: the position is derived from the vertex
// index, which is the only way to cover an attachment without a buffer in a pass that
// already binds everything else it needs.
@vertex
fn vs_shadow_fullscreen(@builtin(vertex_index) vertex_index: u32) -> ArpShadowBlurVaryings {
    // The one triangle that covers a viewport from three vertices: (-1,-1), (3,-1)
    // and (-1,3), whose intersection with the clip cube is the full screen.
    let x = f32((vertex_index & 1u) * 4u) - 1.0;
    let y = f32((vertex_index & 2u) * 2u) - 1.0;
    var out: ArpShadowBlurVaryings;
    out.position = vec4<f32>(x, y, 0.0, 1.0);
    out.uv = vec2<f32>((x + 1.0) * 0.5, 1.0 - (y + 1.0) * 0.5);
    return out;
}

// Scratch: lane 0 is the axis (0 = row, 1 = column), lane 1 the radius as f32 bits and
// lane 2 the tap count. All three are per dispatch, so one bind group serves a whole
// pass and neither a uniform rewrite nor a second pipeline is needed.
@fragment
fn fs_shadow_blur(in: ArpShadowBlurVaryings) -> @location(0) vec2<f32> {
    let dims = vec2<f32>(textureDimensions(ShadowBlurSource));
    let coord = vec2i(floor(in.uv * dims));
    let axis = select(vec2<f32>(0.0, 1.0), vec2<f32>(1.0, 0.0), ArpScratch.x == 0u);
    let radius = bitcast<f32>(ArpScratch.y);
    return arp_shadow_blur_axis(ShadowBlurSource, coord, radius, axis, ARP_SHADOW_TAPS);
}

// ---------------------------------------------------------------------------
// Readback and probes (validation, not part of a frame)
// ---------------------------------------------------------------------------

// Depth readback: the shadow map copied into an r32float field. A depth32float texture
// has no COPY_SRC in WebGPU, so this is the only way any of the map's contents can
// reach the CPU, and the analytic assertions in tests/test_advrender_shadow.py project
// known world points into these texels to check the shadow fell on the expected side.
@compute
@workgroup_size(8, 8, 1)
fn cs_shadow_copy(@builtin(global_invocation_id) gid: vec3<u32>) {
    let dims = vec2i(textureDimensions(ShadowDepthMap));
    if (gid.x >= u32(dims.x) || gid.y >= u32(dims.y)) {
        return;
    }
    let coord = vec2i(gid.xy);
    textureStore(ShadowProbeOut, coord, vec4<f32>(arp_shadow_store(ShadowDepthMap, coord), 0.0, 0.0, 1.0));
}

// Acne readback: arp_shadow_self_shadow() over the whole map. Scratch lane 0 is the
// filter radius as f32 bits and lane 1 the tap count override (0 = the variant's own).
// The output is 1.0 minus the visibility, so a larger number is a worse self shadow,
// which is the direction the bias sweep asserts on.
@compute
@workgroup_size(8, 8, 1)
fn cs_shadow_acne(@builtin(global_invocation_id) gid: vec3<u32>) {
    let dims = vec2i(textureDimensions(ShadowDepthMap));
    if (gid.x >= u32(dims.x) || gid.y >= u32(dims.y)) {
        return;
    }
    let coord = vec2i(gid.xy);
    let radius = bitcast<f32>(ArpScratch.x);
    let taps = select(ARP_SHADOW_TAPS, ArpScratch.y, ArpScratch.y > 0u);
    let visibility = arp_shadow_self_shadow(ShadowDepthMap, ArpShadowBlock, coord, radius, taps);
    textureStore(ShadowProbeOut, coord, vec4<f32>(1.0 - visibility, 0.0, 0.0, 1.0));
}

// One texel of the map, filtered against one receiver depth. Scratch: lane 0 the
// receiver window depth as f32 bits, lane 1 the filter radius, lane 2 the variance
// floor and lane 3 the variance ceiling; the tap count is the folded variant constant.
// A flat receiver is the honest shape for this entry because the pass that knows a
// per texel receiver depth and normal is the shading pass, and that one samples the
// library directly.
@compute
@workgroup_size(8, 8, 1)
fn cs_shadow_probe(@builtin(global_invocation_id) gid: vec3<u32>) {
    let dims = vec2i(textureDimensions(ShadowDepthMap));
    if (gid.x >= u32(dims.x) || gid.y >= u32(dims.y)) {
        return;
    }
    let receiver = bitcast<f32>(ArpScratch.x);
    let radius = bitcast<f32>(ArpScratch.y);
    let min_variance = bitcast<f32>(ArpScratch.z);
    let max_variance = bitcast<f32>(ArpScratch.w);
    let centre = (vec2<f32>(f32(gid.x), f32(gid.y)) + vec2<f32>(0.5, 0.5)) / vec2<f32>(dims);
    var visibility = 1.0;
    if (ARP_SHADOW_FILTER == ARP_SHADOW_VSM) {
        let moments = arp_shadow_moment_load(ShadowMomentMap, vec2i(gid.xy));
        // One texel is one sample, so the nearest caster depth of this window is the stored mean
        // and the probe prices the same law the shading pass shades with, over a smaller window.
        visibility = arp_shadow_vsm_visibility(moments, moments.x, receiver, min_variance,
                                               max_variance);
    } else if (ARP_SHADOW_FILTER == ARP_SHADOW_PCSS) {
        visibility = arp_shadow_pcss(
            ShadowDepthMap,
            ArpShadowBlock.light_view_proj,
            vec3<f32>(centre, receiver),
            radius,
            ARP_SHADOW_TAPS,
            1.0
        );
    } else {
        visibility = arp_shadow_pcf(ShadowDepthMap, vec3<f32>(centre, receiver), radius, ARP_SHADOW_TAPS);
    }
    textureStore(ShadowProbeOut, vec2i(gid.xy), vec4<f32>(visibility, 0.0, 0.0, 1.0));
}
