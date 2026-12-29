// arp_shade.wgsl -- the ARP deferred shading pass (owner dev3, SPEC 5 step 5, SPEC 14).
//
// Reads   g0 b0 ArpCamera, b1 ArpParams, b2 ArpShadow, b4 array<ArpDraw>,
//         b5 the pass scratch vec4<u32> whose x lane is the draw id this call shades.
//         g1 b0 the renderer's own FrameUniform, bound from the reused _frame_group.
//         g2 the reused MaterialLibrary bind group: b0 sampler, b1 base colour map,
//         b2 normal map, b3 the Material row. One bind group per draw, taken straight
//         off the shipped draw record, so a material evaluates here exactly as it does
//         in mesh.wgsl and fs_main -- there is no second implementation to drift.
//         g3 b0 visibility, b1 depth, b2 shadow depth, b3 shadow moments, b4 the
//         clamp-to-edge filtering sampler (for the depth map alone: rg16float moments
//         are not float filterable, so dev4 reads them with textureLoad, see the
//         contract below), b5 the merged DrawParams rows as array<DrawParams>, b6 the
//         merged u32 index list, b7 the merged vertex records -- the last three being
//         dev2's ArpDrawSet buffers.
// Writes  the hdr attachment (rgba16float) with vec4(linear radiance, 1.0).
// Writes  NOTHING else: not the visibility id, not the depth, not the AO slots, which
//         dev5 composites over the top of this buffer in SPEC 5 step 7.
//
// Include chain (SPEC 14): arp_abi.wgsl, arp_lib_shadow.wgsl, common.wgsl, this file.
//
// ---------------------------------------------------------------------------
// What dev3 needs from dev4's arp_lib_shadow.wgsl (the main agent aligns these)
// ---------------------------------------------------------------------------
// Exactly ONE function, named and typed as below, returning a unit visibility term:
//
//   fn arp_shadow_visibility(
//       shadow: ArpShadow,               // g0 b2 content, passed by value
//       params: ArpParams,               // g0 b1 content, passed by value
//       depth_map: texture_depth_2d,     // targets.shadow_depth view
//       moments: texture_2d<f32>,        // targets.shadow_moments or the blurred twin
//       map_sampler: sampler,            // clamp to edge, filtering, not a comparison
//       world: vec3<f32>,                // the surface point, ARP jittered frame
//       normal: vec3<f32>) -> f32        // the surface world normal, unit length
//
// Contract on that return value:
//   * 1.0 when params.shadow_enable == 0u, without reading a texture. "Off" and "never
//     ran" must land on the same bits, which is SPEC 5.4's rule for every term.
//   * 1.0 when the point is outside the map or outside shadow.fade's far end.
//   * [0, 1], never NaN, for any finite world/normal, including a point behind the
//     light: this pass multiplies it straight into a radiance and stores it.
//   * It dispatches on params.shadow_mode over ARP_SHADOW_PCF / _PCSS / _VSM itself;
//     arp_shade.wgsl passes no mode argument and keeps no shadow code of its own.
//   * The library declares NO @group/@binding and NO entry point (SPEC 14), and it is
//     concatenated BEFORE common.wgsl, so it must not name a common.wgsl symbol:
//     FrameUniform, DrawParams, Material, Varyings, srgb_to_linear, finalize,
//     tangent_frame and material_eval are all invisible to it at that point.
//   * It must reach the map with textureLoad or textureSampleLevel. textureGather and
//     texture atomic ops are not available on this naga build (SPEC 0), and a bare
//     textureSample has no implicit derivatives here: a full-screen fragment that
//     samples without an explicit LOD gets undefined mip selection, which is exactly
//     the non-determinism the pixel gate cannot reproduce.
//   * The moments argument reaches it by textureLoad ONLY. SPEC 5.1 makes
//     shadow_moments rg16float, which is not a float-filterable format, so raster.py
//     declares that binding unfilterable-float and a textureSampleLevel of it through
//     map_sampler would fail pipeline creation, not shading. depth_map is depth32float,
//     which is filterable, so map_sampler (filtering, clamp to edge) is for it alone.
// If dev4 lands a different spelling, the merge point is this one call site, below.
//
// ---------------------------------------------------------------------------
// Why the fragment rebuilds the triangle instead of interpolating it
// ---------------------------------------------------------------------------
// A deferred pass has no varyings: one full-screen triangle covers texels written by
// many different draws. So the visibility texel is resolved back to its surface:
// draw id -> ArpDraw -> the primitive's three slots inside this record's range -> the
// three vertex records -> barycentric weights from the world position the depth buffer
// gives back.
// Both rasters name the primitive the same way. arp_mesh.wgsl derives it as
// prim_base + slot / 3u over the same index list; the indexed arm that draws today --
// arp_mesh_indexed.wgsl, reached by draw_indexed from the visibility stage -- reads it
// as prim_base + @builtin(primitive_index). Either way this is the same triangle, not a
// re-derivation of it, and the subtraction of prim_base at the read-back is what turns
// that shared name back into the draw-local slot both helpers index by.
//
// The weights come from the unprojected point rather than from the rasterizer, so they
// are only as good as the depth buffer's precision: a texel on a steep surface lands a
// float32 epsilon off the plane and the weights inherit it. That is the cost of not
// storing attributes, and it buys the one raster that serves every material.
//
// A full-screen triangle has no implicit gradients, so EVERY texture read here is
// either a textureLoad with an integer coordinate or a textureSampleLevel with an
// explicit LOD -- which is also what mesh.wgsl does, at f32(Frame.mip).
//
// ---------------------------------------------------------------------------
// Colour space, which is where a deferred pass goes wrong
// ---------------------------------------------------------------------------
// material_eval's surface is linear (common.wgsl documents it and re-encodes with
// linear_to_srgb on the way out to the shipped channels). ArpParams carries the light
// and ground colours display-referred. So this pass linearizes the light colours, keeps
// the surface linear, multiplies by the shadow term in LINEAR space, and writes linear
// radiance to the float attachment: SPEC 13's "multiply AO and shadow on the linear HDR,
// never on a display-space value". Nothing here calls finalize(): the tone map and the
// display encode are SPEC 5 step 9 and they own the last conversion. The clamp that
// finalize would apply is deliberately absent -- an rgba16float target exists so a
// clipped highlight survives into the tone map.
//
// shade_fragment is called with a copy of the frame whose channel is CH_WORLD_NORMAL,
// which deviates from SPEC 4's literal "channel = 0u" and is deliberate: channel 0 is
// an attribute channel, and shade_fragment only runs the alpha clip test on a material
// channel (common.wgsl, is_material_channel). With channel 0 the clip would never
// fire, so SPEC 5 step 5's "alpha clip" would have no owner, and alpha would be forced
// to 1 by the attribute-channel rule. CH_WORLD_NORMAL is the one material channel that
// returns the vector ARP actually needs -- the two-sided turn, the axis/NDF visible
// normal and the tangent-frame normal-map perturbation, all of them resolved by the
// shipped code rather than restated here -- and it comes back as color.rgb * 0.5 + 0.5,
// which arp_shade_asset decodes. The srgb_target lane is still zeroed, because ARP
// never writes a display-space byte from this pass.
//
// ---------------------------------------------------------------------------
// What this pass cannot do yet, and where it shows up
// ---------------------------------------------------------------------------
// * An alpha clipped quad occludes the surface behind it in the visibility raster,
//   which binds no material and so cannot run the clip test. The quad's texels survive
//   the raster, get clipped here, and go back to the clear value: a hole instead of the
//   background surface. Measured on the tier D cherry at 1280x720 with the AA chain inert
//   (tools/arp_visual_check.py rows mesh_off and aa_inert, a texel called black when
//   max(r,g,b) <= 8): the shipped frame has 258 such texels, this frame has 422, and 419
//   of those are not dark in the shipped frame at all -- 370 of them are single texels
//   with no dark neighbour, lying inside the canopy on the petals, not on the silhouette
//   and not in a ground shadow, because the preset has no ground. The clipped SET is not
//   larger than the shipped one: same FrameUniform alpha_clip, the shipped record's own
//   material group, same mip, so a texel clips here exactly when mesh.wgsl clips it. The
//   difference is the consequence. The forward pass discards and whatever already stands
//   behind the fragment -- another card, or the sky -- is what the pixel shows; here the
//   visibility raster committed this card's depth, so the discard falls to the opaque
//   black HDR clear and the composite still reads the texel as covered geometry. The fix
//   is an alpha-aware visibility pass, in arp_mesh.wgsl and the raster's visibility stage:
//   a texel the material would clip must not be committed to visibility at all. Requested
//   of dev1 in cache/handoff/dev1.md; nothing this pass does can reach it, because by the
//   time this shader runs the depth behind the hole is already gone.
// * No motion vectors: SPEC 5 gives TAA the previous frame's view_proj, so a moving
//   camera reprojects the whole buffer, which is dev5's problem, not this one.
// * The ground has no material row, so it is lit with two constants instead of a table
//   entry (see ARP_GROUND_ROUGHNESS), and ground.color is its albedo.

