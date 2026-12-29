"""Visibility ids and the deterministic sampling every ARP pass shares (owner dev1).

``arp_abi.wgsl`` declares what a visibility texel means (``x`` draw id, ``y``
primitive index, ``z`` node, ``w`` coverage) and the four pure helpers the passes
sample with (``arp_hash2``, ``arp_hash3``, ``arp_r1``, ``arp_unit_angle``).  This
module is the host side of exactly those: it writes the four words a texel holds and
it reproduces the same number sequences on the CPU, which is what lets a test state
"this frame is the next frame's input" without a GPU.

The two halves of that job are different in kind, and the file keeps them separate:

* The id half is exact.  ``pack_visibility`` and ``unpack_visibility`` are inverses on
  the host, and the words they write are the words ``arp_visible`` reads, so a round
  trip is a property rather than an approximation.  ``ARP_GROUND_ID`` is
  ``params.GROUND_PLANE_ID``, which the shader spells ``ARP_GROUND_ID``; the test pins
  all three.
* The sampling half is a transcription.  The WGSL computes in ``f32``, so every
  arithmetic step here is rounded back to ``f32`` with ``f32()`` and the coefficients
  are the literals from the shader text.  That makes the sequence deterministic and
  bit-for-bit reproducible on the host; it does not claim to equal a GPU's ``sin``,
  which is a different implementation.  What a pass may rely on is that both sides
  read the same coefficients, which is what ``tests/test_advrender_abi.py`` checks.

Pure Python like ``abi.py``: ``math``, ``struct`` and the two sibling modules, which
are themselves pure.  The numeric guards come from ``abi`` so that a bad argument is
refused the same way by both.
"""

from __future__ import annotations

import math
import struct

from . import params
from .abi import _number, _refuse, _sequence, _whole, mat4_mul

__all__ = [
    "VIS_WORDS",
    "VIS_BYTES",
    "VIS_FORMAT",
    "ARP_GROUND_ID",
    "ARP_MISS",
    "COVERAGE_HIT",
    "COVERAGE_MISS",
    "U32_MAX",
    "I32_MIN",
    "I32_MAX",
    "R1_STEP",
    "HASH_X_MUL",
    "HASH_Y_MUL",
    "HASH_Z_MUL",
    "HASH_MIX_A",
    "HASH_MIX_B",
    "HASH_OUTPUT_SCALE",
    "UNIT_CIRCLE",
    "HALTON_BASES",
    "MAX_MIP_LANES",
    "f32",
    "frac",
    "hash2",
    "hash3",
    "r1",
    "unit_angle",
    "halton",
    "sample_rotation",
    "jitter_sequence",
    "temporal_sampling",
    "visibility_clear_value",
    "pack_visibility",
    "unpack_visibility",
    "visibility_bytes",
    "is_hit",
    "is_ground",
    "mip_chain_size",
    "aabb_center_radius",
]

#: A visibility texel is four ``u32`` channels, so 16 bytes -- one ``vec4<u32>``,
#: which is also what group 0 binding 5 carries for a pass that needs a texel on
#: the CPU side.
VIS_WORDS = 4
VIS_BYTES = 16
VIS_FORMAT = "<4I"

U32_MAX = 0xFFFFFFFF
I32_MIN = -0x80000000
I32_MAX = 0x7FFFFFFF

#: The ground plane's draw id.  The analytic plane is not a node and gets no
#: ``ArpDraw`` row, so it is named by this reserved id instead, exactly as
#: ``arp_abi.wgsl`` does with ``ARP_GROUND_ID``.
ARP_GROUND_ID = params.GROUND_PLANE_ID

#: A cleared texel.  ``w`` is 0 there, so ``x`` and ``y`` are meaningless -- the
#: shader comment says a caller must not read them, and ``unpack_visibility`` keeps
#: that honest by reporting the miss instead of a plausible draw 0.
ARP_MISS = 0
COVERAGE_HIT = 1
COVERAGE_MISS = 0

#: ``arp_r1``'s step, and the multipliers of ``arp_hash2``/``arp_hash3``.  These
#: literals are the sequence; a change here changes every sampled frame, so the test
#: reads them out of the shader text rather than trusting this list.
#:
#: The hash is an integer mix, not ``sin(x * 127.1) * 43758.5453``. That form lost most
#: of its entropy at binary32 precision (2400 screen texels gave 803 distinct values) and
#: depended on a transcendental whose result differs between the shader and the host, so
#: no Python mirror could reproduce a frame. Every step below is exact u32 arithmetic, and
#: the output is a 24 bit integer over 2^24, which binary32 represents without rounding.
R1_STEP = 0.6180339887
HASH_X_MUL = 0x27D4EB2F
HASH_Y_MUL = 0x9E3779B9
HASH_Z_MUL = 0x85EBCA6B
HASH_MIX_A = 0x7FEB352D
HASH_MIX_B = 0x846CA68B
HASH_OUTPUT_SCALE = 5.96046448e-8

