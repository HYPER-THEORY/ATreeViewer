"""Lock the ARP ABI: shader text, packed bytes, visibility ids, shader loader (dev1).

Run it directly, no pytest needed::

    py -X utf8 -m unittest tests.test_advrender_abi

Four modules and one shader file have to agree on the same memory, and nothing but a
test can tell when they stop doing that.  The chain is

    shaders/arp_abi.wgsl  <-  params.py lane tables  <-  advrender/abi.py  <-  bytes

and this suite walks it from the shader text outward: it parses the structs, compares
field names, declared lane ranges and widths against what ``abi.py`` derived from
``params.py``, then packs values and reads the bytes back.  ``ids.py`` gets the same
treatment for the visibility texel and for the four deterministic sampling helpers,
which are the ABI's read side.  ``loader.py`` is checked on the include order and the
duplicate refusals contract section 14 makes it own; its three compile cases need a
real device and skip without one, so a machine with no GPU still runs the other eighty.

What the classes own:

``ShaderLayoutTest``
    Struct text against the Python tables: field order, lane ranges, alignment, lane
    totals, the ``ARP_*`` constant tables, and the ``ArpDraw`` field list section 4 asks
    to be pinned to a Python list by name.

``ParamsPackTest``
    ``pack_params``: 256 bytes, derived format (no hand written 64 character string),
    every lane written with the value its table says, u32 lanes exact, f32 lanes inside
    float32 precision, refusals for anything the table cannot hold.

``CameraPackTest``
    ``pack_camera``: 384 bytes, matrices column major the way ``FrameUniform`` is
    written, ``view_proj`` the jittered product, ``inv_view_proj`` its true inverse,
    ``prev_view_proj`` the unjittered frame, and the scalar lanes the shader reads.

``ShadowHiZDrawTest``
    ``pack_shadow``/``pack_hiz``/``pack_draw_table``: 128 and 32 byte blocks, the derived
    ``prim_base``/``prim_count`` identity, a signed ``node`` lane, and a 64 byte stride.

``VisibilityIdTest`` / ``SamplingTest`` / ``LightSpaceTest``
    ``ids.py``: pack/unpack inverses including the ground plane and ``-1``, the sampling
    helpers transcribed from the shader text with the same float width, an orthographic
    light matrix that puts the scene centre at mid depth.

``LoaderTest`` / ``LoaderCompileTest``
    Include order, duplicate refusal, library discipline, caching, and -- with a device
    present -- that the assembled text is valid WGSL.
"""

from __future__ import annotations

import ast
import math
import os
import re
import struct
import tempfile
import unittest

from atreeviewer.render.advrender import abi, ids, loader, params

#: Device state, the shape ``tests/test_render_msaa.py`` uses: the module asks for the
#: process wide device once and every GPU case skips with the recorded reason when there
#: is none.  A missing driver must not turn this suite red on a machine that has no GPU.
_STATE = {}


def setUpModule():
    # type: () -> None
    try:
        from atreeviewer.render import device as device_util
        _adapter, device, _queue = device_util.get_device()
    except Exception as exc:  # pragma: no cover - environment dependent
        _STATE["skip"] = loader.sanitize(str(exc))
        return
    _STATE["skip"] = None
    _STATE["device"] = device


def tearDownModule():
    # type: () -> None
    _STATE.pop("device", None)


#: The shader directory as shipped, before any case retargets the loader.
ORIGINAL_SHADER_DIR = loader.ARP_SHADER_DIR
ABI_PATH = os.path.join(ORIGINAL_SHADER_DIR, "arp_abi.wgsl")

with open(ABI_PATH, "rb") as _handle:
    ABI_TEXT = _handle.read().decode("ascii")

#: Lane widths of the four types the ABI uses, the same table the probe script that
#: preceded this suite read.
WIDTHS = {"u32": 1, "i32": 1, "f32": 1, "vec4<f32>": 4, "mat4x4<f32>": 16}

_FIELD_RE = re.compile(
    r"\s*([A-Za-z0-9_]+)\s*:\s*(u32|i32|f32|vec4<f32>|mat4x4<f32>)\s*,"
    r"\s*(?://\s*(\d+)(?:\.\.(\d+))?)?"
)

VIEW = (1.0, 0.0, 0.0, -2.0,
        0.0, 1.0, 0.0, 3.0,
        0.0, 0.0, 1.0, 5.0,
        0.0, 0.0, 0.0, 1.0)
PROJ = (1.5, 0.0, 0.0, 0.0,
        0.0, 2.0, 0.0, 0.0,
        0.0, 0.0, 1.1, -4.4,
        0.0, 0.0, -1.0, 0.0)


# ---------------------------------------------------------------------------
# Local mirrors, deliberately written again instead of imported
# ---------------------------------------------------------------------------


def f32(value):
    # type: (object) -> float
    """Round to binary32, written here so the test cannot inherit a mistake from ``ids``."""
    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


def frac(value):
    # type: (float) -> float
    return value - math.floor(value)


def bits(value):
    # type: (float) -> int
    """``bitcast<u32>`` of a binary32 value, the shader's own reading of a coordinate."""
    return struct.unpack("<I", struct.pack("<f", f32(value)))[0]


def mix_from_text(body, inputs):
    # type: (str, tuple) -> float
    """Re-evaluate an ``arp_hash*`` body in Python, using only what its text spells.

    The constants, the avalanche shifts, the output shift and the scale are read out of
    the shader source; the test then demands that ``ids.hash*`` agree bit for bit. Nothing
    here imports the expression from ``ids``, which is the whole point: a host mirror that
    was edited to match itself proves nothing.
    """
    words = ids.U32_MAX
    mult = [int(token, 16) for token in re.findall(r"0x([0-9A-Fa-f]{8})u", body)]
    shifts = [int(token) for token in re.findall(r"h \^ \(h >> (\d+)u\)", body)]
    out_shift = int(re.search(r"f32\(h >> (\d+)u\)", body).group(1))
    scale = float(re.search(r"\* ([0-9.eE+-]+);", body).group(1))
    h = 0
    for value, factor in zip(inputs, mult):
        h = (h + bits(value) * factor) & words
    # The last constant of a three axis hash is a mix constant, not an input multiplier.
    for index, shift in enumerate(shifts):
        if index:
            h = (h * mult[len(inputs) + index - 1]) & words
        h ^= h >> shift
    return f32(float(h >> out_shift) * scale)


def col_major(matrix):
    # type: (tuple) -> tuple
    """Column major expansion of a row major 16 tuple."""
    return tuple(matrix[row * 4 + column] for column in range(4) for row in range(4))


def mul(left, right):
    # type: (tuple, tuple) -> tuple
    """Row major product, written from the definition rather than from ``abi``."""
    out = [0.0] * 16
    for row in range(4):
        for column in range(4):
            total = 0.0
            for step in range(4):
                total += left[row * 4 + step] * right[step * 4 + column]
            out[row * 4 + column] = total
    return tuple(out)