struct ArpShadeVarying {
    @builtin(position) clip: vec4<f32>,
};

@group(0) @binding(0) var<uniform> arp_camera: ArpCamera;
@group(0) @binding(1) var<uniform> arp_params: ArpParams;
@group(0) @binding(2) var<uniform> arp_shadow_block: ArpShadow;
@group(0) @binding(4) var<storage, read> arp_draws: array<ArpDraw>;
@group(0) @binding(5) var<uniform> arp_scratch: vec4<u32>;

@group(1) @binding(0) var<uniform> Frame: FrameUniform;

@group(2) @binding(0) var MapSampler: sampler;
@group(2) @binding(1) var BaseColorMap: texture_2d<f32>;
@group(2) @binding(2) var NormalMap: texture_2d<f32>;
@group(2) @binding(3) var<storage, read> Mat: Material;

@group(3) @binding(0) var arp_visibility: texture_2d<u32>;
@group(3) @binding(1) var arp_depth: texture_depth_2d;
@group(3) @binding(2) var arp_shadow_depth: texture_depth_2d;
@group(3) @binding(3) var arp_shadow_moments: texture_2d<f32>;
@group(3) @binding(4) var arp_shadow_sampler: sampler;
@group(3) @binding(5) var<storage, read> arp_draw_params: array<DrawParams>;
@group(3) @binding(6) var<storage, read> arp_indices: array<u32>;
@group(3) @binding(7) var<storage, read> arp_vertices: array<vec4<f32>>;

