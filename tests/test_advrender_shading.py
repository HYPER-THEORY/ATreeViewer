"""Lock the ARP lighting rig: ``shaders/arp_shade.wgsl`` against ``advrender`` (dev6, SPEC 5.3).

Runnable three ways, no pytest::

    python tests/test_advrender_shading.py
    python -m unittest tests.test_advrender_shading
    py -X utf8 -m unittest tests.test_advrender_shading -v

What this file is
-----------------

The ARP frame is only lit if five numbers survive a four hop chain: a ``params.py`` row,
an ``abi.py`` lane, an ``ArpParams`` struct field, and an expression in ``arp_shade.wgsl``
that multiplies something by it.  Every one of those hops is a place a parameter can become
a control that moves no pixels -- the repo calls that class of defect an *inert switch*, and
``params.py``'s gate table exists so the panel can at least say why.  This suite checks the
chain from the shader text backward, which is the direction a drift actually happens in: the
table gets a new row, the packer gets a lane, and the shader keeps ignoring it.

It is a **source level** suite on purpose.  ``arp_shade.wgsl`` has no CPU twin, the pixel
proof of these five knobs lives in the visual record (and in
``test_advrender_post.py``'s direction arm, which fails loudly if the normal stops reaching
the output), and a test that asked a real device to shade a frame would take seconds and
still only prove the terms are non-zero rather than that each field lands where the model
needs it.  What a text test can pin is the shape of the model: that the transmission term is
not gated by the factor that vanishes when the sun is behind the leaf, that the ambient
reads the hemisphere rather than a constant, and that the light lanes have readers.

The eight groups:

``LightLaneTest``
    Each ``light.*`` key: a lane in the derived ``abi.ARPPARAMS_LAYOUT``, a field of the
    ``ArpParams`` struct in ``arp_abi.wgsl`` at that lane, and a non comment read of that
    field by ``arp_shade.wgsl``.  Also the reverse direction -- a name read by the shader
    has to be a parameter, so the shader cannot invent a lane.

``LightModelTest``
    The shape of ``arp_shade_light``: the Lambert term multiplies diffuse and specular and
    not the subsurface colour, the back scattering lobe has its own direction test, the
    ambient is a hemisphere built from ``n.y`` and two gains centred on unity, and the
    surface itself still comes from ``common.wgsl``'s ``material_eval``.

``FrameUniformMirrorTest``
    The frozen layout: 56 lanes / 224 bytes, the light trio at 36..47 in the struct order,
    no intensity lane anywhere in it, and no shader on either path reading the trio.  That
    mirror is inert by construction and ``abi.py``'s module docstring is the place that says
    so, so the docstring is checked against the same arithmetic.

``LodContractTest``
    Every texture read of the shade pass is ``textureLoad`` or ``textureSampleLevel``, the
    level it asks for is the expression ``mesh.wgsl`` asks for, and the block that carries that
    level is the renderer's own frame group bound at group 1 -- so the same triangle resolves
    the same texel on both paths.

``DefaultOnceTest``
    The lighting defaults exist in exactly one table.  ``geometry.pack_frame_uniform``
    calibrates the frozen mirror from the same triples, ``params.py`` mirrors *it*, and the
    two have to agree or an ARP frame and a shipped frame describe different lights.

``ParamModelTest``
    SPEC D3's hygiene rules for the owned module: no Qt and no wgpu in ``params.py``, the
    enable defaults the spec names, one control per field, and no lighting key inert once
    ARP is actually on.

``BandTableTest``
    The widened rows are a contract, not a preference: each publishes the band the visual
    audit asked for, still refuses one past each edge, and justifies the edge in its own
    ``desc`` with the number the row actually carries.

``ToneOperatorTest``
    ``tone.operator none`` is declared in the table, the code map and ``arp_abi.wgsl`` at the
    same value, and the encode's side of it -- which is dev5's file -- is checked to either
    be missing (and named as the open request) or be an identity.

Why some helpers live here
--------------------------

``tests/test_advrender_abi.py`` parses the ``ArpParams`` struct already, but for field *order*
and lane totals rather than for who reads what, and it is dev1's file; the scans this suite
needs instead -- :func:`strip_comments`, :func:`struct_fields`, :func:`arp_param_bindings` --
are inlined here rather than imported, so neither suite can break the other by refactoring.
:func:`python_source` exists because three cases read a *module* rather than a shader, and a
suite that pins a docstring or a bind group has to close what it opens.
"""

from __future__ import annotations

import inspect
import os
import re
import struct
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np

from atreeviewer.render import geometry  # noqa: E402
from atreeviewer.render.advrender import abi  # noqa: E402
from atreeviewer.render.advrender import loader  # noqa: E402
from atreeviewer.render.advrender import params  # noqa: E402

SHADER_DIR = loader.ARP_SHADER_DIR

#: The keys this suite is about, in lane order.
LIGHT_KEYS = ("light.dir", "light.color", "light.ambient",
              "light.intensity", "light.ambient_intensity")

#: ``params.py`` key -> ``FrameUniform`` keyword the frozen mirror is filled from, which is
#: the whole of ``renderer.ARP_LIGHT_KWARGS`` and is restated rather than imported so that a
#: seam edit has to be a deliberate one.
MIRROR_KEYS = {"light.dir": "light_dir", "light.color": "light_color",
               "light.ambient": "ambient"}

#: The five ``FrameUniform`` lanes the shade pass is allowed to care about, in the struct's
#: own order.  Everything else in the block belongs to the shipped pipeline.
FRAME_TRIO = ("light_dir", "light_color", "ambient")


def shader_text(name):
    """Raw WGSL for ``name`` (no ``.wgsl`` suffix)."""
    path = os.path.join(SHADER_DIR, name + ".wgsl")
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def strip_comments(text):
    """``text`` with every ``//`` line comment removed, code positions preserved.

    The reads this suite counts are semantic, and a comment that names a field is not one.
    Neither ARP shader carries a string literal, so cutting at ``//`` cannot eat code.
    """
    out = []
    for line in text.split("\n"):
        index = line.find("//")
        out.append(line if index < 0 else line[:index])
    return "\n".join(out)


