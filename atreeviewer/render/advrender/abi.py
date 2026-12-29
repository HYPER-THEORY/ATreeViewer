"""Pack the ARP uniform and storage blocks (owner dev1).

This module turns Python values into the exact bytes ``shaders/arp_abi.wgsl``
declares, so a pass can bind one buffer per block and read what ``params.py``
said.  It is the write side of the ABI; the shader text is the read side, and
``tests/test_advrender_abi.py`` compares this file against that text lane by
lane.  Nothing here is generated at run time from the shader: the lane numbers
come from ``params.py``, which the same test compares to the shader, so the
chain ``shader text -> params table -> packed bytes`` has one place per fact.

Contracts this module keeps
---------------------------

* Pure Python.  Only ``struct`` and the sibling ``params`` module are imported:
  no ``wgpu``, no Qt, no array library.  The bytes it returns go straight into
  ``queue.write_buffer``, which accepts ``bytes``, so a caller never has to
  convert anything.
* No hand written format string.  ``ArpParams`` is 64 mixed u32/f32 lanes; the
  layout, and therefore the ``struct`` format, is derived from
  ``ARPPARAMS_FLAG_LANES``/``ARPPARAMS_VECTOR_LANES``/``ARPPARAMS_FLOAT_LANES``.
  A parameter that is missing from those tables is an import time refusal rather
  than a silent hole in the uniform, and a lane claimed twice is a refusal too.
* Every returned buffer is a multiple of 16 bytes and is asserted to be one
  before it is handed back.  wgpu-native rejects a uniform whose size is not a
  multiple of the struct layout's stride, and it does so at submit time, which
  is the worst possible place to learn it.
* Matrices are expanded column major.  ``geometry.pack_frame_uniform`` writes
  ``view_m.T.reshape(-1)`` for the shipped ``FrameUniform``, and
  ``common.wgsl`` multiplies ``Draw.transform * vec4(p, 1.0)``; an ARP caller
  who builds matrices with ``camera_util`` therefore gets the same memory here,
  and a caller who reads a 4x4 as ``m[row * 4 + column]`` keeps reading it that
  way.  Every matrix argument below accepts a nested 4x4, a flat 16 in that same
  row major order, or anything with a ``tolist()`` (a numpy array), and every
  matrix field a block exposes is the caller's row major form, not the bytes.

Boundaries: this module names bytes and lane order.  It does not create buffers,
does not know about bind groups, and does not read a file -- the shader text it
mirrors is owned by ``loader.py`` and checked by the test.

The blocks, and where the light lives
------------------------------------

Five blocks, none of which is the frozen one, plus the frozen one itself.  The
lane counts are ``arp_abi.wgsl``'s and the constants below restate them so a
reader has one place to look; ``tests/test_advrender_abi.py`` compares both to
the shader text.

``FrameUniform``  56 lanes / 224 bytes, ``common.wgsl`` and
    ``geometry.pack_frame_uniform``, ``ABI_VERSION`` guarded.  NOT an ARP block.
    ARP binds it read only at ``g1 b0`` of the shade pass, reusing the renderer's
    own ``_frame_group``.  What the pass touches of it is ``mip`` -- the explicit
    level every ``textureSampleLevel`` here asks for -- plus a local copy whose
    ``channel`` is forced to ``CH_WORLD_NORMAL`` and whose ``srgb_target`` is
    forced to zero, which is what ``common.wgsl``'s ``shade_fragment`` then reads
    along with ``alpha_clip`` and ``color_mode``.  Lanes 36..47 are the light trio
    the layout reserves -- 36..39 the direction with ``w`` zero, 40..43 the light
    colour, 44..47 the ambient -- and ``renderer.ARP_LIGHT_KWARGS`` does fill them
    from ``light.dir``, ``light.color`` and ``light.ambient``.  No shader on either
    path reads them: the shipped pipeline is unlit by contract and the ARP shade
    pass takes its rig from ``ArpParams`` instead, because the two intensity
    sliders a usable rig needs have no lane in a 56 slot block that was frozen
    before ARP existed.  That mirror is therefore inert by construction, it is
    pinned as inert by ``tests/test_advrender_seam.py``, and it is why the layout
    did not move.  Adding a light lane here would be the one change this file must
    never see.

``ArpCamera``  96 lanes / 1536 bytes.  View, projection, eye, screen, jitter.

``ArpParams``  64 lanes / 256 bytes, and this is the block every ARP parameter
    that is not a camera lives in.  ``params.py`` owns the three lane tables; the
    map is written out here because SPEC's "every other ARP parameter is in a
    separate uniform block" is only checkable if the boundary is legible:

    ======  ==========================================  ==========
    lanes   field                                       kind
    ======  ==========================================  ==========
    0..19   arp_enable, ground_enable, ground_shadow,   u32
            ground_ao, shadow_enable, shadow_samples,
            contact_enable, contact_steps, gtao_enable,
            gtao_samples, dfao_enable, dfao_resolution,
            dfao_steps, taa_enable, tone_operator,
            shadow_mode, shadow_resolution,
            reserved_17, reserved_18, reserved_19
    20..23  ground_color                              vec4 f32
    24..27  light_dir                                 vec4 f32, w = 0
    28..31  light_color                               vec4 f32, w = 0
    32..35  light_ambient                             vec4 f32, w = 0
    36..37  ground_size, ground_offset                f32
    38..39  light_intensity, light_ambient_intensity  f32
    40..47  shadow_radius, shadow_bias,               f32
            shadow_normal_bias, shadow_blocker,
            shadow_vsm_min_variance,
            shadow_vsm_max_variance,
            shadow_vsm_blur, shadow_extent
    48..51  contact_length, contact_thickness,        f32
            contact_power, contact_min_distance
    52..54  gtao_radius, gtao_scale, gtao_power       f32
    55..56  dfao_range, dfao_power                    f32
    57..59  taa_history, taa_clamp, taa_jitter        f32
    60      smaa_threshold                            f32
    61..63  tone_exposure, tone_white, tone_contrast  f32
    ======  ==========================================  ==========

    The five lighting fields are lanes 24, 28, 32, 38 and 39, and all five are
    read: ``arp_shade.wgsl``'s ``arp_shade_light`` and
    ``arp_shade_ambient_irradiance`` take the direction, both colours and both
    intensities, and ``arp_lib_shadow.wgsl`` takes the direction again so the
    shadow map looks along the same vector the surface is lit by.  The trio that
    ``FrameUniform`` also carries is the redundant copy, not the other way round.

``ArpShadow``  32 lanes / 128 bytes.  The light's own view projection and the
    map's placement; ``pack_shadow`` refuses an unset block rather than writing
    zeros, which is the "empty is not zero" rule SPEC 5 records.

``ArpHiZ``  8 lanes / 32 bytes, and ``ArpDraw`` 16 lanes / 64 bytes per row,
    which is a storage record rather than a uniform.
"""