// One vertex record is eight 16 byte vec4 slots, the layout mesh.wgsl documents and
// geometry.VERTEX_STRIDE packs. Same names, same order, same transform rules.
const ARP_SHADE_VERTEX_VEC4S: u32 = 8u;

// The analytic ground has no material row, so these two stand in for the sliders a
// table entry would carry. A dielectric floor: non metallic, a 4 percent F0 scaled by
// the same specular multiplier the standard model reads, and a mid roughness that
// keeps a wet look out of the default picture. params.py owns ground.color and owns
// nothing else about the surface, so the pair is frozen here rather than exposed.
const ARP_GROUND_ROUGHNESS: f32 = 0.65;
const ARP_GROUND_SPECULAR: f32 = 1.0;

// The two halves of the ambient hemisphere, as gains around the one value the parameter
// carries. light.ambient is the sky -- params.py says so in its own words -- and a
// surface that tilts away from the sky sees the ground instead, which returns less light.
// The pair is centred so that a surface exactly on the horizon (n.y == 0) keeps the flat
// value: the split moves the ambient between the two halves of the normal population and
// does not add any of its own. That is deliberate and it is load bearing twice over. The
// default rig's levels were calibrated against a flat ambient (see the block above
// ARP_PARAMS in params.py), and arp_post.wgsl's ambient share estimator is derived from
// this pass writing "albedo * (ndl * radiance + ambient)"; a centred pair leaves both
// readings true at the horizon, which is where most of a canopy's texels sit.
const ARP_AMBIENT_SKY_GAIN: f32 = 1.4;
const ARP_AMBIENT_GROUND_GAIN: f32 = 0.6;