#: ``arp_unit_angle`` turns a low discrepancy number into a direction with this
#: literal, which is the double rounded to the digits the shader spells.
UNIT_CIRCLE = 6.28318530718

#: Bases of the two dimensional Halton sequence used for the TAA jitter: ``x`` from
#: base 2, ``y`` from base 3, so successive frames land in the gaps of the previous
#: ones without repeating a sub-texel offset.
HALTON_BASES = (2, 3)

#: ``ArpHiZ.size.z`` is a mip count in a 32 bit lane; this is only the sanity ceiling
#: a screen would never approach.
MAX_MIP_LANES = 32


# ---------------------------------------------------------------------------
# f32 transcription helpers
# ---------------------------------------------------------------------------


def f32(value):
    # type: (object) -> float
    """``value`` rounded to the nearest IEEE-754 binary32, as a Python float."""
    return struct.unpack("<f", struct.pack("<f", _number(value, "f32 value")))[0]


def frac(value):
    # type: (object) -> float
    """``value - floor(value)``, the ``s - floor(s)`` the shader writes."""
    number = _number(value, "fraction")
    return number - math.floor(number)


def _hash_bits(value):
    # type: (object) -> int
    """``bitcast<u32>(x)`` of a binary32 coordinate, which is what the shader mixes."""
    return struct.unpack("<I", struct.pack("<f", f32(_number(value, "hash coordinate"))))[0]


def _hash_mix(word):
    # type: (int) -> int
    """The avalanche stage both ``arp_hash2`` and ``arp_hash3`` end with."""
    h = word & U32_MAX
    h ^= h >> 16
    h = (h * HASH_MIX_A) & U32_MAX
    h ^= h >> 15
    h = (h * HASH_MIX_B) & U32_MAX
    h ^= h >> 16
    return h


def hash2(x, y):
    # type: (object, object) -> float
    """``arp_hash2``: a stable hash of a texel, in ``0..1``."""
    h = _hash_mix((_hash_bits(x) * HASH_X_MUL + _hash_bits(y) * HASH_Y_MUL) & U32_MAX)
    return f32(float(h >> 8) * HASH_OUTPUT_SCALE)


def hash3(x, y, z):
    # type: (object, object, object) -> float
    """``arp_hash3``: the same hash with a third axis, for a per layer offset."""
    h = _hash_mix((_hash_bits(x) * HASH_X_MUL + _hash_bits(y) * HASH_Y_MUL
                   + _hash_bits(z) * HASH_Z_MUL) & U32_MAX)
    return f32(float(h >> 8) * HASH_OUTPUT_SCALE)


def r1(index, offset=0.0):
    # type: (object, object) -> float
    """``arp_r1``: the R1 (golden ratio) sequence, in ``0..1``.

    ``index`` is the sample or frame number and ``offset`` the per pixel decorrelation
    -- in the passes that is ``arp_hash2(texel)``, which is what ``sample_rotation``
    composes here so that host and shader agree on one expression.
    """
    whole = _whole(index, "r1 index", 0, U32_MAX)
    value = f32(f32(whole) * R1_STEP + f32(_number(offset, "r1 offset")))
    return f32(frac(value))


def unit_angle(t):
    # type: (object) -> tuple
    """``arp_unit_angle``: a direction on the unit circle from one hash value."""
    arc = f32(_number(t, "unit angle input") * UNIT_CIRCLE)
    return (f32(math.cos(arc)), f32(math.sin(arc)))


def halton(index, base):
    # type: (object, int) -> float
    """The ``index`` th (1 based) value of the Halton sequence for ``base``.

    The van-der-Corput reversal is exact for a power-of-two base and stays inside
    ``0..1`` for base 3, which is all the jitter needs; nothing here is random, so a
    frame index selects the same sub-texel offset on every machine.
    """
    base_i = _whole(base, "halton base", 2, 16)
    number = _whole(index, "halton index", 1, U32_MAX)
    result = 0.0
    factor = 1.0
    while number:
        number, remainder = divmod(number, base_i)
        factor /= base_i
        result += remainder * factor
    return result