def struct_fields(text, name):
    """Ordered ``[(field, lane_or_None)]`` for ``struct name`` in WGSL text ``text``.

    The lane comes from the struct's own ``//`` comment when it carries one, which is the
    only reason this can be a check rather than a comparison of two python lists that can
    both be wrong.
    """
    match = re.search(r"struct\s+%s\s*\{(.*?)\n\};" % re.escape(name), text, re.S)
    if match is None:
        raise AssertionError("no struct %s in the shader text" % name)
    fields = []
    for line in match.group(1).split("\n"):
        body = line.split("//")[0].strip()
        note = line.split("//")[1] if "//" in line else ""
        decl = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\s*:", body)
        if decl is None:
            continue
        lanes = re.findall(r"\b(\d+)\b", note)
        fields.append((decl.group(1), int(lanes[0]) if lanes else None))
    return fields


def arp_param_bindings(text):
    """Every WGSL identifier in ``text`` bound to the ``ArpParams`` type.

    Function parameters (``arp_lib_shadow`` takes the block by value) and typed ``let``/``var``
    declarations both count, so a suite can ask who reads the block without knowing what the
    author called it -- which is also why the binding name differs per shader: ``arp_params``
    in the shade and ground passes, ``arp_ao_par`` in ``arp_ao``, ``arp_post_par`` in
    ``arp_post``.
    """
    return sorted(set(re.findall(r"\b([a-z_][a-z0-9_]*)\s*:\s*ArpParams\b", text)))


def frame_uniform_lanes():
    """``{field: first lane}`` for ``FrameUniform``, from its declaration order.

    ``view`` and ``proj`` are ``mat4x4`` (16 lanes each) and the rest are vec4/scalars, so
    a running counter reproduces the offsets the struct lays down without trusting a
    comment to still say the truth.
    """
    text = shader_text("common")
    sizes = {"mat4x4<f32>": 16, "vec4<f32>": 4}
    lanes = {}
    cursor = 0
    for field, _note in struct_fields(text, "FrameUniform"):
        decl = re.search(r"%s\s*:\s*([^,/]+)" % re.escape(field), text)
        kind = decl.group(1).strip().rstrip(",") if decl else ""
        width = sizes.get(kind, 1)
        lanes[field] = cursor
        cursor += width
    return lanes, cursor


def geometry_identity():
    """A 4x4 identity as float32, the shape ``pack_frame_uniform`` insists on."""
    return np.eye(4, dtype=np.float32)


def frame_lanes(block):
    """The integer view of a packed frame block, which is how the packer writes its u32 lanes."""
    return np.asarray(block, np.float32).view(np.uint32)


def python_source(*parts):
    """Text of a python file under ``atreeviewer/render``, read with the handle closed."""
    path = os.path.join(_ROOT, "atreeviewer", "render", *parts)
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


class LightLaneTest(unittest.TestCase):
    """Every lighting parameter has a lane, a field, and a reader."""

    @classmethod
    def setUpClass(cls):
        cls.shade = strip_comments(shader_text("arp_shade"))
        cls.shadow_lib = strip_comments(shader_text("arp_lib_shadow"))
        cls.abi_wgsl = shader_text("arp_abi")
        cls.fields = dict(struct_fields(cls.abi_wgsl, "ArpParams"))

    def test_every_light_key_has_a_lane_and_a_struct_field(self):
        lanes = params.lane_map()
        for key in LIGHT_KEYS:
            with self.subTest(key=key):
                self.assertTrue(params.is_known(key), "%s is not a parameter" % key)
                self.assertIn(key, lanes, "%s reaches no ArpParams lane" % key)
                field = params.wgsl_field(key)
                self.assertIn(field, self.fields,
                              "%s is packed but %s declares no such ArpParams field"
                              % (key, field))

    def test_packed_lane_and_declared_lane_agree(self):
        """The python lane table, the derived layout and the WGSL comment are one fact."""
        lanes = params.lane_map()
        for key in LIGHT_KEYS:
            field = params.wgsl_field(key)
            lane = lanes[key]
            _code, (layout_name, _component) = abi.ARPPARAMS_LAYOUT[lane]
            self.assertEqual(key, layout_name,
                             "lane %d of the packer is %s, the table says %s"
                             % (lane, layout_name, key))
            self.assertEqual(field.replace(".", "_"), layout_name.replace(".", "_"))
            declared = self.fields[field]
            if declared is not None:
                self.assertEqual(declared, lane,
                                 "arp_abi.wgsl puts %s at lane %d, params.py at %d"
                                 % (field, declared, lane))

    def test_every_light_field_is_read_by_the_shade_stage(self):
        """The acceptance claim: no lighting knob is an inert switch.

        A field can survive the packer and still be multiplied by nothing.  Each of these
        five has to appear as a member access on the block's binding name, and the count is
        per field so a rename of the binding cannot satisfy it with a comment.
        """
        for key in LIGHT_KEYS:
            field = params.wgsl_field(key)
            hits = re.findall(r"\barp_params\.%s\b" % re.escape(field), self.shade)
            self.assertGreaterEqual(len(hits), 1,
                                    "arp_shade.wgsl never reads arp_params.%s, so %s is a "
                                    "control that moves no pixels" % (field, key))

    def test_the_direction_is_shared_with_the_shadow_map(self):
        """``light.dir`` has to be the vector the shadow is cast along, not a second one."""
        self.assertRegex(self.shadow_lib, r"\bparams\.light_dir\b",
                         "arp_lib_shadow.wgsl builds its light space from another vector, so "
                         "rotating light.dir would move the lit side and leave the shadow")

    def test_the_shader_reads_no_field_that_is_not_a_parameter(self):
        """The reverse hop: a read of an unpadded name means the block was edited alone.

        Only bindings that are actually ``ArpParams`` count.  ``arp_shade_asset`` names a
        ``DrawParams`` record ``params`` as well -- that is the renderer's 32 lane draw row,
        copied byte for byte by ``sources.py``, and its fields are not ARP parameters.
        """
        names = set(params.lane_map()) | set(abi.RESERVED_PARAMS_LANES)
        allowed = set(params.wgsl_field(n) for n in names)
        for label, source in (("arp_shade.wgsl", self.shade),
                              ("arp_lib_shadow.wgsl", self.shadow_lib)):
            bindings = set(arp_param_bindings(source)) | {"arp_params"}
            if label == "arp_lib_shadow.wgsl":
                self.assertIn("params", bindings,
                              "arp_lib_shadow no longer takes the block by a discoverable "
                              "name, so this check would pass on nothing")
            reads = set()
            for binding in bindings:
                reads.update(re.findall(r"\b%s\.([a-z0-9_]+)\b" % re.escape(binding), source))
            for field in sorted(reads):
                with self.subTest(shader=label, field=field):
                    self.assertIn(field, allowed,
                                  "%s reads %s, which params.py does not pack"
                                  % (label, field))