// Megaplant's back scattering lobe: the power and the shape are the reference's own
// translucency defaults, and the material's strength and colour are already inside
// surf.subsurface_color, which eval_megaplant_trunk and eval_standard both leave at
// zero. So the term is self gating and costs nothing on a surface that has no
// translucency to show, which is what lets the shipped cube and bark arms stay put.
const ARP_TRANSMIT_POWER: f32 = 2.8;
// How much of the shadow term a transmitted ray obeys. Light that reaches the eye
// through a leaf has crossed the leaf's own interior, so the occlusion of the entry side
// softens it rather than switching it off: at a half leak a fully shaded leaf keeps half
// its glow, which is the difference between a canopy that reads as dense foliage and one
// that reads as a silhouette cut out of the sky.
const ARP_TRANSMIT_SHADOW_LEAK: f32 = 0.5;
// The sky reaching the eye through a leaf too, at the same half the first version used
// inline. Weaker than the direct lobe because it arrives from every direction at once.
const ARP_TRANSMIT_AMBIENT: f32 = 0.5;

// One vertex of the triangle the visibility texel named, in world space, after the
// same per vertex transform mesh.wgsl's vs_main applies.
struct ArpSurfaceVertex {
    world: vec3<f32>,
    normal: vec3<f32>,
    tangent: vec4<f32>,
    color: vec4<f32>,
    uv0: vec2<f32>,
    uv1: vec2<f32>,
    uv2: vec2<f32>,
    uv3: vec2<f32>,
};

// The three attribute records of one primitive, fetched the way arp_mesh.wgsl fetches
// its position: arp_indices holds geometry-local indices, so the merged record is
// (vertex_base + local) * 8 + slot. Changing that here without changing arp_mesh.wgsl
// would shade a different triangle than the one the raster wrote the id for.
fn arp_shade_load_vertex(draw: ArpDraw, params: DrawParams, slot: u32) -> ArpSurfaceVertex {
    let local = arp_indices[draw.index_base + slot];
    let base = (draw.vertex_base + local) * ARP_SHADE_VERTEX_VEC4S;
    let m = params.transform;
    var v: ArpSurfaceVertex;
    v.world = (m * vec4<f32>(arp_vertices[base].xyz, 1.0)).xyz;
    v.normal = (m * vec4<f32>(arp_vertices[base + 1u].xyz, 0.0)).xyz;
    // mesh.wgsl normalizes the tangent per vertex, before the interpolation, and
    // passes a zero vector through untouched because normalize() of zero is undefined.
    let tangent_world = (m * vec4<f32>(arp_vertices[base + 2u].xyz, 0.0)).xyz;
    var tangent_xyz = vec3<f32>(0.0, 0.0, 0.0);
    if (dot(tangent_world, tangent_world) > 1.0e-12) {
        tangent_xyz = normalize(tangent_world);
    }
    v.tangent = vec4<f32>(tangent_xyz, arp_vertices[base + 2u].w);
    v.color = arp_vertices[base + 3u];
    v.uv0 = arp_vertices[base + 4u].xy;
    v.uv1 = arp_vertices[base + 5u].xy;
    v.uv2 = arp_vertices[base + 6u].xy;
    v.uv3 = arp_vertices[base + 7u].xy;
    return v;
}

