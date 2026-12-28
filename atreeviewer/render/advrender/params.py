"""Parameter model for the experimental Advanced Render Pipeline (ARP, owner dev1).

This module is pure Python.  It must never import Qt, wgpu or numpy at runtime: the
CLI, the panel, the renderer and the tests all read the same table, and the table has
to answer on a machine with no GPU and no GUI (contract section 7 keeps Qt in ``ui``
and ``render`` Qt-free).

The ARP parameter names are the public strings used by the Advanced Render panel, by
the ``arp`` CLI verb and by ``render/advrender/abi.py``, which packs them into the
``ArpParams`` uniform block declared in ``shaders/arp_abi.wgsl``.  A name is defined
exactly once, here, together with its default, its range and its meaning; the panel
derives its widgets from this table and the controller derives its session state, so
neither can invent a default that disagrees with the other.

Lanes in ``ArpParams`` are the ABI.  ``abi.py`` owns the mapping from a name to a lane
and ``arp_abi.wgsl`` owns the struct; the two are pinned against each other by
``tests/test_advrender_abi.py``.  Adding a parameter here is therefore a three-file
change, and the test is what makes the fourth (a shader that reads it) honest.

Two families of values appear:

* switches -- ``enable`` plus one ``*.enable`` per algorithm.  Every algorithm ships
  switched on, so an ARP frame is the full picture by default and each pass can be
  taken away on its own.
* ranges -- floats bounded by ``minimum``/``maximum`` with a ``step`` for the slider,
  integers chosen from ``choices`` (a resolution, a sample count), tokens chosen from
  ``choices`` (a filter or an operator), and three component vectors.
"""

from __future__ import annotations

__all__ = [
    "BOOL",
    "FLOAT",
    "COUNT",
    "MODE",
    "COLOR",
    "DIRECTION",
    "KINDS",
    "ArpParam",
    "ARP_PARAMS",
    "ARP_PARAM_NAMES",
    "ARP_GROUPS",
    "GROUP_TITLES",
    "SHADOW_MODE_CODE",
    "TONE_OPERATOR_CODE",
    "GROUND_PLANE_ID",
    "defaults",
    "spec",
    "is_known",
    "names",
    "names_in_group",
    "group_of",
    "default",
    "label",
    "description",
    "coerce",
    "parse",
    "format_value",
    "normalize",
    "changed",
    "lane_map",
    "wgsl_field",
    "WGSL_FIELD_OVERRIDES",
    "ARPPARAMS_FLAG_LANES",
    "ARPPARAMS_VECTOR_LANES",
    "ARPPARAMS_FLOAT_LANES",
    "ARPPARAMS_LANES",
    "ARPPARAMS_SIZE",
    "VECTOR_EPSILON",
]

# ---------------------------------------------------------------------------
# Value kinds
# ---------------------------------------------------------------------------

BOOL = "bool"
#: a float bounded by minimum/maximum, edited by a slider plus a spin box
FLOAT = "float"
#: an integer that may only take one of ``choices`` (a sample count, a map resolution)
COUNT = "count"
#: a token that may only take one of ``choices`` (a filter, an operator)
MODE = "mode"
#: three floats in 0..1, edited as three spin boxes
COLOR = "color"
#: three floats, not normalised here, not bounded to the unit cube; ``abi`` normalises
DIRECTION = "direction"

KINDS = (BOOL, FLOAT, COUNT, MODE, COLOR, DIRECTION)

#: Vector components are compared with this tolerance so that a spin box reading back
#: 0.699999988079071 for the value it was handed is the same colour.
VECTOR_EPSILON = 1e-6

#: The analytic ground plane is not a node. The visibility buffer still has to name it,
#: and the shading pass has to know a hit is the plane rather than an asset triangle.
#: ``arp_abi.wgsl`` declares the same number; a test pins the two together.
GROUND_PLANE_ID = 4294967295


class ArpParam(object):
    """One ARP parameter: its key, range, default and what it does.

    ``description`` is part of the model and not a UI string.  The panel relays it as
    the tooltip of the control it builds for this parameter, which is why a parameter
    may not ship with an empty one: an ARP control that moves pixels the user cannot
    name is worse than no control.
    """

    __slots__ = ("name", "group", "kind", "label", "default", "minimum", "maximum",
                 "step", "choices", "description")

    def __init__(self, name, group, kind, label, default, minimum=0.0, maximum=1.0,
                 step=0.01, choices=(), description=""):
        # type: (str, str, str, str, object, float, float, float, tuple, str) -> None
        self.name = str(name)
        self.group = str(group)
        self.kind = str(kind)
        if self.kind not in KINDS:
            # A mistyped kind would otherwise fall through every branch of coerce()
            # and be read as a FLOAT, so the control is built with the wrong bounds
            # and the value is stored in the wrong type.  Refuse it at import.
            raise ValueError("unknown arp parameter kind " + repr(kind)
                             + " for " + str(name))
        self.label = str(label)
        self.minimum = float(minimum)
        self.maximum = float(maximum)
        self.step = float(step)
        self.choices = tuple(choices)
        self.description = str(description or "")
        if self.kind == BOOL or self.kind == MODE or self.kind == COUNT:
            self.default = default
        elif self.kind == FLOAT:
            self.default = float(default)
        else:
            self.default = tuple(float(v) for v in default)

    def is_vector(self):
        # type: () -> bool
        return self.kind in (COLOR, DIRECTION)

    def as_dict(self):
        # type: () -> dict
        return {
            "name": self.name,
            "group": self.group,
            "kind": self.kind,
            "label": self.label,
            "default": self.default,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "step": self.step,
            "choices": list(self.choices),
            "description": self.description,
        }