class LightModelTest(unittest.TestCase):
    """The shape of ``arp_shade_light``: three terms, each with its own geometry."""

    @classmethod
    def setUpClass(cls):
        cls.text = strip_comments(shader_text("arp_shade"))
        start = cls.text.index("fn arp_shade_light(")
        tail = cls.text[start:]
        depth = tail.index("{")
        balance = 0
        for index in range(depth, len(tail)):
            if tail[index] == "{":
                balance += 1
            elif tail[index] == "}":
                balance -= 1
                if balance == 0:
                    break
        cls.body = tail[depth + 1:index]

    def statements(self):
        """``{name: text}`` for the ``let`` bindings of the body, continuation lines joined.

        The terms of the model are what the assertions are about, and the last one is written
        across two source lines, so a line scan would miss it.
        """
        joined = re.sub(r"\s*\n\s*", " ", self.body)
        found = {}
        for match in re.finditer(r"let\s+([a-z0-9_]+)\s*=\s*([^;]*);", joined):
            found[match.group(1)] = match.group(2).strip()
        return found

    def test_the_direct_term_is_lambert_on_diffuse_and_specular_only(self):
        """``subsurface_color`` must not ride inside the ``ndl`` factor.

        That is the defect this stage had: the transmission colour was summed into the
        bracket ``ndl`` multiplied, so a term that peaks when the sun is *behind* the leaf
        was gated by the factor that is zero exactly then, and the shaded half of a two
        sided card fell to ambient alone.
        """
        terms = self.statements()
        for name in ("direct", "transmit", "indirect"):
            self.assertIn(name, terms, "no %s term in arp_shade_light" % name)
        direct = terms["direct"]
        self.assertIn("ndl", direct)
        self.assertIn("diffuse", direct)
        self.assertIn("spec", direct)
        self.assertNotIn("subsurface", direct,
                         "the Lambert factor is gating the transmission term again: %s"
                         % direct)

    def test_the_transmission_term_has_its_own_lobe(self):
        """Back scattering exists, is lit by ``radiance``, and is not gated by ``ndl``."""
        terms = self.statements()
        self.assertIn("transmit", terms, "no transmission term in the shade stage")
        transmit = terms["transmit"]
        self.assertIn("subsurface_color", transmit)
        self.assertIn("radiance", transmit)
        self.assertIn("back", transmit)
        self.assertNotIn("ndl", transmit,
                         "transmission is gated by the front facing term: %s" % transmit)
        self.assertRegex(self.body, r"(?:let|var)\s+back\s*=",
                         "the lobe factor is never built")
        self.assertRegex(self.body, r"arp_params\.light_dir\.xyz",
                         "the lobe has no light vector to work against")

    def test_a_degenerate_lobe_axis_cannot_produce_a_nan(self):
        """``n == ldir`` makes the axis a zero vector; the length test has to come first."""
        self.assertRegex(self.body, r"if\s*\(\s*axis_len2\s*>\s*[0-9.e_-]+\s*\)",
                         "the axis is normalised without a length guard")
        self.assertRegex(self.body, r"pow\s*\(\s*max\s*\(\s*facing\s*,\s*0\.0\s*\)",
                         "the lobe can go negative, which a pow turns into a NaN")

    def test_the_ambient_is_a_hemisphere_and_not_a_constant(self):
        """A flat ambient is base colour times a constant: the one term with no direction."""
        start = self.text.index("fn arp_shade_ambient_irradiance(")
        body = self.text[start:self.text.index("\n}", start)]
        self.assertRegex(body, r"n\.y",
                         "the ambient ignores the normal, so it cannot shade a hemisphere")
        self.assertIn("ARP_AMBIENT_SKY_GAIN", body)
        self.assertIn("ARP_AMBIENT_GROUND_GAIN", body)
        self.assertIn("arp_params.light_ambient.rgb", body)
        self.assertIn("arp_params.light_ambient_intensity", body)
        self.assertRegex(body, r"clamp\s*\(\s*n\.y\s*\*\s*0\.5\s*\+\s*0\.5",
                         "the half vector is not centred on the horizon")

    def test_the_gains_are_centred_so_the_default_level_is_unchanged(self):
        """``up == 0.5`` must return the calibration the flat ambient had.

        The pair is what lets this model keep the shipped ambient default: a horizontal
        surface gets the sky and ground gains averaged, and the constants are written so
        that average is exactly one.  Drift either constant by ten percent and the whole
        frame changes brightness, which is the kind of coupling a comment cannot protect.
        """
        def constant(name):
            match = re.search(r"const\s+%s\s*:\s*f32\s*=\s*([0-9.]+)\s*;" % name, self.text)
            self.assertIsNotNone(match, "%s is not declared" % name)
            return float(match.group(1))

        sky = constant("ARP_AMBIENT_SKY_GAIN")
        ground = constant("ARP_AMBIENT_GROUND_GAIN")
        self.assertGreater(sky, ground, "the sky half is dimmer than the ground half")
        self.assertAlmostEqual(1.0, (sky + ground) / 2.0, places=6,
                               msg="a horizontal surface no longer reads the calibrated "
                                   "ambient level (%.4f)" % ((sky + ground) / 2.0))
        self.assertGreater(ground, 0.0, "the down facing half went black")

    def test_the_indirect_term_is_still_ambient_gated_by_ao(self):
        terms = self.statements()
        indirect = terms["indirect"]
        self.assertIn("diffuse", indirect, "no diffuse contribution from the ambient")
        self.assertIn("surf.ao", indirect,
                      "the indirect term stopped reading the material's AO")
        self.assertIn("irradiance", indirect,
                      "the indirect term uses a constant instead of the hemisphere")

    def test_all_three_terms_reach_the_return(self):
        """A term that is built and never added is the same defect wearing a different hat."""
        returns = re.findall(r"return\s+([^;]+);", self.body)
        self.assertEqual(1, len(returns), self.body)
        added = [term.strip() for term in returns[0].split("+")]
        for name in ("direct", "transmit", "indirect"):
            self.assertIn(name, added,
                          "arp_shade_light builds %s and does not return it: %s"
                          % (name, returns[0]))

    def test_shadow_and_light_are_kept_apart(self):
        """Ambient is unshadowed; only the direct and transmitted halves lose the light.

        A canopy whose ambient half is multiplied by the shadow map greys out uniformly under
        itself, which is the flat look this stage exists to remove.  ``transmit`` is allowed
        the shadow term, but through the documented leak rather than as a plain factor.
        """
        statements = self.statements()
        self.assertIn("sh", statements["direct"].split(),
                      "the shadow term no longer gates the direct light")
        ambient = statements["indirect"].split()
        self.assertNotIn("sh", ambient,
                         "the ambient was shadowed, which is how a canopy turns flat grey")
        self.assertIn("irradiance", ambient)
        leak = statements["transmit"]
        self.assertIn("ARP_TRANSMIT_SHADOW_LEAK", leak,
                      "the transmission term lost its shadow coupling entirely")
        self.assertNotRegex(re.sub(r"mix\s*\(.*?\)", "", leak, flags=re.S), r"\bsh\b",
                            "transmission is multiplied by raw shadow, so a thin leaf in "
                            "shade goes fully black: %s" % leak)

    def test_the_surface_still_comes_from_common_wgsl(self):
        """Reuse, not restatement: ``common.wgsl`` is byte frozen for the normal pipeline."""
        full = shader_text("arp_shade")
        self.assertIn("material_eval(", full)
        self.assertIn("shade_fragment(", full)
        for fn in ("fn material_eval", "fn shade_fragment"):
            self.assertIn(fn, shader_text("common"), "%s is not in common.wgsl" % fn)
            self.assertNotIn(fn, full,
                             "arp_shade.wgsl redefines %s instead of including it" % fn)
        self.assertIn("CH_WORLD_NORMAL", full)
        self.assertRegex(strip_comments(full), r"f\.channel\s*=\s*CH_WORLD_NORMAL\s*;",
                         "the dispatcher is not asked for the normal channel")
        self.assertRegex(strip_comments(full), r"f\.srgb_target\s*=\s*0u\s*;",
                         "the pass lets finalize() encode, but the HDR attachment is linear")

    def test_the_double_sided_turn_is_left_to_the_dispatcher(self):
        """``two_sided`` has to reach ``common.wgsl``'s branch and be read back, not redone."""
        self.assertRegex(self.body, r"let\s+n\s*=\s*normalize\(normal\)",
                         "the stage recomputes the normal instead of trusting the turn")
        self.assertNotIn("two_sided", self.body,
                         "arp_shade_light applies its own two sided turn; shade_fragment "
                         "already did, and two turns make a headlight")
        common = shader_text("common")
        self.assertRegex(common, r"two_sided\s*>\s*0u\s*\|\|\s*axis\)\s*&&\s*dot\(normal,"
                                 r"\s*view_dir\)\s*>\s*0\.0",
                         "common.wgsl's two sided turn moved, so this stage's reading of the "
                         "returned normal is stale")