// Weights of a point on (or a rounding step off) the triangle p0 p1 p2, by the
// projected dot product form: it needs no cross product, no dominant axis choice and
// no area sign, and it degrades to a clamp rather than to a NaN on a sliver.
fn arp_shade_barycentric(p0: vec3<f32>, p1: vec3<f32>, p2: vec3<f32>, p: vec3<f32>) -> vec3<f32> {
    let e0 = p1 - p0;
    let e1 = p2 - p0;
    let e2 = p - p0;
    let d00 = dot(e0, e0);
    let d01 = dot(e0, e1);
    let d11 = dot(e1, e1);
    let d20 = dot(e2, e0);
    let d21 = dot(e2, e1);
    let denom = d00 * d11 - d01 * d01;
    // A degenerate triangle has no weights. Falling back to the first vertex keeps the
    // attributes finite, which is what the shipped channels would rather show than a
    // NaN, and the visibility raster cannot leave a degenerate triangle covering a
    // texel in the first place: it has no area to cover.
    if (abs(denom) < 1.0e-12) {
        return vec3<f32>(1.0, 0.0, 0.0);
    }
    let inv = 1.0 / denom;
    let w1 = (d11 * d20 - d01 * d21) * inv;
    let w2 = (d00 * d21 - d01 * d20) * inv;
    return vec3<f32>(1.0 - w1 - w2, w1, w2);
}

fn arp_shade_mix3(a: f32, b: f32, c: f32, w: vec3<f32>) -> f32 {
    return a * w.x + b * w.y + c * w.z;
}

fn arp_shade_mix3v3(a: vec3<f32>, b: vec3<f32>, c: vec3<f32>, w: vec3<f32>) -> vec3<f32> {
    return a * w.x + b * w.y + c * w.z;
}

fn arp_shade_mix2(a: vec2<f32>, b: vec2<f32>, c: vec2<f32>, w: vec3<f32>) -> vec2<f32> {
    return a * w.x + b * w.y + c * w.z;
}

// The indirect half of the rig: the sky above the horizon and the ground below it, as
// the two centred gains documented beside their constants. Its own function because the
// ground branch and the asset branch differ in their normal and nowhere else, and a second
// copy of the mix is how the two would drift.
fn arp_shade_ambient_irradiance(n: vec3<f32>) -> vec3<f32> {
    let sky = srgb_to_linear(arp_params.light_ambient.rgb)
        * max(arp_params.light_ambient_intensity, 0.0);
    let up = clamp(n.y * 0.5 + 0.5, 0.0, 1.0);
    return sky * mix(ARP_AMBIENT_GROUND_GAIN, ARP_AMBIENT_SKY_GAIN, up);
}

