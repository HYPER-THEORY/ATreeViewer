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
    "MASTER_KEY",
    "GROUND_AO_TERMS",
    "ArpGate",
    "ARP_GATES",
    "GATE_PREFIX",
    "gates",
    "gated_names",
    "blocking_gates",
    "is_inert",
    "inert_names",
    "primary_gate",
    "gate_value",
    "gate_clause",
    "gate_reason",
    "defaults",
    "spec",
    "is_known",
    "names",
    "names_in_group",
    "group_of",
    "default",
    "label",
    "description",
    "hint",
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
    "HINT_LIMIT",
    "SENTENCE_LIMIT",
    "LABEL_LIMIT",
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

#: Characters a parameter's ``hint`` may spend.  The panel shows the hint as the control's
#: tooltip, and a tooltip this long is what a person can read while the pointer stays put;
#: the measurement rationale lives in ``description``, which no widget prints.
HINT_LIMIT = 80

#: Characters a gate sentence may spend.  Same width as :data:`HINT_LIMIT` for the same
#: reason -- both land in one tooltip -- but a different rule, because a hint describes a
#: control and a gate sentence tells a person what to move.  A hint is a sentence and so ends
#: in a full stop; a gate clause is not, it is the tail of
#: ``"Works only when <something> is turned on"``, and the panel joins it to the row's own
#: words with ``arp_strings.TIP_JOIN``, where a full stop in the middle reads as two endings
#: for one line.  The shape rules in :func:`_check_gate_sentences` -- one line, no key, no
#: backtick, no code word, no full stop -- are therefore written against this ceiling and
#: against gate sentences only.  They must never be pointed at a ``hint``, whose 50 shipped
#: entries all end in a period by the convention :mod:`tests.test_advrender_params` pins.
SENTENCE_LIMIT = 80

#: Characters a parameter's ``label`` may spend.  The label is the row's name in the panel's
#: name column, and that column is the 150 pixels the owner pinned -- ``ROW_LABEL_W`` in
#: :mod:`atreeviewer.ui.advanced_render`, the same width
#: :data:`atreeviewer.ui.material_editor.ROW_LABEL_W` ships.  A character ceiling stands in
#: for the pixel one because this module must not know about fonts: measured on the built panel
#: (secondary screen, DPR 1.0, the shipped theme's 12 px Segoe UI), the widest label the table
#: carries is ``enable`` at 22 characters and 131 pixels, so the ceiling is 19 px from the edge
#: of its column and no row is cut.  A label is therefore a phrase rather than a sentence: what
#: a row moves is the label's job, and why or by how much is the hint's.  ``enable`` at 22 is
#: the row that sets the ceiling -- the master switch names the pipeline it switches because the
#: panel's own heading is the only other place the phrase appears -- and
#: :mod:`atreeviewer.ui.arp_strings` is what keeps a longer name off the screen rather than
#: ``params`` shortening it to jargon.
LABEL_LIMIT = 22

#: The analytic ground plane is not a node. The visibility buffer still has to name it,
#: and the shading pass has to know a hit is the plane rather than an asset triangle.
#: ``arp_abi.wgsl`` declares the same number; a test pins the two together.
GROUND_PLANE_ID = 4294967295


class ArpParam(object):
    """One ARP parameter: its key, range, default and what it does.

    Two sentences ride every row, for two different readers:

    * ``hint`` is the UI string.  The panel relays it as the tooltip of the control it
      builds for this parameter, and it is bounded by ``HINT_LIMIT`` because a tooltip is
      read while the pointer stays put.  It states the fact a person needs while dragging.
    * ``description`` is part of the model and not a UI string.  It is the measurement
      record -- what the band was measured on and where it stops mattering -- and it is
      what ``arp <key>`` answers, which is why a parameter may not ship with an empty one:
      an ARP control that moves pixels nobody can name is worse than no control.
    """

    __slots__ = ("name", "group", "kind", "label", "default", "minimum", "maximum",
                 "step", "choices", "description", "hint")

    def __init__(self, name, group, kind, label, default, minimum=0.0, maximum=1.0,
                 step=0.01, choices=(), description="", hint=""):
        # type: (str, str, str, str, object, float, float, float, tuple, str, str) -> None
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
        self.hint = str(hint or "")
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
            "hint": self.hint,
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
GROUP_VIS = "vis"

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
    GROUP_VIS,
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
    GROUP_VIS: "Visibility Raster",
}

# ---------------------------------------------------------------------------
# Tokens that reach the shader as integers.  The order is the encoding, and
# ``arp_abi.wgsl`` switches on the same numbers -- change both sides together.
# A code is append-only: 0, 1 and 2 have been written into saved sessions and into
# frames, so ``none`` took the next free number rather than the alphabetically tidy one,
# and ``tuple(sorted(...))`` below is only ever the menu the panel and the CLI print.
# ---------------------------------------------------------------------------

SHADOW_MODE_CODE = {"pcf": 0, "pcss": 1, "vsm": 2}
#: ``none`` is the identity: exposure and the display encode survive, every curve does
#: not.  It exists so a dim frame can be told apart from a crushed one -- with a curve in
#: the chain, ``tone.exposure`` and ``tone.contrast`` are two names for one knob.
TONE_OPERATOR_CODE = {"reinhard": 0, "aces": 1, "filmic": 2, "none": 3}


def _b(name, group, label, default, desc, hint=""):
    # type: (str, str, str, bool, str, str) -> ArpParam
    return ArpParam(name, group, BOOL, label, bool(default), description=desc, hint=hint)


def _f(name, group, label, default, minimum, maximum, step, desc, hint=""):
    # type: (str, str, str, float, float, float, float, str, str) -> ArpParam
    return ArpParam(name, group, FLOAT, label, default, minimum, maximum, step,
                    description=desc, hint=hint)


def _c(name, group, label, default, choices, desc, hint=""):
    # type: (str, str, str, int, tuple, str, str) -> ArpParam
    return ArpParam(name, group, COUNT, label, int(default), choices=tuple(
        int(v) for v in choices), description=desc, hint=hint)


def _m(name, group, label, default, choices, desc, hint=""):
    # type: (str, str, str, str, tuple, str, str) -> ArpParam
    return ArpParam(name, group, MODE, label, str(default), choices=tuple(
        str(v) for v in choices), description=desc, hint=hint)


def _v(name, group, label, default, kind=COLOR, desc="", hint=""):
    # type: (str, str, str, tuple, str, str, str) -> ArpParam
    return ArpParam(name, group, kind, label, tuple(float(v) for v in default),
                    description=desc, hint=hint)