def sample_rotation(frame_index, pixel):
    # type: (object, object) -> float
    """The per pixel sample rotation, the host form of ``arp_r1(frame, arp_hash2(p))``.

    GTAO and the contact march both start their spiral here, so a frame converges
    under TAA without a noise texture.  ``pixel`` is the ``(x, y)`` texel coordinate
    the pass loads at.
    """
    parts = _pixel(pixel)
    return r1(frame_index, hash2(parts[0], parts[1]))


def jitter_sequence(index, amplitude=1.0):
    # type: (object, object) -> tuple
    """The ``(dx, dy)`` sub-texel jitter of frame ``index``, centred on zero.

    ``index`` is the frame index the camera block carries in ``jitter.z``; the renderer
    hands over the pipeline's per-accumulation sampling clock.  It is mapped to the 1 based
    Halton term so frame 0 is the first sample of the sequence rather than its origin.  The
    two lanes come from ``HALTON_BASES`` -- ``x`` from base 2, ``y`` from base 3 -- and the
    sequence has no
    fixed period: it is not a kernel of N phases that cycles, it keeps refining, so a
    longer accumulation does not repeat an offset it already spent.  The clock restarts
    wherever the pipeline restarts the accumulation, so every accumulation opens on the
    sequence's first term; it used to ride the renderer's global frame counter, which only
    ever counts up, and an entry that was not the process's first opened mid sequence.
    ``amplitude`` is the radius in texels the offset may reach -- ``0.5`` covers one
    texel, which is the largest jitter that cannot sample outside the render target.
    ``abi.pack_camera`` turns the pair into a clip space row shear, so the offset stays
    constant in NDC.
    """
    frame = _whole(index, "jitter frame", 0, U32_MAX)
    reach = _number(amplitude, "jitter amplitude")
    return (f32((halton(frame + 1, HALTON_BASES[0]) * 2.0 - 1.0) * reach),
            f32((halton(frame + 1, HALTON_BASES[1]) * 2.0 - 1.0) * reach))


def temporal_sampling(state, frame_index):
    # type: (object, object) -> tuple
    """``((dx, dy), sampling_index)`` -- the per-frame inputs a frame is allowed to vary.

    Two lanes of ``ArpCamera`` are what makes one ARP frame differ from the next.
    ``jitter.xy`` is sheared into ``view_proj`` by ``abi.pack_camera``, which translates the
    whole projected image by a sub-texel offset -- deliberately constant in screen space
    rather than in depth, which is what makes it a TAA sample.  ``jitter.z`` is the frame
    index, and ``arp_r1`` rotates the GTAO spiral (``arp_ao.wgsl``'s ``cs_gtao``) and the
    DFAO hemisphere (``cs_dfao_sample``) by it.

    Both pay for themselves only when a temporal pass averages the samples they spread.
    With ``taa.enable`` false the route holds the single-sample SMAA-lite pass instead:
    nothing averages anything, and an un-averaged sub-texel translation of the entire frame
    is pure wobble.  Measured on the tier D cherry at 700x700, two renders of one unchanged
    configuration moved 17.6% of their texels with the default amplitude of one texel, and
    4.9% remained after the shear alone was zeroed -- that remainder being the two ``arp_r1``
    rotations the AO passes drive off the same lane.

    So a frame no temporal pass consumes samples index ``0`` with no offset and draws a
    still.  This freezes the sampling *phase*, not the frame: geometry, camera, materials and
    every ARP target are still rebuilt on every render, so moving the camera, the light, or
    any switch changes the picture exactly as it did before.  ``taa.enable`` true keeps the
    sequence untouched.

    While TAA is on the phase is the caller's sampling clock, and the pipeline owns that:
    ``pipeline.sampling_index`` answers the position in the sequences the frame about to be
    built must take -- the clock's current value when the frame continues an accumulation,
    and ``0`` when one of the pipeline's invalidation reasons is about to fire, because the
    frame that clears the history is also the first sample of the accumulation that
    replaces it.  ``pipeline._sync_state`` clears the accumulation on every invalidation
    reason it names -- a content, scene or camera revision, a parameter change, a resize or
    a caller request -- and zeroes ``_history_frames``; ``RESET_ACTIONS`` decides only which
    of those also drop a stage cache; ``_advance_history`` counts the samples back up
    against the convergence budget and zeroes the clock with them on a restart; ``reset``
    and ``set_extent`` zero both directly.  Every accumulation therefore opens on the first
    term, which is what makes a reopened, re-applied, resized or camera-jumped entry the
    same picture as a fresh one at the same point in its accumulation.  The seam asks for
    the phase before it packs the camera block -- the shear is inside ``view_proj`` and the
    index inside ``jitter.z`` by then -- and it passes the global counter only for a
    pipeline that predates the clock door, which keeps the seam stand-ins' answers.  The
    convergence countdown and the sampling phase used to be two clocks that separated on
    every invalidation, including the camera move that keeps every cache; they are one
    clock now, read at two moments of the same frame.

    ``state`` is a normalized ARP state dict.  A missing key falls back to the table default
    so a caller that hands over a partial dict gets the answer the panel would draw.
    """
    frame = _whole(frame_index, "frame index", 0, U32_MAX)
    temporal = _state_value(state, "taa.enable")
    if not bool(temporal):
        return ((0.0, 0.0), 0)
    amplitude = _number(_state_value(state, "taa.jitter"), "taa.jitter")
    return (jitter_sequence(frame, amplitude), frame)