# ---------------------------------------------------------------------------
# Groups.  The panel draws one section per entry, in this order; the last three
# sections sit under the panel's "Render Settings" heading because they are all
# per-algorithm switches, and the section title is what the heading reads as.
# ---------------------------------------------------------------------------

GROUP_MASTER = "master"
GROUP_GROUND = "ground"
GROUP_LIGHT = "light"
GROUP_SHADOW = "shadow"
GROUP_CONTACT = "contact"
GROUP_GTAO = "gtao"
GROUP_DFAO = "dfao"
GROUP_TAA = "taa"
GROUP_POST = "post"

ARP_GROUPS = (
    GROUP_MASTER,
    GROUP_GROUND,
    GROUP_LIGHT,
    GROUP_SHADOW,
    GROUP_CONTACT,
    GROUP_GTAO,
    GROUP_DFAO,
    GROUP_TAA,
    GROUP_POST,
)

GROUP_TITLES = {
    GROUP_MASTER: "Advanced Render Pipeline",
    GROUP_GROUND: "Ground Plane",
    GROUP_LIGHT: "Lighting",
    GROUP_SHADOW: "Shadow Map",
    GROUP_CONTACT: "Contact Shadow",
    GROUP_GTAO: "GTAO",
    GROUP_DFAO: "DFAO",
    GROUP_TAA: "TAA",
    GROUP_POST: "Anti-Aliasing and Tone Mapping",
}

# ---------------------------------------------------------------------------
# Tokens that reach the shader as integers.  The order is the encoding, and
# ``arp_abi.wgsl`` switches on the same numbers -- change both sides together.
# ---------------------------------------------------------------------------

SHADOW_MODE_CODE = {"pcf": 0, "pcss": 1, "vsm": 2}
TONE_OPERATOR_CODE = {"reinhard": 0, "aces": 1, "filmic": 2}


def _b(name, group, label, default, desc):
    # type: (str, str, str, bool, str) -> ArpParam
    return ArpParam(name, group, BOOL, label, bool(default), description=desc)


def _f(name, group, label, default, minimum, maximum, step, desc):
    # type: (str, str, str, float, float, float, float, str) -> ArpParam
    return ArpParam(name, group, FLOAT, label, default, minimum, maximum, step,
                    description=desc)


def _c(name, group, label, default, choices, desc):
    # type: (str, str, str, int, tuple, str) -> ArpParam
    return ArpParam(name, group, COUNT, label, int(default), choices=tuple(
        int(v) for v in choices), description=desc)


def _m(name, group, label, default, choices, desc):
    # type: (str, str, str, str, tuple, str) -> ArpParam
    return ArpParam(name, group, MODE, label, str(default), choices=tuple(
        str(v) for v in choices), description=desc)


def _v(name, group, label, default, kind=COLOR, desc=""):
    # type: (str, str, str, tuple, str, str) -> ArpParam
    return ArpParam(name, group, kind, label, tuple(float(v) for v in default),
                    description=desc)