from __future__ import annotations

import struct

from . import params

__all__ = [
    "LANE_BYTES",
    "CAMERA_LANES",
    "SHADOW_LANES",
    "HIZ_LANES",
    "DRAW_LANES",
    "CAMERA_BYTES",
    "PARAMS_BYTES",
    "SHADOW_BYTES",
    "HIZ_BYTES",
    "DRAW_BYTES",
    "SCRATCH_BYTES",
    "ARP_FLAG_VOXEL",
    "ARP_FLAG_TWO_SIDED",
    "ARP_FLAG_HAS_TANGENT",
    "ARP_FLAG_HAS_COLOR",
    "ARP_FLAG_AXIS_NORMAL",
    "ARP_MAX_SAMPLES",
    "ARP_MAX_STEPS",
    "U32_MAX",
    "I32_MIN",
    "I32_MAX",
    "ARP_DRAW_FIELDS",
    "DRAW_FORMAT",
    "ARPPARAMS_LAYOUT",
    "ARPPARAMS_FORMAT",
    "RESERVED_PARAMS_LANES",
    "ArpCameraBlock",
    "ArpShadowBlock",
    "pack_camera",
    "pack_params",
    "pack_shadow",
    "pack_hiz",
    "pack_draw_table",
    "block_sizes",
    "uniform_bytes",
    "mat4_flat",
    "mat4_mul",
    "mat4_inverse",
    "mat4_column_major",
    "mat4_transform_point",
    "value_token",
]

#: One WGSL lane -- an ``f32``, a ``u32`` or an ``i32`` -- is four bytes, which is
#: why the lane counts in ``arp_abi.wgsl`` and the byte sizes here agree by
#: multiplication rather than by two lists kept in step.
LANE_BYTES = 4

CAMERA_LANES = 96
SHADOW_LANES = 32
HIZ_LANES = 8
DRAW_LANES = 16

CAMERA_BYTES = CAMERA_LANES * LANE_BYTES
PARAMS_BYTES = params.ARPPARAMS_SIZE
SHADOW_BYTES = SHADOW_LANES * LANE_BYTES
HIZ_BYTES = HIZ_LANES * LANE_BYTES
DRAW_BYTES = DRAW_LANES * LANE_BYTES

#: group 0 binding 5 of SPEC section 14: one ``vec4<u32>`` of per pass scratch.
#: The shading pass uses it for a draw index and the compute passes for a mip or
#: a tile, so the size is the only thing every pass agrees on.
SCRATCH_BYTES = 16

# ``ArpDraw.flags`` bits, spelled as ``arp_abi.wgsl`` spells them so a Python
# producer and the shader test the same bit by the same name.
ARP_FLAG_VOXEL = 1
ARP_FLAG_TWO_SIDED = 2
ARP_FLAG_HAS_TANGENT = 4
ARP_FLAG_HAS_COLOR = 8
ARP_FLAG_AXIS_NORMAL = 16

#: The unmasked bound on every per-pixel loop in the ARP sources.  A parameter
#: whose ``choices`` exceed it would be silently clamped inside a shader, so the
#: test reads these two numbers out of the shader text and checks the table.
ARP_MAX_SAMPLES = 48
ARP_MAX_STEPS = 48