class FrameUniformMirrorTest(unittest.TestCase):
    """The frozen 56 lane block: the trio is at 36..47, unread, and cannot grow."""

    def test_the_layout_is_frozen_at_fifty_six_lanes(self):
        self.assertEqual(224, geometry.FRAME_UNIFORM_SIZE)
        self.assertEqual(56, geometry.FRAME_UNIFORM_LANES)
        self.assertEqual(0, geometry.FRAME_UNIFORM_SIZE % 16,
                         "the block is no longer a whole number of 16 byte alignment units")
        _lanes, total = frame_uniform_lanes()
        self.assertEqual(56, total,
                         "the struct now declares %d lanes, not the frozen 56" % total)
        self.assertEqual(total * 4, geometry.FRAME_UNIFORM_SIZE,
                         "the struct and the python byte count disagree")

    def test_the_light_trio_sits_at_the_reserved_thirty_six_to_forty_seven(self):
        lanes, _total = frame_uniform_lanes()
        self.assertEqual(36, lanes["light_dir"], "light_dir moved off lane 36")
        self.assertEqual(40, lanes["light_color"], "light_color moved off lane 40")
        self.assertEqual(44, lanes["ambient"], "ambient moved off lane 44")
        self.assertEqual(48, lanes["channel"],
                         "the trio is no longer the last thing before the integer block")

    def test_the_packer_writes_the_trio_and_stays_inside_the_layout(self):
        block = geometry.pack_frame_uniform(
            view=geometry_identity(), proj=geometry_identity(), eye=(0.0, 0.0, 1.0),
            channel=0, srgb_target=0, alpha_clip=0.5, light_dir=(0.0, 2.0, 0.0),
            light_color=(1.0, 0.0, 0.0), ambient=(0.0, 0.0, 1.0))
        values = np.asarray(block, np.float32)
        self.assertEqual(56, len(values))
        self.assertEqual([0.0, 1.0, 0.0, 0.0], [round(float(v), 6) for v in values[36:40]],
                         "the direction is not normalised into 36..38 with w zero")
        self.assertEqual([1.0, 0.0, 0.0, 0.0], [round(float(v), 6) for v in values[40:44]])
        self.assertEqual([0.0, 0.0, 1.0, 0.0], [round(float(v), 6) for v in values[44:48]])
        ints = frame_lanes(block)
        self.assertEqual(0, int(ints[48]) & 1, "the integer block started inside the trio")
        self.assertEqual(0, int(ints[47]), "lane 47 is an integer again, not ambient's w")

    def test_no_shader_on_either_path_reads_the_mirror(self):
        """The claim ``abi.py`` makes about the trio, checked rather than asserted in prose.

        Nothing reads ``Frame.light_dir`` anywhere in ``atreeviewer/render/shaders``, which is
        why the ARP rig had to go into ``ArpParams`` and why the frozen block stayed frozen.
        If this ever finds a reader, the mirror stopped being inert and the docstring and
        ``params.py``'s calibration note have to be rewritten in the same commit.
        """
        names = "|".join(FRAME_TRIO)
        pattern = re.compile(r"\b(?:Frame|frame|f|F)\.(%s)\b" % names)
        found = []
        for entry in sorted(os.listdir(SHADER_DIR)):
            if not entry.endswith(".wgsl"):
                continue
            text = strip_comments(shader_text(entry[:-5]))
            for match in pattern.finditer(text):
                found.append("%s:%s" % (entry, match.group(0)))
        self.assertEqual([], found,
                         "a shader started reading the frozen mirror: %s" % ", ".join(found))

    def test_the_frozen_block_has_no_lane_for_an_intensity(self):
        """Why ``ArpParams`` carries two knobs the mirror cannot: there is no room."""
        text = strip_comments(shader_text("common"))
        self.assertNotIn("light_intensity", text)
        self.assertNotIn("light_ambient_intensity", text)
        source = python_source("renderer.py")
        block = re.search(r"ARP_LIGHT_KWARGS[^=]*=\s*\{(.*?)\}", source, re.S)
        self.assertIsNotNone(block, "renderer no longer routes the rig to the frozen mirror")
        routed = dict(re.findall(r'"([a-z.]+)"\s*:\s*"([a-z_]+)"', block.group(1)))
        self.assertEqual(MIRROR_KEYS, routed,
                         "the mirror routing table and this suite disagree: %r" % (routed,))
        for key in LIGHT_KEYS:
            self.assertLess(params.lane_map()[key], params.ARPPARAMS_LANES)

    def test_abi_records_where_the_light_lives(self):
        """SPEC's "every other ARP parameter is in a separate block" is only checkable if the
        boundary is written down; ``abi.py``'s module docstring is that place."""
        doc = abi.__doc__ or ""
        self.assertIn("36..47", doc, "abi.py no longer names the reserved light lanes")
        self.assertIn("56", doc, "abi.py no longer states the frozen lane count")
        for key in LIGHT_KEYS:
            field = params.wgsl_field(key)
            self.assertIn(field, doc,
                          "the ArpParams layout in abi.py does not list %s (%s)"
                          % (key, field))
        self.assertRegex(doc.replace("`", "").replace("'", ""),
                         r"lanes 24, 28, 32, 38 and 39",
                         "abi.py's sentence about the five lighting lanes moved")
        for row in ((24, 27, "light_dir"), (28, 31, "light_color"), (32, 35, "light_ambient")):
            self.assertRegex(doc, r"%d\.\.%d\s+%s" % row,
                             "the docstring's table does not put %s at %d..%d"
                             % (row[2], row[0], row[1]))
        self.assertRegex(doc, r"38\.\.39\s+light_intensity,\s*light_ambient_intensity",
                         "the two intensity lanes are missing from the docstring table")