# ``light.dir``, ``light.color`` and ``light.ambient`` default to the same triples
# ``geometry.pack_frame_uniform`` already writes into the reserved FrameUniform lanes
# 36..47.  That is deliberate: an ARP frame with untouched lighting is the picture the
# frozen layout already describes.  The two intensity factors do NOT start at one, and
# neither does the white point, because at one they cannot make a legible frame.  The
# stored colours are display referred, so the unit rig lights with 0.638 linear sun and
# 0.065 linear sky, a tenth of the sun, which puts the brightest surface the default
# scene can produce at about 0.70 -- under a third of a white point of 2.2, which leaves
# every texel of the frame in the toe of the curve.  Measured on the Yoshino cherry bake
# at 900 px with the AO lanes and the shadow map off, read over a canopy mask against the
# same bake drawn unlit in the base colour channel: the unit rig put the canopy at
# p50/p99/max 45/119/150 where the unlit body sits at 115/199/213.  One knob cannot close
# that.  At the ambient lane's ceiling of 4.0 the canopy reads 67/139/166, because the fill
# lifts the floor and leaves the ceiling alone, and moving only the white point onto the
# rig's own range reaches 85/174/199.  The defaults below are that calibration split between
# the two places it belongs: the light carries enough energy that a face-on white surface
# reaches unit radiance, and the tone curve maps unit radiance to display white.  Together
# they land the canopy at 118/203/222.  The relation is pinned in
# ``tests/test_advrender_acceptance.py`` by the case
# ``test_the_default_rig_pictures_the_body_no_darker_than_the_same_body_unlit``, which
# measures the body against the same body drawn unlit and fails for the trio replaced here.
ARP_PARAMS = (
    _b("enable", GROUP_MASTER, "Enable Advanced Render Pipeline", False,
       "Draw the 3D Viewport from the experimental pipeline instead of the shipped "
       "one. The shipped pipeline keeps running byte for byte when this is off."),
    _b("ground.enable", GROUP_GROUND, "Enable Ground Plane", False,
       "Add an analytic plane at the bottom of the scene bounds. It only exists "
       "inside ARP: it is not picked, not boxed, and not in any debug overlay."),
    _v("ground.color", GROUP_GROUND, "Ground Colour", (0.42, 0.42, 0.44),
       desc="Display-referred albedo of the analytic plane. Lit like a surface, so a "
            "white plane under full light clips."),
    _f("ground.size", GROUP_GROUND, "Ground Size", 6.0, 1.0, 40.0, 0.5,
       "Half extent of the plane in scene radii. Past the bound the plane still "
       "receives shadow and AO, so a small value leaves a visible horizon."),
    _f("ground.offset", GROUP_GROUND, "Ground Height Bias", 0.002, 0.0, 0.05, 0.0005,
       "How far above the bottom of the scene bounds the plane sits, in scene radii. "
       "Zero makes a floor coplanar with the asset and z-fights."),
    _b("ground.shadow", GROUP_GROUND, "Ground Receives Shadow", True,
       "Let the plane be darkened by the shadow map. Off leaves it lit even where an "
       "asset occludes the light."),
    _b("ground.ao", GROUP_GROUND, "Ground Receives AO", True,
       "Let the plane be darkened by ambient occlusion, which is what writes the "
       "contact ring under an asset."),
    _v("light.dir", GROUP_LIGHT, "Light Direction", (0.466, 0.744, 0.478),
       kind=DIRECTION,
       desc="Surface to light direction in world space. Normalised when packed; a zero "
            "vector is refused rather than silently pointed somewhere."),
    _f("light.intensity", GROUP_LIGHT, "Light Intensity", 1.6, 0.0, 8.0, 0.05,
       "Multiplier on the direct term. One leaves the sun at the stored colour's own 0.64 "
       "linear, so a white face on it cannot reach display white; 1.6 is the level at "
       "which it does. Zero is a legal value and leaves ambient only."),
    _v("light.color", GROUP_LIGHT, "Light Colour", (0.82, 0.82, 0.78),
       desc="Display-referred colour of the direct light."),
    _v("light.ambient", GROUP_LIGHT, "Ambient Colour", (0.28, 0.28, 0.30),
       desc="Display-referred colour of the sky term that stands in for indirect light."),
    _f("light.ambient_intensity", GROUP_LIGHT, "Ambient Intensity", 2.0, 0.0, 4.0, 0.05,
       "Multiplier on the ambient term. AO scales whatever is left of it. Two puts the "
       "sky term at an eighth of the default sun, which is where the shadow side of the "
       "default scene stops reading as black without flattening the shading."),
    _b("shadow.enable", GROUP_SHADOW, "Enable Shadow", True,
       "Render the scene depth from the light and darken what it occludes. Off removes "
       "the shadow map pass entirely, including its contact-shadow input."),
    _c("shadow.resolution", GROUP_SHADOW, "Shadow Map Resolution", 2048,
       (512, 1024, 2048, 4096),
       "Square depth map edge in texels. A new value rebuilds the map and its filters; "
       "a steady light and scene do not redraw it."),
    _m("shadow.mode", GROUP_SHADOW, "Shadow Filter", "pcf",
       tuple(sorted(SHADOW_MODE_CODE)),
       "pcf is a fixed kernel, pcss searches for blockers and grows the kernel with the "
       "penumbra estimate, vsm blurs a two channel moment map to hold back light leaks."),
    _c("shadow.samples", GROUP_SHADOW, "Shadow Samples", 16, (4, 8, 16, 32),
       "Taps per filtered lookup for pcf and pcss, and the blocker search width for "
       "pcss. For vsm this is the tap count of the blur pass instead."),
    _f("shadow.radius", GROUP_SHADOW, "Shadow Radius", 1.6, 0.0, 8.0, 0.1,
       "Filter radius in shadow texels. Zero makes a hard edged mask, which shows the "
       "map resolution as stair-stepping."),
    _f("shadow.bias", GROUP_SHADOW, "Depth Bias", 0.04, 0.0, 0.5, 0.005,
       "Depth bias as a fraction of a scene radius. One knob feeds both the constant "
       "term and the slope term of the adaptive bias, so it stays a distance on the "
       "surface at any map resolution: raising it detaches the shadow from the caster, "
       "lowering it makes surfaces shadow themselves."),
    _f("shadow.normal_bias", GROUP_SHADOW, "Normal Bias", 0.02, 0.0, 0.2, 0.005,
       "How far along the surface normal the sample is pushed before it is compared, in "
       "scene radii. Thin geometry needs a small value or the shadow disappears."),
    _f("shadow.blocker", GROUP_SHADOW, "Blocker Spread", 1.0, 0.5, 4.0, 0.1,
       "How wide the pcss blocker search reaches relative to the filter radius, and how "
       "much of that spread the penumbra estimate keeps. Ignored by pcf and vsm."),
    _f("shadow.vsm_min_variance", GROUP_SHADOW, "VSM Minimum Variance", 0.002, 0.0, 0.1,
       0.0005, "Floor under the moment map variance. A flat region would otherwise "
       "divide by nothing and report an infinitely soft edge."),
    _f("shadow.vsm_max_variance", GROUP_SHADOW, "VSM Maximum Variance", 0.25, 0.0, 1.0,
       0.01, "Ceiling on the variance, which is what stops the Chebyshev bound from "
             "lighting the far side of a thin caster."),
    _f("shadow.vsm_blur", GROUP_SHADOW, "VSM Blur Radius", 2.0, 0.0, 8.0, 0.1,
       "Separable blur radius applied to the moment map, in texels. Leaks are worst "
       "where this is large and the max variance is small."),
    _f("shadow.extent", GROUP_SHADOW, "Light Volume Extent", 1.2, 0.5, 4.0, 0.05,
       "Scale of the orthographic light volume in scene radii, which is framed around "
       "the casters and the ground their shadows land on rather than around the scene "
       "centre. Everything outside it casts nothing, which is how an oversized asset "
       "keeps its own shadow off."),
    _b("contact.enable", GROUP_CONTACT, "Enable Contact Shadow", True,
       "March the depth buffer along the view ray for a short range and darken where it "
       "hits, which is the only shadow that survives a coarse shadow map."),
    _c("contact.steps", GROUP_CONTACT, "Contact Steps", 16, (4, 8, 16, 24, 32, 48),
       "Screen space marches per pixel. The march stops early on the first hit and "
       "skips empty regions through the Hi-Z pyramid, so the cost is below this count."),
    _f("contact.length", GROUP_CONTACT, "Contact Length", 0.14, 0.0, 1.0, 0.005,
       "March distance in scene radii. Past the depth range the ray has nothing to hit."),
    _f("contact.thickness", GROUP_CONTACT, "Contact Thickness", 0.03, 0.0, 0.5, 0.002,
       "How much depth a hit must exceed the ray's own depth by. A small value makes "
       "surfaces shadow themselves; a large one keeps only thick occluders."),
    _f("contact.power", GROUP_CONTACT, "Contact Power", 2.5, 0.25, 8.0, 0.1,
       "Exponent on the distance falloff of a hit, so where along the march the darkening lands."),
    _f("contact.min_distance", GROUP_CONTACT, "Contact Start Distance", 0.01, 0.0, 0.2,
       0.002,
       "How far along the ray the march begins, in scene radii. Zero makes every "
       "surface find itself in the depth buffer."),
    _b("gtao.enable", GROUP_GTAO, "Enable GTAO", True,
       "Estimate hemispherical visibility from the depth buffer in screen space and "
       "multiply it into the ambient term."),
    _f("gtao.radius", GROUP_GTAO, "GTAO Radius", 0.12, 0.0, 1.0, 0.005,
       "Occlusion query radius in scene radii. Larger values darken crevices and, past "
       "a point, darken whole flat surfaces."),
    _c("gtao.samples", GROUP_GTAO, "GTAO Samples", 16, (4, 8, 16, 32),
       "Directions sampled per pixel. The pattern rotates every frame and TAA averages "
       "it out, so a low count converges slowly rather than looking wrong in one frame."),
    _f("gtao.scale", GROUP_GTAO, "GTAO Height Scale", 1.0, 0.0, 4.0, 0.05,
       "How quickly a sample's height above the horizon is allowed to occlude. Zero "
       "turns the estimate into a flat plane test."),
    _f("gtao.power", GROUP_GTAO, "GTAO Power", 1.0, 0.25, 4.0, 0.05,
       "Exponent on the visibility term, so how much of the ambient survives contact."),
    _b("dfao.enable", GROUP_DFAO, "Enable DFAO", True,
       "Sample a distance field volume built from the occupied cells of the scene, which "
       "is what occludes a surface from behind it where the depth buffer cannot see. "
       "The box the shaded point's own draw contributed is skipped, so the term "
       "darkens contacts instead of the whole picture, and a box that is struck occludes "
       "only in proportion to the share of its own hull its triangles spread over, so a "
       "sparse cluster does not paint its bounding volume. The table "
       "holds 512 world boxes after duplicate rows are folded out, keeps the largest ones "
       "when a scene overflows it, and names the loss once in the notes lane."),
    _c("dfao.resolution", GROUP_DFAO, "Distance Field Resolution", 64, (32, 64, 128),
       "Edge of the distance field volume in voxels. A new value rebuilds the volume, and "
       "a rebuild walks the box table once per voxel, so a full 512-box table nearly "
       "doubles the stage against 128 boxes (12 ms against 6 ms over a 512x256 frame at 64 "
       "voxels, wall clock including the read-back). The asset or its representation "
       "decides the contents."),
    _f("dfao.range", GROUP_DFAO, "DFAO Range", 0.5, 0.0, 1.0, 0.01,
       "Distance over which the field occludes, in scene radii. Beyond it the field reads "
       "as fully open. Every ray starts inside the box its own draw contributed, which "
       "the field reads as solid and the march skips by identity, so the share of this "
       "distance the box's own extent eats decides how much is left to occlude with. A "
       "range under the asset's typical box size leaves the pass with little to report: "
       "the cherry bake's median draw box is 0.33 scene radii, and its whole 700x700 "
       "frame reads 107.43 with the group off, 103.82 at range 0.03, 103.14 at 0.25 and "
       "102.52 at the 0.5 default (mean over every channel, DFAO the only live "
       "occlusion term, TAA off). The sweep is gentle because a box now occludes in "
       "proportion to how much of its own hull its triangles spread over, and a cherry "
       "branch spreads over a tenth of its box."),
    _c("dfao.steps", GROUP_DFAO, "DFAO Steps", 6, (2, 4, 6, 8, 12, 16),
       "Rays cast per pixel into the field. Each ray marches by the distance field "
       "itself, so the step count is an upper bound rather than a fixed cost. A ray the "
       "field has swallowed walks the box table instead, which is where the table size "
       "shows up: about 0.8 ms per hundred boxes per 130k pixels."),
    _f("dfao.power", GROUP_DFAO, "DFAO Power", 1.0, 0.25, 4.0, 0.05,
       "Exponent on the field's visibility term."),
    _b("taa.enable", GROUP_TAA, "Enable TAA", True,
       "Jitter the ARP projection per frame and accumulate history. Off falls back "
       "to an SMAA edge filter over the same frame AND freezes the sampling phase, "
       "so two renders of an unchanged scene are byte-identical (measured: 0 of 13 "
       "consecutive pairs moved a texel, tier D cherry at 700x700). On, the frame "
       "is a running average and never is -- see taa.history."),
    _f("taa.history", GROUP_TAA, "History Weight", 0.85, 0.0, 0.98, 0.01,
       "How much of the previous frame survives the blend. The weight is min(this, "
       "1 - 1/frames), so it stops growing once the history holds 1 / (1 - this) "
       "samples and the fresh jittered frame keeps 1 - this of the picture for as "
       "long as TAA runs: at 0.85 a still camera converges to a stable average, NOT "
       "to a still image, and the convergence countdown reaching zero means the "
       "schedule saturated, not that the frame stopped moving. Tier D cherry at "
       "700x700, texels moved over 2 luma codes between consecutive frames: 17.0% "
       "at 0.0, where nothing accumulates at all, 13.9% here, 7.7% at the 0.98 "
       "ceiling -- which smears, and is why the ceiling is not the default."),
    # The floor is the shader's, not a rounding choice: cs_taa packs the weight through
    # max(par.taa_clamp, 0.05) (arp_post.wgsl:323), so a declared 0.0 would be a slider
    # stop that silently paints 0.05's picture. Naming the reachable minimum instead is
    # what keeps the row honest; 0.05 is already the tightest behaviour the pass has.
    _f("taa.clamp", GROUP_TAA, "Neighbourhood Clamp", 0.35, 0.05, 2.0, 0.05,
       "Size of the colour box a history sample must land inside before it is kept, "
       "scaled by the 3x3 spread of the CURRENT image around the texel, so 1.0 is "
       "the plain box and 0.05 rejects history nearly everywhere -- the frame then "
       "moves as if taa.history were 0 (16.4% of texels per frame against 13.9% "
       "here; 2.0 reaches 10.4%, tier D cherry at 700x700). This box is also what a "
       "camera move costs: it is the only disocclusion guard the pass has, so a "
       "sample that reprojects further than the box is wide pulls the current "
       "colour back instead of carrying the old one across."),
    _f("taa.jitter", GROUP_TAA, "Jitter Amplitude", 1.0, 0.0, 2.0, 0.05,
       "Sub-pixel offset as a RADIUS in texels, so the sample spread is twice this: "
       "1.0 reaches a texel either side of the pixel centre, while 0.5 is the "
       "largest offset that cannot sample outside the target (ids.jitter_sequence). "
       "It is also the reprojection reach the neighbourhood clamp has to cover, so "
       "raising it costs history, not sharpness alone. Zero makes the sequence a "
       "no-op and leaves the accumulation blurring a stationary image: 2.1% of "
       "texels still move per frame at 0.0 against 13.9% here, the remainder the "
       "two arp_r1 rotations the AO passes drive off the frame index."),
    _f("smaa.threshold", GROUP_POST, "SMAA Edge Threshold", 0.08, 0.0, 1.0, 0.005,
       "Colour difference that counts as an edge when TAA is off. Lower catches more "
       "geometry and blurs more interior detail."),
    _f("tone.exposure", GROUP_POST, "Exposure", 1.0, 0.0, 8.0, 0.05,
       "Multiplier applied to the linear HDR buffer before the operator, so it can push "
       "values past the operator's knee."),
    _m("tone.operator", GROUP_POST, "Tone Operator", "aces",
       tuple(sorted(TONE_OPERATOR_CODE)),
       "reinhard is a single limb curve, aces is the fitted filmic S curve, filmic is a "
       "Hable style shoulder. All three run after exposure and before the display encode."),
    _f("tone.white", GROUP_POST, "White Point", 1.0, 0.5, 8.0, 0.05,
       "Linear radiance that maps to display white. Every operator is evaluated at "
       "value / white, so raising it DARKENS the frame and lowering it brightens it. One "
       "is the unit radiance the default light rig reaches head on; 2.2, the value this "
       "table shipped with, put the whole frame in the toe of the curve."),
    _f("tone.contrast", GROUP_POST, "Contrast", 1.0, 0.0, 2.0, 0.01,
       "Slope applied around 0.5 after the operator. One is the identity and zero "
       "flattens the frame to mid grey."),
)