def _state_value(state, name):
    # type: (object, str) -> object
    """``state[name]``, or ``params.default(name)`` when the caller carries no such key.

    Deliberately not ``state.get(name) or default``: ``False`` and ``0.0`` are answers, and a
    switch that is off is exactly the case this helper exists to read.
    """
    getter = getattr(state, "get", None)
    if callable(getter):
        value = getter(name)
        if value is not None:
            return value
    return params.default(name)


def mip_chain_size(width, height):
    # type: (object, object) -> int
    """How many mips a ``width`` x ``height`` target has: ``textureNumLevels``.

    ``floor(log2(max(w, h))) + 1``, the same rule WebGPU uses when it clamps a
    requested mip count, so this is the number a min-max build loop iterates and the
    allocation size a view cache keys on.  Contract section 5.1 states the count as
    ``ceil(log2(max(w, h)))``; the two agree for every size that is not an exact power
    of two, and at a power of two this one is the extra level that reaches the final
    reduction -- 1x1 for a square power of two, the last level the device allows
    otherwise.  A caller that wants the literal section 5.1 number subtracts one there.
    """
    wide = _whole(width, "mip width", 1, U32_MAX)
    high = _whole(height, "mip height", 1, U32_MAX)
    longest = max(wide, high)
    levels = int(math.floor(math.log(longest, 2.0))) + 1
    # math.log of an exact power of two can land a hair below the integer; correct
    # with the integer test rather than a tolerance so the answer is stable.
    while levels > 1 and (1 << (levels - 1)) > longest:
        levels -= 1
    while (1 << levels) <= longest and levels < MAX_MIP_LANES:
        levels += 1
    return levels


# ---------------------------------------------------------------------------
# Visibility ids
# ---------------------------------------------------------------------------


def _pixel(pixel):
    # type: (object) -> tuple
    parts = _sequence(pixel, "pixel")
    if len(parts) == 3:
        parts = parts[:2]
    if len(parts) != 2:
        _refuse("pixel", pixel, "an x y pair")
    return tuple(_number(part, "pixel component") for part in parts)


def visibility_clear_value():
    # type: () -> tuple
    """The clear colour of the visibility target: four zeroes, i.e. sky.

    ``w`` is the coverage bit, so a cleared texel is a miss whatever ``x`` and ``y``
    hold; keeping them zero means a pass that ignores the warning still reads draw 0
    primitive 0 rather than an arbitrary row of the draw table.
    """
    return (ARP_MISS, ARP_MISS, ARP_MISS, COVERAGE_MISS)


def pack_visibility(draw_id, prim_id, node, coverage=COVERAGE_HIT):
    # type: (object, object, object, object) -> tuple
    """The four ``u32`` words one covered texel holds, in ``x y z w`` order.

    ``draw_id`` indexes ``arp_draw_word`` (16 words per ``ArpDraw`` row) and is
    ``ARP_GROUND_ID`` for the analytic plane; ``prim_id`` is the primitive index in
    the *merged* buffer, which is ``abi.pack_draw_table``'s ``prim_base`` offset plus
    the range local index; ``node`` is the ``ArpDraw.node`` value and therefore
    signed, so it is written as its two's complement bits -- the same bits the shader
    re-reads as ``i32``.  ``coverage`` defaults to a hit because a caller that packs a
    texel has one; ``COVERAGE_MISS`` is what a clear writes.
    """
    words = (
        _whole(draw_id, "draw id", 0, U32_MAX),
        _whole(prim_id, "primitive id", 0, U32_MAX),
        _whole(node, "node id", I32_MIN, I32_MAX) & U32_MAX,
        _whole(coverage, "coverage", 0, U32_MAX),
    )
    return words