class LodContractTest(unittest.TestCase):
    """A deferred pass has no derivatives, so the LOD is a contract rather than a default."""

    @classmethod
    def setUpClass(cls):
        cls.raw = shader_text("arp_shade")
        cls.text = strip_comments(cls.raw)

    def test_every_texture_read_names_its_level(self):
        offenders = []
        for match in re.finditer(r"\b(textureSampleLevel|textureSampleBias|textureSampleCompare"
                                 r"|textureGather|textureLoad|textureSample)\s*\(", self.text):
            if match.group(1) not in ("textureLoad", "textureSampleLevel"):
                offenders.append(match.group(1))
        self.assertEqual([], offenders,
                         "a read without an explicit LOD or an integer coordinate crept into "
                         "the shade pass: %s" % ", ".join(sorted(set(offenders))))
        self.assertGreaterEqual(len(re.findall(r"\btextureSampleLevel\s*\(", self.text)), 2,
                                "the map reads vanished, so this checks nothing")
        self.assertGreaterEqual(len(re.findall(r"\btextureLoad\s*\(", self.text)), 1)

    def test_the_map_level_is_the_frame_uniform_mip(self):
        self.assertRegex(self.text, r"let\s+level\s*=\s*f32\(Frame\.mip\)\s*;",
                         "the shade pass no longer takes its level from the frame uniform")
        for match in re.finditer(r"textureSampleLevel\s*\(([^)]*)\)", self.text):
            self.assertIn("level", match.group(1), match.group(0))

    def test_the_level_matches_what_the_normal_pipeline_picks(self):
        """Same expression, same ``Frame``, so the same triangle resolves the same texel."""
        mesh = strip_comments(shader_text("mesh"))
        pattern = r"let\s+level\s*=\s*f32\(Frame\.mip\)\s*;"
        self.assertEqual(1, len(re.findall(pattern, self.text)))
        self.assertGreaterEqual(len(re.findall(pattern, mesh)), 1,
                                "mesh.wgsl no longer picks its level from the frame uniform")
        # And the word both read is lane 50, written as an integer by the shared packer.
        block = geometry.pack_frame_uniform(
            view=geometry_identity(), proj=geometry_identity(), eye=(0.0, 0.0, 1.0),
            channel=0, srgb_target=0, alpha_clip=0.5, mip=3)
        self.assertEqual(3, int(frame_lanes(block)[50]))

    def test_the_bind_group_is_the_shared_frame_block(self):
        """ARP reuses the renderer's own frame group, which is what makes the LOD claim hold.

        The seam hands ``renderer._frame_group`` over on the frame context and the shade pass
        binds it at group 1, so ``Frame.mip`` in ``arp_shade.wgsl`` is the same word the mesh
        pass uploaded -- not a second copy that could be written by a different code path.
        """
        renderer = python_source("renderer.py")
        self.assertRegex(renderer, r'"frame_group"\s*:\s*self\._frame_group',
                         "the seam no longer passes the renderer's own frame group")
        raster = python_source("advrender", "raster.py")
        self.assertRegex(raster, r"set_bind_group\(\s*1\s*,\s*frame_group\s*\)",
                         "the shade pass moved off group 1, so the frame binding this suite "
                         "reasons about is not the one it gets")
        self.assertRegex(raster, r"if\s+frame_group\s+is\s+None",
                         "a missing frame group is no longer refused by name")


class DefaultOnceTest(unittest.TestCase):
    """A default lives in ``params.py``, plus the one place the frozen layout calibrates it."""

    def test_the_mirror_and_the_table_agree(self):
        signature = inspect.signature(geometry.pack_frame_uniform)
        for key, argument in MIRROR_KEYS.items():
            with self.subTest(key=key):
                declared = params.default(key)
                packed = signature.parameters[argument].default
                self.assertEqual(tuple(float(c) for c in declared),
                                 tuple(float(c) for c in packed),
                                 "%s and pack_frame_uniform's %s default differ"
                                 % (key, argument))

    def test_the_calibration_note_points_at_the_right_module(self):
        """``params.py`` says the triples came from the shipped layout; check the sentence."""
        source = python_source("advrender", "params.py")
        self.assertRegex(source, r"no shader on either path reads those twelve lanes",
                         "params.py no longer records that the frozen mirror is unread")

    def test_a_restatement_of_a_lighting_default_cannot_have_drifted(self):
        """A hand typed default is only harmless while it still matches the table.

        Three files besides ``params.py`` spell a lighting default out: ``geometry.py``'s
        signature for the frozen mirror, which the case above ties to the table by name, and
        two fallbacks that should be reading the table instead -- ``post.light_defaults``'s
        ``except`` branch, and ``shadow.py``'s stand-in inside a parameter lookup.  This walks
        the package, and refuses two things at once: a copy whose digits have left the table,
        and a fourth copy appearing anywhere without this list changing in the open.
        """
        table = python_source("advrender", "params.py")
        needles = ("0.744", "0.82, 0.82, 0.78", "0.28, 0.28, 0.30")
        for needle in needles:
            self.assertIn(needle, table,
                          "%r is not in the table any more, so every copy of it is stale"
                          % needle)
        known = {"params.py", "geometry.py", "post.py", "shadow.py"}
        hits = set()
        root = os.path.join(_ROOT, "atreeviewer")
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames
                           if d not in ("__pycache__", ".git", "worktrees", "cache")]
            for name in filenames:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(dirpath, name)
                try:
                    with open(path, "r", encoding="utf-8") as handle:
                        text = handle.read()
                except (OSError, UnicodeDecodeError):
                    continue
                if any(needle in text for needle in needles):
                    hits.add(name)
        self.assertEqual(known, hits,
                         "lighting defaults are spelled out in %s; this list expected only %s"
                         % (", ".join(sorted(hits)), ", ".join(sorted(known))))