ARP_PARAM_NAMES = tuple(item.name for item in ARP_PARAMS)

_BY_NAME = dict((item.name, item) for item in ARP_PARAMS)

# ---------------------------------------------------------------------------
# The lane table.  ``abi.py`` packs into these lanes and ``arp_abi.wgsl`` declares
# them; ``tests/test_advrender_abi.py`` reads the struct out of the shader text and
# fails if a lane, a name or a type disagrees.  Bools, counts and modes are u32
# scalars, colours and directions are vec4, and plain numbers are f32 -- the same
# mixed-scalar layout ``FrameUniform`` uses, so one float is one lane everywhere.
# ---------------------------------------------------------------------------

#: ordered (name, lane) pairs for the scalar u32 words of ``ArpParams``
ARPPARAMS_FLAG_LANES = (
    ("enable", 0),
    ("ground.enable", 1),
    ("ground.shadow", 2),
    ("ground.ao", 3),
    ("shadow.enable", 4),
    ("shadow.samples", 5),
    ("contact.enable", 6),
    ("contact.steps", 7),
    ("gtao.enable", 8),
    ("gtao.samples", 9),
    ("dfao.enable", 10),
    ("dfao.resolution", 11),
    ("dfao.steps", 12),
    ("taa.enable", 13),
    ("tone.operator", 14),
    ("shadow.mode", 15),
    ("shadow.resolution", 16),
    ("reserved_17", 17),
    ("reserved_18", 18),
    ("reserved_19", 19),
)