// ARP's own light. common.wgsl has no BRDF at all -- shade_fragment is a channel
// dispatcher, and the shipped pipeline is unlit by contract -- so the direct and
// ambient terms ARP stores in the HDR buffer live here, and only here. The surface
// scalars, the tangent frame and the alpha decision still come from common.wgsl, which
// is the part that must not be restated.
//
//   surf     material_eval's linear surface (or the ground's stand-in above)
//   normal   the world normal shade_fragment resolved, unit length
//   view_dir normalize(world - eye), the same direction mesh.wgsl hands shade_fragment
//   shadow   arp_shadow_visibility's term, applied to the direct light only
//
// Which normal arrives here is the double sided question, and the answer is deliberate.
// shade_fragment turns a two sided material to face the camera -- row 0 of the shipped
// tier D asset is double_sided, and every leaf card is drawn from both sides -- so the
// vector this function gets is the outward normal of the SIDE THE EYE SEES, not of the
// side the bake happened to write. For a two sided surface that is the correct shading
// normal rather than a headlight: the visible side is a real face with a real outward
// normal, and turning it is what stops a leaf whose back faces the sun from being lit as
// though its front did. What the turn does lose is the far side, and the far side is
// where a thin leaf gets most of its light, so the transmission term below rebuilds it as
// -n instead of trusting n to carry a sign the dispatcher already spent.
//
// Three consequences, each one a defect this function used to have:
//
// * The back scattering lobe is its own geometry. The first version summed the subsurface
//   colour into the same bracket the Lambert factor multiplied, so it gated a term that
//   peaks at ndl == 0 by ndl itself: a backlit canopy went dark exactly when transmission
//   is the whole story, and the dark side of a two sided leaf fell back to the ambient
//   alone. The lobe now owns its own direction test.
// * Ambient is a hemisphere, not a fill. A flat ambient is base colour times a constant,
//   which is the one term in the model that cannot show a direction, and at the shipped
//   ambient default it carried a third of the frame. That is what made the canopy read as
//   the unlit base_colour channel with extra steps.
// * The direct term stays a hard Lambert. The softening a real canopy needs comes from the
//   two terms beside it, not from a wrapped diffuse, which would spend the very contrast
//   the light direction is being asked to demonstrate.
fn arp_shade_light(surf: MegaplantSurface, normal: vec3<f32>, view_dir: vec3<f32>,
                   shadow: f32) -> vec3<f32> {
    let ldir = normalize(arp_params.light_dir.xyz);
    let radiance = srgb_to_linear(arp_params.light_color.rgb)
        * max(arp_params.light_intensity, 0.0);

    let n = normalize(normal);
    let v = -normalize(view_dir);
    let ndl = max(dot(n, ldir), 0.0);
    let ndv = max(dot(n, v), 1.0e-4);
    let h = normalize(ldir + v);
    let ndh = max(dot(n, h), 0.0);
    let hdv = max(dot(h, v), 0.0);

    let metallic = clamp(surf.metallic, 0.0, 1.0);
    let rough = clamp(surf.roughness, 0.04, 1.0);
    // The material's specular slider is the dielectric F0 multiplier, exactly the
    // reading the trunk and leaves models document for that field.
    let f0 = mix(vec3<f32>(0.04 * max(surf.specular, 0.0)), surf.base_color,
                 vec3<f32>(metallic));

    // Trowbridge-Reitz GGX with Schlick Fresnel and the Smith Schlick approximation.
    // Chosen because every term is a few FMAs and none of it needs a lookup table, and
    // because it is the same lobe family the reference materials are authored against.
    let a2 = rough * rough;
    let nh2 = ndh * ndh * (a2 - 1.0) + 1.0;
    let d = a2 / max(3.14159265 * nh2 * nh2, 1.0e-6);
    let k = a2 * 0.5;
    let g = 0.25 / max((ndv * (1.0 - k) + k) * (ndl * (1.0 - k) + k), 1.0e-6);
    let fresnel = f0 + (vec3<f32>(1.0) - f0) * pow(1.0 - hdv, 5.0);
    let spec = fresnel * d * g;

    let diffuse = surf.base_color * (vec3<f32>(1.0) - fresnel) * (1.0 - metallic);
    let sh = clamp(shadow, 0.0, 1.0);

    // Megaplant's back scattering, in the reference's own half vector form: the light
    // enters through the far side, so the lobe axis is that side's normal added to the
    // direction the light travels, which is (n - ldir) once n is the visible side's. It
    // peaks with the sun behind the leaf and the eye in front of it, and it falls to zero
    // on the lit side, where the Lambert term already answers. The length test comes
    // before the normalize because n == ldir is the coincident case, and normalize of a
    // zero vector is the NaN this pass would otherwise store into the HDR buffer.
    let axis = n - ldir;
    let axis_len2 = dot(axis, axis);
    var back = 0.0;
    if (axis_len2 > 1.0e-6) {
        // 1.0 / sqrt rather than inversesqrt: this naga build has no inversesqrt, the
        // same short list that already rules out textureGather (SPEC 0).
        let facing = dot(v, axis) / sqrt(axis_len2);
        back = pow(max(facing, 0.0), ARP_TRANSMIT_POWER);
    }

    let irradiance = arp_shade_ambient_irradiance(n);
    let direct = (diffuse + spec) * radiance * ndl * sh;
    let transmit = surf.subsurface_color * radiance * back
        * mix(vec3<f32>(sh), vec3<f32>(1.0), vec3<f32>(ARP_TRANSMIT_SHADOW_LEAK));
    let indirect = (diffuse + surf.subsurface_color * ARP_TRANSMIT_AMBIENT)
        * irradiance * clamp(surf.ao, 0.0, 1.0);
    return direct + transmit + indirect;
}

