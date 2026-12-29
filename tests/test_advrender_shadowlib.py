"""Lock ARP's two shadow/Hi-Z shader libraries: discipline, signatures, mirrors (dev4).

Run it directly, no pytest needed::

    py -3.11 -m unittest tests.test_advrender_shadowlib

``arp_lib_shadow.wgsl`` and ``arp_lib_hiz.wgsl`` are pure function libraries in the SPEC 14
sense: no bindings, no entry points, every texture, sampler and block handed in as an
argument, because two passes include each of them and the loader concatenates an include
chain into one module. Their signatures were pinned by consumers written BEFORE the
libraries existed -- ``arp_shade.wgsl`` lines 20-45 and ``arp_ao.wgsl`` lines 24-44 -- which
turns the usual direction of proof around: a library cannot be exercised through its caller,
only compared against one. That comparison is what this suite is.

The load-bearing case is also the cheapest one: that

    module_for(device, "arp_shade", ("arp_lib_shadow", "common"))
    module_for(device, "arp_ao", ("arp_lib_hiz", "common"))

both compile. With either file missing the loader raises ``arp shader source missing`` and
no ARP frame encodes at all, so an edit that renames a parameter type, adds a ``@group`` to
an include, or leaks a ``common.wgsl`` symbol into one turns that pair red in about a second
instead of turning the renderer's shadow lane off silently.

What the classes own:

``LibraryDisciplineTest``
    SPEC 14 as data, for both files: ``loader.check_library_text`` passes, zero declaration
    lines survive comment stripping, no global ``var``/``let`` at all, every declared symbol
    carries the file's own prefix, and the declared-name set is disjoint from
    ``common.wgsl`` AND ``arp_abi.wgsl`` -- the overlap computed from those two texts, not
    from a remembered list, because a remembered list drifts the moment someone adds a
    helper there.

``ShadowContractTest`` / ``HiZContractTest``
    The pinned public API: one function with seven parameters in order for the shadow
    library, two functions with four for the Hi-Z library, each definition present exactly
    once, and every call site in the real consumers matching the library type for type --
    the argument types resolved from the bindings those consumers declare. Argument ORDER is
    the one thing a positional call can get wrong without any compile error at all.

``ShadowBranchTest``
    The three modes as three distinct functions plus the dispatch that picks them, the
    ``shadow_enable`` guard ahead of the first texture token in the public body, the bias and
    fade lanes reached through named helpers, and every loop bound by ``ARP_MAX_SAMPLES``
    with a break inside it.

``HiZLayoutTest``
    The pyramid's geometry against the host that allocates it: the per-mip extent rule
    mirrored from the shader text against WebGPU's own halving, the level clamp against
    ``context.hiz_mip_count``/``ids.mip_chain_size``, and the format the library's header
    claims against the format ``context.py`` actually creates.

``VsmFadeMirrorTest``
    A Python transcription of the VSM two-moment test, the fade ramp, the visibility band
    guard and the depth-gradient term, with every constant read out of the shader text so the
    mirror cannot drift, and analytic expectations at the points where the closed form is
    knowable by hand. Style borrowed from ``tests/test_advrender_abi.py``.

``ConsumerCompileTest``
    The two real consumer compiles, one module that carries both libraries at once (the pair
    has to coexist: ``arp_shadow.wgsl`` includes both), and one that carries them WITHOUT
    ``common.wgsl`` -- the compile-level proof of the "concatenated before common" rule that
    the text scan can only approximate.

``LibraryGpuTest``
    Seven dispatches of a test-owned probe against a 4x4 depth map and a 4x4 moment pair, and
    five mip reads of a real ``r32float`` chain, against values worked out by hand here rather
    than read back from the shader. GPU work is demoted behind ``ATREEVIEWER_FULL=1``: the
    default tier runs under a 50 s wall-clock guard and this class needs a device, several
    pipelines and seven submissions.
"""

from __future__ import annotations

import math
import os
import re
import struct
import unittest

from atreeviewer.render.advrender import abi, context, ids, loader, params
from atreeviewer.render.advrender import shadow as shadow_mod

#: The ``--full`` switch, spelled the way every other demoted suite spells it.
FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

#: Device state, the shape ``tests/test_advrender_abi.py`` uses: probe once, and let every
#: device case skip with the recorded reason rather than fail on a machine with no GPU.
_STATE = {}


def setUpModule():
    # type: () -> None
    try:
        from atreeviewer.render import device as device_util
        _adapter, device, _queue = device_util.get_device()
    except Exception as exc:  # pragma: no cover - environment dependent
        _STATE["skip"] = loader.sanitize(str(exc))
        return
    _STATE["skip"] = None if device is not None else "no device"
    _STATE["device"] = device
    _STATE["queue"] = _queue


def tearDownModule():
    # type: () -> None
    _STATE.pop("device", None)
    _STATE.pop("queue", None)


# ---------------------------------------------------------------------------
# The four shader texts this suite compares
# ---------------------------------------------------------------------------

#: Read through the loader, which is also what proves each file is pure ASCII and lives in
#: ``ARP_SHADER_DIR``; a library that fails to load fails this suite at import, which is the
#: right moment -- the renderer would otherwise only notice at the first shadow frame.
SHADOW_TEXT = loader.read_arp_file("arp_lib_shadow")
HIZ_TEXT = loader.read_arp_file("arp_lib_hiz")
SHADE_TEXT = loader.read_arp_file("arp_shade")
AO_TEXT = loader.read_arp_file("arp_ao")
COMMON_TEXT = loader.read_arp_file("common")
ABI_TEXT = loader.read_arp_file("arp_abi")

#: Both libraries, so a case can loop over the pair instead of spelling each twice.
LIBRARIES = (("arp_lib_shadow", SHADOW_TEXT), ("arp_lib_hiz", HIZ_TEXT))

#: Tokens that touch a texture. Used to prove the disabled guard sits ahead of all of them.
TEXTURE_TOKENS = ("textureLoad", "textureSample", "textureSampleLevel", "textureGather",
                  "textureDimensions", "textureNumLevels", "textureNumLayers")

# ---------------------------------------------------------------------------
# Text plumbing, deliberately shared by the text cases
# ---------------------------------------------------------------------------

#: A column zero declaration. Indented locals are excluded on purpose: the contract this
#: suite guards is about module scope, and a local cannot collide with another file.
_DECL_RE = re.compile(r"^(?:fn|struct|const|override|alias)\s+([A-Za-z0-9_]+)", re.M)
_GLOBAL_VAR_RE = re.compile(r"^(?:var|let)\s*(?:<[^>]*>)?\s+([A-Za-z0-9_]+)", re.M)

#: ``@group(N) @binding(M) [address space] name : type;``
_BINDING_RE = re.compile(
    r"@group\((\d+)\)\s+@binding\((\d+)\)\s+var\s*(?:<[^>]*>)?\s+"
    r"([A-Za-z0-9_]+)\s*:\s*([^;]+);"
)


def clean(text):
    # type: (str) -> str
    """``text`` with comments removed, line structure kept (the loader's own function)."""
    return loader._without_comments(text)


def flat(text):
    # type: (str) -> str
    """Whitespace collapsed to single spaces, so a signature can be matched on one line."""
    return " ".join(text.split())


def declared_names(text):
    # type: (str) -> set
    """Every module scope name ``text`` introduces."""
    body = clean(text)
    return set(_DECL_RE.findall(body)) | set(_GLOBAL_VAR_RE.findall(body))