#: name -> first lane of a vec4 word; x, y, z carry the components, w is unused
ARPPARAMS_VECTOR_LANES = (
    ("ground.color", 20),
    ("light.dir", 24),
    ("light.color", 28),
    ("light.ambient", 32),
)

#: name -> lane of an f32 scalar
ARPPARAMS_FLOAT_LANES = (
    ("ground.size", 36),
    ("ground.offset", 37),
    ("light.intensity", 38),
    ("light.ambient_intensity", 39),
    ("shadow.radius", 40),
    ("shadow.bias", 41),
    ("shadow.normal_bias", 42),
    ("shadow.blocker", 43),
    ("shadow.vsm_min_variance", 44),
    ("shadow.vsm_max_variance", 45),
    ("shadow.vsm_blur", 46),
    ("shadow.extent", 47),
    ("contact.length", 48),
    ("contact.thickness", 49),
    ("contact.power", 50),
    ("contact.min_distance", 51),
    ("gtao.radius", 52),
    ("gtao.scale", 53),
    ("gtao.power", 54),
    ("dfao.range", 55),
    ("dfao.power", 56),
    ("taa.history", 57),
    ("taa.clamp", 58),
    ("taa.jitter", 59),
    ("smaa.threshold", 60),
    ("tone.exposure", 61),
    ("tone.white", 62),
    ("tone.contrast", 63),
)