// A texel the visibility raster wrote for the draw this call is shading.
fn arp_shade_asset(coord: vec2i, position: vec4<f32>) -> vec4<f32> {
    let vis = arp_visible(arp_visibility, coord);
    let draw = arp_draws[vis.x];
    let params = arp_draw_params[draw.params_row];

    let depth = textureLoad(arp_depth, coord, 0);
    // The same unprojection arp_mesh.wgsl's raster was jittered by, so the rebuilt
    // point lies on the triangle the raster covered rather than on an unjittered copy.
    let world = arp_world_from_depth(arp_camera, coord, depth);

    // ``vis.y`` is the primitive's index in the MERGED list, while
    // arp_shade_load_vertex takes the slot the way arp_mesh.wgsl's draw did: relative to
    // this record, because it adds ``draw.index_base`` itself. Subtracting prim_base is what
    // keeps the second range of a geometry on its own triangles; leaving it in offsets the
    // read twice and every range after the first shades a triangle that is not its own.
    let prim_local = vis.y - draw.prim_base;
    let p0 = arp_shade_load_vertex(draw, params, prim_local * 3u);
    let p1 = arp_shade_load_vertex(draw, params, prim_local * 3u + 1u);
    let p2 = arp_shade_load_vertex(draw, params, prim_local * 3u + 2u);
    let w = arp_shade_barycentric(p0.world, p1.world, p2.world, world);

    // Interpolate, then hand the shipped dispatch the varyings it expects.
    var vary: Varyings;
    // shade_fragment reads the interpolated attributes and, as voxel_compute.wgsl
    // records, no channel looks at the clip coordinate. It is filled anyway: this is a
    // fragment position, the one value a full-screen pass has for free, and leaving a
    // struct member unset is a trap for the next channel that wants it.
    vary.clip = position;
    vary.world = world;
    vary.normal = arp_shade_mix3v3(p0.normal, p1.normal, p2.normal, w);
    vary.tangent = vec4<f32>(
        arp_shade_mix3v3(p0.tangent.xyz, p1.tangent.xyz, p2.tangent.xyz, w),
        // The bitangent handedness is a sign, not a value to average: whichever way the
        // majority of the three corners point is the way this triangle points.
        arp_shade_mix3(p0.tangent.w, p1.tangent.w, p2.tangent.w, w)
    );
    vary.color = vec4<f32>(
        arp_shade_mix3v3(p0.color.rgb, p1.color.rgb, p2.color.rgb, w),
        arp_shade_mix3(p0.color.a, p1.color.a, p2.color.a, w)
    );
    vary.uv0 = arp_shade_mix2(p0.uv0, p1.uv0, p2.uv0, w);
    vary.uv1 = arp_shade_mix2(p0.uv1, p1.uv1, p2.uv1, w);
    vary.uv2 = arp_shade_mix2(p0.uv2, p1.uv2, p2.uv2, w);
    vary.uv3 = arp_shade_mix2(p0.uv3, p1.uv3, p2.uv3, w);

    let level = f32(Frame.mip);
    let bc = textureSampleLevel(BaseColorMap, MapSampler, vary.uv0, level);
    let nm = textureSampleLevel(NormalMap, MapSampler, vary.uv0, level);

    var f = Frame;
    f.channel = CH_WORLD_NORMAL;
    f.srgb_target = 0u;
    let view_dir = normalize(world - arp_camera.eye.xyz);
    let shaded = shade_fragment(vary, f, params, Mat, bc, nm, view_dir, view_dir);
    if (shaded.clipped) {
        // SPEC 5 step 5's alpha clip. The texel goes back to whatever the clear left,
        // which is the hole arp_mesh.wgsl's header documents: the visibility raster
        // could not know this quad was cut out.
        discard;
    }
    let surf = material_eval(bc, nm, Mat);
    // Decode the channel's * 0.5 + 0.5 encoding. A degenerate vertex normal comes back
    // as MISSING_STREAM, which is a diagnostic colour and not a direction, so the
    // lighting path takes the same +Z stand-in shade_fragment's own lighting branch
    // uses rather than shading along a magenta vector.
    var normal = shaded.color.rgb * 2.0 - 1.0;
    if (dot(vary.normal, vary.normal) < 1.0e-12) {
        normal = vec3<f32>(0.0, 0.0, 1.0);
    } else {
        normal = normalize(normal);
    }
    let shadow = arp_shadow_visibility(
        arp_shadow_block, arp_params, arp_shadow_depth, arp_shadow_moments,
        arp_shadow_sampler, world, normal);
    return vec4<f32>(arp_shade_light(surf, normal, view_dir, shadow), 1.0);
}