# ``light.dir``, ``light.color`` and ``light.ambient`` default to the same triples
# ``geometry.pack_frame_uniform`` already writes into the reserved FrameUniform lanes
# 36..47.  That is deliberate: an ARP frame with untouched lighting is the picture the
# frozen layout already describes.  It is not the picture the frozen layout lights,
# though -- no shader on either path reads those twelve lanes, the shipped pipeline is
# unlit by contract and ``arp_shade.wgsl`` takes its rig from this block, which is the
# only one with room for the two intensity factors.  The mirror is inert on purpose;
# ``abi.py``'s module docstring says where every lane of both blocks goes.
#
# THE CONTRACT, written once here because three rows, two shaders and two other owners
# read it:  a surface facing the sun is drawn no darker than the same surface drawn by
# the shipped unlit pipeline, and a surface facing away from it is still a surface.  Not
# "the frame is as bright as the unlit frame" -- an unlit canopy has nowhere to put its
# shadows and a lit one has nothing else, so a matching mean is a canopy with no light in
# it.
#
# Both halves are measured on the Yoshino cherry bake over ONE fixed mask -- the texels
# the unlit frame lays down over an empty scene -- split by its own luma into the
# brightest third (the sun-facing population) and the darkest third (the shaded one).
# At the frame filling pose (900 px, ``camera fit``, six zoom steps) the unlit frame
# reads mean 160.70 with its two thirds at 188.9 and 120.8.  The defaults below read
# 137.5 / 191.6 / 83.3: the sun-facing third is at parity, the shaded third is at 69 per
# cent of a picture that has no shading to lose, 0.05 per cent of the mask is under 8
# luma and nothing clips.  At the acceptance pose (no fit, no zoom) the same rig reads
# 188.4 against 188.0 on the lit third.
#
# Where the remaining 14 per cent goes, measured by switching one group off at a time:
# the shadow map 27.0 luma points, DFAO 6.7, contact 2.6, GTAO 1.7.  With all four off
# the same rig reads 181.7, which is 13 per cent ABOVE the unlit frame -- the rig and the
# tone chain are not what darkens a canopy, and the intensity row is not carrying an
# exposure crutch for them.  How much of that 27 a canopy owes and how much is the filter
# is the shadow owner's D2 and D7; the numbers above are the baseline to re-read once
# those close.
#
# A brighter sun also moves WHICH term does the shading.  ``post.ambient_reach`` lets
# occlusion darken only the ambient share of the radiance, so every point the direct term
# takes back is a point the AO groups are not allowed to spend, and two of the other
# owners' pins were measured at the old pair: ``tests/test_advrender_post.py``'s floor on
# the occlusion product's spatial signal, and ``tests/test_advrender_shadow.py``'s balance
# of darker against brighter texels when the map edge moves.  Both read short at the
# defaults above for that reason and neither is a defect in this table; both are filed
# with their owners rather than retuned from here.
#
# Neither intensity factor starts at one, and neither did the white point, because at one
# they cannot make a legible frame.  The stored colours are display referred, so the unit
# rig lights with 0.638 linear sun and 0.065 linear sky -- a tenth of the sun, and the
# trio this table shipped with (intensity 1.0, ambient 1.0, white 2.2) put the whole
# canopy in the toe of the curve: 41.1 mean on the same mask, 26 per cent of the unlit
# frame, 7.7 per cent of it under 8 luma.  The pair below is the calibration the visual
# audit asked for and the white point sits at the rig's own unit radiance.  The relation
# is pinned in ``tests/test_advrender_acceptance.py`` by the case
# ``test_the_default_rig_pictures_the_body_no_darker_than_the_same_body_unlit``, which
# measures the body against the same body drawn unlit and fails for the trio replaced
# there.  The canopy halves above are a measurement on the shipped bake, not an assertion
# this suite can make without a device: the frames are in ``cache/mine/`` and the rig that
# re-derives them is ``cache/shot/run6.py calib``.
ARP_PARAMS = (
    _b("enable", GROUP_MASTER, "Enable Advanced Render", False,
       "Draw the 3D Viewport from the experimental pipeline instead of the shipped "
       "one. The shipped pipeline keeps running byte for byte when this is off.",
       hint="Draw the picture with the advanced renderer instead of the usual one."),
    _b("ground.enable", GROUP_GROUND, "Enable Ground", False,
       "Add an analytic plane at the bottom of the scene bounds. It only exists "
       "inside ARP: it is not picked, not boxed, and not in any debug overlay.",
       hint="Adds a flat floor plane at the bottom of the scene."),
    # The section word stays because the panel has a second colour row: ``light.color`` sits
    # 329 px of body below this one, inside the 756 px one screenful of the viewport shows, so
    # a bare ``Colour`` on both rows is one control read twice.  Measured on the built panel,
    # secondary screen at DPR 1.0, tab 420x780 (row pitch 42 px, this row's name label at body
    # y 154, ``light.color`` at 483).
    _v("ground.color", GROUP_GROUND, "Ground Colour", (0.42, 0.42, 0.44),
       desc="Display-referred albedo of the analytic plane. Lit like a surface, so a "
            "white plane under full light clips.",
       hint="Colour of the ground plane; it is lit, so white clips."),
    _f("ground.size", GROUP_GROUND, "Size", 6.0, 1.0, 128.0, 0.5,
       "Half extent of the plane in scene radii. Past the bound the plane still receives "
       "shadow and AO, so a small value leaves a visible horizon, and the horizon is what "
       "the low end of the band is for: at 1 the plane is smaller than the tree's own "
       "shadow and the shadow falls off its edge onto the background, at the default 6 the "
       "far edge still crosses the frame at the acceptance framing, and by 40 it does not. "
       "The band runs to 128 rather than 40 because the top has to be reachable and dead: "
       "40 and 128 draw byte-identical frames at both framings with TAA off (0 of 810000 "
       "texels), where 6 to 40 moves 85165 of them. A reviewer can therefore see the row "
       "stop mattering instead of being told where it stops, and the plateau is the "
       "finding -- whatever the light volume's fit keys on, it has stopped listening to "
       "this lane by 40, which is filed with the shadow owner rather than hidden by a cap "
       "here. The plane is a coverage knob, not a look knob: past the horizon it costs "
       "fill and changes nothing you can see.",
       hint="How wide that floor is; a small one shows a horizon line."),
    _f("ground.offset", GROUP_GROUND, "Ground Height", 0.002, 0.0, 0.05, 0.0005,
       "How far above the bottom of the scene bounds the plane sits, in scene radii. "
       "Zero makes a floor coplanar with the asset and z-fights.",
       hint="How far above the floor the plane sits; zero makes it flicker."),
    _b("ground.shadow", GROUP_GROUND, "Ground Shadow", True,
       "Let the plane be darkened by the shadow map. Off leaves it lit even where an "
       "asset occludes the light.",
       hint="Lets shadows fall on the floor; off leaves it fully lit."),
    _b("ground.ao", GROUP_GROUND, "Ground AO", True,
       "Let the plane be darkened by ambient occlusion, which is what writes the "
       "contact ring under an asset.",
       hint="Lets soft shading darken the floor; it draws the contact ring."),
    _v("light.dir", GROUP_LIGHT, "Direction", (0.466, 0.744, 0.478),
       kind=DIRECTION,
       desc="Surface to light direction in world space. Normalised when packed; a zero "
            "vector is refused rather than silently pointed somewhere. The shadow map "
            "looks along the same vector, so this one line moves the lit side and the "
            "cast shadow together.",
       hint="Which way the light comes from; the shadow map looks along it too."),
    _f("light.intensity", GROUP_LIGHT, "Intensity", 2.4, 0.0, 8.0, 0.05,
       "Multiplier on the direct term. One leaves the sun at the stored colour's own 0.64 "
       "linear, so a white face on it cannot reach display white; 2.4 puts a face-on "
       "white surface at 1.53 linear radiance, past the unit white point, which is what "
       "gives the operator a shoulder to roll off and keeps a sun-facing leaf as bright as "
       "the same leaf drawn by the unlit pipeline (measured over one fixed canopy mask: the "
       "brightest third reads 191.7 against 188.9 unlit at the frame-filling pose, 188.4 "
       "against 188.0 at the acceptance pose). Eight is the far end and it is a wash: the "
       "lit third reaches 231, chroma falls by a third and every top face goes flat white. "
       "It scales the light reaching a surface and the light coming through one, so zero is "
       "a legal value and leaves the ambient hemisphere only -- at zero the mask reads 54 "
       "per cent of the unlit frame and goes 15 luma bluer than it is red, which is the "
       "sky's own colour and nothing else.",
       hint="How strong the light is; one leaves a white face short of white."),
    # The other half of the pair above: 329 px of body away, which one screenful of the
    # viewport shows, so the section word is what keeps the two rows from reading as one.
    _v("light.color", GROUP_LIGHT, "Light Colour", (0.82, 0.82, 0.78),
       desc="Display-referred colour of the direct light, and therefore of the "
            "transmission a thin leaf passes on: a warm lamp makes a backlit canopy warm.",
       hint="Colour of the direct light, and of light through a thin leaf."),
    _v("light.ambient", GROUP_LIGHT, "Ambient Colour", (0.28, 0.28, 0.30),
       desc="Display-referred colour of the sky term that stands in for indirect light. "
            "It is a hemisphere, not a fill: a surface reads it in full facing up and a "
            "dimmed copy of itself facing down, which is what keeps the shaded side of a "
            "leaf from reading as a hole punched in the picture.",
       hint="Colour of the sky, standing in for bounced light."),
    _f("light.ambient_intensity", GROUP_LIGHT, "Ambient Intensity", 4.0, 0.0, 16.0, 0.05,
       "Multiplier on the ambient hemisphere, which ``arp_shade.wgsl`` reads as a sky "
       "above the horizon and a dimmer copy of it below. Four puts the sky at a sixth of "
       "the default sun in red and a fifth in blue, which is where the shaded side of the "
       "default canopy stops reading as a hole punched in the picture: over one fixed "
       "mask the darkest third of the canopy goes 18.6 -> 59.0 -> 85.3 -> 117.9 luma at "
       "0 / 2 / 4 / 8 on this row and the sun-facing third stays between 182 and 206, so "
       "the row lifts the floor without touching the contrast the light direction is there "
       "to show. At zero the frame is worse than dim: 11.1 per cent of the canopy is under "
       "8 luma. At sixteen the whole mask is 20 per cent brighter than the same body drawn "
       "unlit and its chroma has fallen by a third, which is the wash this end is for. AO "
       "scales whatever is left of it, and the composite's reach estimator reads these "
       "same two lanes, so raising this also lets occlusion darken more: 0.637 at the old "
       "pair, 0.662 here. The band runs to sixteen because the row's old ceiling of four "
       "was a default the rig needed rather than a limit the model has.",
       hint="How bright the sky light is; zero leaves shaded sides pitch dark."),
    _b("shadow.enable", GROUP_SHADOW, "Enable Shadow", True,
       "Render the scene depth from the light and darken what it occludes. Off removes "
       "the shadow map pass entirely, including its contact-shadow input.",
       hint="Works out what the light can see and darkens the rest as shadow."),
    _c("shadow.resolution", GROUP_SHADOW, "Resolution", 2048,
       (512, 1024, 2048, 4096),
       "Square depth map edge in texels. A new value rebuilds the map and its filters; "
       "a steady light and scene do not redraw it.",
       hint="Picture quality of the shadow's own photo; higher costs more."),
    _m("shadow.mode", GROUP_SHADOW, "Filter", "pcf",
       tuple(sorted(SHADOW_MODE_CODE)),
       "pcf is a fixed kernel, pcss searches for blockers and grows the kernel with the "
       "penumbra estimate, vsm blurs a two channel moment map to hold back light leaks.",
       hint="How the shadow edge is smoothed: PCF fixed, PCSS adaptive, VSM soft."),
    _c("shadow.samples", GROUP_SHADOW, "Samples", 16, (4, 8, 16, 32),
       "Taps per filtered lookup for pcf and pcss, and the blocker search width for "
       "pcss. For vsm this is the tap count of the blur pass instead. The bottom of the "
       "ladder is the demonstration: at radius 24 on the reference asset, 4 taps leaves "
       "the kernel visible as speckle in the ground shadow where 16 does not. Above 16 "
       "the row is a plateau rather than a look, so the upper stops buy the ceiling the "
       "blocker search and the blur width want, not a softer shadow. The ladder stops at "
       "32 because every rung is a pipeline: the stage folds ``ARP_SHADOW_TAPS`` into the "
       "shader source per variant (``arp_shadow.wgsl``'s 4u | 8u | 16u | 32u domain), so "
       "a rung here is a compile, and the abi's wider ``ARP_MAX_SAMPLES`` guard (48) is "
       "the shader-side bound the loops declare, one stop above the variant domain. A "
       "request past the ladder is refused rather than served.",
       hint="How many probes smooth each shadow edge; 4 shows speckle, 16 is enough."),
    _f("shadow.radius", GROUP_SHADOW, "Radius", 3.0, 0.0, 8.0, 0.1,
       "Filter radius in shadow texels on a map of 2048 edges, so a coarser or finer map "
       "keeps the same physical penumbra and buys silhouette instead. Zero makes a hard "
       "edged mask, which shows the map resolution as stair-stepping; the default sits "
       "above the point where the far clusters still stair-step and below the point "
       "where they merge into one wash. The ceiling is the dissolve point measured at "
       "arp4's calibration -- 8.0 has already dissolved the branch structure inside the "
       "mass -- and the wider band the tone work proposed (64 texels is 3 per cent of "
       "the map and lifts the canopy 8.6 luma, soft to the point of not being there) is "
       "recorded here as the reason NOT to extend: past 8 the row stops buying a look "
       "and the 50-steps-of-headroom rule the mirrors pin would become 610 steps of "
       "unmeasured mush.",
       hint="How soft a shadow's edge is; zero gives a hard stair-step."),
    _f("shadow.bias", GROUP_SHADOW, "Depth Bias", 0.04, 0.0, 0.5, 0.005,
       "Depth bias as a fraction of a scene radius. One knob feeds both the constant "
       "term and the slope term of the adaptive bias, so it stays a distance on the "
       "surface at any map resolution: raising it detaches the shadow from the caster, "
       "lowering it makes surfaces shadow themselves.",
       hint="Slides a shadow along the view; high detaches it from its object."),
    _f("shadow.normal_bias", GROUP_SHADOW, "Normal Bias", 0.02, 0.0, 0.2, 0.005,
       "How far along the surface normal the sample is pushed before it is compared, in "
       "scene radii. Thin geometry needs a small value or the shadow disappears.",
       hint="Nudges each sample off a sloped face; high loses thin leaves."),
    _f("shadow.blocker", GROUP_SHADOW, "Blocker Spread", 1.0, 0.5, 4.0, 0.1,
       "How wide the pcss blocker search reaches relative to the filter radius, and how "
       "much of that spread the penumbra estimate keeps. Ignored by pcf and vsm.",
       hint="How wide PCSS looks for blockers; PCF and VSM ignore it."),
    _f("shadow.vsm_min_variance", GROUP_SHADOW, "VSM Min Variance", 0.002, 0.0, 0.1,
       0.0005, "Floor under the moment map variance. A flat region would otherwise "
       "divide by nothing and report an infinitely soft edge.",
       hint="Sets the softest edge VSM may make; low keeps edges firm."),
    _f("shadow.vsm_max_variance", GROUP_SHADOW, "VSM Max Variance", 0.25, 0.0, 1.0,
       0.01, "Ceiling on the variance, which is what stops the Chebyshev bound from "
             "lighting the far side of a thin caster.",
       hint="Caps how soft VSM may get; a low cap leaks past thin leaves."),
    _f("shadow.vsm_blur", GROUP_SHADOW, "VSM Blur Radius", 2.0, 0.0, 32.0, 0.1,
       "Separable blur radius applied to the moment map, in map texels. The kernel floors a "
       "tap step to half a texel, and the floor is measurable rather than asserted: 0.1, 0.2 "
       "and 0.4 draw byte-identical frames with TAA off, so the first quarter of the ladder "
       "is not a gentler blur but no blur, and the first stop above zero that moves a pixel "
       "is 0.5 (22436 texels against 0.4). A leaf is only a handful of map texels wide on "
       "the reference asset, so the useful band is small and the far end is wasted on "
       "purpose: over the canopy mask 0, 2, 8 and 32 read 157.7, 157.9, 158.4 and 161.0 "
       "luma against 160.7 unlit, and what changes is the ground, where the leaf shadows "
       "lose their edge -- 2 to 32 moves 58848 texels of the acceptance frame. Once the "
       "radius passes the caster's own width the moments stop describing it, the variance "
       "saturates, and light leaks under the leaf instead of the edge softening; 32 is that "
       "frame, and leaks are worst where this is large and the max variance is small.",
       hint="How far the softness spreads; past a leaf's width it leaks."),
    _f("shadow.extent", GROUP_SHADOW, "Light Volume", 1.2, 0.5, 4.0, 0.05,
       "Scale of the orthographic light volume in scene radii, which is framed around "
       "the casters and the ground their shadows land on rather than around the scene "
       "centre. Everything outside it casts nothing, which is how an oversized asset "
       "keeps its own shadow off.",
       hint="How much of the scene the shadow map covers; outside it nothing casts."),
    _b("contact.enable", GROUP_CONTACT, "Enable Contact", True,
       "March the depth buffer along the view ray for a short range and darken where it "
       "hits, which is the only shadow that survives a coarse shadow map. On the tier D "
       "cherry at 1280x720 fitted to 0.80 it is the term that behaves most like a contact: "
       "35.7 per cent of the canopy's texels move, and 3.14 LSB of shade buys 0.66 LSB of "
       "extra crevice-to-face separation -- the best separation per unit of darkening the "
       "group has, because it stops at the first hit instead of tinting everything.",
       hint="Draws the close contact shadow a coarse shadow map would miss."),
    _c("contact.steps", GROUP_CONTACT, "Steps", 16, (4, 8, 16, 24, 32, 48),
       "Screen space marches per pixel. The march stops early on the first hit and "
       "skips empty regions through the Hi-Z pyramid, so the cost is below this count.",
       hint="How many checks each point makes; each stops on the first hit."),
    _f("contact.length", GROUP_CONTACT, "Length", 0.14, 0.0, 1.0, 0.005,
       "March distance in scene radii. Past the depth range the ray has nothing to hit.",
       hint="How far the contact search reaches into the scene."),
    _f("contact.thickness", GROUP_CONTACT, "Thickness", 0.03, 0.0, 0.5, 0.002,
       "How much depth a hit must exceed the ray's own depth by. A small value makes "
       "surfaces shadow themselves; a large one keeps only thick occluders.",
       hint="How deep a hit must be; a small gap makes a face shade itself."),
    _f("contact.power", GROUP_CONTACT, "Power", 2.5, 0.25, 8.0, 0.1,
       "Exponent on the distance falloff of a hit, so where along the march the darkening lands.",
       hint="How quickly the contact shadow fades away; high hugs the touch."),
    _f("contact.min_distance", GROUP_CONTACT, "Start Distance", 0.01, 0.0, 0.2,
       0.002,
       "How far along the ray the march begins, in scene radii. Zero makes every "
       "surface find itself in the depth buffer.",
       hint="Where the search begins; zero makes every face shade itself."),
    _b("gtao.enable", GROUP_GTAO, "Enable GTAO", True,
       "Estimate hemispherical visibility from the depth buffer in screen space and "
       "multiply it into the ambient term. Of the three occlusion terms only it and the "
       "contact shadow darken a crevice more than an open face on a canopy of thin "
       "alpha-tested cards; the distance field does the opposite. Measured on the tier D "
       "cherry at 1280x720 fitted to 0.80 with the sample pinned, it takes 6.28 LSB off a "
       "canopy body of 108.6 over 94.7 per cent of its texels, and the luminance gap "
       "between a crevice band and an open petal face widens by 0.52 LSB of that. The "
       "crevice part is small at this extent because the camera frames the whole tree, and "
       "it does not grow by turning the dial: radius 0.25 and 0.50 buy 7.19 and 7.87 LSB of "
       "level for 0.44 and 0.48 LSB of gap. What decides whether any of it reaches the "
       "picture is the composite, which clips this term under the DFAO floor.",
       hint="Darkens creases from the picture's own depth, added to the sky light."),
    _f("gtao.radius", GROUP_GTAO, "Radius", 0.12, 0.0, 1.0, 0.005,
       "Occlusion query radius in scene radii. Larger values darken crevices and, past "
       "a point, darken whole flat surfaces.",
       hint="How far around a point it looks for cover; large greys flat faces."),
    _c("gtao.samples", GROUP_GTAO, "Samples", 16, (4, 8, 16, 32),
       "Directions sampled per pixel. The pattern rotates every frame and TAA averages "
       "it out, so a low count converges slowly rather than looking wrong in one frame.",
       hint="Directions tried at each point; the pattern turns and TAA blends it."),
    _f("gtao.scale", GROUP_GTAO, "Height Scale", 1.0, 0.0, 4.0, 0.05,
       "How quickly a sample's height above the horizon is allowed to occlude. Zero "
       "turns the estimate into a flat plane test.",
       hint="How tall a neighbour counts as; zero treats everything as flat."),
    _f("gtao.power", GROUP_GTAO, "Power", 1.0, 0.25, 4.0, 0.05,
       "Exponent on the visibility term, so how much of the ambient survives contact.",
       hint="How hard creases are darkened; high leaves less sky light in them."),
    _b("dfao.enable", GROUP_DFAO, "Enable DFAO", True,
       "Sample a distance field volume built from the occupied cells of the scene: the "
       "merged streams' triangles are rasterized into a res-cubed grid over the scene "
       "box, three 13-neighbour chamfer sweeps carry exact world-length distances, and "
       "the encode writes clamp(1 - d / range) into the volume the sampler sphere-"
       "traces. The box the shaded point's own draw contributed is skipped by identity, "
       "and a box that is struck occludes only in proportion to the share of its own "
       "hull its triangles spread over, so a sparse cluster does not paint its bounding "
       "volume. The ownership table holds 512 world boxes after duplicate rows are "
       "folded out, keeps the largest ones when a scene overflows it, and names the "
       "loss once in the notes lane. Measured on the tier D cherry at 1280x720 fitted "
       "to 0.80 with the sample pinned, the lane reads 0.788 mean over the canopy with "
       "0.072 spread against GTAO's 0.830 and 0.150, it moves 99.5 per cent of the "
       "canopy's texels by 9.49 LSB of a 102.1 mean frame luminance, and its crevice "
       "differential keeps the opposite sign to GTAO's: faces lose about 1.1 LSB more "
       "than the crack walls, so the gaps between two blossom clusters come out lighter "
       "than the faces.",
       hint="Darkens creases from a distance map built from the scene's shape."),
    _c("dfao.resolution", GROUP_DFAO, "Resolution", 64, (32, 64, 128),
       "Edge of the distance field volume in voxels. A new value rebuilds the volume: "
       "the rebuild rasterizes the seeded triangles and runs the chamfer sweeps over "
       "res-cubed cells, so its cost follows the cube of this edge and the seeded "
       "triangle count, not the length of the box table. The voxel is also the width "
       "of the tap kernel, so this row weights occlusion as well as sizing it: the "
       "anchored kernel books the near contact at 0.554 / 0.750 / 0.823 at 32 / 64 / "
       "128 voxels (tier D bake), rising toward the lift's own 0.85 reach as the field "
       "sharpens, so a coarse cell keeps its occlusion broad and soft while a fine one "
       "spends its authority on the contact and takes it back from the far wall. The "
       "asset or its representation decides the contents.",
       hint="Detail of the occlusion model; a new value rebuilds it."),
    _f("dfao.range", GROUP_DFAO, "Range", 0.5, 0.0, 4.0, 0.01,
       "Distance over which the field occludes, in scene radii. Beyond it the field "
       "reads as fully open and the march breaks at the volume's wall. The query's "
       "lift and hit floor both scale with it, so narrowing it spends authority on the "
       "contact while widening it lets more rays find a hull: measured on the tier D "
       "cherry at 480x480 with DFAO the only live lane and the sample pinned, the lane "
       "reads 0.784 / 0.843 / 0.788 / 0.775 mean at 0.03 / 0.25 / 0.5 / 1.0 and its "
       "darkest canopy texel 0.710 / 0.786 / 0.735 / 0.714, so the mean response is "
       "not monotone -- the middle undershoots because the widening floor takes "
       "authority from the near tap faster than the widened window pays it back in "
       "hits. The band runs to four scene radii so the reviewer can drive the term past "
       "its useful end; this construction's own measured stops end at 1.0.",
       hint="How far the distance map reaches into the scene."),
    _c("dfao.steps", GROUP_DFAO, "Steps", 6, (2, 4, 6, 8, 12, 16),
       "Rays cast per pixel into the field. Each ray sphere-traces by the distance "
       "field itself with a 12-tap budget, so the step count is an upper bound rather "
       "than a fixed cost. When the field says a tap is solid, the ownership walk "
       "names the blocker and a box distance is 1-Lipschitz, so the walk runs at most "
       "twice per ray and the table's length prices two passes per ray rather than "
       "one per tap.",
       hint="How many probes each point sends into the map; each takes 12 samples."),
    _f("dfao.power", GROUP_DFAO, "Power", 1.0, 0.25, 4.0, 0.05,
       "Exponent on the field's visibility term.",
       hint="How dark the distance map makes creases; high deepens the effect."),
    _b("taa.enable", GROUP_TAA, "Enable TAA", True,
       "Jitter the ARP projection per frame and accumulate history. Off falls back "
       "to an SMAA edge filter over the same frame AND freezes the sampling phase, "
       "so two renders of an unchanged scene are byte-identical (measured: 0 of 13 "
       "consecutive pairs moved a texel, tier D cherry at 700x700). On, the frame "
       "is a running average, and past its window a still view goes byte-still with it "
       "too -- see taa.history.",
       hint="Shifts each frame a little and blends the frames into one picture."),
    _f("taa.history", GROUP_TAA, "History Weight", 0.85, 0.0, 0.98, 0.01,
       "How much of the previous frame survives the blend. The weight is min(this, "
       "1 - 1/frames), so it stops growing once the history holds 1 / (1 - this) "
       "samples; past that window cs_taa hands on a texel whose reprojection landed "
       "back on its own slot untouched, so a still camera goes byte-still instead of "
       "converging to an average that keeps moving. Tier D cherry at 700x700, texels "
       "moved over 2 luma codes between consecutive frames once the window is full: "
       "0.00% here, where the last pair of a twelve-frame walk is identical byte for "
       "byte; 32.06% at 0.0, where nothing accumulates and every frame is one fresh "
       "jittered sample; 1.45% at the 0.98 ceiling, which is not failing to freeze but "
       "asking for a 51-frame window that twelve frames have not filled.",
       hint="Share of the previous frame kept; a still camera settles to steady."),
    # The floor is the shader's, not a rounding choice: cs_taa packs the weight through
    # max(par.taa_clamp, 0.05), so a declared 0.0 would be a slider stop that silently
    # paints 0.05's picture. Naming the reachable minimum instead is
    # what keeps the row honest; 0.05 is already the tightest behaviour the pass has.
    #
    # "Clamp" is the wrong verb for this slider: cs_taa builds the acceptance box as
    # ``extent + extent * max(par.taa_clamp, 0.05)`` (shaders/arp_post.wgsl), so turning the
    # row UP widens the box and keeps MORE history, and turning it down is what cuts the
    # history.  The row is a tolerance, and the shader's own comment calls it that.
    _f("taa.clamp", GROUP_TAA, "Colour Tolerance", 0.35, 0.05, 2.0, 0.05,
       "Size of the colour box a history sample must land inside before it is kept, "
       "scaled by the 3x3 spread of the CURRENT image around the texel, so 1.0 is "
       "the plain box and 0.05 rejects history nearly everywhere -- the frame then "
       "fills its window as if taa.history were low, though it still ends still. What "
       "the box guards is a surface that changed under a camera that did not: a relit "
       "face, a voxel level that swapped. It is not what a camera move costs, because a "
       "move never reaches the box -- any push clears the history outright, so nothing "
       "survives into the next pose to be tested (post.py's scene-revision clear, and "
       "the reason a 0.25 deg orbit is already free of trails). Measured on tier D "
       "cherry at 700x700 over twelve still frames: 0.05, 0.35 and 2.0 all end with the "
       "last pair byte-identical, because past the window the freeze outranks the box.",
       hint="How far a new colour may move before the history is thrown away."),
    _f("taa.jitter", GROUP_TAA, "Jitter Amplitude", 1.0, 0.0, 2.0, 0.05,
       "Sub-pixel offset as a RADIUS in texels, so the sample spread is twice this: "
       "1.0 reaches a texel either side of the pixel centre, while 0.5 is the "
       "largest offset that cannot sample outside the target (ids.jitter_sequence). "
       "It is also the reprojection reach the neighbourhood clamp has to cover, so "
       "raising it costs history, not sharpness alone. Zero makes the sequence a "
       "no-op and leaves the picture on one fixed sample, which is the way to ask what "
       "the jitter contributes: the schedule is not the answer -- both 0.0 and 1.0 end a "
       "twelve-frame still walk byte-identical at tier D 700x700 -- it is the sample "
       "position, since a +-0.5 texel walk is what turns one hard silhouette into the "
       "several different edges the average can soften.",
       hint="How far each frame shifts before mixing; above 0.5 blurs."),
    _f("smaa.threshold", GROUP_POST, "SMAA Threshold", 0.08, 0.0, 1.0, 0.005,
       "Contrast a neighbour pair must straddle before its corner is softened, as the "
       "gap over the luma span of the same triple -- a ratio, not an absolute colour "
       "difference, so it reads the same on a bright silhouette and a dark one. One "
       "never blends anything, the default 0.08 takes real steps and leaves flat and "
       "ramped interiors alone, and the blend itself is scaled by how far the centre "
       "sits off the pair's midpoint, capped at half a texel. Lower catches more "
       "geometry and blurs more interior detail. Only live with TAA off: the accumulate "
       "is the anti-aliaser when the history is running.",
       hint="How sharp an edge must be before SMAA softens it; while TAA is off."),
    _f("tone.exposure", GROUP_POST, "Exposure", 1.0, 0.0, 8.0, 0.05,
       "Multiplier applied to the linear HDR buffer before the operator, so it can push "
       "values past the operator's knee.",
       hint="How bright the whole picture is before the tone curve; high clips."),
    # "Operator" is what the code calls the curve (TONE_OPERATOR_CODE, and the description
    # below keeps the word for the three limbs).  In a name column a person reads it as a job
    # title; the row picks which tone curve the frame is pushed through, so that is the label.
    _m("tone.operator", GROUP_POST, "Tone Curve", "aces",
       tuple(sorted(TONE_OPERATOR_CODE)),
       "reinhard is a single limb curve, aces is the fitted filmic S curve, filmic is a "
       "Hable style shoulder. All three run after exposure and before the display encode. "
       "none is not a fourth curve: it is the identity, so the frame reaches the display "
       "encode with only exposure and the white point multiplied in. It exists to make a "
       "dim frame distinguishable from a crushed one -- a curve maps a brightening back "
       "onto itself, so with any of the three selected, raising exposure past the knee "
       "cannot make a highlight brighter, and the same knob also flattens the mid "
       "tones. Ask for none and the picture is the light rig's own.",
       hint="Tone curve: Reinhard, ACES, Filmic, or None for the raw picture."),
    _f("tone.white", GROUP_POST, "White Point", 1.0, 0.05, 8.0, 0.05,
       "Linear radiance that maps to display white. Every operator is evaluated at "
       "value / white, so raising it DARKENS the frame and lowering it brightens it. One "
       "is the unit radiance the default light rig reaches head on; 2.2, the value this "
       "table shipped with, put the whole frame in the toe of the curve. Both ends are "
       "measured at the defaults: at 0.05 the canopy mask sits at 247.6 luma with 34.8 per "
       "cent of it clipped and its chroma down from 30 to 4 -- a white sheet, which is what "
       "a white point below the encode's reach degenerates into -- and at 8 the same mask "
       "reads 34.0 with 7.9 per cent of it under 8 luma. The floor is the clamp the shader "
       "already applies to this lane, so the slider reaches exactly as far as the encode "
       "can go and no further.",
       hint="What counts as fully white on screen; raising it darkens the picture."),
    _f("tone.contrast", GROUP_POST, "Contrast", 1.0, 0.0, 2.0, 0.01,
       "Slope applied around the middle of the DISPLAY range, after the encode, so 0.5 "
       "here is the grey a person is looking at rather than the linear value that produced "
       "it. One is the identity and zero flattens the frame to mid grey. Pivoting the same "
       "slope in linear instead spends it on the shadows: at 2.0 the tier D cherry frame's "
       "mean channel fell to 63 where the display pivot gives 125, and the shaded canopy "
       "went to solid black, because a linear 0.5 encodes to display 0.74 and everything "
       "below that is pushed a long way down twice as fast.",
       hint="Slope around mid grey; one leaves the picture unchanged."),
    _b("vis.cells", GROUP_VIS, "Cull Cell Boxes", True,
       "Do not draw a voxel box whose eight projected corners bound no sample centre of the "
       "visibility target. Mesh rows are not boxes, are never offered to it, and are byte "
       "identical either way -- measured 0 differing bytes of 3,686,400 at both the acceptance "
       "framing and a frame filling one, tier D leaves at 1280x720. On the voxel arm it offers "
       "2,336,559 boxes over 292 rows, the GPU cull keeps 793,806 of them (33.97%, read back "
       "from the draw arguments' own instance count lane by tools/cell_survivors.py), and it "
       "buys the voxel arm back its ceiling miss: OFF was measured at 3.4519 ms by the "
       "predecessor on this instrument, ON reads 2.599 and 2.596 ms in two certified 9 sample "
       "runs on the final build (card 5-18% utilization, clock 2520 MHz, the fit pose whose "
       "coverage the tool's own record states: the subject spans 0.372 of the frame and covers "
       "2.7% of it) -- still OVER the owner's 2.5 ms ARP-on bar by about 4%, and the cull's own "
       "compute pass is 1.089/1.098 ms of that with the visibility raster it feeds at "
       "0.368/0.370 ms (arp_vis_cull and arp_vis_visibility in the tool's per pass list). An "
       "earlier read on this branch quoted 2.0654 ms ON with a 0.5383 ms cull pass and both "
       "cells under the bar; that split is not reproducible here and the two certified reads "
       "above stand for this build. The certified sweep is the coordinator's; these are shape, "
       "not certificate. The two "
       "defects that held the default at OFF are fixed and re measured on this build: the "
       "first cut bound the packed list at byte 0 of the argument stream, so the cull's table "
       "aliased the draw arguments and the real last survivor fell off the end -- that over "
       "cull failed test_every_material_range_of_a_body_reaches_the_picture at 0.812 "
       "intersection and now reads 0.95865 both ways (tools/matrange_ab.py, painted texels "
       "identical at 7883 with the switch on and off); and the per block atomicAdd compaction "
       "listed survivors in scheduler arrival order, so a re shot frame moved 7 to 23 texels "
       "-- the compaction is three ordered dispatches with no atomic anywhere now, and three "
       "identical shots differ in 0 bytes of 3,686,400 (tools/ab_cells.py --repeat 3, AA "
       "inert). What remains measured is 19 differing texels of 921,600 against the switch "
       "off at the acceptance framing and 9 at a frame filling one: a box whose interior face "
       "was the nearest surface only within depth32float's tie window resolves to a different "
       "triangle, the shade pass rebuilds a near tangent plane instead, and the id lane names "
       "a face the indexed form also contains. Off submits every box of every row the row "
       "level test of raster._off_screen leaves standing and cost the predecessor's certified "
       "read 3.4519 ms on the voxel arm, far past the 2.5 ms bar the cull was written to "
       "meet -- which is why the default stays ON with the cell 4% over it rather than OFF "
       "with it 38% over.",
       hint="Skips screen areas that hold nothing to draw.")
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
    ("vis.cells", 17),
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
# Gates: the switch that decides whether a key is read at all
# ---------------------------------------------------------------------------
# A parameter is *inert* in a state when no pass consults it there.  The pipeline asks a
# question before it reads most lanes -- is the ground plane up, is the shadow map being
# rendered, which filter did the user pick -- and while that question answers the other
# way the key never reaches a shader.  The shipped state is the plain case: ``enable`` is
# off, so the other forty nine keys describe a pipeline that never runs, and
# ``ground.enable`` is off on top of that.
#
# This belongs to the model and not to the panel.  What reads a key is decided by
# ``advrender/raster.py``, ``advrender/shadow.py``, ``advrender/ao.py``,
# ``advrender/post.py`` and the ``arp_*.wgsl`` passes, none of which know that a widget
# exists; the table below is that route written back as data, so the panel, the ``arp``
# verb and a test can each answer "why did moving this change nothing" without any of
# them owning the answer a second time.  ``tools/`` and the tests reach the same sentences
# through :func:`gate_reason`, which is the only reason the wording is here too.
#
# One ``ArpGate`` is one question with one or more acceptable answers, and a tuple of
# gates is the conjunction: every gate has to hold for the key to be read.
# ``_is("shadow.mode", "pcf", "pcss")`` is "the filter is not vsm";
# ``_on("gtao.enable", "dfao.enable", "contact.enable")`` is "some term exists that this
# ground could take occlusion from", and any one of the three satisfies it.  The order
# inside a tuple is the order a reason reads in and it is chosen, not incidental: most
# specific first, so a row that only the vsm filter reads names ``shadow.mode`` before it
# names ``shadow.enable``, and the master switch always comes last because the panel shows
# it once, at the top.  ``_check_gates`` and ``GateTableTest`` both pin that the master gate
# is the final entry, which is what lets the panel treat ``gates(name)[0]`` as the row to
# point a click at.

#: The master switch's key.  Everything except this row is inert while it is off.
MASTER_KEY = "enable"

#: The three switches that can put an occlusion term on the ground.  Named here because
#: ``ground.ao`` hangs on their disjunction, and a reason has to list them in one order.
GROUND_AO_TERMS = ("gtao.enable", "dfao.enable", "contact.enable")


class ArpGate(object):
    """One requirement a parameter has to meet before any pass reads it.

    ``keys`` are the switches able to answer it and ``values`` the values any one of them
    must hold, so the gate holds when at least one key carries at least one of the values.
    That single rule covers both shapes the pipeline uses: several keys make a disjunction
    ("some AO term runs"), several values make a mode set ("the filter is not vsm").
    """

    __slots__ = ("keys", "values")

    def __init__(self, keys, values):
        # type: (tuple, tuple) -> None
        self.keys = tuple(str(key) for key in keys)
        self.values = tuple(values)

    def holds(self, state):
        # type: (object) -> bool
        """Whether ``state`` answers this question the way the key needs."""
        for key in self.keys:
            if _gate_value(state, key) in self.values:
                return True
        return False

    def unmet(self, state):
        # type: (object) -> tuple
        """The keys a caller has to move -- the whole disjunction when it fails."""
        return tuple(key for key in self.keys
                     if _gate_value(state, key) not in self.values)

    def is_switch(self):
        # type: () -> bool
        """Whether this gate asks an on/off question rather than a mode question.

        A reason says "``ground.enable`` is off" for one and "``shadow.mode`` is pcf, not
        vsm" for the other; the split is worth one lookup here rather than a second table
        that can disagree with the first.
        """
        return set(self.values) in ({True}, {False})


def _on(*keys):
    # type: (str) -> ArpGate
    """The requirement that at least one of ``keys`` is on."""
    return ArpGate(keys, (True,))


def _off(key):
    # type: (str) -> ArpGate
    """The requirement that a switch is off -- which is what SMAA asks of TAA."""
    return ArpGate((key,), (False,))


def _is(key, *values):
    # type: (str, str) -> ArpGate
    """The requirement that ``key`` holds one of the mode tokens ``values``."""
    return ArpGate((key,), tuple(str(value) for value in values))


def _gate_value(state, name):
    # type: (object, str) -> object
    """``state``'s coerced answer for the gate key ``name``.

    Gates are read on partial states: a session reply that carries a handful of keys, a
    test that names one, a panel row that cannot yet say a legal value.  A key the state
    does not mention is therefore the table default, exactly as :func:`_value_of` treats
    it.  Unlike ``_value_of``, the fallback also covers a value that will not coerce -- a
    lane out of range says nothing about which switch is holding a row back, and the
    default is the answer the pipeline would have used for it.
    """
    getter = getattr(state, "get", None)
    if callable(getter):
        try:
            return coerce(name, getter(name, default(name)))
        except (ValueError, KeyError):
            return default(name)
    return default(name)


#: ``{key: (ArpGate, ...)}`` -- the conjunction of the questions that have to answer a
#: parameter's way before a pass reads it.  Every one of the fifty keys is a key here,
#: including the ones with nothing in front of them, on purpose: a complete map is what
#: lets :func:`gates` tell "this row has no gate" apart from "nobody looked at this row",
#: and ``_check_gates`` refuses an import that leaves one out.
ARP_GATES = {
    # The master row is the question every other row waits on; it waits on nothing.
    MASTER_KEY: (),

    # The plane exists only inside an ARP frame (advrender/raster.py's ArpGroundStage
    # returns no payload and posts nothing when the switch is off, so the visibility
    # buffer never carries GROUND_PLANE_ID), and two of its five rows need a second pass
    # to exist as well: it cannot receive a shadow from a map that was not rendered, and
    # it cannot receive occlusion from a term that never ran.
    "ground.enable": (_on(MASTER_KEY),),
    "ground.color": (_on("ground.enable"), _on(MASTER_KEY)),
    "ground.size": (_on("ground.enable"), _on(MASTER_KEY)),
    "ground.offset": (_on("ground.enable"), _on(MASTER_KEY)),
    "ground.shadow": (_on("ground.enable"), _on("shadow.enable"), _on(MASTER_KEY)),
    "ground.ao": (_on("ground.enable"), _on(*GROUND_AO_TERMS), _on(MASTER_KEY)),

    # Every lighting row feeds the same shading pass, which the master switch alone
    # decides runs.  No light key gates another: ``arp_shade.wgsl`` adds the ambient and
    # the direct term before it filters either, so an intensity of zero dims the term
    # rather than removing the question -- see the note above ``_check_gates``.
    "light.dir": (_on(MASTER_KEY),),
    "light.intensity": (_on(MASTER_KEY),),
    "light.color": (_on(MASTER_KEY),),
    "light.ambient": (_on(MASTER_KEY),),
    "light.ambient_intensity": (_on(MASTER_KEY),),

    # The shadow group hangs on the prepass: ``arp_shadow_visibility`` returns 1.0 while
    # ``params.shadow_enable`` is 0 -- before it computes a single texture coordinate --
    # and ``advrender/shadow.py`` releases the depth and moment attachments, so the map a
    # filter would read is not there to read.
    "shadow.enable": (_on(MASTER_KEY),),
    "shadow.resolution": (_on("shadow.enable"), _on(MASTER_KEY)),
    "shadow.mode": (_on("shadow.enable"), _on(MASTER_KEY)),
    # Live in all three filters, which is why it carries no mode gate: pcf and pcss take it
    # as the disk loop, and the moment blur takes it as its compiled tap count (one
    # pipeline per ``shadow.samples``, per ``shadow.py``'s variant rule).
    "shadow.samples": (_on("shadow.enable"), _on(MASTER_KEY)),
    # The two lanes below stop at vsm.  ``arp_shadow_visibility`` builds ``receiver`` as the
    # raw window depth, subtracts ``arp_shadow_bias_window`` only on the pcf/pcss routes,
    # and hands ``arp_shadow_vsm`` neither a radius nor a bias -- the moment test is the
    # receiver's own depth against the stored mean.  ``shadow.normal_offset`` is what moves
    # ``receiver`` for every mode, which is why ``shadow.normal_bias`` stays live here.
    "shadow.radius": (_is("shadow.mode", "pcf", "pcss"), _on("shadow.enable"),
                      _on(MASTER_KEY)),
    "shadow.bias": (_is("shadow.mode", "pcf", "pcss"), _on("shadow.enable"),
                    _on(MASTER_KEY)),
    "shadow.normal_bias": (_on("shadow.enable"), _on(MASTER_KEY)),
    # Penumbra widening is the one thing pcss does that the other two filters cannot:
    # ``arp_shadow_pcss`` is the only reader of the blocker search lanes.
    "shadow.blocker": (_is("shadow.mode", "pcss"), _on("shadow.enable"),
                       _on(MASTER_KEY)),
    # The three variance lanes are read inside ``arp_shadow_vsm`` and the blur pass that
    # feeds it, and nothing else.
    "shadow.vsm_min_variance": (_is("shadow.mode", "vsm"), _on("shadow.enable"),
                                _on(MASTER_KEY)),
    "shadow.vsm_max_variance": (_is("shadow.mode", "vsm"), _on("shadow.enable"),
                                _on(MASTER_KEY)),
    "shadow.vsm_blur": (_is("shadow.mode", "vsm"), _on("shadow.enable"),
                        _on(MASTER_KEY)),
    "shadow.extent": (_on("shadow.enable"), _on(MASTER_KEY)),

    # Contact shadows are their own march, encoded only while the switch is on.  The
    # composite multiplies the three terms, so a term is never silenced by its two
    # neighbours: this group's rows need ``contact.enable`` and nothing besides it.
    "contact.enable": (_on(MASTER_KEY),),
    "contact.steps": (_on("contact.enable"), _on(MASTER_KEY)),
    "contact.length": (_on("contact.enable"), _on(MASTER_KEY)),
    "contact.thickness": (_on("contact.enable"), _on(MASTER_KEY)),
    "contact.power": (_on("contact.enable"), _on(MASTER_KEY)),
    "contact.min_distance": (_on("contact.enable"), _on(MASTER_KEY)),

    "gtao.enable": (_on(MASTER_KEY),),
    "gtao.radius": (_on("gtao.enable"), _on(MASTER_KEY)),
    "gtao.samples": (_on("gtao.enable"), _on(MASTER_KEY)),
    "gtao.scale": (_on("gtao.enable"), _on(MASTER_KEY)),
    "gtao.power": (_on("gtao.enable"), _on(MASTER_KEY)),

    "dfao.enable": (_on(MASTER_KEY),),
    "dfao.resolution": (_on("dfao.enable"), _on(MASTER_KEY)),
    "dfao.range": (_on("dfao.enable"), _on(MASTER_KEY)),
    "dfao.steps": (_on("dfao.enable"), _on(MASTER_KEY)),
    "dfao.power": (_on("dfao.enable"), _on(MASTER_KEY)),

    # The history and the clamp are both half of one resolve, and the jitter is not read at
    # all when TAA is off: ``ids.temporal_sampling`` returns the zero offset before it looks
    # at the amplitude, so the jitter knob cannot move a frame that is never resampled.
    "taa.enable": (_on(MASTER_KEY),),
    "taa.history": (_on("taa.enable"), _on(MASTER_KEY)),
    "taa.clamp": (_on("taa.enable"), _on(MASTER_KEY)),
    "taa.jitter": (_on("taa.enable"), _on(MASTER_KEY)),
    # The one gate that runs the other way.  ``post.py`` encodes the three SMAA passes only
    # on the degrade path, which is the path a frame takes when there is no resolve to
    # average -- with TAA on, the threshold sits in a block no pass binds.
    "smaa.threshold": (_off("taa.enable"), _on(MASTER_KEY)),

    # The operator picks which curve the same three numbers go through; ``arp_post.wgsl``
    # reads exposure, white point and contrast before it branches, so no tone row gates
    # another.
    "tone.exposure": (_on(MASTER_KEY),),
    "tone.operator": (_on(MASTER_KEY),),
    "tone.white": (_on(MASTER_KEY),),
    "tone.contrast": (_on(MASTER_KEY),),
    # The switch is a host one: ``ArpVisibilityStage`` picks the entry point pair and the draw
    # call from it, and no shader reads lane 17. It is a parameter and not an environment
    # variable because the picture and the milliseconds both have to be A/B ed with the tools
    # that already exist, and both of them refuse a key the table does not carry.
    "vis.cells": (_on(MASTER_KEY),),
}


def _check_gates():
    # type: () -> None
    """Refuse an import whose gate table does not describe the parameter table.

    A gate is the only reason the panel dims a row, so a table naming a key that does not
    exist, asking a range row for a value it cannot hold, or dropping a parameter would
    print a confident sentence about a control nobody had checked.  Which pass reads which
    lane is pinned where it lives -- ``tests/test_advrender_visibility.py``,
    ``tests/test_advrender_shadow.py``, ``tests/test_advrender_post.py`` -- and this is the
    weaker claim those files cannot make from ``params.py``'s side: that the table is
    complete.  That its sentences come out fit for a tooltip is the separate claim
    :func:`_check_gate_sentences` answers, because a sentence is a property of a gate rather
    than of a row, and one loop over the distinct gates is the honest scope for it.

    Deliberately not modelled: inertness that a *value* at an endpoint causes.  An exposure
    of 0.0 or an intensity of 0.0 silences the term downstream of it, and a person can
    recover from that by moving the same slider back.  A gate is a switch the user is
    looking at while a different switch decides its effect, which is the case the panel
    cannot guess at; stretching the table to endpoints would mark half the rows dim in the
    state they were shipped in and say nothing a readout does not already say.
    """
    missing = [name for name in ARP_PARAM_NAMES if name not in ARP_GATES]
    if missing:
        raise ValueError("arp parameters without a gate entry: " + ", ".join(missing))
    extra = [name for name in sorted(ARP_GATES) if name not in _BY_NAME]
    if extra:
        raise ValueError("arp gates named by no parameter: " + ", ".join(extra))
    if ARP_GATES[MASTER_KEY]:
        raise ValueError("arp master switch carries gates")
    for name, entry in ARP_GATES.items():
        if not isinstance(entry, tuple):
            raise ValueError("arp gates for " + name + " are not a tuple")
        for gate in entry:
            if not isinstance(gate, ArpGate):
                raise ValueError("arp gate for " + name + " is not an ArpGate")
            if not gate.keys or not gate.values:
                raise ValueError("arp gate for " + name + " asks nothing")
            if name in gate.keys:
                raise ValueError("arp gate for " + name + " names the key itself")
            for key in gate.keys:
                item = _BY_NAME[key]
                if item.kind == BOOL:
                    if not gate.is_switch():
                        raise ValueError("arp switch gate for " + name
                                         + " asks a non boolean value of " + key)
                elif item.kind in (MODE, COUNT):
                    for value in gate.values:
                        if str(value) not in [str(choice) for choice in item.choices]:
                            raise ValueError("arp gate for " + name + " asks " + key
                                             + " for a value outside its choices")
                else:
                    raise ValueError("arp gate for " + name + " asks a range row of " + key)
    for name in ARP_PARAM_NAMES:
        reason = gate_reason(name, defaults())
        blocking = blocking_gates(name, defaults())
        if bool(blocking) != bool(reason):
            raise ValueError("arp gate reason for " + name
                             + " disagrees with its blocking gates")
        if reason and not reason.startswith(GATE_PREFIX):
            raise ValueError("arp gate reason for " + name + " does not open with the prefix")


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------

def spec(name):
    # type: (str) -> ArpParam
    """The parameter named ``name``, or a refusal that names what is accepted.

    The lookup is on the object, not on ``str(name)``.  Stringifying a key is the same
    mistake the value side just stopped making: an argument whose ``__str__`` spells a
    declared key -- which is precisely what a half-built state object is -- would otherwise
    name a parameter its caller never typed, through ``coerce``, ``normalize`` and
    ``set_arp_params`` all at once.
    """
    if not isinstance(name, str):
        raise ValueError("unknown arp parameter: " + type(name).__name__)
    item = _BY_NAME.get(name)
    if item is None:
        raise ValueError("unknown arp parameter: " + name)
    return item


def is_known(name):
    # type: (str) -> bool
    return isinstance(name, str) and name in _BY_NAME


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


def hint(name):
    # type: (str) -> str
    """The one-line UI blurb for a parameter, or "" when it has none."""
    return spec(name).hint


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


#: Every sentence :func:`gate_reason` produces opens with these words, so a caller that
#: wants to know whether a string is a gate reason has one test, and the panel can print the
#: clause without the prefix inside a summary line.  The capital is deliberate: the sentence is
#: what a person reads in a tooltip, so it starts a line rather than continuing one.
GATE_PREFIX = "Works only when "


def gates(name):
    # type: (str) -> tuple
    """The gates declared for ``name``, in the order a reason reads them.

    ``()`` means the row is never inert, which only the master switch achieves.
    """
    return ARP_GATES[spec(name).name]


def gated_names():
    # type: () -> tuple
    """Every key that at least one gate can hold back, in declaration order."""
    return tuple(name for name in ARP_PARAM_NAMES if ARP_GATES[name])


def blocking_gates(name, state):
    # type: (str, object) -> tuple
    """The gates of ``name`` that ``state`` does not satisfy; empty when the row is live.

    The order is the table's, so the first element is the gate a panel should point at and
    the last is normally the master switch.
    """
    return tuple(gate for gate in gates(name) if not gate.holds(state))


def is_inert(name, state):
    # type: (str, object) -> bool
    """Whether no pass reads ``name`` in ``state``."""
    return bool(blocking_gates(name, state))


def inert_names(state):
    # type: (object) -> tuple
    """Every key the state holds back, in declaration order."""
    return tuple(name for name in ARP_PARAM_NAMES if is_inert(name, state))


def primary_gate(name, state):
    # type: (str, object) -> ArpGate
    """The nearest gate ``state`` fails, or ``None`` when the row has an effect.

    One gate rather than the conjunction because a person needs one place to go: the
    group's own switch is nearer than the master row, and moving the nearer one is what
    makes the reason change, which is the fastest way to discover the rest.
    """
    for gate in blocking_gates(name, state):
        return gate
    return None


def gate_reason(name, state):
    # type: (str, object) -> str
    """One plain ASCII sentence naming the nearest switch that holds ``name`` back, or ``""``.

    Contract 10.3's rule is that an ineffective switch has to say why, and the sentence is
    built only out of the table: the label of the control a person has to move, plus what to
    do with it.  The wording lives here rather than in the panel because the CLI's ``arp``
    note, the tooltip and a test have to be able to say the same thing about the same state,
    and a second copy of a sentence is a second copy that can drift.

    One clause, for the nearest gate, and not one per failing gate.  A row can sit behind two
    switches at once, and the conjunction of both in plain words runs past what a tooltip line
    holds (:data:`SENTENCE_LIMIT`); the alternative -- naming both and dropping to the keys to
    make them fit -- is the thing this sentence exists to stop.  The row is marked either way,
    the click lands on the switch the sentence names, and the next sentence appears once that
    one moves, so the panel walks a person down the chain one switch at a time.  A caller that
    wants the whole conjunction has :func:`blocking_gates`.

    The key never appears.  ``ground.enable`` is what the ``arp`` verb takes; "Enable Ground"
    is what the row is called, and the reader of a tooltip is looking at the row, not at a
    terminal.  What a caller needs the key for -- a click, a report line, a test -- is on the
    gate object, and :func:`primary_gate` hands that out unchanged.
    """
    blocking = blocking_gates(name, state)
    if not blocking:
        return ""
    return GATE_PREFIX + gate_clause(blocking[0], state)


def gate_value(name, state):
    # type: (str, object) -> object
    """The answer ``state`` gives for the gate key ``name``, the default when it says nothing.

    Public because a gate is only useful beside the value that failed it: the panel's summary
    line asks whether the master switch is on, and a second default lookup written there is how
    a mark and a tooltip come to disagree about one state.
    """
    return _gate_value(state, spec(name).name)


def gate_clause(gate, state):
    # type: (ArpGate, object) -> str
    """One gate, in one clause, in the words a person who does not program can read.

    Without :data:`GATE_PREFIX`, so a caller can stand the clause on its own or lead it with a
    subject of its own choosing.

    Three shapes, one verb each.  A switch reads as what to do with it ("Enable Ground is
    turned on", and "Enable TAA is turned off" for the one gate that runs the other way); a
    mode reads as the setting it has to reach ("Filter is set to vsm"); and a disjunction names
    every control that would answer, because "turn the ambient occlusion on" has no single row
    to point at.

    What the row holds *today* is left out on purpose.  Saying "is pcf, not vsm" needs the
    reader to know which of the two is the wish, it doubles the text a person has to parse to
    find one instruction, and it is the reason the conjunction of two gates overflowed a
    tooltip.  The control already displays its own value; the sentence's whole job is the
    answer the gate wants.  That also makes a clause a function of the gate alone, which is
    what keeps the reachable set at one sentence per distinct gate -- pinned by
    :func:`_check_gate_sentences` and by the table in :mod:`tests.test_advrender_params`.

    No key, no parentheses, no code word: the row label is the only name a person looking at
    this panel owns, and the key a caller needs is on the gate itself.
    """
    keys = gate.unmet(state) or gate.keys
    named = [label(key) for key in keys]
    if not gate.is_switch():
        return "%s is set to %s" % (named[0], _gate_words(gate.values))
    if len(named) > 1:
        # Several keys are a disjunction (the gate holds when any one of them does), so the
        # subject stays singular: "one of A, B or C is turned on".  A bare "A, B or C is
        # turned on" hangs a singular verb off a plural list, and "are" would lie about the
        # gate, which needs only one of them.
        return "one of %s is turned %s" % (", ".join(named[:-1]) + " or " + named[-1],
                                           _switch_word(gate.values[0]))
    return "%s is turned %s" % (named[0], _switch_word(gate.values[0]))


def _gate_words(values):
    # type: (tuple) -> str
    """The acceptable side of a gate, in the words the row itself prints."""
    if set(values) in ({True}, {False}):
        return "on" if values[0] else "off"
    return " or ".join(str(value) for value in values)


def _switch_word(value):
    # type: (object) -> str
    """How this table says a switch's state: on and off, the panel's own words."""
    return "on" if value else "off"


def _gate_shapes():
    # type: () -> tuple
    """The distinct gates the table declares, first-declaration order.

    Two rows that wait on the same question share a :class:`ArpGate` shape, and a sentence is a
    property of that shape rather than of the row, so this is the whole reachable sentence set
    in twelve entries.  Written over the table instead of being a list because a hand-copied
    sentence table is the second copy this module keeps refusing to have.
    """
    shapes = []
    seen = set()
    for name in ARP_PARAM_NAMES:
        for gate in ARP_GATES[name]:
            shape = (gate.keys, gate.values)
            if shape not in seen:
                seen.add(shape)
                shapes.append(gate)
    return tuple(shapes)


def _gate_probe_states():
    # type: () -> tuple
    """Two complete states that together flip every gate key to each of its answers.

    The all-down half is the shipped state and the all-up half is what a person reaches after
    following every sentence on the panel; the mode rides at its last choice and its first.
    Between them every gate is met both when it holds and when it fails, which is what lets
    :func:`_check_gate_sentences` ask whether a clause reads the same in both -- the claim that
    makes the reachable set finite rather than open-ended.

    Only two states and only the keys a gate names, because ``params.py`` is imported by the CLI
    on every ``arp`` call: the exhaustive product belongs in
    :mod:`tests.test_advrender_params`, which can afford it.
    """
    keys = []
    for name in ARP_PARAM_NAMES:
        for gate in ARP_GATES[name]:
            for key in gate.keys:
                if key not in keys:
                    keys.append(key)
    down = dict([(name, default(name)) for name in ARP_PARAM_NAMES])
    up = dict(down)
    for key in keys:
        item = _BY_NAME[key]
        if item.kind in (MODE, COUNT):
            choices = [str(choice) for choice in item.choices]
            down[key] = choices[-1]
            up[key] = choices[0]
        else:
            down[key] = False
            up[key] = True
    return (down, up)


def _check_gate_sentence(where, text):
    # type: (str, str) -> None
    """Refuse a gate sentence that is written for a programmer rather than for a person.

    Five things, all cheap enough to check on every import: it fits one tooltip line
    (:data:`SENTENCE_LIMIT`), it is one ASCII line, and it carries no full stop, no backtick and
    no code word.  The last three are how a key, a shader name or a ``docs`` quotation reaches
    somebody who was never going to type it anywhere -- a dotted key is the common case, and
    banning the dot bans every key this table can write at once.

    This runs over :func:`gate_reason` and :func:`gate_clause` output and over nothing else.  It
    must never be pointed at a parameter's ``hint`` or ``description``, which are prose and end
    in a full stop on purpose: every one of the 50 shipped hints does, and that convention is
    pinned in ``tests/test_advrender_params.py`` by the case
    ``test_labels_and_descriptions_are_real_sentences``.  Feeding a hint through this would
    refuse the import for a rule the hint never owed anybody.
    """
    if not text:
        return
    if len(text) > SENTENCE_LIMIT:
        raise ValueError("arp sentence for " + where + " runs " + str(len(text))
                         + " characters, past the " + str(SENTENCE_LIMIT) + " a tooltip holds")
    for banned in (".", "`"):
        if banned in text:
            raise ValueError("arp sentence for " + where + " carries " + repr(banned)
                             + ", which is a key or a code span, not a word")
    if "params" in text.lower():
        raise ValueError("arp sentence for " + where + " names the uniform block")
    if not text.isascii() or "\n" in text or "\r" in text:
        raise ValueError("arp sentence for " + where + " is not one ASCII line")


def _check_gate_sentences():
    # type: () -> None
    """Refuse an import whose reachable gate sentences are not fit for a tooltip.

    Three claims, one loop.  Every distinct gate writes a sentence that passes
    :func:`_check_gate_sentence`; every gate writes the *same* sentence whatever the state, which
    is what makes the set reachable rather than open-ended; and every row's reason at the shipped
    state is one of those sentences with the prefix on the front.  The exhaustive cross product of
    states is checked in :mod:`tests.test_advrender_params` instead -- a test can afford 384
    states, and an import that re-derived the table on every ``arp`` call could not.
    """
    shapes = _gate_shapes()
    if not shapes:
        raise ValueError("arp gate table declares no gate at all")
    probes = _gate_probe_states()
    for gate in shapes:
        first = gate_clause(gate, probes[0])
        _check_gate_sentence(" / ".join(gate.keys), first)
        for state in probes[1:]:
            if gate_clause(gate, state) != first:
                raise ValueError("arp sentence for " + " / ".join(gate.keys)
                                 + " changes with the state, so the set is not enumerable")
        if not first or first.startswith(GATE_PREFIX):
            raise ValueError("arp gate clause for " + " / ".join(gate.keys)
                             + " does not read as a bare clause")
    for name in ARP_PARAM_NAMES:
        reason = gate_reason(name, defaults())
        _check_gate_sentence(name, reason)
        blocking = blocking_gates(name, defaults())
        if reason and not reason.startswith(GATE_PREFIX):
            raise ValueError("arp gate reason for " + name + " does not open with the prefix")
        if reason and not reason.endswith(gate_clause(blocking[0], defaults())):
            raise ValueError("arp gate reason for " + name + " is not its nearest gate alone")


# ---------------------------------------------------------------------------
# Values in, values out
# ---------------------------------------------------------------------------

def _refuse(item, raw, wanted):
    # type: (ArpParam, object, str) -> None
    raise ValueError("arp " + item.name + " wants " + wanted + ", got " + _plain(raw))


def _as_number(value):
    # type: (object) -> object
    """``value`` as a float, or ``None`` when it is neither a number nor numeric text.

    Only three things count: a real ``int``, a real ``float``, and text.  That exclusion is
    the point, because the gate used to widen itself.  ``coerce`` reached for
    ``float(str(value).strip())`` on the COUNT branch and ``float(value)`` on the FLOAT
    branch, and either one accepts an object that merely *knows how to say a number* --
    a ``Decimal``, a ``Fraction``, anything with ``__float__``, and on the COUNT side
    anything whose ``__str__`` spells digits.  A caller cannot be caught lying to a
    validator that agrees to believe its ``repr``.  The panel hands over ``float`` and
    ``int``, the CLI hands over ``str``, ``json`` hands over ``float``, ``int`` and ``str``,
    and those three spellings are the whole grammar this table can also emit back through
    :func:`format_value`, which is the round trip the acceptance case pins.

    Text has to be ASCII and free of the underscore separator.  Python reads Unicode
    decimal digits, so a full-width 2048 pasted out of a document is the number 2048 to
    ``float``, and its literal separators make 2_048 the same.  Both reach a shader lane
    from a spelling no control can show and no :func:`format_value` will ever write back.
    Exponents stay legal for exactly that round trip: ``"%.6g"`` prints ``1e-05``, so
    refusing the ``e`` form would break the CLI text loop.
    """
    if isinstance(value, bool):
        # ``bool`` is an ``int``, and ``True`` is not a number to a render table: it is a
        # switch handed to a lane that stores floats.  Refused on every numeric branch.
        return None
    if isinstance(value, (int, float)):
        try:
            # OverflowError: float(10 ** 400) is a plain int that is too large to be a lane
            # value, and it is exactly what a CLI caller typing a big number gets.
            return float(value)
        except OverflowError:
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text or not text.isascii() or "_" in text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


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
    # Text, tuple or list, and nothing else.  The old branch would take *any* iterable and
    # ``list()`` it, which is a hole with three separate shapes: a ``set`` of three colours
    # came out ordered by hash rather than by position, so the same input gave a different
    # red after a rehash; a ``dict`` was read by its KEYS, so ``{0: 0.4, 1: 0.4, 2: 0.44}``
    # became the direction (0, 1, 2) and the values were silently thrown away; and
    # ``b"\x01\x02\x03"`` was a direction too.  A component of a colour is positional, so a
    # container with no agreed order cannot express one.
    if isinstance(raw, str):
        parts = [piece for piece in raw.replace(";", ",").split(",") if piece.strip()]
    elif isinstance(raw, (tuple, list)):
        parts = list(raw)
    else:
        parts = None
    if parts is None or len(parts) != 3:
        _refuse(item, raw, "three numbers")
    values = []
    for piece in parts:
        value = _as_number(piece)
        if value is None:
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

    Wrong *type* is a refusal too, and on every branch.  The rule is that a value arrives
    either as the text the CLI typed or as the Python type the parameter stores, and an
    object of some other type is a caller bug rather than something to interrogate with
    ``str()``.  That is the general form of the hole ``tone.operator none`` exposed:
    ``str(None)`` is the word ``none``, so a validator that stringifies accepts what an
    author never chose.  ``name`` follows the same rule -- it has to be text, or an object
    that knows how to print a key can move that key.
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
        # A mode is a name, so it is folded and not cast.  ``str(None)`` is the word
        # "none", which is a choice ``tone.operator`` now carries: casting would let a
        # session that lost its value ask for the identity operator and never be told,
        # the same way a ``None`` reaching a float lane would read as a number if it
        # were stringified.  Anything that is not text is refused with the menu named.
        if not isinstance(value, str):
            _refuse(item, value, "one of: %s" % ", ".join(item.choices))
        token = value.strip().lower()
        if token not in item.choices:
            _refuse(item, value, "one of: %s" % ", ".join(item.choices))
        return token
    if item.kind == COUNT:
        # Was ``float(str(value).strip())``: the same ``str()`` that turned ``None`` into the
        # mode ``none``.  Here it turned any object whose ``__str__`` spells digits into a
        # legal count, so a ladder member could be reached by an argument that is not a
        # number at all.  ``_as_number`` keeps the text path the CLI needs.
        number = _as_number(value)
        if number is None:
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
    number = _as_number(value)
    if number is None:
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
    persisted a state older than this table can still read it back.  A key that is not
    text raises either way: ``str(key)`` was the lookup, and an object that only prints as
    a declared parameter is a caller bug rather than a name -- the same rule ``spec`` and
    ``coerce`` hold on the other side of the pair.
    """
    result = defaults()
    if not isinstance(state, dict):
        raise ValueError("arp state must be a dict, got " + type(state).__name__)
    for key, value in state.items():
        if not isinstance(key, str):
            raise ValueError("arp parameter keys must be text, got "
                             + type(key).__name__)
        name = key
        if not is_known(name):
            if known_only:
                continue
            raise ValueError("unknown arp parameter: " + name)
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


_check_gates()


_check_gate_sentences()