def function_region(text, name):
    # type: (str, str) -> str
    """From ``fn name`` through its matching close brace, comments removed.

    Brace matching rather than a non-greedy ``}`` search because the helper bodies contain
    nested blocks, and an early ``}`` would silently truncate the very statements a case is
    looking for -- a truncated body makes a missing guard look present.
    """
    body = clean(text)
    head = re.search(r"\bfn\s+%s\s*\(" % re.escape(name), body)
    if head is None:
        return ""
    open_at = body.find("{", head.end())
    if open_at < 0:
        return ""
    depth = 0
    for index in range(open_at, len(body)):
        char = body[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return body[head.start():index + 1]
    return body[head.start():]


def function_parameters(text, name):
    # type: (str, str) -> list
    """``[(name, type), ...]`` of ``fn name``, or an empty list when it is not declared."""
    region = function_region(text, name)
    if not region:
        return []
    header = flat(region.split("{", 1)[0])
    match = re.match(r"fn\s+%s\s*\((.*)\)\s*->" % re.escape(name), header)
    if match is None:
        return []
    out = []
    for item in match.group(1).split(","):
        token = item.strip()
        if not token:
            continue
        field, _, type_ = token.partition(":")
        out.append((field.strip(), type_.strip()))
    return out


def call_sites(text, name):
    # type: (str, str) -> list
    """Each CALL to ``name`` in real code (comments stripped) as a list of argument texts.

    A definition is not a call: the ``fn`` lookbehind keeps ``arp_hiz_mip_depth``'s own
    declaration out of a count whose whole point is how many times the function is reached.
    """
    out = []
    pattern = r"(?<!fn )\b%s\s*\(([^)]*)\)" % re.escape(name)
    for match in re.finditer(pattern, clean(text)):
        out.append([item.strip() for item in match.group(1).split(",") if item.strip()])
    return out


def shader_const(text, name):
    # type: (str, str) -> float
    """One ``const NAME: f32 = value;`` literal read out of the shader source.

    The mirrors below take their thresholds as arguments and get them from here, so a cap
    moved in the WGSL moves in the mirror on the same edit; a mirror with its own copy of the
    number proves nothing about the file it claims to describe.
    """
    match = re.search(r"\bconst\s+%s\s*:\s*f32\s*=\s*([-0-9.eE+]+)\s*;" % re.escape(name),
                      clean(text))
    if match is None:
        raise AssertionError("const %s is not a plain f32 literal in the shader text anymore"
                             % name)
    return f32(float(match.group(1)))


# ---------------------------------------------------------------------------
# Local numeric helpers
# ---------------------------------------------------------------------------


def f32(value):
    # type: (object) -> float
    """Round to binary32, written here rather than imported so the mirror owns its width."""
    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


def clamp(value, low, high):
    # type: (float, float, float) -> float
    """WGSL's ``clamp(e, lo, hi)``, which is ``min(max(e, lo), hi)`` -- order matters at a NaN."""
    return min(max(value, low), high)


def half(value):
    # type: (object) -> float
    """Round to binary16: what an ``rg16float`` moment texel actually holds."""
    return struct.unpack("<e", struct.pack("<e", float(value)))[0]


# ---------------------------------------------------------------------------
# Mirrors of the library's arithmetic
# ---------------------------------------------------------------------------

SHADOW_CONSTS = dict(
    w_guard=shader_const(SHADOW_TEXT, "ARP_SHADOW_W_GUARD"),
    fade_guard=shader_const(SHADOW_TEXT, "ARP_SHADOW_FADE_GUARD"),
    bias_max=shader_const(SHADOW_TEXT, "ARP_SHADOW_BIAS_MAX"),
    slope_cap=shader_const(SHADOW_TEXT, "ARP_SHADOW_SLOPE_CAP"),
    slope_floor=shader_const(SHADOW_TEXT, "ARP_SHADOW_SLOPE_FLOOR"),
    vsm_span=shader_const(SHADOW_TEXT, "ARP_SHADOW_VSM_SPAN"),
    edge_fade=shader_const(SHADOW_TEXT, "ARP_SHADOW_EDGE_FADE"),
    radius_ref=shader_const(SHADOW_TEXT, "ARP_SHADOW_RADIUS_REF"),
    radius_slope_max=shader_const(SHADOW_TEXT, "ARP_SHADOW_RADIUS_SLOPE_MAX"),
    vis_floor=shader_const(SHADOW_TEXT, "ARP_SHADOW_FLOOR"),
    pcss_kernel_max=shader_const(SHADOW_TEXT, "ARP_SHADOW_PCSS_KERNEL_MAX"),
    pcss_sun=shader_const(SHADOW_TEXT, "ARP_SHADOW_PCSS_SUN"),
    pcss_search_min=shader_const(SHADOW_TEXT, "ARP_SHADOW_PCSS_SEARCH_MIN"),
)

HIZ_NONE = shader_const(HIZ_TEXT, "ARP_HIZ_NONE")


def fade_weight(fade_x, fade_y, receiver):
    # type: (float, float, float) -> float
    """``arp_shadow_fade_weight``: 1 at or before ``fade.x``, 0 at or after ``fade.y``.

    A pair that does not increase has no range to fade across, so it answers 0 -- no shadow --
    for every receiver, which is the lane that makes an unpacked block agree with off.
    """
    start = f32(fade_x)
    stop = f32(fade_y)
    if not (stop > f32(start + SHADOW_CONSTS["fade_guard"])):
        return 0.0
    # The receiver arrives as an f32 in the shader, so it is rounded here too: without that,
    # asking for the ramp's own end point comes back a few ulps off zero and the exact
    # assertions below would be measuring the mirror rather than the law.
    recv = f32(receiver)
    return f32(clamp(f32(stop - recv) / f32(stop - start), 0.0, 1.0))


def edge_weight(uv_x, uv_y):
    # type: (float, float) -> float
    """``arp_shadow_edge_weight``: 1 inside the map, 0 on its border, linear across the band.

    The distance to the nearest edge is what the shader takes the minimum of, so all four sides
    are the same rule and the value is symmetric about uv 0.5 in both axes.
    """
    nearest = min(min(f32(uv_x), f32(1.0 - uv_x)), min(f32(uv_y), f32(1.0 - uv_y)))
    return f32(clamp(f32(nearest / f32(max(SHADOW_CONSTS["edge_fade"], 1.0e-6))), 0.0, 1.0))


def visibility_term(vis, weight):
    # type: (float, float) -> float
    """The public function's last three statements: mix out, then the band guard, then clamp."""
    value = f32(f32(1.0) - f32(f32(1.0 - vis) * weight))
    if not (value >= 0.0) and not (value <= 1.0):
        return 1.0
    return f32(clamp(value, 0.0, 1.0))


def gaussian_tail(value, sigma):
    # type: (float, float) -> float
    """``arp_shadow_gaussian_tail``: Phi(-value/sigma) by Abramowitz & Stegun 7.1.26.

    Mirrored term for term rather than by calling ``math.erf``, because the point of this file is
    that the GPU's arithmetic has a CPU twin; the polynomial is what the shader rounds through.
    """
    z = f32(value / f32(max(sigma, SHADOW_CONSTS["vsm_span"])))
    x = f32(f32(abs(z)) * f32(0.7071067811865476))
    t = f32(1.0 / f32(1.0 + f32(0.3275911) * x))
    poly = f32(f32(t) * f32(f32(0.254829592) + f32(f32(t) * f32(
        f32(-0.284496736) + f32(f32(t) * f32(f32(1.421413741) + f32(f32(t) * f32(
            f32(-1.453152027) + f32(f32(t) * f32(1.061405429))))))))))
    near = f32(f32(0.5) * f32(poly) * f32(math.exp(f32(-1.0) * f32(x * x))))
    return f32(near if z >= 0.0 else f32(1.0 - near))


def chebyshev_bound(sigma2, delta):
    # type: (float, float) -> float
    """The upper bound on lit mass the vsm read used to answer with, kept as the yardstick."""
    s2 = f32(max(sigma2, 1.0e-9))
    return f32(f32(s2) / f32(s2 + f32(delta * delta)))


def vsm_visibility(mean, mean_square, receiver, min_variance, max_variance):
    # type: (float, float, float, float, float) -> float
    """``arp_shadow_vsm``'s two-moment test: twice the one-sided tail of the pair behind the caster.

    The mirror sees one moment pair, not the four taps the shader blends, so its caster depth is
    ``mean`` where the shader's is ``nearest``; on a map that is uniform over the kernel -- the
    device case below, and a flat region of any real one -- the two are the same statement, and the
    probe of ``arp_shadow.wgsl`` reads one texel for the same reason.
    """
    floor = f32(max(min_variance, 0.0))
    ceiling = f32(max(max_variance, floor))
    sigma2 = f32(clamp(f32(mean_square - f32(mean * mean)), floor, ceiling))
    delta = f32(receiver - mean)
    if delta <= 0.0:
        return 1.0
    return f32(clamp(f32(2.0) * gaussian_tail(delta, f32(math.sqrt(f32(sigma2)))), 0.0, 1.0))


def depth_gradient(normal, light_dir):
    # type: (tuple, tuple) -> float
    """``arp_shadow_gradient``: tan of the surface against the plane square to the light."""
    squared = f32(sum(c * c for c in normal))
    if squared <= 1.0e-12:
        return 1.0
    ndl = f32(abs(f32(sum(a * b for a, b in zip(normal, light_dir))))
              / f32(math.sqrt(squared)))
    side = f32(math.sqrt(f32(max(f32(1.0 - f32(ndl * ndl)), 0.0))))
    return f32(min(f32(side / f32(max(ndl, SHADOW_CONSTS["slope_floor"]))),
                    SHADOW_CONSTS["slope_cap"]))


def bias_window(constant, slope, gradient):
    # type: (float, float, float) -> float
    """``arp_shadow_bias_window``: the constant plus the slope term, inside the band."""
    return f32(clamp(f32(constant + f32(slope * gradient)), 0.0, SHADOW_CONSTS["bias_max"]))


def hiz_levels(mip_count):
    # type: (float) -> int
    """``arp_hiz_levels``: at least one, so a clamp cannot run backwards."""
    return max(int(mip_count), 1)


def hiz_level(mip_count, level):
    # type: (float, int) -> int
    """``arp_hiz_level``: a request past the chain gets the coarsest mip that exists."""
    return min(int(level), hiz_levels(mip_count) - 1)


def hiz_extent(width, height, level):
    # type: (float, float, int) -> tuple
    """``arp_hiz_level_extent``: WebGPU's halving per axis, floored at one texel."""
    div = f32(2.0 ** int(level))
    base_w = f32(max(f32(width), 1.0))
    base_h = f32(max(f32(height), 1.0))
    return (f32(max(math.floor(f32(base_w / div)), 1.0)),
            f32(max(math.floor(f32(base_h / div)), 1.0)))


def hiz_texel(width, height, mip_count, uv, level):
    # type: (float, float, float, tuple, int) -> tuple
    """``arp_hiz_texel``: the block of ``level`` a screen uv falls in, clamped into it."""
    extent = hiz_extent(width, height, hiz_level(mip_count, level))
    last = (int(extent[0]) - 1, int(extent[1]) - 1)
    return (int(clamp(math.floor(f32(uv[0] * extent[0])), 0, last[0])),
            int(clamp(math.floor(f32(uv[1] * extent[1])), 0, last[1])))


def mip_extent(width, height, level):
    # type: (int, int, int) -> tuple
    """The device's own rule, written independently of the shader: ``max(1, edge >> level)``."""
    return (max(1, int(width) >> int(level)), max(1, int(height) >> int(level)))


# ---------------------------------------------------------------------------
# SPEC 14 discipline
# ---------------------------------------------------------------------------


class LibraryDisciplineTest(unittest.TestCase):
    """What an include is allowed to contain, checked as data rather than by eye."""

    def test_the_loader_accepts_both_as_includes(self):
        # check_library_text is the host's own rule; if it starts refusing these files the
        # renderer's include list is what breaks, so the refusal has to be this suite's.
        for name, text in LIBRARIES:
            loader.check_library_text(name, text)

    def test_no_directive_line_survives_comment_stripping(self):
        # The header comments DO spell @group/@binding -- that is how the pinned ARP file list
        # finds an "@" byte in a library -- so the assertion runs on the stripped text, which
        # is the only reading that separates a note from a declaration.
        for name, text in LIBRARIES:
            self.assertEqual(loader.declaration_lines(text), [], name)
            self.assertEqual(loader.binding_lines(text), [], name)
            self.assertIn("@", text, name)

    def test_no_module_scope_variable_of_any_kind(self):
        # A `var<uniform>` or `var<storage` here would be a second declaration of the same slot
        # the moment a second pass includes the file, and the compile error names the
        # concatenation instead of the offender. Column zero only: an indented `let` inside a
        # helper is ordinary code, and there are dozens of them.
        for name, text in LIBRARIES:
            for line in clean(text).splitlines():
                for space in ("var<uniform>", "var<storage", "var<persisting", "var ", "let "):
                    self.assertFalse(line.startswith(space),
                                     "%s declares a module scope %r" % (name, line[:48]))

    def test_every_declared_name_carries_the_file_prefix(self):
        prefixes = {"arp_lib_shadow": ("arp_shadow_", "ARP_SHADOW_"),
                    "arp_lib_hiz": ("arp_hiz_", "ARP_HIZ_")}
        for name, text in LIBRARIES:
            for symbol in sorted(declared_names(text)):
                self.assertTrue(symbol.startswith(prefixes[name]),
                                "%s declares %s outside its own prefix, so it can collide "
                                "with a symbol another file owns" % (name, symbol))

    def test_neither_library_redeclares_common_or_the_abi(self):
        # The overlap is computed from the two texts, not from a remembered list: common.wgsl
        # and arp_abi.wgsl both grow, and a name added there that one of these files happens
        # to use is a duplicate-declaration compile error in every ARP pass at once.
        others = declared_names(COMMON_TEXT) | declared_names(ABI_TEXT)
        for name, text in LIBRARIES:
            overlap = declared_names(text) & others
            self.assertEqual(overlap, set(),
                             "%s redeclares %s, which the loader puts ahead of it"
                             % (name, sorted(overlap)))
            self.assertTrue(others, "the reference name sets came out empty; the scan is wrong")

    def test_the_two_libraries_do_not_collide_with_each_other(self):
        # arp_shadow.wgsl is specified to include both, so the pair has to sit in one module.
        # ConsumerCompileTest proves it with a device; this proves which names are at risk.
        shared = declared_names(SHADOW_TEXT) & declared_names(HIZ_TEXT)
        self.assertEqual(shared, set())


# ---------------------------------------------------------------------------
# The pinned public API, and the consumers that pin it
# ---------------------------------------------------------------------------

SHADOW_SIGNATURE = [
    ("shadow", "ArpShadow"),
    ("params", "ArpParams"),
    ("depth_map", "texture_depth_2d"),
    ("moments", "texture_2d<f32>"),
    ("map_sampler", "sampler"),
    ("world", "vec3<f32>"),
    ("normal", "vec3<f32>"),
]

HIZ_SIGNATURE = [
    ("hiz", "texture_2d<f32>"),
    ("hz", "ArpHiZ"),
    ("uv", "vec2<f32>"),
    ("level", "u32"),
]


class ShadowContractTest(unittest.TestCase):
    """``arp_shade.wgsl``'s side of the bargain, read off both files."""

    def test_exactly_one_public_function(self):
        body = clean(SHADOW_TEXT)
        self.assertEqual(len(re.findall(r"\bfn\s+arp_shadow_visibility\s*\(", body)), 1)

    def test_the_pinned_signature(self):
        # Types and order are the contract (the call is positional); the names are what this
        # file's header documents and what the merge diff compares, so they are pinned too and
        # a rename has to touch the header in the same edit.
        self.assertEqual(function_parameters(SHADOW_TEXT, "arp_shadow_visibility"),
                         SHADOW_SIGNATURE)

    def test_the_return_type_is_f32(self):
        header = flat(function_region(SHADOW_TEXT, "arp_shadow_visibility").split("{", 1)[0])
        self.assertTrue(header.endswith(") -> f32"), header[-60:])

    def test_the_map_geometry_comes_from_the_texture_not_the_block(self):
        # A deliberate omission, pinned so it reads as a decision: ArpShadow.texel carries the
        # same numbers, but a block that disagrees with the attachment moves the tap pattern
        # silently instead of failing. The header paragraph states the reasoning; this is the
        # half that notices when an edit starts trusting the block again.
        body = clean(SHADOW_TEXT)
        self.assertNotIn("shadow.texel", body)
        self.assertIn("textureDimensions(depth_map, 0u)", flat(body))
        self.assertIn("textureDimensions(moments)", flat(body))

    def test_the_consumer_passes_the_bindings_in_the_declared_order(self):
        # The failure this case exists for: two arguments swapped, both still vec-typed at the
        # call, and naga is happy. ArpShadow and ArpParams are 128 and 256 bytes of unrelated
        # lanes, so a swap changes what every bias and every mode code means, quietly.
        bindings = dict((name, type_.strip())
                        for _g, _b, name, type_ in _BINDING_RE.findall(clean(SHADE_TEXT)))
        library_types = [type_ for _n, type_ in SHADOW_SIGNATURE]
        calls = call_sites(SHADE_TEXT, "arp_shadow_visibility")
        self.assertEqual(len(calls), 2, "arp_shade.wgsl's shadow call sites changed shape")
        for args in calls:
            self.assertEqual(len(args), 7)
            for index in range(5):
                self.assertIn(args[index], bindings,
                              "argument %d is not a declared binding of arp_shade.wgsl" % index)
                self.assertEqual(bindings[args[index]], library_types[index],
                                 "arp_shade.wgsl passes %s (%s) where the library wants %s"
                                 % (args[index], bindings[args[index]], library_types[index]))
            # The last two are caller locals (a rebuilt triangle's world position and normal);
            # the library's own vec3<f32> types are pinned by the case above.
            for name in args[5:]:
                self.assertTrue(re.match(r"^[A-Za-z0-9_]+$", name), name)
                self.assertNotIn(name, bindings)


class HiZContractTest(unittest.TestCase):
    """``arp_ao.wgsl``'s side of the bargain, plus what the file promises about the chain."""

    def test_both_pinned_signatures(self):
        for name in ("arp_hiz_min_depth", "arp_hiz_max_depth"):
            self.assertEqual(function_parameters(HIZ_TEXT, name), HIZ_SIGNATURE, name)
            self.assertEqual(
                len(re.findall(r"\bfn\s+%s\s*\(" % name, clean(HIZ_TEXT))), 1, name)

    def test_the_consumer_only_asks_for_the_min_today(self):
        # Not a style preference: with one r32float lane per texel the max IS the min, so the
        # moment a march starts calling arp_hiz_max_depth for something that matters, the
        # rg32float change this file's header describes stops being theoretical. This
        # assertion is the tripwire for that day.
        called = set()
        for name in ("arp_hiz_min_depth", "arp_hiz_max_depth"):
            if call_sites(AO_TEXT, name):
                called.add(name)
        self.assertEqual(called, set(["arp_hiz_min_depth"]))

    def test_the_consumer_hands_over_the_pyramid_it_declares(self):
        bindings = dict((name, type_.strip())
                        for _g, _b, name, type_ in _BINDING_RE.findall(clean(AO_TEXT)))
        library_types = [type_ for _n, type_ in HIZ_SIGNATURE]
        calls = call_sites(AO_TEXT, "arp_hiz_min_depth")
        self.assertEqual(len(calls), 2, "arp_ao.wgsl's mip reads changed shape")
        for args in calls:
            self.assertEqual(len(args), 4)
            for index in (0, 1):
                self.assertEqual(bindings.get(args[index]), library_types[index],
                                 "arp_ao.wgsl passes %s where the library wants %s"
                                 % (args[index], library_types[index]))

    def test_the_single_read_path_is_what_the_signatures_use(self):
        # min and max both forward to one loader. When the chain grows a second lane this is
        # the only place that has to change, which is the reason the two public functions are
        # thin: a format change that has to be made twice is a format change made once wrong.
        for name in ("arp_hiz_min_depth", "arp_hiz_max_depth"):
            self.assertIn("arp_hiz_mip_depth(", function_region(HIZ_TEXT, name))
        self.assertEqual(len(call_sites(HIZ_TEXT, "arp_hiz_mip_depth")), 2)

    def test_the_empty_footprint_answer_is_the_far_end_of_the_domain(self):
        self.assertGreater(HIZ_NONE, 1.0e6)
        self.assertTrue(math.isfinite(HIZ_NONE))
        self.assertIn("if (!(value > 0.0))", flat(HIZ_TEXT))
        # The builder's half of the same law, stated in the file, pinned as text: a pyramid
        # whose unwritten texels meant "nearest thing in the frame" would darken every AO
        # step, and only the header records which end of the domain the passes agreed on.
        self.assertIn("far-plane eye depth", HIZ_TEXT)


# ---------------------------------------------------------------------------
# Branch structure
# ---------------------------------------------------------------------------


class ShadowBranchTest(unittest.TestCase):
    """The three modes, the guard, and the bias terms, as distinguishable code paths."""

    def test_three_branch_functions_exist(self):
        for name in ("arp_shadow_pcf", "arp_shadow_pcss", "arp_shadow_vsm"):
            self.assertEqual(
                len(re.findall(r"\bfn\s+%s\s*\(" % name, clean(SHADOW_TEXT))), 1, name)
        # PCSS is PCF with a grown kernel, but it has to run the tap loop itself: a PCSS that
        # only calls the blocker search returns a binary shadow.
        self.assertIn("arp_shadow_pcf(", function_region(SHADOW_TEXT, "arp_shadow_pcss"))
        self.assertIn("arp_shadow_blockers(", function_region(SHADOW_TEXT, "arp_shadow_pcss"))

    def test_the_pcss_kernel_grows_with_the_gap_and_not_only_with_the_spread(self):
        """``pcss`` must be a law of the receiver's distance behind the occluders.

        Measured on the reference bake at 1280x720 before this was fixed, mode pcss answered
        mean RGB [105.7, 107.7, 114.3] against pcf's [105.6, 107.7, 114.3] and an edge energy
        of 3.1893 against 3.1903 -- the same picture, because the old law grew the kernel only
        by the DEPTH SPREAD of the blockers inside a ``radius * shadow_blocker`` search, and
        over a locally flat sheet that spread is the map's own quantisation. Three things have
        to be true in the code for the law to reach the frame, and all three are pinned here
        because each one failing on its own puts pcss back onto pcf silently:

        1. the search has a floor in texels, so it can see a stack and not one leaf;
        2. the gap -- receiver minus the blockers' mean depth, in world units -- enters the
           penumbra directly, against the named virtual sun angle;
        3. the spread term is still bounded by how deep into the volume the receiver sits.
        """
        body = flat(function_region(SHADOW_TEXT, "arp_shadow_pcss"))
        self.assertIn("ARP_SHADOW_PCSS_SUN", body)
        self.assertIn("ARP_SHADOW_PCSS_SEARCH_MIN", body)
        self.assertRegex(body, r"let\s+search\s*=\s*clamp\(")
        self.assertRegex(
            body,
            r"let\s+gap_world\s*=\s*max\(\s*receiver\s*-\s*block\.x\s*,\s*0\.0\s*\)")
        self.assertRegex(
            body,
            r"let\s+penumbra_world\s*=\s*\(gap_world\s*\*\s*ARP_SHADOW_PCSS_SUN"
            r"\s*\+\s*spread_world\s*\*\s*reach\s*\)\s*\*\s*knob\s*;")
        # The kernel still converts a world penumbra with the map's own texel, and it is still
        # capped, so a deep stack cannot turn one lookup into a kernel the size of the map.
        self.assertRegex(
            body,
            r"let\s+kernel\s*=\s*min\(\s*radius\s*\+\s*penumbra_world\s*/\s*texel_world\s*,")
        # And the two constants are real numbers in the published domain: a virtual sun at or
        # above a quarter of a circle is not a sun, and a search floor at or above the kernel
        # cap would make the search wider than anything the kernel could use.
        self.assertGreater(SHADOW_CONSTS["pcss_sun"], 0.0)
        self.assertLess(SHADOW_CONSTS["pcss_sun"], 0.5)
        self.assertGreaterEqual(SHADOW_CONSTS["pcss_search_min"], 2.0)
        self.assertLess(SHADOW_CONSTS["pcss_search_min"], SHADOW_CONSTS["pcss_kernel_max"])

    def test_the_public_function_dispatches_on_the_mode_lane(self):
        body = flat(function_region(SHADOW_TEXT, "arp_shadow_visibility"))
        self.assertIn("params.shadow_mode == ARP_SHADOW_VSM", body)
        self.assertIn("params.shadow_mode == ARP_SHADOW_PCSS", body)
        self.assertIn("else", body)
        for helper in ("arp_shadow_vsm(", "arp_shadow_pcss(", "arp_shadow_pcf("):
            self.assertIn(helper, body, helper)
        # The mode codes themselves come from the ABI, not from a literal in this file.
        for code in ("ARP_SHADOW_PCF", "ARP_SHADOW_PCSS", "ARP_SHADOW_VSM"):
            self.assertRegex(ABI_TEXT, r"\bconst\s+%s\b" % code)

    def test_the_disabled_case_returns_before_any_texture_touch(self):
        region = function_region(SHADOW_TEXT, "arp_shadow_visibility")
        body = flat(region)
        guard = re.search(r"if \(params\.shadow_enable == 0u\) \{ return 1\.0; \}", body)
        self.assertIsNotNone(guard, "the shadow_enable guard is no longer an early 1.0 return")
        # And it is the function's FIRST statement, not merely an early one: a projection or a
        # dimension query ahead of it still touches the map on the way out.
        self.assertEqual(body[body.index("{") + 1:guard.start()].strip(), "",
                         "the disabled guard is not the first statement of the public body")
        first = len(body)
        for token in TEXTURE_TOKENS:
            if token in body:
                first = min(first, body.index(token))
        self.assertLess(guard.end(), first,
                        "a texture read is reachable with shadow_enable at 0, so turning the "
                        "mode off and never running the pass can no longer land on the same bits")

    def test_the_bias_terms_are_reached_through_named_helpers(self):
        # Four separate facts, because one packed lane can be reinterpreted by an edit that
        # looks harmless. Lanes 24 and 25 are world units of light distance and become window
        # depth exactly once, through the volume's own scale; lane 26 is world units along the
        # receiver normal and needs no conversion at all; lane 27 is the tap geometry's world
        # size and belongs to no bias term.
        bias = flat(function_region(SHADOW_TEXT, "arp_shadow_bias_window"))
        self.assertIn("shadow.bias.x", bias)
        self.assertIn("shadow.bias.y *", bias)
        self.assertIn("arp_shadow_window_per_world(shadow)", bias,
                      "a world-unit bias reaches the window-depth compare through the volume's "
                      "own depth scale, so shadow.extent moves the map and not the meaning")
        self.assertIn("ARP_SHADOW_BIAS_MAX", bias)
        offset = flat(function_region(SHADOW_TEXT, "arp_shadow_normal_offset"))
        self.assertIn("shadow.bias.z", offset)
        self.assertNotIn("shadow.bias.w", offset,
                         "the normal offset is a distance, so scaling it by the shadow texel "
                         "size would make shadow.resolution move the shadow instead of "
                         "sharpening it -- one knob four times as far at 512 as at 4096")
        gradient = function_region(SHADOW_TEXT, "arp_shadow_gradient")
        self.assertIn("ARP_SHADOW_SLOPE_CAP", flat(gradient))
        public = flat(function_region(SHADOW_TEXT, "arp_shadow_visibility"))
        self.assertIn("world + n * arp_shadow_normal_offset(shadow)", public,
                      "the normal offset has to move the sample, not the compare")
        self.assertIn("let gradient = arp_shadow_gradient(n, light_dir)", public)
        self.assertIn("arp_shadow_bias_window(shadow, gradient)", public,
                      "the slope term must be applied against the depth-gradient magnitude")

    def test_the_fade_lanes_drive_the_mix(self):
        weight = flat(function_region(SHADOW_TEXT, "arp_shadow_fade_weight"))
        self.assertIn("shadow.fade.x", weight)
        self.assertIn("shadow.fade.y", weight)
        self.assertIn("if (stop <= start + ARP_SHADOW_FADE_GUARD) { return 0.0; }", weight,
                      "a non increasing fade pair must ask for no shadow, which is the lane "
                      "that makes an unpacked block agree with shadow_enable = 0u")
        self.assertIn("clamp((stop - receiver) / (stop - start), 0.0, 1.0)", weight)
        public = flat(function_region(SHADOW_TEXT, "arp_shadow_visibility"))
        self.assertIn("1.0 - (1.0 - vis) * arp_shadow_fade_weight(shadow, receiver)", public)

    def test_every_loop_is_constant_bound_with_a_break(self):
        body = clean(SHADOW_TEXT)
        heads = re.findall(r"for\s*\(([^)]*)\)", body)
        self.assertGreaterEqual(len(heads), 2, "the PCF and blocker tap loops are the point")
        for head in heads:
            self.assertIn("ARP_MAX_SAMPLES", head,
                          "a tap loop bounded by a runtime value: %s" % flat(head))
        self.assertEqual(len(re.findall(r"\bwhile\b", body)), 0,
                         "a while loop in a library has no bound the gate can reason about")
        # Each bounded loop needs the break that makes a 4 tap request cost 4 taps.
        for name in ("arp_shadow_pcf", "arp_shadow_blockers"):
            loop = function_region(SHADOW_TEXT, name)
            self.assertEqual(loop.count("break"), loop.count("for ("), name)
            self.assertIn("i >= samples", flat(loop), name)

    def test_the_map_edge_and_behind_light_answers_are_unshadowed(self):
        # "1.0 outside the map or past the far end", plus the two degenerate blocks: behind the
        # light for a perspective transform (clip.w) and a light matrix nobody packed.
        body = flat(function_region(SHADOW_TEXT, "arp_shadow_visibility"))
        self.assertIn("if (p.w <= ARP_SHADOW_W_GUARD) { return 1.0; }", body)
        self.assertIn("if (!arp_shadow_inside(p.xy)) { return 1.0; }", body)
        self.assertIn("if (p.z <= 0.0) { return 1.0; }", body)
        self.assertRegex(body, r"if \(res\.x < 1\.0 \|\| res\.y < 1\.0\) \{ return 1\.0; \}")

    def test_the_volume_border_dissolves_instead_of_clipping(self):
        # A receiver one texel inside the map edge reads as fully shadowed and one outside reads
        # as lit, so the border of the light volume is drawn on the floor as a straight line
        # whenever the ground plane outruns the fitted window -- the ordinary case, since
        # ground.size is a scene radius and the fit is capped. Releasing the shadow across the
        # last band of uv is what turns that line into a gradient. Pinned as text because a
        # Python mirror can only say what the formula does, not that the caller reaches it.
        weight = flat(function_region(SHADOW_TEXT, "arp_shadow_edge_weight"))
        self.assertIn("min(uv.x, 1.0 - uv.x)", weight)
        self.assertIn("min(uv.y, 1.0 - uv.y)", weight)
        self.assertIn("clamp(nearest / max(ARP_SHADOW_EDGE_FADE, 1.0e-6), 0.0, 1.0)", weight)
        public = flat(function_region(SHADOW_TEXT, "arp_shadow_visibility"))
        self.assertIn("1.0 - (1.0 - vis) * arp_shadow_edge_weight(p.xy)", public,
                      "the side walls have to release the shadow, not gate the term off")
        # The order matters for the safety argument, not for the value: the mixed product is the
        # same either way, but a band guard ahead of the last mix is what lets the file claim it
        # only ever scales an ordered number.
        self.assertGreater(public.index("arp_shadow_edge_weight(p.xy)"),
                           public.index("if (!(vis >= 0.0) && !(vis <= 1.0))"),
                           "the edge mix runs after the band guard, so it cannot rescale a NaN")

    def test_the_visibility_floor_lifts_a_hard_shadow_off_black(self):
        # ARP_SHADOW_FLOOR is the fraction of the direct term a shadow keeps. It has to be a
        # floor and not a softening: a texel the filter answers 0.0 comes back at exactly the
        # constant, a texel the filter answers 0.4 is left alone, and a receiver the volume lets
        # go of still reaches 1.0 exactly -- otherwise "shadow off" and "shadow on over empty sky"
        # stop agreeing, which SPEC 5.4 forbids.
        floor = SHADOW_CONSTS["vis_floor"]
        self.assertGreater(floor, 0.0)
        self.assertLess(floor, 0.25)
        self.assertAlmostEqual(shadow_mod.SHADOW_VISIBILITY_FLOOR, floor, places=6)
        public = flat(function_region(SHADOW_TEXT, "arp_shadow_visibility"))
        self.assertIn("vis = max(vis, ARP_SHADOW_FLOOR);", public)
        # After the band guard, before the edge release: the guard still sees the filter's own
        # zero, and a receiver outside the faded band or on the volume border still mixes to 1.0.
        self.assertGreater(public.index("vis = max(vis, ARP_SHADOW_FLOOR)"),
                           public.index("if (!(vis >= 0.0) && !(vis <= 1.0))"))
        self.assertLess(public.index("vis = max(vis, ARP_SHADOW_FLOOR)"),
                        public.index("arp_shadow_edge_weight(p.xy)"))
        for raw in (0.0, -0.0):
            self.assertEqual(max(raw, floor), floor)
        for raw in (floor, f32(0.4), 1.0):
            self.assertEqual(max(raw, floor), raw)
        # A fully shadowed receiver keeps the floor through both mixes, and a released one does
        # not keep anything: visibility_term is the fade half of the chain.
        self.assertAlmostEqual(visibility_term(floor, 1.0), floor, places=6)
        self.assertEqual(visibility_term(floor, 0.0), 1.0)

    def test_the_band_guard_keeps_a_hard_shadow_hard(self):
        # The obvious NaN escape -- `if (!(vis > 0.0)) return 1.0;` -- is also true for the
        # exactly zero that a fully shadowed texel produces, and it erases every shadow in the
        # frame while compiling happily. Both compares are needed, joined by AND.
        body = flat(function_region(SHADOW_TEXT, "arp_shadow_visibility"))
        self.assertIn("if (!(vis >= 0.0) && !(vis <= 1.0)) { return 1.0; }", body)
        self.assertIn("return clamp(vis, 0.0, 1.0);", body)
        self.assertNotIn("if (!(vis > 0.0))", body)


# ---------------------------------------------------------------------------
# Pyramid layout, against the host that allocates it
# ---------------------------------------------------------------------------


class HiZLayoutTest(unittest.TestCase):
    """The chain this library reads has to be the chain context.py builds."""

    def test_the_format_the_header_claims_is_the_format_allocated(self):
        # The file states its texel layout as a fact about context.py rather than as a choice;
        # if the allocation moves to rg32float the .r read stays legal but arp_hiz_max_depth
        # starts lying, so this is the pair that has to be edited together.
        self.assertEqual(context._HIZ_FORMAT, "r32float")
        self.assertIn("r32float", HIZ_TEXT)

    def test_the_mip_extent_rule_matches_the_devices(self):
        for width, height in ((8, 4), (2048, 2048), (1171, 641), (1, 1), (3, 4096)):
            mips = ids.mip_chain_size(width, height)
            self.assertEqual(mips, context.hiz_mip_count(width, height))
            for level in range(mips):
                self.assertEqual(
                    tuple(int(edge) for edge in hiz_extent(width, height, level)),
                    mip_extent(width, height, level),
                    "mip %d of %dx%d" % (level, width, height))

    def test_the_level_clamp_only_names_allocated_mips(self):
        width, height = 1171, 641
        mips = ids.mip_chain_size(width, height)
        for asked in range(0, mips + 6):
            served = hiz_level(mips, asked)
            self.assertLessEqual(served, mips - 1)
            self.assertGreaterEqual(served, 0)
        self.assertEqual(hiz_level(0, 3), 0, "a zero mip count must not clamp backwards")

    def test_uv_outside_the_frame_clamps_instead_of_wrapping(self):
        width, height, mips = 8, 4, 3
        for uv in ((0.5, 0.5), (0.0, 0.0), (1.0, 1.0), (1.25, -0.5), (-3.0, 9.0),
                   (1.0e6, -1.0e6)):
            texel = hiz_texel(width, height, mips, uv, 0)
            self.assertTrue(0 <= texel[0] < width and 0 <= texel[1] < height, uv)
        self.assertEqual(hiz_texel(width, height, mips, (0.5, 0.5), 0), (4, 2))
        self.assertEqual(hiz_texel(width, height, mips, (1.25, -0.5), 0), (7, 0))
        self.assertEqual(hiz_texel(width, height, mips, (0.5, 0.5), 1), (2, 1))
        # A level past the chain reads the coarsest mip, not a mip that was never allocated.
        self.assertEqual(hiz_texel(width, height, mips, (0.5, 0.5), 7),
                         hiz_texel(width, height, mips, (0.5, 0.5), mips - 1))

    def test_the_read_is_a_texture_load_at_an_explicit_level(self):
        # textureGather is out (SPEC 0) and r32float is not float-filterable, so a filtered
        # read would fail pipeline creation rather than shading; the explicit level is also
        # what makes the CPU mirror above able to say anything at all.
        self.assertNotIn("textureGather", clean(HIZ_TEXT))
        self.assertNotIn("textureSample", clean(HIZ_TEXT))
        self.assertIn("textureLoad(hiz, coord, i32(level_i))", flat(HIZ_TEXT))


# ---------------------------------------------------------------------------
# CPU mirrors
# ---------------------------------------------------------------------------


class VsmFadeMirrorTest(unittest.TestCase):
    """The two laws a full frame cannot show cheaply, evaluated point by point in Python."""

    def test_delta_at_or_below_the_mean_is_fully_lit(self):
        for mean, receiver in ((0.5, 0.5), (0.5, 0.4), (0.25, 0.0)):
            self.assertEqual(vsm_visibility(mean, mean * mean + 0.01, receiver, 0.002, 0.25),
                             1.0, (mean, receiver))

    def test_one_sigma_is_the_one_sided_gaussian_tail_doubled(self):
        # 2 * Phi(-1) = 0.31731054..., written out by hand rather than computed here. The pair is
        # the widest one a moment texel can actually hold -- an even split of the two window ends,
        # variance a quarter of the window -- with both knobs pinned to it, so sigma is exactly 0.5
        # and the receiver sits one sigma behind the caster. The bound this law replaced answered
        # 1/(1+1) = 0.5 at the same point, which is the whole leak: half the maximum light admitted
        # one sigma into a shadow. The factor of two is the half-normal: the depth field is only one
        # sided about its mean, so the tail that matters is counted from that side alone.
        pair = (0.25, 0.25 * 0.25 + 0.25)
        self.assertAlmostEqual(vsm_visibility(pair[0], pair[1], 0.75, 0.25, 0.25),
                               0.3173105, places=6)

    def test_two_sigma_is_the_next_table_value(self):
        # Same pair, receiver two sigma behind the mean: 2 * Phi(-2) = 0.04550013. Chebyshev's
        # 1/(1+4) = 0.2 is the second point of the same story, and the past-one-sigma ramp the old
        # law carried could not close it: that ramp only started at delta = sqrt(ceiling), and the
        # shipped ceiling is 0.25, so a receiver 0.5 behind the mean was the first texel the blend
        # could reach at all.
        pair = (0.25, 0.25 * 0.25 + 0.25)
        self.assertAlmostEqual(vsm_visibility(pair[0], pair[1], 1.25, 0.25, 0.25),
                               0.0455001, places=6)

    def test_the_tail_never_asserts_more_light_than_the_bound_did(self):
        """The claim the repair rests on, checked against the bound's own mirror.

        2 * Phi(-x) < 1/(1+x^2) for every x > 0 -- true because the half-normal tail falls faster
        than a rational one and both start at 1.0 at x = 0 -- so a texel is never handed light the
        two moments did not already allow. Without this the change is "a different guess", with it
        the new law is strictly inside the old one's admissible band, which is what lets the mode
        keep its name.
        """
        for sigma2 in (0.0004, 0.002, 0.01, 0.0625, 0.25):
            sigma = math.sqrt(sigma2)
            for step in (0.01, 0.05, 0.1, 0.25, 1.0, 2.0, 3.0, 10.0):
                delta = f32(sigma * step)
                est = f32(f32(2.0) * gaussian_tail(delta, f32(sigma)))
                bound = chebyshev_bound(f32(sigma2), delta)
                self.assertLess(est, bound, (sigma2, step))
                self.assertTrue(0.0 < est < 1.0, (sigma2, step, est))

    def test_the_variance_floor_is_a_live_knob(self):
        # A flat region has zero variance to f32. With no floor the tail has no width, so it is a
        # step: a hard shadow on a surface nothing is in front of. The default floor moves that
        # into the soft range the mode exists for -- delta 0.01 at sigma sqrt(0.002) = 0.0447 is
        # z 0.2236, i.e. 2 * Phi(-0.2236) = 0.8231, a fifth of the maximum darkening.
        flat_pair = (0.5, 0.25)
        floored = vsm_visibility(flat_pair[0], flat_pair[1], 0.51, 0.002, 0.25)
        raw = vsm_visibility(flat_pair[0], flat_pair[1], 0.51, 0.0, 0.25)
        self.assertAlmostEqual(floored, 0.8230635, delta=1.0e-5)
        self.assertEqual(raw, 0.0)

    def test_the_ceiling_is_a_live_knob(self):
        series = [vsm_visibility(0.25, 0.26, 0.40, 0.0, ceiling)
                  for ceiling in (0.0025, 0.01, 0.05, 0.25, 1.0)]
        self.assertEqual(series, sorted(series),
                         "raising shadow_vsm_max_variance must not darken a texel")

    def test_the_tail_is_monotone_in_delta(self):
        series = [vsm_visibility(0.25, 0.3025, 0.25 + step, 0.002, 0.25)
                  for step in (0.0, 0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 4.0)]
        self.assertEqual(series, sorted(series, reverse=True), series)

    def test_the_two_knobs_cannot_order_the_wrong_way(self):
        # A ceiling below the floor is a state the parameter ranges allow; the shader raises it
        # to the floor instead of handing clamp() an inverted band.
        self.assertAlmostEqual(vsm_visibility(0.25, 0.26, 0.27, 0.05, 0.0),
                               vsm_visibility(0.25, 0.26, 0.27, 0.05, 0.05), places=9)

    def test_the_two_moment_test_stays_inside_its_band(self):
        for mean in (0.01, 0.25, 0.5, 0.9, 1.0):
            for shift in (-0.5, 0.0, 0.01, 0.1, 0.5, 2.0):
                for variance in (0.0, 0.001, 0.05, 1.0, 4.0):
                    value = vsm_visibility(mean, mean * mean + variance,
                                           mean + shift, 0.002, 0.25)
                    self.assertTrue(math.isfinite(value), (mean, shift, variance))
                    self.assertTrue(0.0 <= value <= 1.0, (mean, shift, variance))

    def test_a_hard_shadow_survives_the_band_guard(self):
        # The regression this whole case set is here for: vis 0.0 is the legitimate fully
        # shadowed answer, and an escape hatch written as a single negated compare turns it
        # into 1.0 and removes the shadow.
        self.assertEqual(visibility_term(0.0, 1.0), 0.0)
        # A weight of 1.0 is the identity, up to the two subtractions the mix is written with:
        # 0.4 does not survive 1 - (1 - 0.4) in binary32 exactly, and the GPU does the same
        # arithmetic, so the assertion is a band rather than a bit pattern.
        self.assertAlmostEqual(visibility_term(0.4, 1.0), f32(0.4), delta=1.0e-6)
        self.assertEqual(visibility_term(1.0, 1.0), 1.0)

    def test_a_zero_fade_weight_dissolves_the_term(self):
        for vis in (0.0, 0.25, 0.5, 1.0):
            self.assertEqual(visibility_term(vis, 0.0), 1.0)

    def test_the_ramp_is_linear_across_the_pair(self):
        near, far = 0.3, 0.6
        self.assertEqual(fade_weight(near, far, 0.0), 1.0)
        self.assertEqual(fade_weight(near, far, near), 1.0)
        # Half way between two lanes that are not binary fractions: f32 lands a hair high.
        self.assertAlmostEqual(fade_weight(near, far, 0.45), 0.5, delta=1.0e-6)
        self.assertEqual(fade_weight(near, far, far), 0.0)
        self.assertEqual(fade_weight(near, far, 1.0), 0.0)
        self.assertEqual(fade_weight(near, far, 1.0e6), 0.0)

    def test_a_degenerate_fade_pair_asks_for_no_shadow_anywhere(self):
        # What abi.pack_shadow's zero block carries, i.e. "the pass never ran", and the reason
        # SPEC 5.4 says it must be indistinguishable from shadow_enable = 0u. An inverted pair
        # is the other thing a caller can hand over, and it means the same thing here.
        for pair in ((0.0, 0.0), (0.5, 0.5), (0.7, 0.2)):
            for receiver in (0.0, 1.0e-9, 0.25, 0.5, 0.99, 1.0, 4.0):
                self.assertEqual(fade_weight(pair[0], pair[1], receiver), 0.0, (pair, receiver))
                self.assertEqual(visibility_term(0.0, fade_weight(pair[0], pair[1], receiver)),
                                 1.0)

    def test_the_side_band_is_the_identity_away_from_the_border(self):
        band = SHADOW_CONSTS["edge_fade"]
        self.assertEqual(edge_weight(0.5, 0.5), 1.0)
        for uv in (band, 0.25, 0.5, 1.0 - band):
            self.assertEqual(edge_weight(uv, 0.5), 1.0, uv)
            self.assertEqual(edge_weight(0.5, uv), 1.0, uv)
        # The band is a fraction of the window, so a map that is bigger, smaller or a different
        # aspect than the volume all dissolve over the same part of the floor.
        self.assertAlmostEqual(edge_weight(band * 0.5, 0.5), 0.5, delta=1.0e-6)

    def test_the_side_band_releases_a_hard_shadow_at_the_border(self):
        for uv in ((0.0, 0.0), (0.0, 0.5), (1.0, 0.5), (0.5, 0.0), (0.5, 1.0),
                   (-0.4, 0.5), (0.5, 1.7)):
            self.assertEqual(edge_weight(*uv), 0.0, uv)
            self.assertEqual(visibility_term(0.0, edge_weight(*uv)), 1.0, uv)
        # Symmetric about the centre in both axes, and monotone from the border inward, so the
        # wall cannot be softer on one side of the map than the other.
        for probe in (0.002, 0.005, 0.009):
            self.assertAlmostEqual(edge_weight(probe, 0.5), edge_weight(1.0 - probe, 0.5),
                                   places=7)
            self.assertLess(edge_weight(probe, 0.5), edge_weight(probe + 0.001, 0.5), probe)

    def test_the_guard_only_fires_on_a_value_that_cannot_be_ordered(self):
        self.assertEqual(visibility_term(float("nan"), 1.0), 1.0)
        self.assertEqual(visibility_term(4.0, 1.0), 1.0)
        self.assertEqual(visibility_term(-4.0, 1.0), 0.0,
                         "an out of band value below the range is a harder shadow, not a miss")

    def test_the_depth_gradient_is_bounded_and_scale_free(self):
        # A named axis rather than the default sun: what matters here is the ANGLE between the
        # normal and the light, and an axis pair makes 0, 45 and 90 degrees exact numbers.
        light = (0.0, 0.0, 1.0)
        self.assertAlmostEqual(depth_gradient(light, light), 0.0, places=7)
        self.assertAlmostEqual(depth_gradient((0.7071068, 0.0, 0.7071068), light), 1.0,
                               delta=1.0e-6)
        self.assertEqual(depth_gradient((1.0, 0.0, 0.0), light), SHADOW_CONSTS["slope_cap"],
                         "a grazing face must get the cap, not infinity")
        self.assertEqual(depth_gradient((0.0, 0.0, 0.0), light), 1.0)
        self.assertEqual(depth_gradient((0.0, 0.0, -1.0), light), 0.0,
                         "the compare is on |ndl|, so a back facing normal is not a slope")
        for scale in (1.0, 7.0, 1.0e-3):
            self.assertAlmostEqual(depth_gradient((0.3 * scale, 0.5 * scale, 0.1 * scale), light),
                                   depth_gradient((0.3, 0.5, 0.1), light), places=7)
        for angle in range(0, 91, 5):
            rad = math.radians(angle)
            value = depth_gradient((math.sin(rad), 0.0, math.cos(rad)), light)
            self.assertTrue(0.0 <= value <= SHADOW_CONSTS["slope_cap"], angle)

    def test_the_slope_term_moves_the_bias(self):
        cap = SHADOW_CONSTS["slope_cap"]
        light = (0.0, 0.0, 1.0)
        head = bias_window(0.02, 0.05, depth_gradient((0.0, 0.0, 1.0), light))
        side = bias_window(0.02, 0.05, depth_gradient((1.0, 0.0, 0.0), light))
        self.assertAlmostEqual(head, f32(0.02), places=7)
        self.assertAlmostEqual(side, f32(0.02 + 0.05 * cap), places=7)
        self.assertGreater(side, head, "the slope scale has to react to the gradient")
        # Constant plus slope inside the band, and the band's own edges: a negative constant
        # that the slope term outweighs still lands on a forward bias, and a heavy one is
        # capped rather than allowed to erase the shadow.
        self.assertAlmostEqual(bias_window(-0.1, 0.05, cap), f32(0.1), places=7)
        self.assertEqual(bias_window(-0.5, 0.05, cap), 0.0)
        self.assertEqual(bias_window(0.4, 0.5, cap), SHADOW_CONSTS["bias_max"])

    def test_a_mirror_constant_is_not_invented(self):
        # Cheap and load-bearing: if a constant is renamed the parse above raises, and if it is
        # renamed to something the mirror does not read the case list below goes quiet.
        self.assertEqual(sorted(SHADOW_CONSTS), sorted(
            ["bias_max", "edge_fade", "fade_guard", "radius_ref", "radius_slope_max",
             "slope_cap", "slope_floor", "vsm_span", "vis_floor", "w_guard",
             "pcss_kernel_max", "pcss_sun", "pcss_search_min"]))
        self.assertLess(SHADOW_CONSTS["w_guard"], 1.0)
        self.assertGreater(SHADOW_CONSTS["slope_cap"], 1.0)
        # The side wall band is a fraction of the window's own uv range: a value at or above 1.0
        # would dissolve the whole map rather than its border, and a negative one is a hard edge
        # with extra arithmetic on it.
        self.assertGreater(SHADOW_CONSTS["edge_fade"], 0.0)
        self.assertLess(SHADOW_CONSTS["edge_fade"], 0.5)

    def test_the_radius_is_a_world_width_and_not_a_texel_count(self):
        """``shadow.radius`` is a penumbra, so it cannot be allowed to track the texel.

        A texel is a distance that moves -- with ``shadow.resolution``, with ``shadow.extent``
        and with how far the fit had to reach -- while the softness a caller asked for does not.
        Measured on the reference bake at the shipped 1.6 (low sun, so the volume widened to a
        half of 6.23 and one texel is 0.0061 world units), the mid-ramp share of the visible
        ground came to 8.57% at 2048, 11.24% at 512 and 7.41% at 4096, against 8.34% at radius
        0: the resolution row was setting the softness, and the softness row was worth about
        three screen pixels of the eleven a quarter of the same map covers. Scaling the kernel by
        ``res / ARP_SHADOW_RADIUS_REF`` is the audit's "rescale it by the map size", and these
        are the three ways it can silently stop happening.
        """
        ref = SHADOW_CONSTS["radius_ref"]
        self.assertGreater(ref, 0.0)
        # The reference map size IS the shipped default, so the shipped picture is the picture
        # this law describes: the factor is 1.0 there and no existing frame changes.
        self.assertEqual(ref, float(params.default("shadow.resolution")))
        # The scaling sits on the radius itself, ahead of every branch, because pcf, the pcss
        # blocker search and its kernel cap all read this one value. A per-branch factor would
        # make the modes disagree about what the same row means.
        self.assertRegex(
            clean(SHADOW_TEXT),
            r"let\s+radius\s*=\s*max\(\s*params\.shadow_radius\s*,\s*0\.0\s*\)\s*"
            r"\*\s*\(\s*res\.x\s*/\s*ARP_SHADOW_RADIUS_REF\s*\)\s*"
            r"\*\s*arp_shadow_slope_spread\(\s*gradient\s*\)\s*;")
        # And the law as a number: half the map edges is half the texels for the same world
        # width, so a coarser map must not arrive with a wider penumbra attached.
        spread = SHADOW_CONSTS["radius_slope_max"]

        def slope_spread(gradient):
            g = max(float(gradient), 0.0)
            return min(math.sqrt(1.0 + g * g), spread)

        def texels(param, res, gradient=0.0):
            return f32(max(float(param), 0.0) * (f32(float(res)) / f32(ref))
                       * slope_spread(gradient))
        self.assertAlmostEqual(texels(1.6, 2048), 1.6, places=6)
        self.assertAlmostEqual(texels(1.6, 1024), 0.8, places=6)
        self.assertAlmostEqual(texels(1.6, 4096), 3.2, places=6)
        self.assertAlmostEqual(texels(1.6, 512) * 4.0, texels(1.6, 2048), places=6)
        # A row parked on zero stays a single tap at every map size: the normalization scales a
        # radius, it does not invent one.
        for edge in (16, 512, 2048, 4096):
            self.assertEqual(texels(0.0, edge), 0.0)
        # The slope factor is the same 1/cos(theta) law the bias cap states, and it is bounded:
        # a grazing receiver gets ARP_SHADOW_RADIUS_SLOPE_MAX times the disk, never an infinite one.
        self.assertGreater(SHADOW_CONSTS["radius_slope_max"], 1.0)
        self.assertEqual(slope_spread(0.0), 1.0)
        self.assertAlmostEqual(slope_spread(1.0), math.sqrt(2.0), places=9)
        self.assertEqual(slope_spread(9.0), SHADOW_CONSTS["radius_slope_max"])
        self.assertEqual(slope_spread(-2.0), 1.0)
        self.assertAlmostEqual(texels(1.6, 2048, 1.0), f32(1.6 * math.sqrt(2.0)), places=6)
        self.assertAlmostEqual(texels(1.6, 2048, 4.0),
                               f32(1.6 * SHADOW_CONSTS["radius_slope_max"]), places=6)
        # A face-on surface is unaffected by the second factor at all, which is the half that
        # keeps this a softness fix rather than a relight of every shadow in the frame.
        self.assertEqual(texels(1.6, 2048, 0.0), texels(1.6, 2048))


# ---------------------------------------------------------------------------
# The two consumer compiles
# ---------------------------------------------------------------------------


class ConsumerCompileTest(unittest.TestCase):
    """What the renderer needs from these files, asked of the loader on a real device."""

    def _device(self):
        # type: () -> object
        if _STATE.get("skip"):
            self.skipTest("no wgpu device: %s" % _STATE["skip"])
        return _STATE["device"]

    def setUp(self):
        # type: () -> None
        loader.clear_cache()

    def tearDown(self):
        # type: () -> None
        loader.clear_cache()

    def test_arp_shade_compiles_with_the_shadow_library(self):
        device = self._device()
        module = loader.module_for(device, "arp_shade", ("arp_lib_shadow", "common"))
        self.assertIsNotNone(module)

    def test_arp_ao_compiles_with_the_hiz_library(self):
        device = self._device()
        module = loader.module_for(device, "arp_ao", ("arp_lib_hiz", "common"))
        self.assertIsNotNone(module)

    def test_both_libraries_can_share_one_module(self):
        # SPEC 5 hands arp_shadow.wgsl both files. Two headers, two helper sets, one module:
        # the collision this rules out is the one a per-pass compile never sees.
        device = self._device()
        module = loader.module_for(
            device, "arp_shade", ("arp_lib_shadow", "arp_lib_hiz", "common"))
        self.assertIsNotNone(module)

    def test_the_libraries_compile_without_common(self):
        # The strongest available form of "names nothing from common.wgsl": a module built from
        # the ABI, these two files and a test-owned entry point, with no common.wgsl in the
        # chain at all, has to resolve every symbol the libraries use.
        device = self._device()
        source = "\n".join((ABI_TEXT, SHADOW_TEXT, HIZ_TEXT, _PROBE_BODY))
        module = device.create_shader_module(code=source, label="atree-test-arp-lib-no-common")
        self.assertIsNotNone(module)
        # And the same source still validates as two library files, so the entry point inside
        # it is the only thing in the chain that declares a binding.
        for name, text in LIBRARIES:
            loader.check_library_text(name, text)


# ---------------------------------------------------------------------------
# GPU tier
# ---------------------------------------------------------------------------

#: A probe pass: test-owned bindings, two entry points, one storage lane. The libraries are
#: reached only through the pinned signatures, and the geometry of each case is written out
#: here so the expected numbers can be checked with a pencil.
_PROBE_BODY = """
// Test-owned probe for arp_lib_shadow / arp_lib_hiz (tests/test_advrender_shadowlib.py).
// Owns every binding; the libraries own no bindings at all.
@group(0) @binding(0) var<uniform> arp_test_params: ArpParams;
@group(0) @binding(1) var<uniform> arp_test_shadow: ArpShadow;
@group(0) @binding(2) var<uniform> arp_test_hz: ArpHiZ;
@group(0) @binding(3) var arp_test_depth: texture_depth_2d;
@group(0) @binding(4) var arp_test_moments: texture_2d<f32>;
@group(0) @binding(5) var arp_test_sampler: sampler;
@group(0) @binding(6) var arp_test_hiz: texture_2d<f32>;
@group(1) @binding(0) var<storage, read_write> arp_test_out: array<f32>;

@compute @workgroup_size(1)
fn cs_arp_test_shadow(@builtin(global_invocation_id) gid: vec3<u32>) {
    let i = gid.x;
    // One light-space uv per case, an identity light transform means clip == world:
    // uv = (x * 0.5 + 0.5, 0.5 - y * 0.5) and window = z.
    var world = vec3<f32>(0.0, 0.0, 0.5);
    var normal = vec3<f32>(0.0, 1.0, 0.0);
    if (i == 1u) {
        // uv.x becomes 2.0: outside the map.
        world = vec3<f32>(3.0, 0.0, 0.5);
    } else if (i == 2u) {
        // Window depth below zero: behind the light's own plane.
        world = vec3<f32>(0.0, 0.0, -0.5);
    } else if (i == 3u) {
        // Past the fade pair, so the term is mixed out to unshadowed.
        world = vec3<f32>(0.0, 0.0, 1.5);
    } else if (i == 4u) {
        // In front of every caster in the map.
        world = vec3<f32>(0.0, 0.0, 0.1);
        normal = vec3<f32>(0.466, 0.744, 0.478);
    }
    arp_test_out[i] = arp_shadow_visibility(arp_test_shadow, arp_test_params,
        arp_test_depth, arp_test_moments, arp_test_sampler, world, normal);
}

@compute @workgroup_size(1)
fn cs_arp_test_hiz(@builtin(global_invocation_id) gid: vec3<u32>) {
    let i = gid.x;
    var uv = vec2<f32>(0.5, 0.5);
    var level = 0u;
    if (i == 1u) {
        level = 1u;
    } else if (i == 2u) {
        level = 2u;
    } else if (i == 3u) {
        uv = vec2<f32>(1.25, -0.5);
    } else if (i == 4u) {
        // Past the chain: must answer the coarsest mip that exists, never a bogus one.
        level = 7u;
    }
    arp_test_out[i] = arp_hiz_min_depth(arp_test_hiz, arp_test_hz, uv, level);
    arp_test_out[i + 8u] = arp_hiz_max_depth(arp_test_hiz, arp_test_hz, uv, level);
}
"""


def _drain(device, queue, buffer, lanes):
    # type: (object, object, object, int) -> tuple
    """The probe's storage buffer, copied out and read as ``lanes`` floats.

    The readback idiom ``tests/test_advrender_ao.py`` uses: a separate MAP_READ buffer (a
    buffer cannot be both a storage binding and a mapped read target), one submission,
    ``map_sync``, then destroy, so a case that runs seven times does not hold seven mappings.
    """
    import wgpu
    size = int(lanes) * 4
    target = device.create_buffer(size=size, usage=int(wgpu.BufferUsage.COPY_DST)
                                  | int(wgpu.BufferUsage.MAP_READ))
    encoder = device.create_command_encoder()
    encoder.copy_buffer_to_buffer(buffer, 0, target, 0, size)
    queue.submit([encoder.finish()])
    target.map_sync(wgpu.MapMode.READ)
    raw = bytes(target.read_mapped())
    target.unmap()
    target.destroy()
    return struct.unpack("<%df" % int(lanes), raw[:size])


@unittest.skipUnless(
    FULL,
    "seven compute dispatches with a readback submission each: the default tier runs under a "
    "50 s wall-clock guard and the text and mirror cases above already pin the same laws")
class LibraryGpuTest(unittest.TestCase):
    """The libraries against real textures: the guards, the three branch values, five mip reads.

    Everything here is a number that can be worked out from the data below without running the
    shader: a 4x4 map cleared to window 0.25, a 4x4 moment pair holding (0.25, 0.0725), an
    identity light transform so that a world point's map coordinates are its own xyz, and a
    8x4 ``r32float`` chain whose third level nobody wrote. The dispatches are grouped so that
    one bind group answers all five surface cases of a mode.
    """

    MAP_EDGE = 4
    HIZ_WIDTH = 8
    HIZ_HEIGHT = 4
    HIZ_MIPS = 3
    CASES = MAP_EDGE + 1

    @classmethod
    def setUpClass(cls):
        import wgpu
        if _STATE.get("skip"):
            raise unittest.SkipTest("the GPU library case needs a device: %s"
                                    % _STATE["skip"])
        cls.w = wgpu
        cls.device = _STATE["device"]
        cls.queue = _STATE["queue"]
        cls.identity = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0,
                        0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        module = cls.device.create_shader_module(
            code="\n".join((ABI_TEXT, SHADOW_TEXT, HIZ_TEXT, _PROBE_BODY)),
            label="atree-test-arp-lib")
        uniform = {"buffer": {"type": "uniform", "has_dynamic_offset": False}}
        depth = {"texture": {"sample_type": "depth", "view_dimension": "2d",
                             "multisampled": False}}
        unfiltered = {"texture": {"sample_type": "unfilterable-float", "view_dimension": "2d",
                                  "multisampled": False}}
        sampler = {"sampler": {"type": "filtering"}}
        storage = {"buffer": {"type": "storage", "has_dynamic_offset": False}}
        stage = int(wgpu.ShaderStage.COMPUTE)
        cls.layout = cls.device.create_bind_group_layout(entries=[
            dict(binding=0, visibility=stage, **uniform),
            dict(binding=1, visibility=stage, **uniform),
            dict(binding=2, visibility=stage, **uniform),
            dict(binding=3, visibility=stage, **depth),
            dict(binding=4, visibility=stage, **unfiltered),
            dict(binding=5, visibility=stage, **sampler),
            dict(binding=6, visibility=stage, **unfiltered),
        ])
        cls.storage_layout = cls.device.create_bind_group_layout(
            entries=[dict(binding=0, visibility=stage, **storage)])
        pipeline_layout = cls.device.create_pipeline_layout(
            bind_group_layouts=[cls.layout, cls.storage_layout])
        cls.pipelines = {}
        for entry in ("cs_arp_test_shadow", "cs_arp_test_hiz"):
            cls.pipelines[entry] = cls.device.create_compute_pipeline(
                label="atree-test-" + entry, layout=pipeline_layout,
                compute={"module": module, "entry_point": entry})
        cls.out = cls.device.create_buffer(
            size=64, usage=int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_SRC))
        cls.sampler = cls.device.create_sampler(
            label="atree-test-arp-lib-sampler", address_mode_u="clamp-to-edge",
            address_mode_v="clamp-to-edge")
        # The map, window 0.25 in every texel. write_texture cannot reach a depth format on
        # this device (tests/test_advrender_ao.py measures that), so the clear value of an
        # empty render pass fills it -- which is also the builder obligation this library's
        # header states, only with a nearer clear than a real volume would use.
        cls.depth_tex = cls.device.create_texture(
            label="atree-test-arp-lib-depth", size=(cls.MAP_EDGE, cls.MAP_EDGE, 1),
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT)
            | int(wgpu.TextureUsage.TEXTURE_BINDING), dimension="2d",
            format="depth32float", mip_level_count=1, sample_count=1)
        encoder = cls.device.create_command_encoder()
        passed = encoder.begin_render_pass(
            label="atree-test-arp-lib-clear", color_attachments=[],
            depth_stencil_attachment={
                "view": cls.depth_tex.create_view(format="depth32float"),
                "depth_load_op": "clear", "depth_store_op": "store",
                "depth_clear_value": 0.25})
        passed.end()
        cls.queue.submit([encoder.finish()])
        cls.depth_view = cls.depth_tex.create_view(format="depth32float")
        # The moment pair: mean 0.25 and mean square 0.0725, i.e. a variance of 0.01 about the
        # same depth the map holds. rg16float is not float-filterable, which is why the layout
        # entry above says unfilterable-float and why the library loads instead of samples.
        cls.moment_tex = cls.device.create_texture(
            label="atree-test-arp-lib-moments", size=(cls.MAP_EDGE, cls.MAP_EDGE, 1),
            usage=int(wgpu.TextureUsage.TEXTURE_BINDING) | int(wgpu.TextureUsage.COPY_DST),
            dimension="2d", format="rg16float", mip_level_count=1, sample_count=1)
        texel = struct.pack("<e", half(0.25)) + struct.pack("<e", half(0.0725))
        row = texel * cls.MAP_EDGE
        row = row + b"\0" * (((len(row) + 255) // 256) * 256 - len(row))
        cls.queue.write_texture(
            {"texture": cls.moment_tex, "mip_level": 0, "origin": (0, 0, 0)},
            row * cls.MAP_EDGE,
            {"bytes_per_row": 256, "rows_per_image": cls.MAP_EDGE},
            (cls.MAP_EDGE, cls.MAP_EDGE, 1))
        cls.moment_view = cls.moment_tex.create_view(format="rg16float")
        # The pyramid: levels 0 and 1 written with a distinct value per texel, level 2 left at
        # the device's zero fill -- which is exactly the "a level nobody wrote" case the
        # library answers with ARP_HIZ_NONE instead of with a depth of zero.
        cls.hiz_tex = cls.device.create_texture(
            label="atree-test-arp-lib-hiz", size=(cls.HIZ_WIDTH, cls.HIZ_HEIGHT, 1),
            usage=int(wgpu.TextureUsage.STORAGE_BINDING)
            | int(wgpu.TextureUsage.TEXTURE_BINDING) | int(wgpu.TextureUsage.COPY_DST),
            dimension="2d", format=context._HIZ_FORMAT, mip_level_count=cls.HIZ_MIPS,
            sample_count=1)
        for level in (0, 1):
            edge = mip_extent(cls.HIZ_WIDTH, cls.HIZ_HEIGHT, level)
            data = b""
            for y in range(edge[1]):
                values = b"".join(struct.pack("<f", cls._hiz_value(level, x, y))
                                  for x in range(edge[0]))
                data += values + b"\0" * (256 - len(values))
            cls.queue.write_texture(
                {"texture": cls.hiz_tex, "mip_level": level, "origin": (0, 0, 0)}, data,
                {"bytes_per_row": 256, "rows_per_image": edge[1]},
                (edge[0], edge[1], 1))
        cls.hiz_view = cls.hiz_tex.create_view(format=context._HIZ_FORMAT)

    @classmethod
    def tearDownClass(cls):
        # type: () -> None
        for name in ("out", "sampler", "depth_tex", "depth_view", "moment_tex", "moment_view",
                     "hiz_tex", "hiz_view"):
            handle = getattr(cls, name, None)
            if handle is not None and hasattr(handle, "destroy"):
                handle.destroy()
        cls.pipelines = {}
        cls.device = None
        cls.queue = None

    @staticmethod
    def _hiz_value(level, x, y):
        # type: (int, int, int) -> float
        """The chain's CPU twin: a value that names its own level and its own texel."""
        return 10.0 + x + 40.0 * y + (100.0 if level else 0.0)

    # -- plumbing ----------------------------------------------------------

    def _uniform(self, data):
        buffer = self.device.create_buffer(
            size=max(len(data), 16),
            usage=int(self.w.BufferUsage.UNIFORM) | int(self.w.BufferUsage.COPY_DST))
        self.queue.write_buffer(buffer, 0, bytes(data))
        return buffer

    def _state(self, **over):
        # A partial dict, completed by params.normalize inside pack_params, so a case states
        # only the lanes it means to move.
        state = params.defaults()
        state.update(over)
        return state

    def _run(self, entry, state, shadow_block, invocations, lanes):
        buffers = [self._uniform(abi.pack_params(state)), self._uniform(shadow_block),
                   self._uniform(abi.pack_hiz(self.HIZ_WIDTH, self.HIZ_HEIGHT, self.HIZ_MIPS))]
        # wgpu-py picks the entry kind from the resource object itself (a buffer, a sampler, a
        # view, or a buffer-binding dict), not from the layout, so the textures go in bare.
        group = self.device.create_bind_group(
            label="atree-test-arp-lib-bind", layout=self.layout, entries=[
                {"binding": 0, "resource": buffers[0]},
                {"binding": 1, "resource": buffers[1]},
                {"binding": 2, "resource": buffers[2]},
                {"binding": 3, "resource": self.depth_view},
                {"binding": 4, "resource": self.moment_view},
                {"binding": 5, "resource": self.sampler},
                {"binding": 6, "resource": self.hiz_view},
            ])
        out_group = self.device.create_bind_group(
            layout=self.storage_layout,
            entries=[{"binding": 0, "resource": {"buffer": self.out, "offset": 0, "size": 64}}])
        encoder = self.device.create_command_encoder()
        passed = encoder.begin_compute_pass(label="atree-test-arp-lib")
        passed.set_pipeline(self.pipelines[entry])
        passed.set_bind_group(0, group)
        passed.set_bind_group(1, out_group)
        passed.dispatch_workgroups(invocations, 1, 1)
        passed.end()
        self.queue.submit([encoder.finish()])
        found = _drain(self.device, self.queue, self.out, lanes)
        for buffer in buffers:
            buffer.destroy()
        return found

    # -- the shadow library ------------------------------------------------

    def test_shadow_modes_and_the_four_guards(self):
        block = abi.pack_shadow(self.identity, self.MAP_EDGE, (0.9, 1.0),
                                (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(len(block), 128)
        # Case 0 sits at window 0.5 behind a map at 0.25, so every tap is a caster and the
        # answer is 0.0 -- including through the band guard, which is the regression the mirror
        # class above works through. Cases 1..4 are the guards: outside the map, behind the
        # light plane, past the fade pair, in front of every caster.
        for mode in ("pcf", "pcss"):
            found = self._run("cs_arp_test_shadow", self._state(**{
                "shadow.enable": True, "shadow.mode": mode, "shadow.samples": 16,
                "shadow.radius": 1.6}), block, self.CASES, self.CASES)
            # The filter's own answer for case 0 is 0.0 -- every tap is a caster -- and step (4b)
            # lifts it to ARP_SHADOW_FLOOR. What this line is guarding is that the lift is a
            # constant and not an escape: the regression it catches is the band guard reading a
            # legitimate near-zero as unordered and answering 1.0, which fails here as loudly as
            # it failed when the floor was zero.
            self.assertAlmostEqual(found[0], f32(SHADOW_CONSTS["vis_floor"]), places=6,
                                   msg=mode)
            self.assertLess(found[0], 0.5, mode)
            self.assertEqual(list(found[1:]), [1.0] * self.MAP_EDGE, mode)
        # Off, at the same surfaces the two modes above just shadowed: the whole lane answers
        # 1.0, which is the "off" half of the identity SPEC 5.4 asks for. The other half -- that
        # an unpacked block agrees -- is the case below.
        off = self._run("cs_arp_test_shadow",
                        self._state(**{"shadow.enable": False, "shadow.mode": "pcf"}),
                        block, self.CASES, self.CASES)
        self.assertEqual(list(off), [1.0] * self.CASES)

    def test_shadow_vsm_matches_the_mirror(self):
        block = abi.pack_shadow(self.identity, self.MAP_EDGE, (0.9, 1.0),
                                (0.0, 0.0, 0.0, 0.0))
        found = self._run("cs_arp_test_shadow", self._state(**{
            "shadow.enable": True, "shadow.mode": "vsm", "shadow.vsm_min_variance": 0.002,
            "shadow.vsm_max_variance": 0.25}), block, self.CASES, self.CASES)
        mean = half(0.25)
        square = half(0.0725)
        # delta 0.25 is 2.4988 sigma of the variance this pair stores, so the filter's own answer is
        # 2 * Phi(-2.4988) = 0.0124622, taken from the table rather than from the mirror: that is the
        # sentence the assertion below is here to check. The stored moments are binary16, which is
        # why sigma is 0.100049 rather than 0.1 -- the same rounding the moment map applies on a
        # real frame.
        variance = square - mean * mean
        self.assertAlmostEqual(f32(math.sqrt(f32(variance))), 0.10004882, delta=1.0e-6)
        self.assertAlmostEqual(vsm_visibility(mean, square, 0.5, 0.002, 0.25), 0.0124622,
                               delta=1.0e-5)
        # The public function lifts a filter answer under ARP_SHADOW_FLOOR up to the floor, so the
        # floor is what the frame shows here. Asserted as the composition rather than as a number so
        # the test says which half of the law produced it.
        self.assertAlmostEqual(found[0], max(vsm_visibility(mean, square, 0.5, 0.002, 0.25),
                                             f32(SHADOW_CONSTS["vis_floor"])), delta=1.0e-6)
        self.assertAlmostEqual(f32(found[0]), f32(SHADOW_CONSTS["vis_floor"]), places=6)
        # The regression the mode was filed for, on the simplest map that can show it: every texel of
        # this one is the same caster 0.25 in front of the receiver, and the Chebyshev bound the old
        # law answered with put sigma2/(sigma2+delta^2) = 0.01/0.0725 = 0.1379 of the maximum light
        # there -- eleven times the tail, and above the floor rather than under it, which is why
        # it reached the frame as light instead of as ambient.
        self.assertLess(f32(found[0]), f32(0.01 / 0.0725), found[0])
        self.assertEqual(list(found[1:]), [1.0] * self.MAP_EDGE)
        # Case 4 is the direction a real frame cares about: a receiver in FRONT of the mean is
        # never shadowed, no matter what the moments say.
        self.assertEqual(vsm_visibility(mean, square, 0.1, 0.002, 0.25), 1.0)

    def test_shadow_fade_ramp_on_device(self):
        # fade (0.3, 0.6) with the receiver at 0.5 sits a third of the way past the near lane,
        # so a fully shadowed texel comes back as 1 - 1 * 1/3 = 2/3 instead of 0.0.
        block = abi.pack_shadow(self.identity, self.MAP_EDGE, (0.3, 0.6),
                                (0.0, 0.0, 0.0, 0.0))
        found = self._run("cs_arp_test_shadow",
                          self._state(**{"shadow.enable": True, "shadow.mode": "pcf"}),
                          block, self.CASES, self.CASES)
        self.assertAlmostEqual(found[0], 2.0 / 3.0, delta=1.0e-6)
        self.assertEqual(list(found[1:]), [1.0] * self.MAP_EDGE)

    def test_an_unpacked_block_answers_like_off(self):
        # The zero block: no light matrix, no fade pair, no bias terms. clip.w is 0, so the
        # first guard fires, and the numbers are identical to the disabled dispatch above --
        # "the shadow pass never ran" and "shadow is off" cannot be told apart downstream.
        block = abi.pack_shadow(tuple([0.0] * 16), self.MAP_EDGE, (0.0, 0.0),
                                (0.0, 0.0, 0.0, 0.0))
        found = self._run("cs_arp_test_shadow",
                          self._state(**{"shadow.enable": True, "shadow.mode": "pcf"}),
                          block, self.CASES, self.CASES)
        self.assertEqual(list(found), [1.0] * self.CASES)

    # -- the Hi-Z library --------------------------------------------------

    def test_hiz_mip_reads_and_their_clamps(self):
        block = abi.pack_shadow(self.identity, self.MAP_EDGE, (0.0, 1.0), (0.0, 0.0, 0.0, 0.0))
        # 13 lanes: the five min answers at 0..4 and the five max answers at 8..12.
        found = self._run("cs_arp_test_hiz", self._state(), block, 5, 13)
        probes = (((0.5, 0.5), 0), ((0.5, 0.5), 1), ((0.5, 0.5), 2), ((1.25, -0.5), 0),
                  ((0.5, 0.5), 7))
        for index, (uv, level) in enumerate(probes):
            served = hiz_level(self.HIZ_MIPS, level)
            texel = hiz_texel(self.HIZ_WIDTH, self.HIZ_HEIGHT, self.HIZ_MIPS, uv, level)
            if served == self.HIZ_MIPS - 1:
                expected = HIZ_NONE
            else:
                expected = self._hiz_value(served, *texel)
            self.assertEqual(found[index], expected, probes[index])
            # One r32float lane carries the min only, so the max answers with it; see the
            # format paragraph in arp_lib_hiz.wgsl before either side moves.
            self.assertEqual(found[index + 8], found[index], probes[index])
        # The two levels that hold data must read differently, or the mip level argument is
        # doing nothing at all and the pyramid is being read at level 0 whatever is asked for.
        self.assertNotEqual(found[0], found[1])
        self.assertEqual(found[0], self._hiz_value(0, 4, 2))
        self.assertEqual(found[1], self._hiz_value(1, 2, 1))
        self.assertEqual(found[3], self._hiz_value(0, 7, 0))
        self.assertEqual(found[2], found[4], "both must land on the coarsest mip")


class VsmCeilingReachabilityTest(unittest.TestCase):
    """Where ``shadow.vsm_max_variance`` stops being a switch, proved with no device in sight.

    The row is published 0.0..1.0 as the ceiling of the moment variance, and the audit that filed
    the defect blamed ``ARP_SHADOW_VSM_SPAN`` for the inert top of that range. The span is not it:
    it is ``1.0e-6``, the divide guard of the tail's sigma divide, and it sits below every stop the
    row offers. What really bounds the ceiling is the moment map. ``arp_shadow_moments_of`` clamps a
    depth into the 0..1 window before packing ``(d, d*d)`` and both axes of ``arp_shadow_blur_axis``
    mix those pairs with positive weights over a summed total, so ``m.g - m.r*m.r`` is a variance
    over values confined to an interval of length one, which cannot exceed a quarter of it. A
    ceiling at or above 0.25 therefore never cuts ``sigma2`` -- and 0.25 is the shipped default.

    Every premise is read out of the shipped shader text by :meth:`test_the_moment_lanes_keep_their
    _unit_window`, so a shader that stops clamping a depth or starts mixing with signed weights
    fails this class instead of quietly invalidating it.
    """

    PAINT_TEXT = None

    @classmethod
    def setUpClass(cls):
        cls.PAINT_TEXT = loader.read_arp_file("arp_lib_shadow_paint")

    def moments(self, depths, weights):
        """``(m.r, m.g)`` of one convex blur tap set, exactly as the kernel forms it."""
        total = sum(weights)
        self.assertGreater(total, 0.0)
        mean = f32(sum(f32(w) * f32(d) for w, d in zip(weights, depths)) / f32(total))
        square = f32(sum(f32(w) * f32(d * d) for w, d in zip(weights, depths)) / f32(total))
        return mean, square

    def mixtures(self):
        """Depth multisets a moment texel can hold: window depths, positive normalised weights."""
        pairs = ((0.0, 1.0), (0.0, 0.5), (0.2, 0.9), (0.45, 0.55), (1.0, 1.0),
                 (0.0, 0.0), (0.05, 0.95, 0.5), (0.3, 0.31), (0.0, 0.25, 0.5, 0.75, 1.0))
        shares = (0.0, 0.05, 0.25, 0.5, 0.75, 0.95, 1.0)
        for depths in pairs:
            for share in shares:
                weights = [1.0 - share] + [share / max(len(depths) - 1, 1)] * (len(depths) - 1)
                yield depths, weights

    def test_the_reachable_variance_stops_at_a_quarter_of_the_window(self):
        worst = 0.0
        for depths, weights in self.mixtures():
            mean, square = self.moments(depths, weights)
            variance = f32(square - f32(mean * mean))
            self.assertTrue(variance <= 0.25 + 1.0e-7, (depths, weights, variance))
            worst = max(worst, variance)
        # The bound is tight rather than merely safe: an even split of the two window ends is a
        # quarter of the window, which is exactly where the ceiling stops being able to bite.
        self.assertAlmostEqual(worst, 0.25, places=6)

    def test_the_moment_lanes_keep_their_unit_window(self):
        """The two shader facts the bound rests on, read off the shipped source.

        A depth that could leave 0..1, or a blur that could mix with a signed or unnormalised
        weight, would let the variance past a quarter and make the inert band smaller than the
        table's ceiling -- which is the case the note has to stop claiming, so it is the case this
        assertion is here to catch.
        """
        moments = function_region(self.PAINT_TEXT, "arp_shadow_moments_of")
        self.assertIn("clamp(depth, 0.0, 1.0)", flat(moments), moments)
        self.assertIn("d * d", flat(moments), moments)
        blur = flat(function_region(self.PAINT_TEXT, "arp_shadow_blur_axis"))
        self.assertIn("total / weight_sum", blur, blur)
        self.assertIn("1.0 - abs(t) + 0.05", blur, "the tap weights stopped being positive")
        # And the repair the kernel applies only ever lowers the second moment, never raises it.
        self.assertIn("if (mean.y < mean.x * mean.x)", blur, blur)

    def test_the_span_is_a_divide_guard_and_not_the_dead_band(self):
        """The audit's mechanism, measured: 1.0e-6 cannot floor any stop the row publishes.

        ``ARP_SHADOW_VSM_SPAN`` is what keeps ``value / sigma`` from dividing by nothing when both
        variance rows are set to 0.0. It is five orders of magnitude below the row's own step, so a
        stop of 0.01 is nowhere near it -- and the mirror shows such a stop is effective, which is
        what the band claim has to be tested against rather than assumed.
        """
        # binary32 of 1.0e-6, which is what shader_const hands back: the point is the
        # five orders of magnitude, not the last bit.
        self.assertAlmostEqual(SHADOW_CONSTS["vsm_span"], 1.0e-6, delta=1.0e-13)
        self.assertLess(SHADOW_CONSTS["vsm_span"], params.spec("shadow.vsm_max_variance").step)
        live = vsm_visibility(0.5, 0.5 ** 2 + 0.05, 0.65, 0.0, 0.01)
        wider = vsm_visibility(0.5, 0.5 ** 2 + 0.05, 0.65, 0.0, 0.25)
        self.assertNotEqual(live, wider,
                            "a ceiling under the cap answered like a ceiling at it")

    def test_a_ceiling_at_or_over_the_cap_is_one_answer(self):
        """0.25, 0.5, 0.75 and 1.0 -- the shipped default and the whole band above it -- are one.

        Held to receivers within one sigma of the cap, which is the condition the measured frame
        satisfies, and which is now the whole story: the tail reads sigma and nothing else, so a
        ceiling the map cannot reach cannot move a texel either. A ceiling the map can outgrow is
        shown to differ in the same case, so the equality below is a statement about the band and
        not about a mirror that ignores its arguments.
        """
        for mean, square, receiver in ((0.5, 0.3, 0.6), (0.25, 0.1, 0.55), (0.8, 0.68, 0.9)):
            delta = receiver - mean
            self.assertLessEqual(delta, 0.5, "this case wants a ramp that has not started")
            at_cap = vsm_visibility(mean, square, receiver, 0.0, 0.25)
            for ceiling in (0.26, 0.5, 0.75, 1.0):
                self.assertEqual(vsm_visibility(mean, square, receiver, 0.0, ceiling), at_cap,
                                 (mean, square, receiver, ceiling))
            self.assertNotEqual(vsm_visibility(mean, square, receiver, 0.0, 0.01), at_cap,
                                (mean, square, receiver))

    def test_the_cap_the_host_quotes_is_the_quarter_the_window_allows(self):
        """``shadow.py``'s published cap is the arithmetic bound, not an invented number."""
        from atreeviewer.render.advrender import shadow as shadow_module

        self.assertEqual(shadow_module.SHADOW_VSM_VARIANCE_CAP, 0.25)
        self.assertEqual(shadow_module.SHADOW_VSM_VARIANCE_CAP,
                         params.spec("shadow.vsm_max_variance").default,
                         "the default stopped sitting on the cap the note speaks about")



if __name__ == "__main__":
    unittest.main()