U32_MAX = 0xFFFFFFFF
I32_MIN = -2147483648
I32_MAX = 2147483647

#: ``ArpDraw`` field order, one entry per lane group.  ``arp_abi.wgsl`` carries no
#: lane numbers on this struct's comments, so the ABI test compares this list --
#: names and declared types -- against the struct text instead of trusting a
#: second copy of the layout.  Only ``node`` is signed; its bits are identical to
#: the unsigned spelling a visibility texel uses, which is what lets
#: ``ids.unpack_visibility`` hand back ``-1`` instead of ``4294967295``.
ARP_DRAW_FIELDS = (
    ("vertex_base", "u32"),
    ("index_base", "u32"),
    ("index_count", "u32"),
    ("flags", "u32"),
    ("node", "i32"),
    ("representation", "u32"),
    ("material", "u32"),
    ("prim_base", "u32"),
    ("prim_count", "u32"),
    ("first_index", "u32"),
    ("params_row", "u32"),
    ("color_a_data", "u32"),
    ("spare_0", "u32"),
    ("spare_1", "u32"),
    ("spare_2", "u32"),
    ("spare_3", "u32"),
)

#: One ``ArpDraw`` row as ``struct`` format characters, derived from the field
#: table the same way ``ARPPARAMS_FORMAT`` is derived from the lane tables.  The
#: layout is spelled once, in ``ARP_DRAW_FIELDS`` above.
_DRAW_CODES = "".join("i" if code == "i32" else "I"
                      for _name, code in ARP_DRAW_FIELDS)
DRAW_FORMAT = "<" + _DRAW_CODES

if len(_DRAW_CODES) != DRAW_LANES:
    raise ValueError("arp draw field table has %d entries, not %d"
                     % (len(_DRAW_CODES), DRAW_LANES))
if struct.calcsize(DRAW_FORMAT) != DRAW_BYTES:
    raise ValueError("arp draw row is %d bytes, not %d"
                     % (struct.calcsize(DRAW_FORMAT), DRAW_BYTES))

#: A mode token is written to its ``ArpParams`` lane as the integer the shader
#: switches on.  The two tables come from ``params.py``; the test pins each one to
#: the ``ARP_*`` constants in the shader text and to the parameter's own
#: ``choices`` order, so the map cannot disagree with either side.
_MODE_CODES = {
    "shadow.mode": dict(params.SHADOW_MODE_CODE),
    "tone.operator": dict(params.TONE_OPERATOR_CODE),
}

_F32_CODE = "f"
_U32_CODE = "I"


# ---------------------------------------------------------------------------
# Refusal text
# ---------------------------------------------------------------------------


def value_token(value):
    # type: (object) -> str
    """One ASCII token for ``value`` inside a refusal message.

    A contract of this repository is that an error text is a single ASCII line.
    ``repr`` is only honest when its output already is one: an out of range value
    can be an object whose ``repr`` carries a newline or a non ASCII glyph, and a
    caller that pastes such a value into ``%s`` would break the one-line rule the
    CLI reply envelope depends on.  Anything unprintable is named by its type
    instead of quoted.  ``params._plain`` does the same job for the parameter
    table; this is the copy for the packer, which may not reach into a private.
    """
    text = repr(value)
    if text.isascii() and len(text) <= 48 and "\n" not in text and "\r" not in text:
        return text
    return "<%s>" % (type(value).__name__,)


def _refuse(what, value, wanted):
    # type: (str, object, str) -> None
    raise ValueError("arp " + what + " wants " + wanted + ", got " + value_token(value))


def _number(value, what):
    # type: (object, str) -> float
    """``value`` as a finite ``float``, refusing bools and non finite numbers."""
    if isinstance(value, bool):
        _refuse(what, value, "a finite number")
    try:
        result = float(value)
    except (TypeError, ValueError):
        _refuse(what, value, "a finite number")
    if result != result or result in (float("inf"), float("-inf")):
        _refuse(what, value, "a finite number")
    return result


def _whole(value, what, low, high):
    # type: (object, str, int, int) -> int
    """``value`` as an integer in ``low..high``, accepting an integral float."""
    if isinstance(value, bool) or isinstance(value, str):
        _refuse(what, value, "an integer in %d..%d" % (low, high))
    try:
        number = float(value)
    except (TypeError, ValueError):
        _refuse(what, value, "an integer in %d..%d" % (low, high))
    if number != number or number != int(number):
        _refuse(what, value, "an integer in %d..%d" % (low, high))
    result = int(number)
    if result < low or result > high:
        _refuse(what, value, "an integer in %d..%d" % (low, high))
    return result


def _sequence(value, what):
    # type: (object, str) -> list
    """``value`` as a list, accepting anything iterable plus a ``tolist()`` object."""
    source = value
    tolist = getattr(source, "tolist", None)
    if callable(tolist):
        source = tolist()
    if isinstance(source, (str, bytes)):
        _refuse(what, value, "a sequence of numbers")
    try:
        return list(source)
    except TypeError:
        _refuse(what, value, "a sequence of numbers")
        return []