#: The nouns the table ships more than once, each one saved by the heading its row sits under.
#: ``b868232`` took the section word off 23 labels -- "Distance Field Resolution" became
#: "Resolution" -- and argued the five survivors with measured body distances in
#: ``tests/test_advrender_params.py:LABEL_REPEATS``, the suite that owns this copy and that reads
#: the panel's own ``ROW_H``/``theme.SPACING`` to know what a screenful is.  This list is the
#: ratchet rather than the argument: a sixth shared noun fails here before anyone has measured
#: how far apart its rows happen to sit, and a label that stops repeating fails here too, so the
#: two files have to move together instead of one quietly contradicting the other.
HEADING_SAVED_NOUNS = ("Power", "Radius", "Resolution", "Samples", "Steps")


def section_anchor(group):
    """One label in ``group`` that spells the section title the panel prints above the block.

    ``advanced_render.py`` lays the table out as one heading per group, taken from
    ``params.GROUP_TITLES``, and every algorithm block opens with an ``Enable <section>`` row.  A
    bare noun is legible under that arrangement only because the block says which block it is, so
    that anchor is what a repeat leans on -- and it is checkable from the table alone, with no
    font, no widget and no pixel.

    The match is on the stem and not the whole word, because "Light Colour" under "Lighting"
    names its section exactly as loudly as "Enable DFAO" under "DFAO"; the helper
    ``tests.test_advrender_params._echoing_words`` makes the same call for the same reason, and
    the two files have to agree about what an echo is or one of them is wrong.  Words shorter
    than three letters are left out, because "AO" is the name of the effect and no heading is
    spelled that short.
    """
    title_words = [w for w in re.findall(r"[a-z]+",
                        str(params.GROUP_TITLES.get(group, group)).lower()) if len(w) >= 3]
    for name in params.names_in_group(group):
        label_words = [w for w in re.findall(r"[a-z]+", params.spec(name).label.lower())
                       if len(w) >= 3]
        for word in label_words:
            for top in title_words:
                if word == top or word.startswith(top) or top.startswith(word):
                    return params.spec(name).label
    return ""