def floats(block):
    # type: (bytes) -> tuple
    return struct.unpack("<%df" % (len(block) // 4), bytes(block))


def words(block):
    # type: (bytes) -> tuple
    return struct.unpack("<%dI" % (len(block) // 4), bytes(block))


def signed(block):
    # type: (bytes) -> tuple
    return struct.unpack("<%di" % (len(block) // 4), bytes(block))


def want32(values):
    # type: (tuple) -> tuple
    """``values`` at the width the block stores, so an exact comparison is fair."""
    return tuple(f32(value) for value in values)


def cross(left, right):
    # type: (tuple, tuple) -> tuple
    out = (left[1] * right[2] - left[2] * right[1],
           left[2] * right[0] - left[0] * right[2],
           left[0] * right[1] - left[1] * right[0])
    length = math.sqrt(sum(value * value for value in out)) or 1.0
    return tuple(value / length for value in out)


def max_gap(left, right):
    # type: (tuple, tuple) -> float
    return max(abs(float(a) - float(b)) for a, b in zip(left, right))


def struct_fields(name, text=None):
    # type: (str, str) -> list
    """``[(field, type, declared lane, declared last lane)]`` for one struct."""
    body = (text or ABI_TEXT).split("struct %s {" % name, 1)[1].split("};", 1)[0]
    out = []
    for line in body.splitlines():
        match = _FIELD_RE.match(line)
        if match:
            out.append((match.group(1), match.group(2),
                        int(match.group(3)) if match.group(3) else None,
                        int(match.group(4)) if match.group(4) else None))
    return out


def lane_total(fields):
    # type: (list) -> int
    return sum(WIDTHS[type_name] for _name, type_name, _lane, _last in fields)


def const_u32(name, text=None):
    # type: (str, str) -> int
    match = re.search(r"const %s: u32 = (\d+)u;" % re.escape(name), text or ABI_TEXT)
    if match is None:
        raise AssertionError("arp_abi.wgsl declares no const %s" % name)
    return int(match.group(1))


def const_map(prefix, text=None):
    # type: (str, str) -> dict
    return dict((match.group(1), int(match.group(2))) for match in re.finditer(
        r"const %s(\w+): u32 = (\d+)u;" % re.escape(prefix), text or ABI_TEXT))


def function_body(name, text=None):
    # type: (str, str) -> str
    head = "fn %s(" % name
    start = (text or ABI_TEXT).index(head)
    open_at = (text or ABI_TEXT).index("{", start)
    return (text or ABI_TEXT)[open_at:(text or ABI_TEXT).index("}", open_at)]


def abi_source():
    # type: () -> str
    with open(os.path.join(os.path.dirname(os.path.abspath(loader.__file__)), "abi.py"),
              "rb") as handle:
        return handle.read().decode("ascii")


# ---------------------------------------------------------------------------
# Shader text against the Python tables
# ---------------------------------------------------------------------------


class ShaderLayoutTest(unittest.TestCase):

    def test_field_and_lane_counts_are_pinned(self):
        """The probe script's numbers as assertions: 52 fields over 64 lanes, 256 bytes."""
        fields = struct_fields("ArpParams")
        self.assertEqual(len(fields), 52, "ArpParams gained or lost a field")
        self.assertEqual(lane_total(fields), 64)
        self.assertEqual(params.ARPPARAMS_LANES, 64)
        self.assertEqual(abi.PARAMS_BYTES, 256)
        self.assertEqual(len(params.ARPPARAMS_FLAG_LANES), 20,
                         "17 flag lanes plus 3 reserved are the u32 half")
        self.assertEqual(len(params.ARPPARAMS_VECTOR_LANES), 4)
        self.assertEqual(len(params.ARPPARAMS_FLOAT_LANES), 28)
        self.assertEqual(len(params.ARP_PARAM_NAMES), 49)
        self.assertEqual(len(params.ARP_GROUPS), 9)
        self.assertEqual(sum(1 for name in params.ARP_PARAM_NAMES
                             if name.endswith(".enable") and params.defaults()[name]), 5,
                         "the number of effects switched on by default changed")
        self.assertEqual(20 + 4 * 4 + 28, params.ARPPARAMS_LANES)

    def test_abi_file_is_pure_ascii(self):
        with open(ABI_PATH, "rb") as handle:
            raw = handle.read()
        raw.decode("ascii")
        self.assertTrue(ABI_TEXT.startswith("// arp_abi.wgsl"),
                        "the ABI include is expected to name itself first")

    def test_params_field_order_is_the_lane_tables(self):
        fields = struct_fields("ArpParams")
        want = [params.wgsl_field(name) for name, _lane in
                list(params.ARPPARAMS_FLAG_LANES)
                + list(params.ARPPARAMS_VECTOR_LANES)
                + list(params.ARPPARAMS_FLOAT_LANES)]
        names = [entry[0] for entry in fields]
        self.assertEqual(len(names), len(want),
                         "ArpParams declares %d fields, the tables name %d" % (
                             len(names), len(want)))
        for index, (got, expected) in enumerate(zip(names, want)):
            self.assertEqual(got, expected,
                             "lane %d: the shader says %s, params.py says %s"
                             % (index, got, expected))
        self.assertEqual(sorted(set(names) ^ set(want)), [])

    def test_params_types_follow_the_lane_kind(self):
        vectors = set(params.wgsl_field(name)
                      for name, _lane in params.ARPPARAMS_VECTOR_LANES)
        flags = set(params.wgsl_field(name)
                    for name, _lane in params.ARPPARAMS_FLAG_LANES)
        self.assertEqual(len(vectors) + len(flags) + len(params.ARPPARAMS_FLOAT_LANES),
                         len(struct_fields("ArpParams")))
        for (name, type_name, _lane, _last), table in zip(
                struct_fields("ArpParams"),
                [entry[0] for entry in abi.ARPPARAMS_LAYOUT]):
            self.assertEqual(type_name == "vec4<f32>", name in vectors,
                             "%s is a vec4 in the shader and not in the table" % name)
            self.assertEqual(type_name == "u32", name in flags,
                             "%s is u32 in the shader and not a flag lane in the table"
                             % name)
            self.assertEqual(table, "I" if type_name == "u32" else "f",
                             "%s is %s in the shader but packed as %s" % (
                                 name, type_name, table))

    def test_declared_lane_numbers_are_honest(self):
        problems = []
        running = 0
        for name, type_name, declared, last in struct_fields("ArpParams"):
            width = WIDTHS[type_name]
            if declared is None:
                problems.append("%s carries no lane comment" % name)
            elif declared != running:
                problems.append("%s declared lane %d, running lane %d"
                                % (name, declared, running))
            elif width > 1 and last != declared + width - 1:
                problems.append("%s lane range does not span %d..%d"
                                % (name, declared, declared + width - 1))
            elif width > 1 and declared % 4:
                problems.append("%s is not 16 byte aligned" % name)
            running += width
        self.assertEqual(problems, [], "; ".join(problems))
        self.assertEqual(running, params.ARPPARAMS_LANES)

    def test_struct_lane_totals_are_the_packed_sizes(self):
        pairs = (("ArpCamera", abi.CAMERA_LANES, abi.CAMERA_BYTES),
                 ("ArpParams", params.ARPPARAMS_LANES, abi.PARAMS_BYTES),
                 ("ArpShadow", abi.SHADOW_LANES, abi.SHADOW_BYTES),
                 ("ArpHiZ", abi.HIZ_LANES, abi.HIZ_BYTES),
                 ("ArpDraw", abi.DRAW_LANES, abi.DRAW_BYTES))
        for name, lanes, size in pairs:
            fields = struct_fields(name)
            self.assertTrue(fields, "no fields parsed from " + name)
            self.assertEqual(lane_total(fields), lanes,
                             "%s declares %d lanes, abi.py packs %d"
                             % (name, lane_total(fields), lanes))
            self.assertEqual(size, lanes * 4, name + " byte size is not lanes * 4")
            self.assertEqual(size % 16, 0, name + " is not a multiple of 16 bytes")

    def test_multi_lane_fields_are_word_aligned(self):
        for name in ("ArpCamera", "ArpShadow", "ArpHiZ"):
            running = 0
            for field, type_name, declared, last in struct_fields(name):
                width = WIDTHS[type_name]
                self.assertEqual(declared, running,
                                 "%s.%s is declared at lane %s, running %d"
                                 % (name, field, declared, running))
                if width > 1:
                    self.assertEqual(declared % 4, 0,
                                     "%s.%s breaks the 16 byte rule" % (name, field))
                    self.assertEqual(last, declared + width - 1)
                running += width
            self.assertEqual(running, lane_total(struct_fields(name)))

    def test_draw_field_names_are_pinned_to_the_python_list(self):
        """Contract section 4: the struct order and the Python list, by name."""
        fields = struct_fields("ArpDraw")
        self.assertEqual([entry[0] for entry in fields],
                         [name for name, _code in abi.ARP_DRAW_FIELDS],
                         "ArpDraw's field order moved; arp_draw_word and the shading pass "
                         "read by position, so this is an ABI change")
        self.assertEqual(len(fields), abi.DRAW_LANES)
        self.assertEqual([entry[2] for entry in fields], [None] * len(fields),
                         "ArpDraw carries lane numbers, which this parse does not expect")

    def test_only_the_node_lane_is_signed(self):
        for name, type_name, _lane, _last in struct_fields("ArpDraw"):
            code = dict(abi.ARP_DRAW_FIELDS)[name]
            self.assertEqual(type_name, code,
                             "ArpDraw.%s is %s in the shader and %s in Python"
                             % (name, type_name, code))
        self.assertEqual([name for name, code in abi.ARP_DRAW_FIELDS if code == "i32"],
                         ["node"])

    def test_camera_field_order_is_what_pack_camera_writes(self):
        self.assertEqual([entry[0] for entry in struct_fields("ArpCamera")],
                         ["view", "proj", "view_proj", "inv_view_proj",
                          "prev_view_proj", "eye", "screen", "jitter", "depth_range"])
        self.assertEqual([entry[0] for entry in struct_fields("ArpShadow")],
                         ["light_view_proj", "texel", "fade", "bias", "spare"])
        self.assertEqual([entry[0] for entry in struct_fields("ArpHiZ")],
                         ["size", "texel"])

    def test_ground_and_miss_constants_agree_with_python(self):
        self.assertEqual(const_u32("ARP_GROUND_ID"), params.GROUND_PLANE_ID)
        self.assertEqual(ids.ARP_GROUND_ID, params.GROUND_PLANE_ID)
        self.assertEqual(const_u32("ARP_MISS"), ids.ARP_MISS)
        self.assertEqual(const_u32("ARP_MISS"), 0)

    def test_mode_constants_are_the_parameter_code_maps(self):
        shadow = const_map("ARP_SHADOW_")
        tone = const_map("ARP_TONE_")
        self.assertEqual(shadow, dict((key.upper(), value)
                                     for key, value in params.SHADOW_MODE_CODE.items()),
                         "ARP_SHADOW_* and SHADOW_MODE_CODE disagree")
        self.assertEqual(tone, dict((key.upper(), value)
                                    for key, value in params.TONE_OPERATOR_CODE.items()),
                         "ARP_TONE_* and TONE_OPERATOR_CODE disagree")

    def test_flag_bit_constants_are_the_python_values(self):
        table = const_map("ARP_FLAG_")
        self.assertEqual(table, {"VOXEL": abi.ARP_FLAG_VOXEL,
                                 "TWO_SIDED": abi.ARP_FLAG_TWO_SIDED,
                                 "HAS_TANGENT": abi.ARP_FLAG_HAS_TANGENT,
                                 "HAS_COLOR": abi.ARP_FLAG_HAS_COLOR,
                                 "AXIS_NORMAL": abi.ARP_FLAG_AXIS_NORMAL})
        values = sorted(table.values())
        self.assertEqual(values, [1, 2, 4, 8, 16], "ARP_FLAG_* are no longer distinct bits")

    def test_loop_bound_constants_cover_the_choice_lists(self):
        samples = const_u32("ARP_MAX_SAMPLES")
        steps = const_u32("ARP_MAX_STEPS")
        self.assertEqual(samples, abi.ARP_MAX_SAMPLES)
        self.assertEqual(steps, abi.ARP_MAX_STEPS)
        for name in ("gtao.samples", "shadow.samples"):
            self.assertLessEqual(max(params.spec(name).choices), samples,
                                 "%s offers a count the unmasked loop cannot run" % name)
        for name in ("contact.steps", "dfao.steps"):
            self.assertLessEqual(max(params.spec(name).choices), steps,
                                 "%s offers a count the unmasked loop cannot run" % name)
        self.assertLessEqual(samples, 64, "a loop bound this large is a shader budget change")

    def test_sampling_literals_live_in_the_shader_text(self):
        body = function_body("arp_r1")
        match = re.search(r"f32\(index\) \* ([0-9.]+) \+ offset", body)
        self.assertIsNotNone(match, "arp_r1 no longer multiplies by a literal step")
        self.assertAlmostEqual(float(match.group(1)), ids.R1_STEP, places=9)
        self.assertIn("v - floor(v)", body.replace("\n", " ").replace("  ", " "))
        for name, multipliers in (("arp_hash2", (ids.HASH_X_MUL, ids.HASH_Y_MUL,
                                                 ids.HASH_MIX_A, ids.HASH_MIX_B)),
                                  ("arp_hash3", (ids.HASH_X_MUL, ids.HASH_Y_MUL,
                                                 ids.HASH_Z_MUL, ids.HASH_MIX_A,
                                                 ids.HASH_MIX_B))):
            body = function_body(name)
            spelled = [int(token, 16) for token in
                       re.findall(r"0x([0-9A-Fa-f]{8})u", body)]
            self.assertEqual(spelled, list(multipliers),
                             "%s does not mix the constants the host mirrors" % name)
            self.assertIn("* 5.96046448e-8;", body,
                          "%s no longer scales by 2^-24, the exactness the mirror needs"
                          % name)
            self.assertNotIn("sin(", body,
                             "%s went back to a transcendental, which cannot be mirrored"
                             % name)

    def test_uniform_bytes_names_every_block(self):
        self.assertEqual(abi.block_sizes(),
                         {"ArpCamera": abi.CAMERA_BYTES,
                          "ArpParams": abi.PARAMS_BYTES,
                          "ArpShadow": abi.SHADOW_BYTES,
                          "ArpHiZ": abi.HIZ_BYTES,
                          "ArpDraw": abi.DRAW_BYTES})
        for alias, want in (("camera", 384), ("params", 256), ("shadow", 128),
                            ("hiz", 32), ("draw", 64), ("scratch", 16),
                            ("ArpCamera", 384), ("arp_camera", 384), ("ArpHiZ", 32),
                            ("PARAMS", 256), ("Arp_Draw", 64)):
            self.assertEqual(abi.uniform_bytes(alias), want, alias)
        for bad in ("", "nonsense", None, 4):
            self.assertRaises(ValueError, abi.uniform_bytes, bad)

    def test_group_zero_bindings_are_the_documented_sizes(self):
        """Contract section 14's binding table, as bytes."""
        self.assertEqual([abi.uniform_bytes("camera"), abi.uniform_bytes("params"),
                          abi.uniform_bytes("shadow"), abi.uniform_bytes("hiz"),
                          abi.uniform_bytes("draw"), abi.uniform_bytes("scratch")],
                         [384, 256, 128, 32, 64, 16])


# ---------------------------------------------------------------------------
# ArpParams
# ---------------------------------------------------------------------------


class ParamsPackTest(unittest.TestCase):

    def test_layout_is_derived_and_dense(self):
        layout = abi.ARPPARAMS_LAYOUT
        self.assertEqual(len(layout), params.ARPPARAMS_LANES)
        names = [name for _code, (name, _part) in layout]
        for name, lane in params.ARPPARAMS_FLAG_LANES:
            self.assertEqual(names[lane], name)
        for name, lane in params.ARPPARAMS_VECTOR_LANES:
            self.assertEqual(names[lane:lane + 4], [name] * 4)
            self.assertEqual([part for _code, (_n, part) in layout[lane:lane + 4]],
                             [0, 1, 2, 3])
        for name, lane in params.ARPPARAMS_FLOAT_LANES:
            self.assertEqual(names[lane], name)
        reserved = set(name for name, _lane in params.ARPPARAMS_FLAG_LANES
                       if name.startswith("reserved_"))
        self.assertEqual(set(names), set(params.ARP_PARAM_NAMES) | reserved,
                         "the layout names are not the parameter names plus the padding")
        self.assertEqual(len(names), len(set(names)) + sum(
            3 for _n, _l in params.ARPPARAMS_VECTOR_LANES),
                         "a vector name should repeat exactly four times")

    def test_format_is_derived_not_written(self):
        codes = [code for code, _field in abi.ARPPARAMS_LAYOUT]
        self.assertEqual(abi.ARPPARAMS_FORMAT, "<" + "".join(codes))
        self.assertEqual(codes.count("I"), len(params.ARPPARAMS_FLAG_LANES))
        self.assertEqual(codes.count("f"), len(params.ARPPARAMS_FLOAT_LANES)
                         + 4 * len(params.ARPPARAMS_VECTOR_LANES))
        self.assertEqual(struct.calcsize(abi.ARPPARAMS_FORMAT), abi.PARAMS_BYTES)
        self.assertEqual(len(abi.DRAW_FORMAT.replace("<", "")), abi.DRAW_LANES)
        self.assertEqual(abi.ARP_DRAW_FIELDS[4][0], "node")
        # The rule: no 64 character format string was typed by hand anywhere in the file.
        tree = ast.parse(abi_source(), filename="abi.py")
        long_formats = [node.value for node in ast.walk(tree)
                        if isinstance(node, ast.Constant) and isinstance(node.value, str)
                        and len(node.value) >= 8
                        and set(node.value) <= set("<>=!iidfIxX?")]
        self.assertEqual(long_formats, [],
                         "abi.py carries a hand written struct format: %r" % long_formats)

    def test_default_state_size_and_alignment(self):
        block = abi.pack_params(params.defaults())
        self.assertIsInstance(block, bytes)
        self.assertEqual(len(block), 256)
        self.assertEqual(len(block) % 16, 0)

    def test_default_state_lane_values(self):
        state = params.defaults()
        block = abi.pack_params(state)
        u32 = words(block)
        f32v = floats(block)
        self.assertEqual(u32[0], 0, "enable is off by default and must read 0")
        for name, lane in params.ARPPARAMS_FLAG_LANES:
            if name.startswith("reserved_"):
                self.assertEqual(u32[lane], 0, name + " must stay zero")
                continue
            value = state[name]
            kind = params.spec(name).kind
            if kind == params.BOOL:
                self.assertEqual(u32[lane], 1 if value else 0, name)
            elif kind == params.COUNT:
                self.assertEqual(u32[lane], int(value), name)
            else:
                table = (params.SHADOW_MODE_CODE if value in params.SHADOW_MODE_CODE
                         else params.TONE_OPERATOR_CODE)
                self.assertEqual(u32[lane], table[value], name)
        for name, lane in params.ARPPARAMS_FLOAT_LANES:
            self.assertAlmostEqual(f32v[lane], state[name], places=5, msg=name)
        for name, lane in params.ARPPARAMS_VECTOR_LANES:
            vector = state[name]
            want = (ids._direction(vector) if params.spec(name).kind == params.DIRECTION
                    else vector)
            for part in range(3):
                self.assertAlmostEqual(f32v[lane + part], f32(want[part]), places=6,
                                       msg="%s component %d" % (name, part))
            self.assertEqual(f32v[lane + 3], 0.0, name + " w lane is unused and zero")

    def test_written_values_survive_for_every_parameter(self):
        probes = {
            params.BOOL: (True, False),
            params.FLOAT: None,
            params.COUNT: None,
            params.MODE: None,
            params.COLOR: ((0.125, 0.5, 0.875), (0.0, 0.0, 0.0)),
            params.DIRECTION: ((0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
        }
        lane_of = params.lane_map()
        for name in params.ARP_PARAM_NAMES:
            item = params.spec(name)
            for value in probes[item.kind] or self._probe_values(item):
                state = params.defaults()
                state[name] = value
                block = abi.pack_params(state)
                lane = lane_of[name]
                if item.kind == params.BOOL:
                    u32 = words(block)
                    self.assertEqual(u32[lane], 1 if value else 0, name)
                elif item.kind == params.COUNT:
                    u32 = words(block)
                    self.assertEqual(u32[lane], value, name)
                elif item.kind == params.MODE:
                    u32 = words(block)
                    table = (params.SHADOW_MODE_CODE
                             if value in params.SHADOW_MODE_CODE
                             else params.TONE_OPERATOR_CODE)
                    self.assertEqual(u32[lane], table[value], "%s=%s" % (name, value))
                elif item.kind == params.FLOAT:
                    got = floats(block)[lane]
                    self.assertLessEqual(abs(got - value),
                                         max(1e-6, abs(value) * 1e-6),
                                         "%s=%r packed as %r" % (name, value, got))
                else:
                    parts = floats(block)[lane:lane + 4]
                    want = value if item.kind == params.COLOR else ids._direction(value)
                    for index, (got, expected) in enumerate(zip(parts, want)):
                        self.assertLessEqual(abs(got - f32(expected)), 1e-6,
                                             "%s=%r component %d packed as %r"
                                             % (name, value, index, parts))
                    self.assertEqual(parts[3], 0.0, "%s w lane is unused" % name)

    def _probe_values(self, item):
        # type: (object) -> tuple
        if item.kind == params.FLOAT:
            return (item.minimum, item.maximum, item.default,
                    (item.minimum + item.maximum) * 0.5)
        return tuple(item.choices)

    def test_direction_is_normalised_and_colour_is_raw(self):
        state = params.defaults()
        state["light.dir"] = (0.0, 0.0, 3.0)
        state["ground.color"] = (0.25, 0.5, 0.75)
        block = floats(abi.pack_params(state))
        lane = dict(params.ARPPARAMS_VECTOR_LANES)["light.dir"]
        self.assertAlmostEqual(block[lane], 0.0, places=7)
        self.assertAlmostEqual(block[lane + 1], 0.0, places=7)
        self.assertAlmostEqual(block[lane + 2], 1.0, places=7)
        self.assertEqual(block[lane + 3], 0.0)
        lane = dict(params.ARPPARAMS_VECTOR_LANES)["ground.color"]
        self.assertEqual(tuple(block[lane:lane + 3]), (0.25, 0.5, 0.75),
                         "a display referred colour is stored as typed, not linearised")

    def test_pack_params_refuses_and_does_not_mutate(self):
        state = {"enable": True, "gone.key": 1}
        _refusal(self, lambda: abi.pack_params(state), "gone.key", "unknown key")
        _refusal(self, lambda: abi.pack_params(None), "dict", "None state")
        _refusal(self, lambda: abi.pack_params("enable"), "dict", "string state")
        held = {"ground.size": 12.0}
        abi.pack_params(held)
        self.assertEqual(held, {"ground.size": 12.0},
                         "pack_params wrote through to the caller's session state")

    def test_a_missing_lane_entry_would_be_refused(self):
        # The derivation is the guard: a table that skips a lane, double claims one, or
        # names a parameter that does not exist has to fail while building the layout.
        clone = list(params.ARPPARAMS_FLOAT_LANES)
        clone[0] = ("tone_contrast", clone[0][1])
        held = params.ARPPARAMS_FLOAT_LANES
        params.ARPPARAMS_FLOAT_LANES = tuple(clone)
        try:
            with self.assertRaises(ValueError) as caught:
                abi._build_params_layout()
            self.assertIn("do not exist", str(caught.exception))
        finally:
            params.ARPPARAMS_FLOAT_LANES = held
        overlap = list(params.ARPPARAMS_FLAG_LANES)
        overlap[0] = ("enable", overlap[1][1])
        held_flags = params.ARPPARAMS_FLAG_LANES
        params.ARPPARAMS_FLAG_LANES = tuple(overlap)
        try:
            with self.assertRaises(ValueError) as caught:
                abi._build_params_layout()
            self.assertIn("claimed by both", str(caught.exception))
        finally:
            params.ARPPARAMS_FLAG_LANES = held_flags
        self.assertEqual(abi._build_params_layout(), abi.ARPPARAMS_LAYOUT,
                         "the layout did not come back after the tables were restored")


# ---------------------------------------------------------------------------
# ArpCamera
# ---------------------------------------------------------------------------


class CameraPackTest(unittest.TestCase):

    def _pack(self, **kwargs):
        # type: (object) -> bytes
        args = {"view": VIEW, "proj": PROJ, "eye": (1.0, 2.0, 3.0),
                "scene_radius": 12.5, "width": 640, "height": 480,
                "jitter": (0.25, -0.5), "frame_index": 7, "near": 0.1,
                "far": 200.0, "texel_world": 0.004}
        args.update(kwargs)
        return abi.pack_camera(**args)

    def test_size_and_block_type(self):
        block = self._pack()
        self.assertIsInstance(block, abi.ArpCameraBlock)
        self.assertIsInstance(block, bytes)
        self.assertEqual(len(block), 384)
        self.assertEqual(block.lane_count, 96)
        self.assertEqual(block.nbytes, 384)
        self.assertEqual(len(block) % 16, 0)

    def test_matrices_are_written_column_major(self):
        block = self._pack()
        lanes = floats(block)
        self.assertEqual(max_gap(lanes[0:16], col_major(VIEW)), 0.0,
                         "view is not the column major form of the argument")
        self.assertLess(max_gap(lanes[16:32], col_major(PROJ)), 1e-6)
        named = abi.mat4_column_major(VIEW)
        self.assertEqual(max_gap(lanes[0:16], named), 0.0,
                         "pack_camera and mat4_column_major disagree")

    def test_view_proj_is_base_plus_the_texel_shear(self):
        block = self._pack()
        lanes = floats(block)
        base = mul(PROJ, VIEW)
        offset_x = 2.0 * 0.25 / 640.0
        offset_y = -2.0 * -0.5 / 480.0
        sheared = list(base)
        for column in range(4):
            sheared[column] += offset_x * base[12 + column]
            sheared[4 + column] += offset_y * base[12 + column]
        self.assertLess(max_gap(lanes[32:48], col_major(tuple(sheared))), 1e-6,
                        "view_proj is not the jittered clip shear the shader projects with")
        unjittered = max_gap(lanes[32:48], col_major(base))
        self.assertGreater(unjittered, 1e-5,
                           "the jitter did not reach view_proj at all")

    def test_inverse_inverts_the_jittered_matrix(self):
        block = self._pack()
        lanes = floats(block)
        view_proj = [0.0] * 16
        inv = [0.0] * 16
        for column in range(4):
            for row in range(4):
                view_proj[row * 4 + column] = lanes[32 + column * 4 + row]
                inv[row * 4 + column] = lanes[48 + column * 4 + row]
        product = mul(tuple(view_proj), tuple(inv))
        identity = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        self.assertLess(max_gap(product, identity), 1e-3,
                        "inv_view_proj * view_proj is not I: arp_world_from_depth "
                        "would unproject to the wrong place")

    def test_prev_view_proj_defaults_to_the_unjittered_frame(self):
        lanes = floats(self._pack())
        base = mul(PROJ, VIEW)
        self.assertLess(max_gap(lanes[64:80], col_major(base)), 1e-6,
                        "frame 0 must reproject onto itself through the unjittered matrix")
        held = mul(PROJ, VIEW)
        lanes = floats(self._pack(prev_view_proj=tuple(v * 0.5 for v in held)))
        self.assertLess(max_gap(lanes[64:80], col_major(tuple(v * 0.5 for v in held))), 1e-6)

    def test_scalar_lanes_match_the_struct(self):
        block = self._pack()
        lanes = floats(block)
        self.assertEqual(max_gap(lanes[80:84], (1.0, 2.0, 3.0, 12.5)), 0.0)
        self.assertAlmostEqual(lanes[84], 640.0)
        self.assertAlmostEqual(lanes[85], 480.0)
        self.assertAlmostEqual(lanes[86], 1.0 / 640.0, places=8)
        self.assertAlmostEqual(lanes[87], 1.0 / 480.0, places=8)
        self.assertAlmostEqual(lanes[88], 0.25)
        self.assertAlmostEqual(lanes[89], -0.5)
        self.assertEqual(lanes[90], 7.0, "the frame index lives in jitter.z")
        self.assertEqual(lanes[91], 0.0)
        self.assertAlmostEqual(lanes[92], 0.1, places=7)
        self.assertAlmostEqual(lanes[93], 200.0)
        self.assertAlmostEqual(lanes[94], 0.004, places=7)
        self.assertAlmostEqual(lanes[95], 640.0 / 480.0, places=6)
        self.assertEqual(block.eye, (1.0, 2.0, 3.0))
        self.assertEqual(block.scene_radius, 12.5)
        self.assertEqual((block.width, block.height), (640, 480))
        self.assertEqual(block.jitter, (0.25, -0.5))
        self.assertEqual(block.frame_index, 7)
        self.assertEqual((block.near, block.far), (0.1, 200.0))
        self.assertEqual(block.texel_world, 0.004)

    def test_jitter_from_the_taa_sequence_reaches_the_clip_rows(self):
        for frame in range(4):
            jx, jy = ids.jitter_sequence(frame, 0.5)
            block = self._pack(jitter=(jx, jy), frame_index=frame)
            lanes = floats(block)
            self.assertLessEqual(abs(lanes[88]), 0.5 + 1e-6)
            self.assertLessEqual(abs(lanes[89]), 0.5 + 1e-6)
            base = mul(PROJ, VIEW)
            expected = list(base)
            for column in range(4):
                expected[column] += (2.0 * jx / 640.0) * base[12 + column]
                expected[4 + column] += (-2.0 * jy / 480.0) * base[12 + column]
            self.assertLess(max_gap(lanes[32:48], col_major(tuple(expected))), 1e-6,
                            "frame %d jitter is not the shear pack_camera documents" % frame)

    def test_a_numpy_shaped_matrix_is_accepted(self):
        try:
            import numpy
        except ImportError:  # pragma: no cover - numpy is a test dependency
            self.skipTest("numpy is not installed")
        nested = [[VIEW[row * 4 + column] for column in range(4)] for row in range(4)]
        flat = self._pack()
        for value in (nested, numpy.array(nested), numpy.array(nested, numpy.float32)):
            self.assertEqual(max_gap(floats(self._pack(view=value)), floats(flat)), 0.0,
                             "a %s view matrix packed differently" % type(value).__name__)

    def test_refusals(self):
        for kwargs, needle in (({"near": 0.0}, "near"),
                               ({"near": -1.0}, "near"),
                               ({"far": 0.05}, "far"),
                               ({"width": 0}, "width"),
                               ({"width": 1.5}, "width"),
                               ({"height": -4}, "height"),
                               ({"jitter": (0.5, float("nan"))}, "jitter"),
                               ({"jitter": (0.5,)}, "jitter"),
                               ({"jitter": (True, 0.5)}, "jitter"),
                               ({"eye": (1.0, 2.0)}, "eye"),
                               ({"scene_radius": 0.0}, "radius"),
                               ({"frame_index": -1}, "frame"),
                               ({"texel_world": float("inf")}, "texel"),
                               ({"view": (1.0, 2.0, 3.0)}, "matrix"),
                               ({"proj": "mat4x4"}, "matrix")):
            _refusal(self, lambda k=kwargs: self._pack(**k), needle,
                     "camera refusal for %s" % needle)

    def test_a_singular_projection_is_refused_not_inverted_to_infinities(self):
        flat = tuple([1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 0.0, 0.0, 0, 0, 0, 1.0])
        _refusal(self, lambda: abi.pack_camera(VIEW, flat, (0, 0, 0), 1.0, 8, 8,
                                              (0.0, 0.0), 0, 0.1, 10.0, 1.0),
                 "invertible", "singular projection")

    def test_blocks_are_immutable_bytes(self):
        """A block is the payload a queue write takes, not a container that can drift."""
        block = self._pack()
        self.assertFalse(hasattr(block, "__setitem__"),
                         "a block that could be edited in place could drift from its fields")
        view = memoryview(block)
        self.assertTrue(view.readonly)
        self.assertRaises(TypeError, view.__setitem__, 0, 65)
        self.assertRaises(AttributeError, setattr, block, "lane_count", 3)
        self.assertEqual(bytes(block), block)
        self.assertEqual(len(memoryview(block)), 384)
        self.assertRaises(ValueError, abi.ArpCameraBlock, b"\x00" * 383)
        self.assertRaises(ValueError, abi.ArpShadowBlock, b"\x00" * 128 + b"\x00" * 16)
        self.assertEqual(abi._BlockBase(b"\x00" * 48).lane_count, 12)
        shadow = abi.ArpShadowBlock(abi.pack_shadow(VIEW, 8, (0.0, 1.0),
                                                   (0.0, 0.0, 0.0, 0.0)))
        self.assertEqual(len(shadow), 128)
        self.assertIsInstance(shadow, abi.ArpShadowBlock)
        self.assertIsInstance(shadow, bytes)


# ---------------------------------------------------------------------------
# ArpShadow, ArpHiZ, the draw table
# ---------------------------------------------------------------------------


class ShadowHiZDrawTest(unittest.TestCase):

    def test_shadow_block_layout(self):
        block = abi.pack_shadow(PROJ, 1024, (0.5, 40.0), (0.001, 1.5, 2.0, 0.0009))
        self.assertIsInstance(block, abi.ArpShadowBlock)
        self.assertEqual(len(block), 128)
        lanes = floats(block)
        self.assertLess(max_gap(lanes[0:16], col_major(PROJ)), 1e-6)
        self.assertEqual(max_gap(lanes[16:20], want32(
            (1.0 / 1024.0, 1.0 / 1024.0, 1024.0, 1024.0))), 0.0,
                         "texel is not 1/res, 1/res, res, res")
        self.assertEqual(max_gap(lanes[20:24], (0.5, 40.0, 0.0, 0.0)), 0.0)
        self.assertEqual(max_gap(lanes[24:28], want32((0.001, 1.5, 2.0, 0.0009))), 0.0)
        self.assertEqual(max_gap(lanes[28:32], (0.0, 0.0, 0.0, 0.0)), 0.0,
                         "ArpShadow.spare must stay zero until a cascade table needs it")
        self.assertEqual(block.resolution, (1024, 1024))
        self.assertEqual(block.fade, (0.5, 40.0))

    def test_shadow_accepts_the_forms_a_caller_has(self):
        scalar = floats(abi.pack_shadow(VIEW, 512, (0.0, 1.0), 0.002))
        pair = floats(abi.pack_shadow(VIEW, (512, 256), (0.0, 1.0), [0.002]))
        self.assertEqual(max_gap(scalar[16:20], want32(
            (1.0 / 512.0, 1.0 / 512.0, 512.0, 512.0))), 0.0)
        self.assertEqual(max_gap(pair[16:20], want32(
            (1.0 / 512.0, 1.0 / 256.0, 512.0, 256.0))), 0.0,
            "a rectangular map must keep both edges readable in one vec4")
        self.assertEqual(pair[24], f32(0.002), "a lone bias number is the constant bias")
        self.assertEqual(max_gap(pair[25:28], (0.0, 0.0, 0.0)), 0.0)
        short = floats(abi.pack_shadow(VIEW, 8, (1.0, 2.0), (0.1, 0.2, 0.3)))
        self.assertEqual(max_gap(short[24:28], want32((0.1, 0.2, 0.3, 0.0))), 0.0)

    def test_shadow_refusals(self):
        for args, needle in (((VIEW, 0, (0.0, 1.0), (0.0,)), "resolution"),
                             ((VIEW, 4.5, (0.0, 1.0), (0.0,)), "resolution"),
                             ((VIEW, (4, 5, 6), (0.0, 1.0), (0.0,)), "resolution"),
                             ((VIEW, "1024", (0.0, 1.0), (0.0,)), "resolution"),
                             ((VIEW, 1024, (0.0,), (0.0,)), "fade"),
                             ((VIEW, 1024, (0.0, 1.0, 2.0), (0.0,)), "fade"),
                             ((VIEW, 1024, (0.0, 1.0), ()), "bias"),
                             ((VIEW, 1024, (0.0, 1.0), (0,) * 5), "bias"),
                             ((VIEW, 1024, (0.0, float("nan")), (0.0,)), "fade")):
            _refusal(self, lambda a=args: abi.pack_shadow(*a), needle, "shadow " + needle)

    def test_hiz_block_layout(self):
        block = abi.pack_hiz(1600, 900, 11)
        self.assertEqual(len(block), 32)
        self.assertEqual(len(block) % 16, 0)
        lanes = floats(block)
        self.assertEqual(max_gap(lanes[0:4], (1600.0, 900.0, 11.0, 0.0)), 0.0)
        self.assertEqual(max_gap(lanes[4:8], want32((1.0 / 1600.0, 1.0 / 900.0, 0.0, 0.0))),
                         0.0, "hiz.texel is not 1/width, 1/height")
        for bad in ((0, 8, 1), (8, 0, 1), (8, 8, 0), (8, 8, -1), (8.5, 8, 1),
                    (None, 8, 1)):
            _refusal(self, lambda b=bad: abi.pack_hiz(*b), "hiz", "hiz %r" % (bad,))
        self.assertEqual(ids.mip_chain_size(1600, 900), 11,
                         "pack_hiz was handed a mip count the size cannot hold")

    def test_draw_table_stride_and_field_order(self):
        record = {"vertex_base": 12, "index_base": 30, "index_count": 9, "flags": 5,
                  "node": 7, "representation": 2, "material": 4, "prim_base": 10,
                  "prim_count": 3, "first_index": 1, "params_row": 6,
                  "color_a_data": 8, "spare_0": 0, "spare_1": 0, "spare_2": 0,
                  "spare_3": 0}
        positional = tuple(record[name] for name, _code in abi.ARP_DRAW_FIELDS)
        block = abi.pack_draw_table([record, positional, _Row(*positional)])
        self.assertEqual(len(block), 3 * 64)
        self.assertEqual(len(block) % 16, 0)
        rows = [words(block)[index * 16:(index + 1) * 16] for index in range(3)]
        self.assertEqual(rows[0], rows[1])
        self.assertEqual(rows[1], rows[2])
        self.assertEqual(rows[0][:6], (12, 30, 9, 5, 7, 2))
        self.assertEqual(abi.uniform_bytes("draw") * 3, len(block))
        for index, (name, _code) in enumerate(abi.ARP_DRAW_FIELDS):
            self.assertEqual(rows[0][index], record[name],
                             "lane %d should hold %s" % (index, name))

    def test_draw_node_lane_is_signed(self):
        record = {"vertex_base": 0, "index_base": 0, "index_count": 3, "flags": 0,
                  "node": -1, "representation": 0, "material": 0, "prim_base": 0,
                  "prim_count": 1, "first_index": 0, "params_row": 0, "color_a_data": 0,
                  "spare_0": 0, "spare_1": 0, "spare_2": 0, "spare_3": 0}
        block = abi.pack_draw_table([record])
        self.assertEqual(signed(block)[4], -1)
        self.assertEqual(words(block)[4], 0xFFFFFFFF)
        record["node"] = -2147483648
        self.assertEqual(signed(abi.pack_draw_table([record]))[4], -2147483648)

    def test_draw_derives_prim_lanes_and_keeps_what_is_given(self):
        base = {"vertex_base": 0, "index_base": 33, "index_count": 12}
        derived = words(abi.pack_draw_table([base]))
        self.assertEqual(derived[7], 11, "prim_base should be index_base / 3")
        self.assertEqual(derived[8], 4, "prim_count should be index_count / 3")
        self.assertEqual(derived[4], 0xFFFFFFFF, "an absent node is -1")
        given = dict(base)
        given.update({"prim_base": 99, "prim_count": 98})
        kept = words(abi.pack_draw_table([given]))
        self.assertEqual((kept[7], kept[8]), (99, 98),
                         "a record that carries its own prim lanes was overwritten")

    def test_draw_refusals(self):
        _refusal(self, lambda: abi.pack_draw_table([{"vertex_base": 0}]), "index_base",
                 "a row with no index range")
        with self.assertRaises(ValueError) as caught:
            abi.pack_draw_table([dict({"vertex_base": 0, "index_base": 0,
                                       "index_count": 3}, node=2 ** 31)])
        self.assertIn("node", str(caught.exception))
        self.assertRaises(ValueError, abi.pack_draw_table,
                          [{"vertex_base": 0, "index_base": 0, "index_count": 3,
                            "flags": -1}])
        self.assertRaises(ValueError, abi.pack_draw_table, [(1, 2, 3)])
        self.assertRaises(ValueError, abi.pack_draw_table, [b"0123456789012345"])
        self.assertRaises(ValueError, abi.pack_draw_table, ["x" * 16])
        self.assertEqual(abi.pack_draw_table([]), b"")
        self.assertEqual(abi.pack_draw_table(None), b"")

    def test_draw_table_is_big_enough_to_bind(self):
        record = {"vertex_base": 0, "index_base": 0, "index_count": 3}
        for count in (1, 2, 37):
            block = abi.pack_draw_table([record] * count)
            self.assertEqual(len(block), count * abi.DRAW_BYTES)
            self.assertEqual(len(block) % 16, 0)
            self.assertEqual(abi._draw_words(record, 0)[0], 0)


class _Row(object):
    """A record that answers by attribute only, the shape ``sources.py`` may use."""

    def __init__(self, *values):
        # type: (object) -> None
        for (name, _code), value in zip(abi.ARP_DRAW_FIELDS, values):
            setattr(self, name, value)


# ---------------------------------------------------------------------------
# ids.py
# ---------------------------------------------------------------------------


class VisibilityIdTest(unittest.TestCase):

    CASES = ((0, 0, 0), (1, 0, -1), (7, 12996, 42), (ids.ARP_GROUND_ID, 0, -1),
             (2 ** 32 - 2, 2 ** 32 - 1, 2 ** 31 - 1), (3, 4, -2 ** 31),
             (1024, 3402823670, 1234567))

    def test_clear_value_is_a_miss(self):
        clear = ids.visibility_clear_value()
        self.assertEqual(clear, (0, 0, 0, 0))
        self.assertEqual(len(clear), ids.VIS_WORDS)
        self.assertFalse(ids.is_hit(clear))
        self.assertFalse(ids.is_ground(clear))
        self.assertEqual(ids.unpack_visibility(clear)[3], False)
        self.assertEqual(const_u32("ARP_MISS"), clear[3])

    def test_pack_and_unpack_are_inverses(self):
        for draw_id, prim_id, node in self.CASES:
            packed = ids.pack_visibility(draw_id, prim_id, node)
            self.assertEqual(len(packed), 4)
            self.assertEqual(packed[:3], (draw_id, prim_id, node & 0xFFFFFFFF))
            self.assertEqual(packed[3], ids.COVERAGE_HIT)
            back = ids.unpack_visibility(packed)
            self.assertEqual(back, (draw_id, prim_id, node, True),
                             "round trip lost %r" % (packed,))
            self.assertEqual(ids.unpack_visibility(list(packed)), back)
            self.assertEqual(ids.unpack_visibility(ids.visibility_bytes(packed)), back)

    def test_words_are_u32_sized(self):
        for draw_id, prim_id, node in self.CASES:
            for value in ids.pack_visibility(draw_id, prim_id, node):
                self.assertIsInstance(value, int)
                self.assertGreaterEqual(value, 0)
                self.assertLessEqual(value, 2 ** 32 - 1)
        self.assertEqual(len(ids.visibility_bytes((1, 2, 3, 4))), 16)
        self.assertEqual(ids.visibility_bytes((1, 2, 3, 4)), struct.pack("<4I", 1, 2, 3, 4))

    def test_ground_and_hit_follow_the_shader_predicates(self):
        ground = ids.pack_visibility(ids.ARP_GROUND_ID, 0, -1)
        hit = ids.pack_visibility(4, 11, 2)
        sky = ids.visibility_clear_value()
        self.assertTrue(ids.is_ground(ground))
        self.assertTrue(ids.is_hit(ground))
        self.assertFalse(ids.is_ground(hit))
        self.assertTrue(ids.is_hit(hit))
        self.assertFalse(ids.is_hit(sky))
        # A cleared texel names draw 0, so only w can be trusted. arp_is_ground says the
        # same thing: w > 0 and x == ARP_GROUND_ID.
        self.assertFalse(ids.is_ground((ids.ARP_GROUND_ID, 0, 0, 0)))
        body = function_body("arp_is_ground").replace("\n", " ")
        self.assertIn("vis.w > 0u", body)
        self.assertIn("vis.x == ARP_GROUND_ID", body)

    def test_pack_visibility_refusals(self):
        for args in ((-1, 0, 0), (0, -1, 0), (0, 0, 2 ** 31), (0, 0, -2 ** 31 - 1),
                     (2 ** 32, 0, 0), (1.5, 0, 0), ("3", 0, 0), (None, 0, 0)):
            _refusal(self, lambda a=args: ids.pack_visibility(*a), "id",
                     "visibility %r" % (args,))
        for bad in ((1, 2, 3), (1, 2, 3, 4, 5), (1, 2, 3, -4), (1, 2, 3, 4.5),
                    "abcd", None):
            self.assertRaises(ValueError, ids.unpack_visibility, bad)

    def test_ids_constants_are_the_params_constants(self):
        self.assertEqual(ids.ARP_GROUND_ID, params.GROUND_PLANE_ID)
        self.assertEqual(ids.U32_MAX, 2 ** 32 - 1)
        self.assertEqual(ids.I32_MIN, -2 ** 31)
        self.assertEqual(ids.I32_MAX, 2 ** 31 - 1)
        self.assertEqual(ids.VIS_BYTES, 16)
        self.assertEqual(ids.VIS_BYTES % 16, 0)


class SamplingTest(unittest.TestCase):

    def test_hash2_is_the_shader_expression_in_u32(self):
        body = function_body("arp_hash2")
        for x, y in ((0.0, 0.0), (1.0, 2.0), (37.0, 19.0), (639.0, 479.0),
                     (1.0, 1000.0), (17.0, 42.0), (40000.0, 1.0)):
            want = mix_from_text(body, (x, y))
            self.assertEqual(ids.hash2(x, y), want,
                             "ids.hash2(%g, %g) is not the shader expression" % (x, y))
            self.assertEqual(ids.hash2(int(x), int(y)), want,
                             "integer texel coordinates changed the answer")
            self.assertGreaterEqual(want, 0.0)
            self.assertLess(want, 1.0)
        # The reason the mix replaced sin: a screen of texels has to spread out, and it
        # has to still spread out at coordinates the old form collapsed.
        grid = [ids.hash2(float(index % 1280), float(index // 1280))
                for index in range(2400)]
        self.assertEqual(len(set(grid)), 2400, "the hash repeated itself over one screen")
        far = [ids.hash2(float(index) * 40000.0, float(index)) for index in range(500)]
        self.assertEqual(len(set(far)), 500, "the hash collapsed at large texel indices")

    def test_hash3_adds_the_third_axis(self):
        body = function_body("arp_hash3")
        for x, y, z in ((3.0, 7.0, 1.0), (0.0, 0.0, 0.0), (12.0, 9.0, 5.0),
                        (640.0, 480.0, 17.0)):
            self.assertEqual(ids.hash3(x, y, z), mix_from_text(body, (x, y, z)),
                             "ids.hash3(%g, %g, %g) is not the shader expression"
                             % (x, y, z))
        # The third axis has to change the answer, or a per layer offset is decoration.
        # z = 0 is deliberately not the control: its bit pattern is zero, so it adds
        # nothing and agrees with hash2 exactly.
        self.assertNotEqual(ids.hash3(4.0, 9.0, 1.0), ids.hash3(4.0, 9.0, 2.0))
        self.assertNotEqual(ids.hash3(4.0, 9.0, 1.0), ids.hash2(4.0, 9.0))
        self.assertEqual(ids.hash3(4.0, 9.0, 0.0), ids.hash2(4.0, 9.0))

    def test_r1_matches_the_shader_step(self):
        step = float(re.search(r"f32\(index\) \* ([0-9.]+)",
                               function_body("arp_r1")).group(1))
        for index in (0, 1, 2, 7, 48, 1000):
            for offset in (0.0, 0.13, 0.987654):
                value = f32(f32(index) * step + f32(offset))
                self.assertEqual(ids.r1(index, offset), frac(value),
                                 "ids.r1(%d, %r) drifted from arp_r1" % (index, offset))
        self.assertEqual(ids.R1_STEP, step)
        spread = [ids.r1(index) for index in range(32)]
        for value in spread:
            self.assertGreaterEqual(value, 0.0)
            self.assertLess(value, 1.0)
        self.assertGreater(len(set(round(value, 6) for value in spread)), 28,
                           "the golden ratio sequence repeated itself")

    def test_unit_angle_matches_the_shader(self):
        body = function_body("arp_unit_angle").replace(" ", "")
        self.assertIn("t*6.28318530718", body)
        self.assertEqual(ids.UNIT_CIRCLE, 6.28318530718)
        for t in (0.0, 0.25, 0.5, 0.999):
            x, y = ids.unit_angle(t)
            self.assertAlmostEqual(x * x + y * y, 1.0, places=5)
            self.assertEqual((x, y), (f32(math.cos(f32(t * ids.UNIT_CIRCLE))),
                                      f32(math.sin(f32(t * ids.UNIT_CIRCLE)))))

    def test_sample_rotation_is_the_shader_composition(self):
        for frame in (0, 3, 41):
            for pixel in ((0, 0), (17, 42), (639, 479), [5, 9]):
                want = ids.r1(frame, ids.hash2(float(pixel[0]), float(pixel[1])))
                self.assertEqual(ids.sample_rotation(frame, pixel), want)
        self.assertEqual(ids.sample_rotation(3, (17, 42)), ids.sample_rotation(3, (17, 42)),
                         "a deterministic sampler is not deterministic")
        across = {ids.sample_rotation(0, (x, y)) for x in range(12) for y in range(12)}
        self.assertGreater(len(across), 100,
                           "sample_rotation barely decorrelates between texels")
        self.assertRaises(ValueError, ids.sample_rotation, 0, (1, 2, 3, 4))
        self.assertRaises(ValueError, ids.sample_rotation, 0, 7)

    def test_jitter_sequence_is_centred_deterministic_and_bounded(self):
        seen = [ids.jitter_sequence(index) for index in range(8)]
        for index, (dx, dy) in enumerate(seen):
            self.assertLessEqual(abs(dx), 1.0 + 1e-6)
            self.assertLessEqual(abs(dy), 1.0 + 1e-6)
            self.assertEqual(ids.jitter_sequence(index), (dx, dy), "frame %d moved" % index)
        scaled = [ids.jitter_sequence(index, 0.5) for index in range(8)]
        for (dx, dy), (sx, sy) in zip(seen, scaled):
            self.assertAlmostEqual(sx, dx * 0.5, places=7)
            self.assertAlmostEqual(sy, dy * 0.5, places=7)
        self.assertEqual(ids.jitter_sequence(0)[0], 0.0,
                         "the first Halton term of base 2 is a half, so a centred x is zero")
        self.assertNotEqual(seen[0], seen[1], "two frames jittered identically")
        self.assertGreater(len(set(seen)), 6)
        self.assertEqual(ids.HALTON_BASES, (2, 3))
        self.assertLessEqual(max(abs(value) for pair in scaled for value in pair), 0.5 + 1e-6)
        _refusal(self, lambda: ids.jitter_sequence(-1), "frame", "negative frame index")
        _refusal(self, lambda: ids.jitter_sequence(0, float("nan")), "amplitude",
                 "non finite amplitude")

    def test_halton_places_the_first_terms(self):
        self.assertEqual([ids.halton(index, 2) for index in range(1, 9)],
                         [0.5, 0.25, 0.75, 0.125, 0.625, 0.375, 0.875, 0.0625])
        self.assertEqual([round(ids.halton(index, 3), 6) for index in range(1, 7)],
                         [0.333333, 0.666667, 0.111111, 0.444444, 0.777778, 0.222222])
        for base in ids.HALTON_BASES:
            for index in range(1, 64):
                value = ids.halton(index, base)
                self.assertGreaterEqual(value, 0.0)
                self.assertLess(value, 1.0)

    def test_mip_chain_size(self):
        for width, height, want in ((1, 1, 1), (2, 2, 2), (3, 3, 2), (4, 4, 3),
                                    (5, 5, 3), (8, 8, 4), (1000, 1000, 10),
                                    (1024, 1024, 11), (2048, 2048, 12),
                                    (1600, 900, 11), (1920, 1080, 11), (1, 2048, 12)):
            self.assertEqual(ids.mip_chain_size(width, height), want,
                             "%dx%d" % (width, height))
        for width, height in ((1, 1), (7, 3), (1024, 512), (1237, 999)):
            got = ids.mip_chain_size(width, height)
            self.assertGreaterEqual(got, 1)
            self.assertLessEqual(got, 32)
            self.assertTrue((1 << (got - 1)) <= max(width, height) < (1 << got)
                            or (max(width, height) == 1 and got == 1),
                            "%dx%d claims %d mips" % (width, height, got))
        _refusal(self, lambda: ids.mip_chain_size(0, 8), "width", "zero width")
        _refusal(self, lambda: ids.mip_chain_size(8, -1), "height", "negative height")

    def test_section_5_1_formula_diverges_only_at_powers_of_two(self):
        """Recorded, not assumed: contract 5.1 states ceil(log2(max(w,h)))."""
        for longest in (2, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 2048):
            self.assertEqual(ids.mip_chain_size(longest, 1),
                             int(math.ceil(math.log(longest, 2))) + 1,
                             "%d is a power of two" % longest)
        for longest in (3, 5, 17, 100, 1000, 1023):
            self.assertEqual(ids.mip_chain_size(longest, 1),
                             int(math.ceil(math.log(longest, 2))),
                             "%d is not a power of two and the formulas must agree" % longest)

    def test_hash_inputs_are_refused_not_invented(self):
        for bad in (("x", 1), (float("nan"), 1), (float("inf"), 1), (None, 1),
                    (True, 1), ((1,), 1)):
            self.assertRaises(ValueError, ids.hash2, *bad)
        self.assertRaises(ValueError, ids.r1, -1)
        self.assertRaises(ValueError, ids.r1, 1, float("nan"))
        self.assertRaises(ValueError, ids.frac, "half")


class LightSpaceTest(unittest.TestCase):

    def test_ortho_places_the_scene_centre_at_mid_depth(self):
        direction = (0.466, 0.744, 0.478)
        matrix = ids.ortho_light_view_proj(direction, (0.0, 0.0, 0.0), 5.0, 0.5, 40.0)
        self.assertEqual(len(matrix), 16)
        near, far = 0.5, 40.0
        eye = tuple(part * (near + far) * 0.5 for part in ids._direction(direction))
        def project(point):
            clip = abi.mat4_transform_point(matrix, point)
            inv = 1.0 / clip[3] if abs(clip[3]) > 1e-9 else 1.0
            return tuple(value * inv for value in clip[:3])
        # The scene centre is the look at target, so it must land in the middle of the
        # depth window and at the middle of the square frustum.
        centre = project((0.0, 0.0, 0.0))
        self.assertAlmostEqual(centre[0], 0.0, places=5)
        self.assertAlmostEqual(centre[1], 0.0, places=5)
        self.assertAlmostEqual(centre[2], 0.5, places=5,
                               msg="the look-at target must land mid depth window")
        toward = ids._direction(direction)
        side = cross(toward, (0.0, 1.0, 0.0))
        up = cross(toward, side)
        for offset in ((5.0, 0.0, 0.0), (-5.0, 0.0, 0.0)):
            point = tuple(offset[0] * side[axis] for axis in range(3))
            clip = project(point)
            self.assertAlmostEqual(clip[2], 0.5, places=5,
                                   msg="a lateral move must not change light depth")
            self.assertAlmostEqual(abs(clip[0]), 1.0, places=5,
                                   msg="extent 5 must put this point on the frustum edge")
            self.assertAlmostEqual(clip[1], 0.0, places=5)
        for offset in ((0.0, 5.0, 0.0),):
            point = tuple(offset[1] * up[axis] for axis in range(3))
            clip = project(point)
            self.assertAlmostEqual(abs(clip[1]), 1.0, places=5,
                                   msg="the light up axis must scale with the extent")
            self.assertAlmostEqual(abs(clip[0]), 0.0, places=5)
        # The window ends are the near and far planes the caller named, measured from the
        # eye, which sits (near + far) / 2 in front of the target.
        for reach, want in ((0.5, 0.0), (40.0, 1.0)):
            offset = (0.5 + 40.0) * 0.5 - reach
            point = tuple(toward[axis] * offset for axis in range(3))
            self.assertAlmostEqual(project(point)[2], want, places=5,
                                   msg="depth %g is not at the window edge" % reach)
        behind = project(tuple(-toward[axis] * 45.0 for axis in range(3)))
        self.assertGreater(behind[2], 1.0, "a point behind the far plane should clip out")

    def test_ortho_feeds_pack_shadow(self):
        matrix = ids.ortho_light_view_proj((1.0, 0.0, 0.0), (0.0, 0.0, 0.0), 4.0, 1.0, 9.0)
        block = abi.pack_shadow(matrix, 2048, (1.0, 9.0), (0.0, 0.0, 0.0, 1.0 / 2048.0))
        self.assertEqual(len(block), 128)
        self.assertLess(max_gap(floats(block)[0:16],
                               abi.mat4_column_major(matrix)), 1e-6)

    def test_overhead_light_does_not_collapse_the_basis(self):
        for direction in ((0.0, 1.0, 0.0), (0.0, -1.0, 0.0), (1e-9, 1.0, 1e-9)):
            matrix = ids.ortho_light_view_proj(direction, (0.0, 0.0, 0.0), 2.0, 0.5, 5.0)
            self.assertEqual(len(matrix), 16)
            for value in matrix:
                self.assertTrue(value == value and abs(value) < 1e12,
                                "a straight down light produced %r" % (value,))
        _refusal(self, lambda: ids.ortho_light_view_proj((0, 0, 0), (0, 0, 0), 1.0,
                                                        0.5, 5.0),
                 "direction", "a zero light direction")
        for bad in (((1, 0, 0), (0, 0, 0), 0.0, 0.5, 5.0),
                    ((1, 0, 0), (0, 0, 0), -2.0, 0.5, 5.0),
                    ((1, 0, 0), (0, 0, 0), 2.0, 5.0, 0.5),
                    ((1, 0, 0), (0, 0, 0), 2.0, 0.5, 0.5)):
            _refusal(self, lambda b=bad: ids.ortho_light_view_proj(*b), "light",
                     "bad light window")

    def test_aabb_center_radius(self):
        center, radius = ids.aabb_center_radius(((-1.0, -2.0, -3.0), (1.0, 2.0, 3.0)))
        self.assertEqual(center, (0.0, 0.0, 0.0))
        self.assertAlmostEqual(radius, math.sqrt(14.0), places=9,
                               msg="the radius is the centre to corner span")
        flat = ids.aabb_center_radius([0.0, 0.0, 0.0, 2.0, 2.0, 2.0])
        self.assertEqual(flat, ((1.0, 1.0, 1.0), math.sqrt(3.0)))
        point = ids.aabb_center_radius(((1.0, 1.0, 1.0), (1.0, 1.0, 1.0)))
        self.assertEqual(point[1], 1.0, "an empty box must not divide by zero")
        _refusal(self, lambda: ids.aabb_center_radius(((1.0, 0.0, 0.0), (0.0, 0.0, 0.0))),
                 "aabb", "inverted box")
        _refusal(self, lambda: ids.aabb_center_radius((1.0, 2.0, 3.0)), "aabb",
                 "three numbers")
        _refusal(self, lambda: ids.aabb_center_radius(None), "aabb", "None")

    def test_matrix_helpers(self):
        identity = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        self.assertEqual(max_gap(abi.mat4_mul(VIEW, identity), VIEW), 0.0)
        self.assertEqual(abi.mat4_flat(list([[1, 2, 3, 4]] * 4))[4], 1)
        self.assertEqual(abi.mat4_column_major(identity), identity)
        self.assertEqual(abi.mat4_transform_point(VIEW, (1.0, 1.0, 1.0)),
                         (-1.0, 4.0, 6.0, 1.0))
        inverse = abi.mat4_inverse(VIEW)
        self.assertLess(max_gap(mul(VIEW, inverse), identity), 1e-9)
        self.assertLess(max_gap(mul(inverse, VIEW), identity), 1e-9)
        singular = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
                    0.0, 0.0, 0.0, 0.0)
        with self.assertRaises(ValueError) as caught:
            abi.mat4_inverse(singular)
        self.assertIn("invertible", str(caught.exception))
        _refusal(self, lambda: abi.mat4_flat((1, 2, 3)), "matrix", "a three tuple matrix")
        _refusal(self, lambda: abi.mat4_transform_point(VIEW, (1.0, 2.0)), "point",
                 "a two number point")

    def test_value_token_keeps_refusals_one_line(self):
        ugly = "\u4e2d\u6587" * 60
        token = abi.value_token(ugly)
        self.assertTrue(token.isascii())
        self.assertNotIn("\n", token)
        self.assertEqual(token, "<str>")
        self.assertEqual(abi.value_token(3.5), "3.5")
        with self.assertRaises(ValueError) as caught:
            abi.pack_hiz(ugly, 8, 1)
        self.assertTrue(str(caught.exception).isascii())
        self.assertNotIn("\n", str(caught.exception))


# ---------------------------------------------------------------------------
# loader.py
# ---------------------------------------------------------------------------


class _FakeDevice(object):
    """Records module requests; no wgpu object is ever built."""

    def __init__(self, error=None):
        # type: (object) -> None
        self.error = error
        self.calls = []

    def create_shader_module(self, label=None, code=None):
        # type: (str, str) -> object
        if self.error is not None:
            raise self.error
        self.calls.append((label, code))
        return "module-%d" % len(self.calls)


class LoaderTest(unittest.TestCase):

    def setUp(self):
        # type: () -> None
        loader.clear_cache()
        self.addCleanup(loader.clear_cache)
        ORIGINAL_SHADER_DIR = loader.ARP_SHADER_DIR

    def tearDown(self):
        # type: () -> None
        loader.ARP_SHADER_DIR = ORIGINAL_SHADER_DIR
        loader.clear_cache()

    def _write(self, name, text):
        # type: (str, str) -> None
        # bytes, so one fixture can hold a shader the ASCII gate has to catch.
        with open(os.path.join(self.tree, name + ".wgsl"), "wb") as fh:
            fh.write(text.encode("utf-8"))

    def _tree(self, bodies=None):
        # type: (dict) -> str
        """A shader tree with the real ABI plus synthetic bodies, pointed at by the loader."""
        self.tree = tempfile.mkdtemp(prefix="arp-loader")
        self.addCleanup(_rmtree, self.tree)
        loader.ARP_SHADER_DIR = self.tree
        loader.clear_cache()
        shutil_copy(ABI_PATH, os.path.join(self.tree, "arp_abi.wgsl"))
        default = {
            "common": "// shared pure functions\nfn material_eval() -> f32 { return 1.0; }\n",
            "arp_lib_shadow": "// usage: @group(3) @binding(0)\nfn shadow_step() -> f32 { return 0.5; }\n",
            "arp_lib_hiz": "// @binding(3)\nfn hiz_walk() -> f32 { return 0.25; }\n",
            "arp_mesh": "fn arp_visibility_main() {}\n",
            "arp_shade": "fn arp_shade_main() {}\n",
            "arp_leaky": "@group(3) @binding(0) var<storage, read> leak: array<u32>;\n",
            "arp_entry": "@compute @workgroup_size(8)\nfn main() {}\n",
            "arp_notascii": "// \u00e9\nfn nope() {}\n",
        }
        default.update(bodies or {})
        for name, text in default.items():
            self._write(name, text)
        return self.tree

    def test_shader_dir_is_derived_not_hardcoded(self):
        package = os.path.dirname(os.path.abspath(loader.__file__))
        self.assertEqual(loader.ARP_SHADER_DIR,
                         os.path.join(os.path.dirname(package), "shaders"))
        self.assertTrue(os.path.isdir(loader.ARP_SHADER_DIR))
        import atreeviewer.render.renderer as renderer
        self.assertEqual(loader.ARP_SHADER_DIR, renderer.SHADER_DIR,
                         "ARP and the shipped pipeline must read one shader directory")
        with open(os.path.abspath(loader.__file__), "rb") as handle:
            text = handle.read().decode("ascii")
        for marker in ("C:/", "F:/", "/home/", "Users"):
            self.assertNotIn(marker, text, "loader.py names a machine path")

    def test_abi_comes_first_and_the_body_last(self):
        self._tree()
        source = loader.read_arp_source("arp_shade", ("arp_lib_shadow", "common"))
        abi_text = loader.read_arp_file("arp_abi")
        body = loader.read_arp_file("arp_shade")
        self.assertTrue(source.startswith(abi_text), "arp_abi.wgsl is not first")
        self.assertTrue(source.endswith(body), "the body is not last")
        self.assertLess(source.index("shadow_step"), source.index("material_eval"),
                        "includes are not in the order the caller gave")
        self.assertLess(source.index("material_eval"), source.index("arp_shade_main"))
        self.assertIn("struct ArpCamera", source)
        self.assertEqual(source.count("struct ArpCamera"), 1,
                         "the ABI got concatenated twice")

    def test_common_is_not_prefixed_by_default(self):
        """The reason ARP does not use ``renderer.read_shader``."""
        self._tree()
        source = loader.read_arp_source("arp_mesh", ("arp_lib_hiz",))
        self.assertNotIn("material_eval", source,
                         "common.wgsl leaked in without being asked for")
        self.assertIn("hiz_walk", source)
        import atreeviewer.render.renderer as renderer
        held_read, held_common = renderer.read_shader, renderer.common_source
        renderer.read_shader = lambda name: self.fail("loader called read_shader")
        renderer.common_source = lambda: self.fail("loader called common_source")
        try:
            loader.clear_cache()
            loader.read_arp_source("arp_mesh", ("arp_lib_hiz",))
            loader.module_for(_FakeDevice(), "arp_mesh", ("arp_lib_hiz",))
        finally:
            renderer.read_shader, renderer.common_source = held_read, held_common

    def test_include_order_is_the_callers_not_a_sorted_one(self):
        self._tree({"arp_lib_second": "fn second_marker() {}\n"})
        first = loader.read_arp_source("arp_shade",
                                       ("arp_lib_shadow", "arp_lib_second"))
        second = loader.read_arp_source("arp_shade",
                                        ("arp_lib_second", "arp_lib_shadow"))
        self.assertLess(first.index("shadow_step"), first.index("second_marker"))
        self.assertLess(second.index("second_marker"), second.index("shadow_step"))
        self.assertNotEqual(first, second, "the cache ignored the include order")

    def test_duplicate_and_self_includes_are_refused(self):
        self._tree()
        for includes, needle in ((("common", "common"), "twice"),
                                 (("arp_abi",), "always first"),
                                 (("arp_lib_shadow", "arp_abi", "common"), "always first"),
                                 (("arp_shade",), "itself"),
                                 (("arp_lib_shadow", "arp_lib_shadow"), "twice")):
            with self.assertRaises(loader.ShaderSourceError) as caught:
                loader.read_arp_source("arp_shade", includes)
            message = str(caught.exception)
            self.assertIn(needle, message, "%r said %r" % (includes, message))
            self.assertNotIn("\n", message)
            self.assertTrue(message.isascii())
        self.assertRaises(loader.ShaderSourceError, loader.read_arp_source,
                          "arp_shade", "common")

    def test_bad_names_are_refused(self):
        self._tree()
        for bad in ("", "  ", "../renderer", "a/b", "a\\b", "arp_abi.wgsl.wgsl",
                    "9lives", "no-op", "\u00e9lan", None, 7, ("tuple",), b"bytes"):
            self.assertRaises(loader.ShaderSourceError, loader.read_arp_source, bad)
        self.assertEqual(loader._stem("arp_abi.wgsl", "shader name"), "arp_abi",
                         "a suffix should be tolerated")
        self.assertRaises(loader.ShaderSourceError, loader.arp_source_path, "")

    def test_missing_source_is_reported_with_the_path(self):
        self._tree()
        with self.assertRaises(loader.ShaderSourceError) as caught:
            loader.read_arp_source("arp_nope")
        self.assertIn(os.path.join(self.tree, "arp_nope.wgsl"), str(caught.exception))

    def test_a_library_that_declares_a_binding_is_refused(self):
        self._tree()
        for name in ("arp_leaky", "arp_entry"):
            with self.assertRaises(loader.ShaderSourceError) as caught:
                loader.read_arp_source("arp_shade", (name,))
            self.assertIn(name, str(caught.exception))
        # A comment that merely documents the slot a caller must pass is legal, and so is
        # a struct member annotation: common.wgsl has nine of them.
        self._write("arp_lib_note", "// usage: @group(0) @binding(4)\n/* @binding(9) */\n"
                                    "struct S { @location(0) p: vec4<f32> };\n")
        source = loader.read_arp_source("arp_shade", ("arp_lib_note",))
        self.assertIn("struct S", source)
        self.assertEqual(loader.binding_lines(loader.read_arp_file("arp_lib_note")), [])
        self.assertEqual(loader.binding_lines(loader.read_arp_file("common")), [],
                         "common.wgsl must stay includable")
        self.assertEqual(loader.binding_lines(loader.read_arp_file("arp_abi")), [])
        # The rule is about includes only: a pass file is where bindings belong.
        self.assertTrue(loader.declaration_lines(loader.read_arp_file("arp_entry")),
                        "an entry pass should present its directives")
        self.assertIn("@group(3) @binding(0)", loader.read_arp_source("arp_leaky"))
        self.assertIn("@compute", loader.read_arp_source("arp_entry"))

    def test_non_ascii_source_is_refused(self):
        self._tree()
        with self.assertRaises(loader.ShaderSourceError) as caught:
            loader.read_arp_source("arp_notascii")
        message = str(caught.exception)
        self.assertTrue(message.isascii(), message)
        self.assertIn("not pure ASCII", message)

    def test_caching_and_clearing(self):
        self._tree()
        device = _FakeDevice()
        self.assertEqual(loader.cache_stats(), {"files": 0, "sources": 0, "modules": 0})
        first = loader.module_for(device, "arp_shade", ("arp_lib_shadow",))
        again = loader.module_for(device, "arp_shade", ("arp_lib_shadow",))
        other = loader.module_for(device, "arp_shade", ("arp_lib_hiz", "common"))
        second_device = _FakeDevice()
        foreign = loader.module_for(second_device, "arp_shade", ("arp_lib_shadow",))
        self.assertIs(first, again, "one (name, includes) on one device compiled twice")
        self.assertIsNot(first, other, "a different include chain reused the module")
        self.assertIsNot(first, foreign, "a second device got the first one's module")
        self.assertEqual(len(device.calls), 2)
        self.assertEqual(len(second_device.calls), 1)
        stats = loader.cache_stats()
        self.assertEqual(stats["modules"], 2)
        self.assertGreater(stats["files"], 0)
        loader.clear_cache()
        self.assertEqual(loader.cache_stats(), {"files": 0, "sources": 0, "modules": 0})
        self.assertEqual(device.calls[0][0], "atree-arp-shade")
        self.assertIn("struct ArpCamera", device.calls[0][1])

    def test_module_label_shape(self):
        self.assertEqual(loader._module_label("arp_shade"), "atree-arp-shade")
        self.assertEqual(loader._module_label("common"), "atree-arp-common")
        self.assertEqual(loader._module_label("arp_abi"), "atree-arp-abi")

    def test_compile_failure_becomes_a_one_line_error(self):
        self._tree()
        device = _FakeDevice(error=RuntimeError("Parse error at 3:7\n  unexpected token"))
        with self.assertRaises(loader.ShaderCompileError) as caught:
            loader.module_for(device, "arp_shade")
        message = str(caught.exception)
        self.assertNotIn("\n", message)
        self.assertTrue(message.isascii())
        self.assertIn("arp_shade", message)
        self.assertEqual(loader.cache_stats()["modules"], 0,
                         "a failed compile was cached anyway")

    def test_shader_names_lists_the_arp_files(self):
        self._tree()
        names = loader.shader_names()
        self.assertIn("arp_abi", names)
        self.assertIn("arp_shade", names)
        self.assertNotIn("mesh", names)
        self.assertEqual(list(names), sorted(names))
        loader.ARP_SHADER_DIR = os.path.join(self.tree, "nowhere")
        self.assertEqual(loader.shader_names(), ())

    def test_pinned_shader_files_are_readable(self):
        """Section 14's file table: what exists today must load in the right order."""
        loader.ARP_SHADER_DIR = ORIGINAL_SHADER_DIR
        loader.clear_cache()
        source = loader.read_arp_source("arp_abi")
        self.assertIn("struct ArpDraw", source)
        self.assertIn("fn arp_texel", source)
        self.assertEqual(source.count("struct ArpCamera"), 1,
                         "the ABI was prefixed onto itself")
        self.assertEqual(source, loader.read_arp_file("arp_abi"))
        for name in ("arp_abi", "common"):
            text = loader.read_arp_file(name)
            self.assertTrue(text.isascii())
            self.assertGreater(len(text), 100)


class LoaderCompileTest(unittest.TestCase):
    """The assembled text has to be valid WGSL, which only a device can say."""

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
        loader.ARP_SHADER_DIR = ORIGINAL_SHADER_DIR
        loader.clear_cache()

    def test_the_abi_include_compiles_on_its_own(self):
        device = self._device()
        loader.ARP_SHADER_DIR = ORIGINAL_SHADER_DIR
        loader.clear_cache()
        module = loader.module_for(device, "arp_abi")
        self.assertIsNotNone(module, "arp_abi.wgsl did not compile")
        self.assertIs(loader.module_for(device, "arp_abi"), module,
                      "the real device's module was rebuilt")

    def test_an_assembled_pass_compiles_with_its_includes(self):
        """A pass built the section 14 way is valid WGSL, ABI visible to everything."""
        device = self._device()
        tree = self._sandbox()
        with open(os.path.join(tree, "arp_lib_probe.wgsl"), "wb") as handle:
            handle.write(
                b"// usage: @group(3) @binding(0) is the caller's scratch slot\n"
                b"fn arp_probe_step(vis: vec4<u32>) -> f32 {\n"
                b"    return arp_r1(vis.x, arp_hash2(f32(vis.y), f32(vis.z)));\n"
                b"}\n")
        with open(os.path.join(tree, "arp_probe.wgsl"), "wb") as handle:
            handle.write(
                b"@group(0) @binding(0) var<uniform> arps: array<ArpCamera, 1>;\n"
                b"@group(0) @binding(4) var<storage, read> draws: array<ArpDraw>;\n"
                b"@group(0) @binding(5) var<storage, read_write> scratch: array<vec4<u32>>;\n"
                b"@compute @workgroup_size(8)\n"
                b"fn arp_probe_main(@builtin(global_invocation_id) gid: vec3<u32>) {\n"
                b"    let cam: ArpCamera = arps[0];\n"
                b"    let vis: vec4<u32> = vec4<u32>(draws[gid.x].prim_count, gid.y, gid.z, 1u);\n"
                b"    let step: f32 = arp_probe_step(vis)\n"
                b"        + dot(srgb_to_linear(vec3<f32>(0.5)), vec3<f32>(1.0));\n"
                b"    let texel: vec2<f32> = arp_texel(cam, vec3<f32>(0.0));\n"
                b"    if step > cam.depth_range.y + texel.x {\n"
                b"        scratch[gid.x] = vis;\n"
                b"    }\n"
                b"}\n")
        loader.ARP_SHADER_DIR = tree
        loader.clear_cache()
        includes = ("arp_lib_probe", "common")
        module = loader.module_for(device, "arp_probe", includes)
        self.assertIsNotNone(module, "an assembled ARP pass did not compile")
        source = loader.read_arp_source("arp_probe", includes)
        self.assertLess(source.index("struct ArpCamera"), source.index("arp_probe_step"),
                        "the pass cannot see the ABI it is written against")
        self.assertLess(source.index("fn srgb_to_linear"), source.index("arp_probe_main"),
                        "common.wgsl must be usable by the body it is included into")
        self.assertIs(loader.module_for(device, "arp_probe", includes), module,
                      "the real device's module was rebuilt")
        self.assertEqual(loader.cache_stats()["modules"], 1)

    def test_a_pass_without_common_still_compiles(self):
        """The other half of the include contract: a pass that skips common is legal."""
        device = self._device()
        tree = self._sandbox()
        with open(os.path.join(tree, "arp_plain.wgsl"), "wb") as handle:
            handle.write(
                b"@group(0) @binding(0) var<uniform> cam: ArpCamera;\n"
                b"@compute @workgroup_size(1)\n"
                b"fn arp_plain_main() {\n"
                b"    let span: f32 = cam.depth_range.y - cam.depth_range.x;\n"
                b"    if span < 0.0 { }\n"
                b"}\n")
        loader.ARP_SHADER_DIR = tree
        loader.clear_cache()
        module = loader.module_for(device, "arp_plain")
        self.assertIsNotNone(module, "a single block pass did not compile")
        self.assertNotIn("fn srgb_to_linear", loader.read_arp_source("arp_plain"))

    def _sandbox(self):
        # type: () -> str
        """A shader tree holding the real ABI plus whatever the case writes."""
        tree = tempfile.mkdtemp(prefix="arp-compile")
        shutil_copy(os.path.join(ORIGINAL_SHADER_DIR, "arp_abi.wgsl"),
                    os.path.join(tree, "arp_abi.wgsl"))
        shutil_copy(os.path.join(ORIGINAL_SHADER_DIR, "common.wgsl"),
                    os.path.join(tree, "common.wgsl"))
        self.addCleanup(_rmtree, tree)
        return tree


def _rmtree(tree):
    # type: (str) -> None
    import shutil
    shutil.rmtree(tree, ignore_errors=True)


def shutil_copy(source, target):
    # type: (str, str) -> str
    """``shutil.copyfile`` kept small so the temp tree cannot inherit a stray file."""
    import shutil
    return shutil.copyfile(source, target)


def _refusal(case, call, contains, what):
    # type: (unittest.TestCase, object, str, str) -> str
    with case.assertRaises(ValueError) as caught:
        call()
    message = str(caught.exception)
    case.assertTrue(message.isascii(), "%s refused in non ASCII: %r" % (what, message))
    case.assertNotIn("\n", message, "%s refusal spans lines" % what)
    case.assertIn(contains, message, "%s refusal does not name it: %s" % (what, message))
    return message


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