def unpack_visibility(rgba):
    # type: (object) -> tuple
    """``(draw_id, prim_id, node, hit)`` for one visibility texel.

    The inverse of ``pack_visibility``: ``node`` comes back signed, and the fourth
    value is the coverage flag ``arp_is_hit`` tests, which is the only field a caller
    may branch on before reading the other three.  A ground texel is
    ``hit and draw_id == ARP_GROUND_ID``; ``is_ground`` says so in one call.
    """
    parts = _words(rgba)
    return (parts[0], parts[1], _signed(parts[2]), parts[3] != COVERAGE_MISS)


def visibility_bytes(rgba):
    # type: (object) -> bytes
    """One texel as the 16 bytes a ``vec4<u32>`` uniform or storage slot holds."""
    return struct.pack(VIS_FORMAT, *_words(rgba))


def is_hit(rgba):
    # type: (object) -> bool
    """Whether a texel was written, i.e. the ``w > 0`` of ``arp_is_hit``."""
    return _words(rgba)[3] != COVERAGE_MISS


def is_ground(rgba):
    # type: (object) -> bool
    """Whether a texel is the analytic plane, i.e. ``arp_is_ground``."""
    parts = _words(rgba)
    return parts[3] != COVERAGE_MISS and parts[0] == ARP_GROUND_ID


def _words(value):
    # type: (object) -> tuple
    """``value`` as four ``u32`` words: a texel, a 4 tuple, or the 16 readback bytes.

    Accepting the byte form keeps ``unpack_visibility`` usable on a buffer a host has
    just read back, where the texel arrives as ``bytes`` and not as four numbers.
    """
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        if len(raw) != VIS_BYTES:
            _refuse("visibility texel", value, "%d bytes" % VIS_BYTES)
        parts = struct.unpack(VIS_FORMAT, raw)
    else:
        parts = _sequence(value, "visibility texel")
        if len(parts) != VIS_WORDS:
            _refuse("visibility texel", value, "%d words" % VIS_WORDS)
    return tuple(_whole(part, "visibility word", 0, U32_MAX) for part in parts)


def _signed(word):
    # type: (int) -> int
    """A ``u32`` channel read back as the ``i32`` ``ArpDraw.node`` was written as."""
    value = word & U32_MAX
    return value - (1 << 32) if value > I32_MAX else value


# ---------------------------------------------------------------------------
# Vectors and light volumes
# ---------------------------------------------------------------------------


def _direction(value):
    # type: (object) -> tuple
    """A unit ``xyz`` triple, refusing a vector too short to point anywhere."""
    parts = _point(value, "direction")
    length = math.sqrt(sum(part * part for part in parts))
    if length < 1.0e-6:
        _refuse("direction", value, "a non zero vector")
    return tuple(part / length for part in parts)


def _point(value, what):
    # type: (object, str) -> tuple
    parts = _sequence(value, what)
    if len(parts) != 3:
        _refuse(what, value, "three numbers")
    return tuple(_number(part, what + " component") for part in parts)


def aabb_center_radius(aabb):
    # type: (object) -> tuple
    """``(center, radius)`` of an axis aligned box, as ``(cx, cy, cz)`` and a float.

    ``aabb`` is the ``((minx, miny, minz), (maxx, maxy, maxz))`` pair the scene
    reports, or the same six numbers flat.  The radius is the circumsphere, which is
    what a Hi-Z or shadow extent needs; an empty box gets ``1.0`` rather than zero so
    a caller cannot divide by it -- the same floor ``camera_util.bounds_center_radius``
    uses, kept so a host side cull and a shader side cull agree.
    """
    parts = _sequence(aabb, "aabb")
    if len(parts) == 6:
        lo = tuple(_number(part, "aabb minimum") for part in parts[:3])
        hi = tuple(_number(part, "aabb maximum") for part in parts[3:])
    elif len(parts) == 2:
        lo = _point(parts[0], "aabb minimum")
        hi = _point(parts[1], "aabb maximum")
    else:
        _refuse("aabb", aabb, "two corners or six numbers")
        lo = (0.0, 0.0, 0.0)
        hi = (0.0, 0.0, 0.0)
    for axis in range(3):
        if hi[axis] < lo[axis]:
            _refuse("aabb", aabb, "maximum at or above minimum on every axis")
    center = tuple((lo[axis] + hi[axis]) * 0.5 for axis in range(3))
    span = tuple(hi[axis] - lo[axis] for axis in range(3))
    radius = math.sqrt(sum(part * part for part in span)) * 0.5
    if radius <= 0.0:
        radius = 1.0
    return center, radius