#: ``ArpParams`` in float32 words: 64 lanes, 256 bytes, the size ``abi.py`` allocates.
ARPPARAMS_LANES = 64
ARPPARAMS_SIZE = ARPPARAMS_LANES * 4

#: Every name that occupies a lane. A parameter without an entry is a bug, not a
#: free addition: it would be dropped from the uniform in silence.
_ARP_LANES = {}
for _pair in ARPPARAMS_FLAG_LANES + ARPPARAMS_VECTOR_LANES + ARPPARAMS_FLOAT_LANES:
    if not _pair[0].startswith("reserved_"):
        _ARP_LANES[_pair[0]] = _pair[1]
del _pair


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------

def spec(name):
    # type: (str) -> ArpParam
    """The parameter named ``name``, or a refusal that names what is accepted."""
    item = _BY_NAME.get(str(name))
    if item is None:
        raise ValueError("unknown arp parameter: " + str(name))
    return item


def is_known(name):
    # type: (str) -> bool
    return str(name) in _BY_NAME


def names(group=None):
    # type: (str) -> tuple
    """Every parameter name in declaration order, optionally limited to one group."""
    if group is None:
        return ARP_PARAM_NAMES
    return tuple(item.name for item in ARP_PARAMS if item.group == str(group))


def names_in_group(group):
    # type: (str) -> tuple
    return names(group)


def group_of(name):
    # type: (str) -> str
    return spec(name).group


def default(name):
    # type: (str) -> object
    return spec(name).default


def label(name):
    # type: (str) -> str
    return spec(name).label


def description(name):
    # type: (str) -> str
    return spec(name).description


def defaults():
    # type: () -> dict
    """A fresh complete state: every parameter at its declared default.

    A dict rather than a shared mapping because the controller stores this as its
    session state and then edits it in place.
    """
    return dict((item.name, item.default) for item in ARP_PARAMS)


#: Parameters whose ``ArpParams`` field is not the key with dots replaced.  WGSL keeps
#: ``enable`` as a reserved word, so the master switch is spelled ``arp_enable`` in the
#: struct while staying ``enable`` as a key -- ``arp enable true`` is what a person types.
#: The shader file and the ABI test both go through ``wgsl_field``, so one entry here is
#: the whole exception.
WGSL_FIELD_OVERRIDES = {"enable": "arp_enable"}