class ParamModelTest(unittest.TestCase):
    """SPEC D3 hygiene for the owned model: pure, one control per field, none inert."""

    def test_params_imports_no_qt_and_no_wgpu(self):
        source = python_source("advrender", "params.py")
        for match in re.finditer(r"^\s*(?:import|from)\s+([A-Za-z0-9_.]+)", source, re.M):
            module = match.group(1).lower()
            self.assertNotIn("pyside", module, match.group(0))
            self.assertNotIn("PySide".lower(), module)
            self.assertFalse(module.startswith("wgpu"), match.group(0))
            self.assertFalse(module.startswith("numpy"), match.group(0))
        self.assertIn("from __future__ import annotations", source)

    def test_abi_is_equally_free_of_the_gpu_and_the_gui(self):
        source = python_source("advrender", "abi.py")
        for match in re.finditer(r"^\s*(?:import|from)\s+([A-Za-z0-9_.]+)", source, re.M):
            module = match.group(1).lower()
            self.assertNotIn("pyside", module, match.group(0))
            self.assertFalse(module.startswith(("wgpu", "qt")), match.group(0))

    def test_the_enable_defaults_the_spec_names(self):
        want = {"enable": False, "ground.enable": False, "shadow.enable": True,
                "contact.enable": True, "gtao.enable": True, "dfao.enable": True,
                "taa.enable": True}
        for key, value in want.items():
            with self.subTest(key=key):
                self.assertIn(key, params.ARP_PARAM_NAMES, "%s is not a switch" % key)
                self.assertIs(value, params.default(key),
                              "%s defaults to %r, SPEC says %r"
                              % (key, params.default(key), value))

    def test_every_key_is_described_and_grouped_exactly_once(self):
        """One key per row, a sentence per key, and a name a reader can act on.

        The name half used to demand that no two of the 50 rows print the same words anywhere on
        the panel.  That was a rule, not a measurement, and the table stopped obeying it on
        purpose: ``b868232`` took the section word off 23 labels so a row says what it moves
        rather than restating the heading above it, and it recorded the five bare nouns that came
        out the other side against the panel's real geometry.  A panel-wide ban contradicts that
        work, so this suite pins the part of the rule no distance can excuse -- and no heading can
        supply either.

        * Two rows of *one* section may never share a label.  They sit 42 px apart under the same
          heading, which is the separator the argument leans on, so a heading cannot tell them
          apart and the pair is one control read twice.  ``LABEL_REPEATS``' own tolerance is
          measured between sections and says nothing about this case.
        * A section that lends its noun to another block has to say its own name inside itself.
          That anchor is what makes a bare "Radius" readable, and a block without one would make
          the repeat a guess -- which is the difference between "Power" under "GTAO" (a row
          called "Enable GTAO" opens it) and a shared noun in a block that never names itself.
        * The repeats are exactly :data:`HEADING_SAVED_NOUNS`, so the set can only be changed by
          an edit that has to name the argued ledger it came from.

        How far apart two carriers actually sit, and whether that clears one scroll viewport, is
        the params suite's claim to make with numbers; it is asserted there, not duplicated here.
        """
        seen = {}
        for name in params.ARP_PARAM_NAMES:
            seen[name] = seen.get(name, 0) + 1
        self.assertEqual([], sorted(n for n, c in seen.items() if c > 1),
                         "a parameter key is declared twice")
        self.assertEqual(len(params.ARP_PARAMS), len(seen))
        carriers = {}
        for item in params.ARP_PARAMS:
            text = item.description
            self.assertGreaterEqual(len(text), 30, "%s has a stub description" % item.name)
            self.assertTrue(text.isascii(), "%s description is not ASCII" % item.name)
            self.assertTrue(text.endswith("."), "%s description does not end in a period"
                            % item.name)
            self.assertNotIn("\n", text, "%s description is not single line" % item.name)
            self.assertIsNotNone(params.group_of(item.name),
                                 "%s belongs to no panel group" % item.name)
            carriers.setdefault(item.label, []).append(item)
        shared = dict((label, rows) for label, rows in carriers.items() if len(rows) > 1)
        for label, rows in sorted(shared.items()):
            groups = [row.group for row in rows]
            self.assertEqual(len(set(groups)), len(groups),
                             "%r names %s inside one section, where the heading they share is "
                             "the only thing that could tell them apart"
                             % (label, ", ".join(row.name for row in rows)))
            for row in rows:
                self.assertTrue(section_anchor(row.group),
                                "%r is repeated in %r, a block whose rows never spell their own "
                                "heading, so nothing on the screen says which %s is meant"
                                % (label, params.GROUP_TITLES.get(row.group, row.group), label))
        self.assertEqual(sorted(HEADING_SAVED_NOUNS), sorted(shared),
                         "the table repeats %s; %s is the set argued with measured distances in "
                         "tests/test_advrender_params.py:LABEL_REPEATS, and a change here has to "
                         "move that ledger with it"
                         % (", ".join(sorted(shared)) or "nothing",
                            ", ".join(HEADING_SAVED_NOUNS)))
        self.assertEqual(len(params.ARP_PARAMS), len(params.names()))

    def test_the_light_group_holds_the_five_rig_keys_and_nothing_else(self):
        group = params.spec("light.dir").group
        self.assertEqual(sorted(params.names_in_group(group)), sorted(LIGHT_KEYS),
                         "%s is not the rig this suite is about" % group)

    def test_no_lighting_key_is_inert_once_arp_is_on(self):
        """The master switch legitimately gates everything; the rig must not be gated twice.

        With ``enable`` on, every ``light.*`` key has to be free of a blocking gate.  A key
        that gained one would still pack, still reach the shader, and still do nothing until
        some unrelated switch was flipped -- which is exactly what the panel exists to warn
        about, and exactly what the lighting stage must not need a warning for.
        """
        state = dict(params.defaults())
        state["enable"] = True
        for key in LIGHT_KEYS:
            with self.subTest(key=key):
                self.assertFalse(params.is_inert(key, state),
                                 "%s: %s" % (key, params.gate_reason(key, state)))

    def test_pack_params_is_a_pure_function_of_the_table(self):
        """Packing the defaults twice gives the same 256 bytes and touches no device."""
        first = abi.pack_params(params.defaults())
        second = abi.pack_params(params.defaults())
        self.assertEqual(bytes(first), bytes(second))
        self.assertEqual(params.ARPPARAMS_SIZE, len(bytes(first)))
        lanes = params.lane_map()
        for key in LIGHT_KEYS:
            lane = lanes[key]
            self.assertNotEqual(b"\x00\x00\x00\x00", bytes(first)[lane * 4:lane * 4 + 4],
                                "%s packs to a zero lane %d" % (key, lane))

    def test_the_packed_direction_is_the_unit_default_direction(self):
        """Read the vector out of the bytes rather than trusting the packer's intent.

        ``pack_params`` normalises, so the comparison is against the unit form of the table's
        triple -- which is also why ``normalize()`` in ``arp_shade_light`` is belt and not the
        braces: a caller that packed an unnormalised vector still gets a unit light.
        """
        blob = bytes(abi.pack_params(params.defaults()))
        base = params.lane_map()["light.dir"]
        want = [float(c) for c in params.default("light.dir")]
        length = sum(c * c for c in want) ** 0.5
        self.assertGreater(length, 0.0, "the default direction is the zero vector")
        got = tuple(round(struct.unpack_from("<f", blob, (base + i) * 4)[0], 5)
                    for i in range(3))
        self.assertEqual(tuple(round(c / length, 5) for c in want), got,
                         "light.dir arrives at the shader as %r, not the table's %r"
                         % (got, tuple(round(c / length, 5) for c in want)))
        magnitude = sum(c * c for c in got) ** 0.5
        self.assertAlmostEqual(1.0, magnitude, places=4,
                               msg="the direction reaching the shader is not a unit vector "
                                   "(%.4f), so a wrapped map and a lit surface would "
                                   "disagree about what light.dir means" % magnitude)
        self.assertEqual(0.0, struct.unpack_from("<f", blob, (base + 3) * 4)[0],
                         "the direction's w lane is not zero, so a shader that reads .w "
                         "would find a value no parameter owns")