def _sequence_or_scalar(value, what):
    # type: (object, str) -> list
    """``_sequence`` for a container, or a one element list for a lone number.

    ``shadow.resolution`` is a single ``u32`` lane in ``params.py``, so a caller
    hands the map edge over as a bare int as often as as an ``(x, y)`` pair; the
    rectangular form exists for a future non square cascade.
    """
    if isinstance(value, (str, bytes)):
        _refuse(what, value, "a number or a sequence of numbers")
    if isinstance(value, (list, tuple)):
        return list(value)
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        flat = tolist()
        if isinstance(flat, (list, tuple)):
            return list(flat)
        return [flat]
    try:
        iter(value)
    except TypeError:
        return [value]
    return list(value)


def _components(value, what, count):
    # type: (object, str, int) -> tuple
    parts = _sequence(value, what)
    if len(parts) != count:
        _refuse(what, value, "%d numbers" % count)
    return tuple(_number(part, what) for part in parts)


def _finite_pair(value, what, low=None):
    # type: (object, str, object) -> tuple
    parts = _components(value, what, 2)
    if low is not None:
        for part in parts:
            if part < low:
                _refuse(what, value, "two numbers at or above %g" % low)
    return parts


# ---------------------------------------------------------------------------
# Matrices
# ---------------------------------------------------------------------------


def mat4_flat(value):
    # type: (object) -> tuple
    """``value`` as 16 floats in row major order, ``m[row * 4 + column]``.

    Accepts a nested 4x4, a flat 16 already in row major order (which is what
    ``numpy.reshape(-1)`` of a 4x4 produces), or an object with ``tolist()``.
    A flat 16 is read as rows, never as columns: the only way to be unsure is a
    caller who transposed by hand, and ``pack_camera`` transposes for them.
    """
    parts = _sequence(value, "matrix")
    if len(parts) == 16:
        return tuple(_number(part, "matrix element") for part in parts)
    if len(parts) == 4:
        flat = []
        for row in parts:
            pieces = _sequence(row, "matrix row")
            if len(pieces) != 4:
                _refuse("matrix", value, "four rows of four numbers")
            flat.extend(_number(piece, "matrix element") for piece in pieces)
        return tuple(flat)
    _refuse("matrix", value, "four rows of four numbers")
    return ()


def mat4_mul(left, right):
    # type: (object, object) -> tuple
    """Row major 4x4 product ``left @ right`` (column vector convention)."""
    a = mat4_flat(left)
    b = mat4_flat(right)
    out = [0.0] * 16
    for row in range(4):
        base = row * 4
        for column in range(4):
            total = 0.0
            for step in range(4):
                total += a[base + step] * b[step * 4 + column]
            out[base + column] = total
    return tuple(out)


def mat4_inverse(matrix):
    # type: (object) -> tuple
    """Row major inverse by Gauss-Jordan elimination with partial pivoting.

    ``ArpCamera.inv_view_proj`` is a struct field, so a singular view-projection
    has to be refused here rather than produce a block of infinities that the
    unprojection in ``arp_world_from_depth`` divides by.
    """
    source = mat4_flat(matrix)
    rows = []
    for row in range(4):
        cut = row * 4
        rows.append(list(source[cut:cut + 4]) + [1.0 if row == other else 0.0
                                                 for other in range(4)])
    for column in range(4):
        pivot = max(range(column, 4), key=lambda index: abs(rows[index][column]))
        if abs(rows[pivot][column]) < 1.0e-12:
            raise ValueError("arp matrix is not invertible")
        rows[column], rows[pivot] = rows[pivot], rows[column]
        scale = rows[column][column]
        rows[column] = [value / scale for value in rows[column]]
        for index in range(4):
            if index == column:
                continue
            factor = rows[index][column]
            if factor == 0.0:
                continue
            rows[index] = [value - factor * held
                           for value, held in zip(rows[index], rows[column])]
    return tuple(value for row in rows for value in row[4:])


def mat4_column_major(matrix):
    # type: (object) -> tuple
    """The 16 floats a WGSL ``mat4x4`` field occupies, column by column.

    Word ``column * 4 + row`` holds ``m[row][column]``, which is the same memory
    ``numpy.asarray(m).T.reshape(-1)`` gives -- the form
    ``geometry.pack_frame_uniform`` uses for ``FrameUniform``.
    """
    source = mat4_flat(matrix)
    return tuple(source[row * 4 + column]
                 for column in range(4)
                 for row in range(4))


def mat4_transform_point(matrix, point):
    # type: (object, object) -> tuple
    """``matrix`` times ``(x, y, z, 1)``, returning the un-divided clip position.

    Lives here because the only thing that makes a packed matrix useful on this
    side of the upload is being able to multiply it the way the shader does, and
    a second implementation in a pass module is how the two drift apart.  Callers
    that project a bounding box -- the shading scissor in ``sources.py`` -- divide
    by ``w`` themselves so the sign of ``w`` stays visible to them.
    """
    source = mat4_flat(matrix)
    parts = _components(point, "point", 3)
    out = []
    for row in range(4):
        base = row * 4
        out.append(source[base] * parts[0] + source[base + 1] * parts[1]
                   + source[base + 2] * parts[2] + source[base + 3])
    return tuple(out)