def wgsl_field(name):
    # type: (str) -> str
    """The ``ArpParams`` field that carries ``name``.

    A WGSL identifier cannot hold a dot, so the shader spells every ARP parameter with
    underscores.  The rule is one direction only: this is what the shader author must
    write, and the ABI test compares the two through it rather than keeping a second
    list that can drift.
    """
    key = str(name)
    if key in WGSL_FIELD_OVERRIDES:
        return WGSL_FIELD_OVERRIDES[key]
    return key.replace(".", "_")


def lane_map():
    # type: () -> dict
    """``{name: lane}`` for every parameter that reaches ``ArpParams``."""
    return dict(_ARP_LANES)


# ---------------------------------------------------------------------------
# Values in, values out
# ---------------------------------------------------------------------------

def _refuse(item, raw, wanted):
    # type: (ArpParam, object, str) -> None
    raise ValueError("arp " + item.name + " wants " + wanted + ", got " + _plain(raw))


def _plain(value):
    # type: (object) -> str
    """One ASCII token for the offending value in a refusal.

    ``render`` does not import ``core``, so the message is assembled here instead of
    through ``single_line_ascii``.  ``repr`` is only safe when its output is: a caller
    can hand ``coerce`` an object whose ``repr`` is Chinese or carries a newline, and a
    refusal that spans lines or leaves ASCII breaks the contract every CLI reply reads
    back through.  Anything else is named by its type instead of quoted.
    """
    text = repr(value)
    if text.isascii() and len(text) <= 48 and "\n" not in text and "\r" not in text:
        return text
    return "<%s>" % (type(value).__name__,)


def _vector(item, raw):
    # type: (ArpParam, object) -> tuple
    if isinstance(raw, str):
        parts = [piece for piece in raw.replace(";", ",").split(",") if piece.strip()]
    else:
        try:
            parts = list(raw)
        except TypeError:
            parts = None
    if parts is None or len(parts) != 3:
        _refuse(item, raw, "three numbers")
    values = []
    for piece in parts:
        if isinstance(piece, bool):
            _refuse(item, raw, "three numbers")
        try:
            value = float(piece)
        except (TypeError, ValueError, OverflowError):
            _refuse(item, raw, "three numbers")
        if value != value or value in (float("inf"), float("-inf")):
            _refuse(item, raw, "three finite numbers")
        values.append(value)
    vector = (values[0], values[1], values[2])
    if item.kind == COLOR:
        for value in vector:
            if value < 0.0 or value > 1.0:
                _refuse(item, raw, "three numbers in 0..1")
    elif not any(abs(value) > 1e-6 for value in vector):
        _refuse(item, raw, "a non zero direction")
    return vector


def coerce(name, value):
    # type: (str, object) -> object
    """``value`` in the type this parameter stores, or a ``ValueError``.

    Out of range is a refusal and not a clamp.  The panel cannot ask for it (its
    controls are bounded) and a CLI caller who types ``arp gtao.radius 40`` should get
    the sentence that says the bound rather than a silent different answer.
    """
    item = spec(name)
    if item.kind == BOOL:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            token = value.strip().lower()
            if token in ("true", "1", "on", "yes"):
                return True
            if token in ("false", "0", "off", "no"):
                return False
        _refuse(item, value, "true or false")
    if item.kind == MODE:
        token = str(value).strip().lower()
        if token not in item.choices:
            _refuse(item, value, "one of: %s" % ", ".join(item.choices))
        return token
    if item.kind == COUNT:
        if isinstance(value, bool):
            _refuse(item, value, "one of: %s" % ", ".join(
                str(v) for v in item.choices))
        try:
            number = float(str(value).strip())
        except (TypeError, ValueError):
            _refuse(item, value, "one of: %s" % ", ".join(
                str(v) for v in item.choices))
        # float("inf") survives the parse above, and int(inf) raises OverflowError
        # rather than ValueError; the frame loop calls changed() which only catches
        # ValueError, so one typed "inf" would take the viewport down.
        if number != number or number in (float("inf"), float("-inf")):
            _refuse(item, value, "one of: %s" % ", ".join(
                str(v) for v in item.choices))
        if number != int(number):
            _refuse(item, value, "one of: %s" % ", ".join(
                str(v) for v in item.choices))
        whole = int(number)
        if whole not in item.choices:
            _refuse(item, value, "one of: %s" % ", ".join(
                str(v) for v in item.choices))
        return whole
    if item.kind in (COLOR, DIRECTION):
        return _vector(item, value)
    # FLOAT
    if isinstance(value, bool):
        _refuse(item, value, "a number in %g..%g" % (item.minimum, item.maximum))
    try:
        number = float(str(value).strip() if isinstance(value, str) else value)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: float(10 ** 400) is a plain int that is too large to be a
        # lane value, and it is exactly what a CLI caller typing a big number gets.
        _refuse(item, value, "a number in %g..%g" % (item.minimum, item.maximum))
    if number != number or number in (float("inf"), float("-inf")):
        _refuse(item, value, "a finite number in %g..%g" % (item.minimum, item.maximum))
    if number < item.minimum or number > item.maximum:
        _refuse(item, value, "a number in %g..%g" % (item.minimum, item.maximum))
    return number