class BandTableTest(unittest.TestCase):
    """The published bands are the contract item A asked for, so they are pinned as one.

    A slider is only a control if a reviewer can drive a feature from "off-looking" to
    "obviously too much" inside it, and the visual audit filed five rows whose whole useful
    band sat above their own ceiling -- ``shadow.radius`` and ``shadow.vsm_blur`` capped at 8
    on a 2048 map, ``dfao.range`` at 1, ``ground.size`` at 40, ``shadow.samples`` at 32, and
    ``tone.white`` floored at 0.5 by a shader that clamps it at 0.05.  This case is the floor
    under that fix: the row has to reach the value the audit typed, and the ``desc`` has to
    cite the edge it now publishes rather than the one it used to.
    """

    #: ``name -> (minimum, maximum, step, choices)`` with the fields the row does not use left
    #: ``None``.  Written out rather than derived, because a pin that reads the table back
    #: cannot catch the table moving.
    PUBLISHED = {
        "ground.size": (1.0, 128.0, 0.5, None),
        "light.ambient_intensity": (0.0, 16.0, 0.05, None),
        "light.intensity": (0.0, 8.0, 0.05, None),
        # Step 7 narrowed both rows back to the calibrated bands (radius dissolve point
        # 8.0, samples limited to the stage's per-variant compile domain); 16.0 and 48
        # were the audit's asks under the wide band and are refused by design now.
        "shadow.radius": (0.0, 8.0, 0.1, None),
        "shadow.vsm_blur": (0.0, 32.0, 0.1, None),
        "shadow.samples": (None, None, None, (4, 8, 16, 32)),
        "dfao.range": (0.0, 4.0, 0.01, None),
        "tone.white": (0.05, 8.0, 0.05, None),
    }

    #: ``name -> (token, edge, value)``: the word the description uses for the edge it is
    #: justifying, which edge that is, and the number the row actually publishes.
    BAND_CLAIMS = {
        "ground.size": ("128", "maximum", 128.0),
        "light.ambient_intensity": ("sixteen", "maximum", 16.0),
        "shadow.radius": ("8.0", "maximum", 8.0),
        "shadow.vsm_blur": ("32", "maximum", 32.0),
        "shadow.samples": ("32", "maximum", 32),
        "dfao.range": ("four", "maximum", 4.0),
        "tone.white": ("0.05", "minimum", 0.05),
    }

    #: The values the audit typed and was refused.  Each is now inside its row, and a refusal
    #: here means a band was narrowed without moving this list.
    AUDIT_REQUESTS = {
        "shadow.radius": 8.0,
        "shadow.vsm_blur": 16.0,
        "dfao.range": 2.0,
        "ground.size": 100.0,
        "shadow.samples": 32,
        "tone.white": 0.4,
        "light.ambient_intensity": 12.0,
    }

    def test_the_rows_publish_the_bands_this_lane_chose(self):
        for name, (low, high, step, choices) in sorted(self.PUBLISHED.items()):
            spec = params.spec(name)
            with self.subTest(name=name):
                if choices is not None:
                    self.assertEqual(choices, tuple(spec.choices))
                    self.assertIn(spec.default, spec.choices)
                    continue
                self.assertAlmostEqual(low, spec.minimum, places=9)
                self.assertAlmostEqual(high, spec.maximum, places=9)
                self.assertAlmostEqual(step, spec.step, places=9)
                self.assertTrue(spec.minimum <= spec.default <= spec.maximum,
                                "%s defaults outside its own band" % name)

    def test_the_values_the_audit_asked_for_are_accepted(self):
        for name, value in sorted(self.AUDIT_REQUESTS.items()):
            spec = params.spec(name)
            with self.subTest(name=name):
                self.assertEqual(params.coerce(name, value), params.coerce(
                    name, params.format_value(name, value)))
                if spec.choices:
                    self.assertIn(value, spec.choices,
                                  "%s %s is still off the published ladder" % (name, value))
                else:
                    self.assertTrue(spec.minimum <= value <= spec.maximum,
                                    "%s %s is still outside the published band" % (name, value))

    def test_one_past_each_edge_is_still_refused_naming_the_band(self):
        for name in sorted(self.PUBLISHED):
            spec = params.spec(name)
            if spec.choices:
                for value in (2, 64):
                    with self.assertRaises(ValueError) as caught:
                        params.coerce(name, value)
                    self.assertIn(", ".join(str(c) for c in spec.choices),
                                  str(caught.exception))
                continue
            for value in (spec.minimum - spec.step, spec.maximum + spec.step):
                with self.subTest(name=name, value=value):
                    with self.assertRaises(ValueError) as caught:
                        params.coerce(name, value)
                    message = str(caught.exception)
                    self.assertIn("arp " + name, message)
                    self.assertIn("%g..%g" % (spec.minimum, spec.maximum), message)

    def test_a_description_cites_the_edge_it_publishes(self):
        """The reason a band is what it is has to name the band, or it is a remembered number.

        ``desc`` is what the panel tooltip and ``arp help`` show, so a sentence that justifies
        a ceiling by a measurement taken at a different ceiling is the same drift this wave
        keeps finding in the calibration notes, one layer down.
        """
        for name, (token, edge, value) in sorted(self.BAND_CLAIMS.items()):
            spec = params.spec(name)
            with self.subTest(name=name):
                self.assertIn(token, spec.description,
                              "%s publishes %s=%s and its description never says so"
                              % (name, edge, value))
                if spec.choices:
                    # A ladder has no numeric band of its own; its ends are its stops.
                    got = (min(spec.choices) if edge == "minimum" else max(spec.choices))
                else:
                    got = getattr(spec, edge)
                self.assertEqual(value, got,
                                 "%s's description argues about %s=%s but the row says %s"
                                 % (name, edge, token, got))


class ToneOperatorTest(unittest.TestCase):
    """``tone.operator none``: the parameter side is this lane's, the encode is dev5's."""

    def test_the_identity_is_declared_everywhere_a_curve_is(self):
        self.assertEqual(3, params.TONE_OPERATOR_CODE["none"],
                         "the identity is not code 3; 0, 1 and 2 are already written into "
                         "saved sessions, so a reordering would relabel them")
        self.assertIn("none", params.spec("tone.operator").choices)
        text = strip_comments(shader_text("arp_abi"))
        self.assertRegex(text, r"const\s+ARP_TONE_NONE\s*:\s*u32\s*=\s*3u\s*;",
                         "arp_abi.wgsl has no ARP_TONE_NONE, so the shader cannot decode "
                         "the choice the table publishes")
        self.assertEqual(sorted(params.TONE_OPERATOR_CODE),
                         sorted(params.spec("tone.operator").choices),
                         "the code map and the published menu differ")

    def test_the_identity_operator_is_the_identity(self):
        """What ``none`` owes the reviewer, stated so it survives dev5 landing the branch.

        Today ``arp_post_tone_scalar`` knows three curves and falls through to reinhard, so
        code 3 draws reinhard's frame byte for byte -- measured at the acceptance pose with
        TAA off, 0 of 810000 texels differ (``cache/mine/M_op.png``).  That is the request in
        ``cache/handoff/dev5.md``, not a bug here, and this case is written so it passes in
        both states: once the branch exists it has to be an identity, and if it does not
        exist yet the exemption that lets ``none`` through the distinctness loop in
        ``test_advrender_acceptance`` has to be the reason it is allowed to.
        """
        body = shader_text("arp_post")
        match = re.search(r"fn arp_post_tone_scalar\([^)]*\)\s*->\s*f32\s*\{(.*?)\n\}",
                          body, re.S)
        self.assertIsNotNone(match, "arp_post.wgsl no longer has arp_post_tone_scalar")
        code = strip_comments(match.group(1))
        if "ARP_TONE_NONE" not in code:
            self.assertIn("arp_post_reinhard", code,
                          "the tone scalar neither decodes ARP_TONE_NONE nor falls through "
                          "to a curve, so code 3 draws something this lane cannot describe")
            return
        branch = code.split("ARP_TONE_NONE", 1)[1]
        branch = branch.split("}", 1)[0]
        for curve in ("arp_post_aces", "arp_post_filmic", "arp_post_reinhard"):
            self.assertNotIn(curve, branch,
                             "the ARP_TONE_NONE branch calls %s, so the identity the table "
                             "publishes is still a curve" % curve)
        self.assertIn("white", branch,
                      "the ARP_TONE_NONE branch ignores tone.white, so the lane stops "
                      "meaning anything under the identity")


if __name__ == "__main__":
    unittest.main(verbosity=2)