def _shear_rows(matrix, offset_x, offset_y):
    # type: (tuple, float, float) -> tuple
    """Add ``offset`` times the clip ``w`` row onto ``x`` and ``y``.

    This is the projection side of a temporal jitter.  Doing it as a row operation
    on the clip position -- and not as a change to the translation column -- is
    what makes the offset a constant screen shift instead of one that shrinks with
    depth: ``ndc.x`` becomes ``ndc.x + offset_x`` for every ``w``.
    """
    out = list(matrix)
    for column in range(4):
        out[column] += offset_x * matrix[12 + column]
        out[4 + column] += offset_y * matrix[12 + column]
    return tuple(out)


# ---------------------------------------------------------------------------
# Blocks
# ---------------------------------------------------------------------------


class _BlockBase(bytes):
    """A packed uniform block that is its own bytes and keeps named fields.

    Subclassing ``bytes`` rather than wrapping it means every consumer gets one
    shape: ``queue.write_buffer(buffer, 0, block)`` takes it, ``len(block)`` is the
    allocation size, and a test or a pass can still read the numbers it was built
    from instead of repacking them.
    """

    def __new__(cls, data, **fields):
        # type: (type, bytes, object) -> "_BlockBase"
        size = len(data)
        if size % 16:
            raise ValueError("arp block %s is %d bytes, not a multiple of 16"
                             % (cls.__name__, size))
        expected = getattr(cls, "BYTES", None)
        if expected is not None and size != expected:
            raise ValueError("arp block %s packed %d bytes, expected %d"
                             % (cls.__name__, size, expected))
        block = bytes.__new__(cls, data)
        for name, value in fields.items():
            setattr(block, name, value)
        return block

    @property
    def lane_count(self):
        # type: () -> int
        return len(self) // LANE_BYTES

    @property
    def nbytes(self):
        # type: () -> int
        return len(self)


class ArpCameraBlock(_BlockBase):
    """``ArpCamera``: 96 lanes, 384 bytes, group 0 binding 0.

    The matrix fields are the caller's row major 16 tuples; the bytes hold them
    column major, which is the only order a WGSL ``mat4x4`` can be read in.
    ``view_proj`` is the jittered matrix the shader projects with (matching
    ``arp_clip``), and ``prev_view_proj`` is the one the reprojection reads.
    """

    LANES = CAMERA_LANES
    BYTES = CAMERA_BYTES


class ArpShadowBlock(_BlockBase):
    """``ArpShadow``: 32 lanes, 128 bytes, group 0 binding 2.

    ``resolution`` is the ``(x, y)`` edge the map was built at, ``fade`` the light
    space depth window past which a sample is unshadowed, and ``bias`` the four
    terms ``arp_lib_shadow`` compares with.
    """

    LANES = SHADOW_LANES
    BYTES = SHADOW_BYTES


def _claim_lane(table, lane, code, field):
    # type: (list, int, str, tuple) -> None
    if lane < 0 or lane >= params.ARPPARAMS_LANES:
        raise ValueError("arp parameter %s claims lane %d outside 0..%d"
                         % (field[0], lane, params.ARPPARAMS_LANES - 1))
    held = table[lane]
    if held is not None:
        raise ValueError("arp lane %d claimed by both %s and %s"
                         % (lane, held[1][0], field[0]))
    table[lane] = (code, field)


def _build_params_layout():
    # type: () -> tuple
    """``[(struct code, parameter name, vector component)]`` per lane.

    A vector lane carries its component (0..3) so the packer never has to take a
    field name apart, and the test can print the layout as the table it came from.
    """
    table = [None] * params.ARPPARAMS_LANES
    for name, lane in params.ARPPARAMS_FLAG_LANES:
        _claim_lane(table, lane, _U32_CODE, (name, None))
    for name, lane in params.ARPPARAMS_VECTOR_LANES:
        if params.spec(name).kind not in (params.COLOR, params.DIRECTION):
            raise ValueError("arp vector lane %s is kind %s"
                             % (name, params.spec(name).kind))
        for component in range(4):
            _claim_lane(table, lane + component, _F32_CODE, (name, component))
    for name, lane in params.ARPPARAMS_FLOAT_LANES:
        _claim_lane(table, lane, _F32_CODE, (name, None))
    empty = [index for index, entry in enumerate(table) if entry is None]
    if empty:
        raise ValueError("arp params lanes with no table entry: %r" % (empty,))
    unknown = sorted({entry[1][0] for entry in table
                      if not entry[1][0].startswith("reserved_")
                      and not params.is_known(entry[1][0])})
    if unknown:
        raise ValueError("arp lane table names parameters that do not exist: %r"
                         % (unknown,))
    return tuple(table)


#: The derived layout.  ``ARPPARAMS_FORMAT`` is built from it, which is what keeps
#: 64 lanes of mixed ``u32`` and ``f32`` honest without typing 64 characters.
ARPPARAMS_LAYOUT = _build_params_layout()
ARPPARAMS_FORMAT = "<" + "".join(entry[0] for entry in ARPPARAMS_LAYOUT)