def parse(name, raw):
    # type: (str) -> object
    """Read a value off the CLI text for ``name`` -- the whole argument, one token."""
    return coerce(name, raw)


def format_value(name, value):
    # type: (str, object) -> str
    """One ASCII token (or a comma triple) that ``parse`` reads back identically."""
    item = spec(name)
    if item.kind == BOOL:
        # Coerced, not truth-tested: bool("no") is True, so a state that arrived from
        # a dict written elsewhere would format as "true" and read back as True for a
        # value the CLI would refuse.  This way format_value's output always parses.
        return "true" if coerce(name, value) else "false"
    if item.kind in (COLOR, DIRECTION):
        return ", ".join("%.6g" % float(v) for v in coerce(name, value))
    if item.kind in (COUNT, MODE):
        return str(coerce(name, value))
    return "%.6g" % coerce(name, value)


def normalize(state, known_only=False):
    # type: (dict, bool) -> dict
    """A complete state from a partial one, every value coerced to its stored type.

    Unknown keys raise, unless ``known_only`` is set, which is how a caller that
    persisted a state older than this table can still read it back.
    """
    result = defaults()
    if not isinstance(state, dict):
        raise ValueError("arp state must be a dict, got " + type(state).__name__)
    for key, value in state.items():
        name = str(key)
        if not is_known(name):
            if known_only:
                continue
            raise ValueError("unknown arp parameter: " + str(name))
        result[name] = coerce(name, value)
    return result


def changed(before, after):
    # type: (dict, dict) -> tuple
    """The names whose stored value differs between two states, in declaration order.

    The renderer's cache policy hangs off this: a frame whose shadow resolution did not
    move does not redraw the shadow map, and a float that changed in the last bit does
    move.  ``shadow.resolution`` is in the list whenever the map needs rebuilding.
    """
    moved = []
    for name in ARP_PARAM_NAMES:
        left = _value_of(before, name)
        right = _value_of(after, name)
        if left is None or right is None:
            if left != right:
                moved.append(name)
            continue
        if isinstance(left, tuple) or isinstance(right, tuple):
            if _vector_equal(left, right):
                continue
            moved.append(name)
            continue
        if left != right:
            moved.append(name)
    return tuple(moved)


def _value_of(state, name):
    # type: (dict, str) -> object
    try:
        return coerce(name, state.get(name, default(name)))
    except ValueError:
        return None


def _vector_equal(left, right):
    # type: (object, object) -> bool
    if not isinstance(left, tuple) or not isinstance(right, tuple):
        return False
    if len(left) != 3 or len(right) != 3:
        return False
    return all(abs(float(a) - float(b)) <= VECTOR_EPSILON for a, b in zip(left, right))


def _check_lane_tables():
    # type: () -> None
    """Refuse an import whose lane tables disagree with themselves.

    Every ARP shader field is placed by these tables and ``arp_abi.wgsl`` writes the
    same lanes in the same order, so a table that overlaps, gaps past the reserved
    lanes, or forgets a parameter is a wrong picture on screen rather than an error
    message.  This runs at import; the full comparison against the shader text lives
    in ``tests/test_advrender_abi.py``.
    """
    placed = {}
    for entry in list(ARPPARAMS_FLAG_LANES) + list(ARPPARAMS_VECTOR_LANES) \
            + list(ARPPARAMS_FLOAT_LANES):
        key, lane = entry[0], entry[1]
        width = 4 if (key, lane) in list(ARPPARAMS_VECTOR_LANES) else 1
        if width == 4 and lane % 4:
            raise ValueError("arp vector lane for " + str(key) + " is not 16 byte aligned")
        for offset in range(width):
            if not 0 <= lane + offset < ARPPARAMS_LANES:
                raise ValueError("arp lane " + str(lane + offset) + " for " + str(key)
                                 + " is past the " + str(ARPPARAMS_LANES) + " lane block")
            if lane + offset in placed:
                raise ValueError("arp lanes shared by " + str(placed[lane + offset])
                                 + " and " + str(key))
            placed[lane + offset] = key
    owners = set(placed.values())
    missing = [name for name in ARP_PARAM_NAMES if name not in owners]
    if missing:
        raise ValueError("arp parameters without a lane: " + ", ".join(missing))
    extra = [key for key in sorted(owners) if key not in ARP_PARAM_NAMES
             and not key.startswith("reserved_")]
    if extra:
        raise ValueError("arp lanes named by no parameter: " + ", ".join(extra))
    fields = [wgsl_field(name) for name in ARP_PARAM_NAMES]
    if len(set(fields)) != len(fields):
        raise ValueError("arp shader field names collide")
    for field in fields:
        if not field.isidentifier() or not field.isascii():
            raise ValueError("arp shader field name is not an ASCII identifier: "
                             + repr(field))
    if ARPPARAMS_SIZE != ARPPARAMS_LANES * 4 or ARPPARAMS_SIZE % 16:
        raise ValueError("arp parameter block must be a whole number of 16 byte rows")


_check_lane_tables()