// A texel arp_ground.wgsl claimed. Its depth is the plane's, which is why this branch
// needs no plane payload: the unprojection that serves an asset serves the floor too.
fn arp_shade_ground(coord: vec2i) -> vec4<f32> {
    let depth = textureLoad(arp_depth, coord, 0);
    let world = arp_world_from_depth(arp_camera, coord, depth);
    let normal = vec3<f32>(0.0, 1.0, 0.0);
    let view_dir = normalize(world - arp_camera.eye.xyz);

    var surf: MegaplantSurface;
    surf.tangent_normal = vec3<f32>(0.0, 0.0, 1.0);
    surf.base_color = srgb_to_linear(arp_params.ground_color.rgb);
    surf.specular = ARP_GROUND_SPECULAR;
    surf.roughness = ARP_GROUND_ROUGHNESS;
    surf.subsurface_color = vec3<f32>(0.0);
    surf.metallic = 0.0;
    surf.ao = 1.0;

    var shadow = 1.0;
    if (arp_params.ground_shadow > 0u) {
        shadow = arp_shadow_visibility(
            arp_shadow_block, arp_params, arp_shadow_depth, arp_shadow_moments,
            arp_shadow_sampler, world, normal);
    }
    return vec4<f32>(arp_shade_light(surf, normal, view_dir, shadow), 1.0);
}

@vertex
fn vs_main(@builtin(vertex_index) vertex_index: u32) -> ArpShadeVarying {
    var corners = array<vec2<f32>, 3>(
        vec2<f32>(-1.0, -1.0),
        vec2<f32>(3.0, -1.0),
        vec2<f32>(-1.0, 3.0)
    );
    var out: ArpShadeVarying;
    out.clip = vec4<f32>(corners[vertex_index], 0.0, 1.0);
    return out;
}

@fragment
fn fs_main(in: ArpShadeVarying) -> @location(0) vec4<f32> {
    let coord = vec2i(floor(in.clip.xy));
    let vis = arp_visible(arp_visibility, coord);
    if (!arp_is_hit(vis)) {
        discard;  // sky: no draw owns this texel, so the cleared value stands
    }
    if (arp_is_ground(vis)) {
        // The plane arrives as one more "draw" whose scratch id is ARP_GROUND_ID, which
        // is the value no range can have, so the two branches below cannot both fire.
        if (arp_scratch.x != ARP_GROUND_ID) {
            discard;
        }
        return arp_shade_ground(coord);
    }
    if (vis.x != arp_scratch.x) {
        discard;  // another draw's surface; that draw's call is the one that shades it
    }
    return arp_shade_asset(coord, in.clip);
}