#: The lane names that are a hole in the struct rather than a parameter.  A new
#: ARP parameter is added by taking one of these, in ``params.py`` and in the
#: shader together, which is why the packer refuses to guess a value for it.
RESERVED_PARAMS_LANES = frozenset(
    name for _code, (name, _component) in ARPPARAMS_LAYOUT
    if name.startswith("reserved_")
)


def _u32_lane(name, value):
    # type: (str, object) -> int
    if name.startswith("reserved_"):
        return 0
    kind = params.spec(name).kind
    if kind == params.BOOL:
        return 1 if value else 0
    if kind == params.COUNT:
        return _whole(value, name, 0, U32_MAX)
    if kind == params.MODE:
        codes = _MODE_CODES.get(name)
        if codes is None:
            raise ValueError("arp mode parameter %s has no code table" % name)
        token = str(value)
        if token not in codes:
            _refuse(name, value, "a token in %s" % sorted(codes))
        return int(codes[token])
    raise ValueError("arp u32 lane %s cannot carry kind %s" % (name, kind))


def _vector_lane(name, component, value):
    # type: (str, int, object) -> float
    """xyz of a colour or direction, with ``w`` held at zero.

    A direction is normalised on the way in because ``light.dir`` is documented
    that way in both ``params.py`` and the shader comment, and because the shading
    pass takes the dot product without checking.  A colour is not: it is display
    referred storage, and normalising an albedo would be a change of meaning.
    """
    parts = params.coerce(name, value)
    if component == 3:
        return 0.0
    if params.spec(name).kind != params.DIRECTION:
        return float(parts[component])
    total = 0.0
    for item in parts:
        total += float(item) * float(item)
    length = total ** 0.5
    if length <= 0.0:
        raise ValueError("arp %s is a zero direction, which cannot be normalised" % name)
    return float(parts[component]) / length


def pack_params(state):
    # type: (object) -> bytes
    """The 64 lane ``ArpParams`` block for an ARP state dict, 256 bytes.

    The state is completed through ``params.normalize`` first, so a partial dict
    packs at its defaults and an unknown key is refused instead of being dropped:
    a parameter that reaches the shader as a stale lane is worse than one that
    fails loudly on the way in.
    """
    values = params.normalize(state)
    args = []
    for code, (name, component) in ARPPARAMS_LAYOUT:
        if name in RESERVED_PARAMS_LANES:
            # A reserved lane is the shader's room to grow, not a parameter, so it
            # carries no state: zero is what a pass that reads it early must see.
            args.append(0 if code == _U32_CODE else 0.0)
        elif code == _U32_CODE:
            args.append(_u32_lane(name, values[name]))
        elif component is None:
            args.append(float(values[name]))
        else:
            args.append(_vector_lane(name, component, values[name]))
    data = struct.pack(ARPPARAMS_FORMAT, *args)
    if len(data) != PARAMS_BYTES or len(data) % 16:
        raise ValueError("arp params packed %d bytes, expected %d"
                         % (len(data), PARAMS_BYTES))
    return data


def pack_camera(view, proj, eye, scene_radius, width, height, jitter, frame_index,
                near, far, texel_world, prev_view_proj=None):
    # type: (object, object, object, object, object, object, object, object, object, object, object, object) -> ArpCameraBlock
    """The 96 lane ``ArpCamera`` block, 384 bytes.

    ``view`` and ``proj`` are the shipped ``camera_util`` matrices as the renderer
    holds them; ``view_proj`` is derived here so the block cannot carry a product
    that disagrees with its own factors.  ``jitter`` is the frame's sub-pixel offset
    in *texel* units with the screen's own sign (positive y is down the frame,
    matching ``arp_texel``), and it is folded into ``view_proj`` and its inverse --
    the unjittered product is what ``prev_view_proj`` defaults to, so a first frame
    reprojects onto itself instead of onto an identity matrix.

    ``texel_world`` is the third lane of ``depth_range``: world units per texel at
    the focus plane, which the contact march and GTAO radius both scale by.  The
    fourth lane is the aspect the projection was built with, stored so a pass can
    turn a world distance into a texel distance without re-deriving it.
    """
    view_m = mat4_flat(view)
    proj_m = mat4_flat(proj)
    eye_v = _components(eye, "eye", 3)
    width_i = _whole(width, "viewport width", 1, U32_MAX)
    height_i = _whole(height, "viewport height", 1, U32_MAX)
    frame_i = _whole(frame_index, "frame index", 0, U32_MAX)
    jitter_v = _finite_pair(jitter, "jitter", None)
    near_f = _number(near, "near plane")
    far_f = _number(far, "far plane")
    radius_f = _number(scene_radius, "scene radius")
    texel_f = _number(texel_world, "texel world size")
    if near_f <= 0.0:
        _refuse("near plane", near, "a positive depth window start")
    if far_f <= near_f:
        _refuse("far plane", far, "a value above the near plane %g" % near_f)
    if radius_f <= 0.0:
        _refuse("scene radius", scene_radius, "a positive world radius")

    base = mat4_mul(proj_m, view_m)
    offset_x = 2.0 * float(jitter_v[0]) / float(width_i)
    offset_y = -2.0 * float(jitter_v[1]) / float(height_i)
    view_proj = _shear_rows(base, offset_x, offset_y)
    inv_view_proj = mat4_inverse(view_proj)
    prev = base if prev_view_proj is None else mat4_flat(prev_view_proj)

    lanes = []
    for matrix in (view_m, proj_m, view_proj, inv_view_proj, prev):
        lanes.extend(mat4_column_major(matrix))
    lanes.extend([eye_v[0], eye_v[1], eye_v[2], radius_f])
    lanes.extend([float(width_i), float(height_i),
                  1.0 / float(width_i), 1.0 / float(height_i)])
    lanes.extend([float(jitter_v[0]), float(jitter_v[1]), float(frame_i), 0.0])
    lanes.extend([near_f, far_f, texel_f, float(width_i) / float(height_i)])
    data = struct.pack("<%df" % len(lanes), *lanes)
    return ArpCameraBlock(
        data,
        view=view_m,
        proj=proj_m,
        view_proj=view_proj,
        inv_view_proj=inv_view_proj,
        prev_view_proj=prev,
        eye=eye_v,
        scene_radius=radius_f,
        width=width_i,
        height=height_i,
        aspect=float(width_i) / float(height_i),
        jitter=jitter_v,
        frame_index=frame_i,
        near=near_f,
        far=far_f,
        texel_world=texel_f,
    )


def pack_shadow(light_view_proj, resolution, fade, bias_terms):
    # type: (object, object, object, object) -> ArpShadowBlock
    """The 32 lane ``ArpShadow`` block, 128 bytes.

    ``resolution`` is ``shadow.resolution`` for a square map, or an ``(x, y)`` pair
    for a rectangular one; it lands in ``texel`` as ``(1/rx, 1/ry, rx, ry)``, which
    is the square form ``arp_abi.wgsl`` describes when both edges agree.  ``fade`` is
    the ``(near, far)`` light space window beyond which a sample is left unshadowed,
    and ``bias_terms`` the four compares in struct order: constant bias, slope
    scale, normal bias, texel world size.  Short sequences are zero padded, so a
    caller with three bias terms still fills the lane honestly.
    """
    matrix = mat4_flat(light_view_proj)
    parts = _sequence_or_scalar(resolution, "shadow resolution")
    if len(parts) == 1:
        edges = (_whole(parts[0], "shadow resolution", 1, U32_MAX),) * 2
    elif len(parts) == 2:
        edges = (_whole(parts[0], "shadow resolution", 1, U32_MAX),
                 _whole(parts[1], "shadow resolution", 1, U32_MAX))
    else:
        _refuse("shadow resolution", resolution, "one edge or an x y pair")
        edges = (1, 1)
    fade_v = _components(fade, "shadow fade", 2)
    bias_list = [_number(item, "shadow bias term")
                 for item in _sequence_or_scalar(bias_terms, "shadow bias terms")]
    if not 1 <= len(bias_list) <= 4:
        _refuse("shadow bias terms", bias_terms, "one to four numbers")
    bias_v = tuple((bias_list + [0.0, 0.0, 0.0, 0.0])[:4])

    lanes = list(mat4_column_major(matrix))
    lanes.extend([1.0 / float(edges[0]), 1.0 / float(edges[1]),
                  float(edges[0]), float(edges[1])])
    lanes.extend([float(fade_v[0]), float(fade_v[1]), 0.0, 0.0])
    lanes.extend([float(v) for v in bias_v])
    lanes.extend([0.0, 0.0, 0.0, 0.0])
    data = struct.pack("<%df" % len(lanes), *lanes)
    return ArpShadowBlock(data, resolution=edges, fade=fade_v, bias=bias_v)


def pack_hiz(width, height, mip_count):
    # type: (object, object, object) -> bytes
    """The 8 lane ``ArpHiZ`` block, 32 bytes."""
    width_i = _whole(width, "hiz width", 1, U32_MAX)
    height_i = _whole(height, "hiz height", 1, U32_MAX)
    mips_i = _whole(mip_count, "hiz mip count", 1, U32_MAX)
    lanes = [float(width_i), float(height_i), float(mips_i), 0.0,
             1.0 / float(width_i), 1.0 / float(height_i), 0.0, 0.0]
    return struct.pack("<%df" % len(lanes), *lanes)


def _draw_field_value(record, name, code):
    # type: (object, str, str) -> int
    low, high = (I32_MIN, I32_MAX) if code == "i32" else (0, U32_MAX)
    holder = getattr(record, "get", None)
    found = False
    value = None
    if callable(holder):
        try:
            if name in record:
                value = record[name]
                found = True
        except TypeError:
            found = False
    if not found:
        sentinel = object()
        value = getattr(record, name, sentinel)
        found = value is not sentinel
    if not found:
        return None
    return _whole(value, "draw " + name, low, high)


def _draw_words(record, index):
    # type: (object, int) -> tuple
    """The 16 words of one ``ArpDraw`` row, in ``ARP_DRAW_FIELDS`` order."""
    if isinstance(record, (bytes, bytearray, str)):
        _refuse("draw record %d" % index, record, "a mapping, an object or 16 words")
    # A record is read by name when it can be -- a mapping, a dataclass, a
    # namedtuple, anything that answers for its own fields -- and only then by
    # position, so a producer that carries one extra side field is not mistaken
    # for a 16 word tuple that starts one lane late.
    keyed = hasattr(record, "get") or hasattr(record, "vertex_base")
    positional = None
    if not keyed:
        parts = _sequence(record, "draw record %d" % index)
        if len(parts) != DRAW_LANES:
            _refuse("draw record %d" % index, record, "%d words" % DRAW_LANES)
        positional = parts
    values = []
    for position, (name, code) in enumerate(ARP_DRAW_FIELDS):
        if positional is not None:
            low, high = ((I32_MIN, I32_MAX) if code == "i32" else (0, U32_MAX))
            values.append(_whole(positional[position], "draw " + name, low, high))
            continue
        value = _draw_field_value(record, name, code)
        if value is None:
            value = _draw_default(record, name, index)
        values.append(value)
    return tuple(values)


def _draw_default(record, name, index):
    # type: (object, str, int) -> int
    """What an absent ``ArpDraw`` field means.

    ``prim_base`` and ``prim_count`` are the identity the struct comment states
    (``index_base / 3u`` and ``index_count / 3u``), so a record may name the ranges
    it really has and leave the two derived ones out; a record that carries them
    wins, which is what lets ``sources.py`` keep its own arithmetic authoritative.
    ``node`` is ``-1`` because that is the struct's documented "no node", and every
    other absent word is zero.
    """
    if name == "node":
        return -1
    if name == "prim_base":
        index_base = _draw_field_value(record, "index_base", "u32")
        if index_base is None:
            raise ValueError("arp draw record %d has neither prim_base nor index_base"
                             % index)
        return int(index_base) // 3
    if name == "prim_count":
        index_count = _draw_field_value(record, "index_count", "u32")
        if index_count is None:
            raise ValueError("arp draw record %d has neither prim_count nor index_count"
                             % index)
        return int(index_count) // 3
    if name in ("flags", "representation", "material", "first_index", "params_row",
                "color_a_data", "spare_0", "spare_1", "spare_2", "spare_3"):
        return 0
    raise ValueError("arp draw record %d has no %s" % (index, name))


def pack_draw_table(records):
    # type: (object) -> bytes
    """``records`` as a packed ``array<ArpDraw>``, 64 bytes per record.

    A record may be a mapping, an object with attributes, or 16 words in
    ``ARP_DRAW_FIELDS`` order; keys the struct does not name are ignored so a
    producer can carry side data beside a row.  The result is the storage buffer
    content for group 0 binding 4 -- ``arp_draw_word(draw_id)`` in the shader is
    ``draw_id * 16u`` lanes, which is ``draw_id * DRAW_BYTES`` here.
    """
    rows = []
    count = 0
    for index, record in enumerate(records or ()):
        rows.extend(_draw_words(record, index))
        count += 1
    data = struct.pack("<" + _DRAW_CODES * count, *rows)
    if len(data) % 16:
        raise ValueError("arp draw table is %d bytes, not a multiple of 16"
                         % len(data))
    return data


# ---------------------------------------------------------------------------
# Sizes
# ---------------------------------------------------------------------------


def block_sizes():
    # type: () -> dict
    """``{struct name: bytes}`` for every block ``arp_abi.wgsl`` declares."""
    return {
        "ArpCamera": CAMERA_BYTES,
        "ArpParams": PARAMS_BYTES,
        "ArpShadow": SHADOW_BYTES,
        "ArpHiZ": HIZ_BYTES,
        "ArpDraw": DRAW_BYTES,
    }


_BLOCK_ALIASES = {
    "camera": "ArpCamera",
    "params": "ArpParams",
    "shadow": "ArpShadow",
    "hiz": "ArpHiZ",
    "draw": "ArpDraw",
    "scratch": "Scratch",
}


def uniform_bytes(name):
    # type: (str) -> int
    """The buffer size a block needs, by struct name or by short pass name.

    ``camera``, ``Camera`` and ``ArpCamera`` are one block, so a caller that spells
    it the way the shader declares it and one that spells it the way the pass names
    it get the same number.  ``ArpDraw`` is a storage record rather than a uniform,
    so the number this returns for it is a stride: multiply by the record count for
    the allocation.
    """
    key = str(name).strip().lower().replace("_", "").replace("-", "")
    if len(key) > 3 and key.startswith("arp"):
        key = key[3:]
    canonical = _BLOCK_ALIASES.get(key)
    if canonical is None:
        _refuse("block name", name, "one of: %s" % ", ".join(sorted(_BLOCK_ALIASES)))
    if canonical == "Scratch":
        return SCRATCH_BYTES
    return block_sizes()[canonical]
