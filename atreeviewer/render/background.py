"""Analytic CPU model of the sky/ground gradient (contract 4.3).

Single source of truth for what the sky/ground ramp must be for a given camera,
shared by the CLI frame statistics, the render acceptance tests and the harness.
``atreeviewer/render/shaders/background.wgsl`` is the pixel side of the same formula;
every number produced here has to round-trip to that shader within the test LSB
tolerance, otherwise the reference model and the renderer disagree.

The ramp is the one ImprovedAOBaker's preview draws (``BG_WGSL.fs_main``): the colour
at a pixel comes from the *elevation of that pixel's world space view ray* above the
world horizon,

    t = clamp(dot(normalize(ray_world), up) * 0.5 + 0.5, 0, 1)

so the gradient is an angle, not a screen position. The horizon is where ``t == 0.5``;
orbiting swings the ramp around it, looking down pushes the whole frame toward the
ground colour and looking up toward the sky colour, camera roll swings it sideways, and
how fast the ramp runs across the frame is set by the field of view, because a wider
frustum reaches a higher elevation at the same device coordinate.

``ray_world`` is never needed explicitly. The view matrix's rotation block is
orthonormal, so the dot product with world up can be taken in camera space, where the
ray through device coordinate ``(x, y)`` is

    ray_cam = (x / proj[0][0], y / proj[1][1], -1)

and world up in camera space is column 1 of the view matrix. The shader writes that
pair as ``ray_cam * proj[0][0] * proj[1][1]``, which is a positive multiple of the same
direction and therefore the same normalised ray, which keeps it free of divisions.

With ``view`` and ``proj`` left at the identity the model describes the frame a fresh
renderer draws, which is the pose every "no camera" caller means. That pose is a 90 by
90 degree frustum, so it reads ``t = 0.5 + 0.5 * ndc_y / sqrt(1 + ndc_y * ndc_y)`` down
the centre column: ``[168, 175, 182]`` at the top row, the arithmetic midpoint
``[116, 128, 139]`` on the horizon and ``[65, 82, 97]`` at the bottom. This is where the
elevation model differs from the band model it replaces: no finite field of view puts
the frame edge at the zenith, so the literal ``#bdc3c7`` and ``#2c3e50`` endpoints are
the constants of the mix rather than bytes a level pose reaches.

That picture spans 145 red bytes, and a viewport column only crosses about fifty of
them, so the analytic ramp posterises into bands: rows that hold one flat colour across
the whole width, with a hard edge where the next byte begins. ``expected_bytes`` is the
map the shader actually paints, which is that ramp plus one step of interleaved gradient
noise (contract 10.40). The noise depends on the pixel alone -- no time, no seed -- so the
frame stays reproducible and a signature still identifies a picture, and it is symmetric,
so row medians, endpoints and frame means are the analytic numbers. Compare a readback byte
for byte against ``expected_bytes``; use ``expected_pixels`` only where the ramp itself,
rather than the store, is the thing under test.

Both whole frame maps are memoed (``cache_stats``, ``clear_caches``), because the model is
pure and a caller that grades several frames from one pose asks for the identical map every
time. A memo hit returns the same array object, so treat these outputs as read only; see
:data:`_EXPECTED_CACHE_ITEMS` for the limits and what one entry costs.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any, Dict, List, Tuple

import numpy as np

SKY_TOP = (189, 195, 199)
GROUND_BOTTOM = (44, 62, 80)

#: The dither's amplitude, in 8 bit display steps. One step peak to peak means a pixel
#: sits half a step above or half a step below the analytic ramp, which is exactly the
#: amount an 8 bit store needs to be able to land on either of the two bytes the banding
#: alternated between. More than this and the noise itself becomes the picture.
DITHER_STEP = 1.0

#: Interleaved gradient noise (Jorge Jimenez's ``IGN``), the two coefficients
#: ``background.wgsl`` multiplies the pixel position by. The model carries them so the
#: noise the CPU predicts is the noise the GPU paints; a gate compares both ends.
IGN_A = 0.06711056
IGN_B = 0.00583715
IGN_SCALE = 52.9829189

#: Every function here is a pure function of its arguments, and the two whole frame maps
#: are called often enough to matter: :meth:`HeadlessController._frame_stats` grades a
#: presented frame with :func:`expected_bytes`, ``cli/_stub_renderer`` paints its
#: background with it, and ``tools/visual_acceptance`` compares each captured frame against
#: it. At 1280x720 that measured 105 ms of numpy per call (56 ms for the ray field, 13 ms
#: for the noise table, the rest the byte mix), almost all of it float64 temporaries across
#: 921,600 pixels. So the last few results are kept. The limits are small because the maps
#: are big: one 1920x1080 byte map is 50 MB, which is why two entries is the ceiling and why
#: a map over :data:`_CACHE_MAX_BYTES` is computed fresh rather than parked in RAM.
#:
#: A hit hands back the *same array object*, so a caller must treat it as read only. That is
#: the convention :meth:`ViewerRenderer.read_pixels` already uses for its own memo, and it is
#: what every caller here does: each one reduces, rounds or downcasts the map rather than
#: writing into it.
_EXPECTED_CACHE_ITEMS = 2
_DITHER_CACHE_ITEMS = 4
_CACHE_MAX_BYTES = 64 * 1024 * 1024
_expected_cache: "OrderedDict" = OrderedDict()
_dither_cache: "OrderedDict" = OrderedDict()
#: Process wide hit/miss tally, so a gate can say the memo was exercised rather than infer it
#: from a wall time on shared hardware.
_cache_counts = {"expected_hits": 0, "expected_misses": 0,
                 "dither_hits": 0, "dither_misses": 0}


def _cache_put(cache: "OrderedDict", key: Any, value: Any, limit: int) -> None:
    """Store one memo entry, evicting the least recently used above the limit."""
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > limit:
        cache.popitem(last=False)


def _pose_key(view: Any, proj: Any) -> Tuple[bytes, bytes]:
    """Content key for a view/projection pair, in the form the model reads it.

    :func:`ray_basis` upcasts both matrices to float64 and reshapes each to 4x4, so the
    float64 bytes of a pair *are* its whole observable input: a float32 view and the float64
    view beside it agree on the key because they agree on every value the ramp uses, and two
    poses that differ by one bit differ here too. ``None`` is keyed as the identity matrix
    :func:`expected_pixels` substitutes for it, so the two spellings of "no camera" share one
    entry -- which is only honest because they compute the same map.
    """
    parts: List[bytes] = []
    for matrix in (view, proj):
        value = np.eye(4, dtype=np.float64) if matrix is None else matrix
        parts.append(np.ascontiguousarray(value, np.float64).tobytes())
    return (parts[0], parts[1])


def dither_offsets(height, width):
    """The ``(height, width)`` offset the shader adds, in byte units, ``[-0.5, 0.5)``.

    Interleaved gradient noise, evaluated in float32 because that is what the fragment
    stage runs, and anchored to the pixel centre -- ``(column + 0.5, row + 0.5)`` counted
    from the top left, which is the same corner the device ``y`` of :func:`device_rows`
    counts down from. The centre is the definition rather than an assumption about the
    rasteriser: ``background.wgsl`` floors its ``@builtin(position)`` argument to the pixel
    and adds the half step back, so the number stays this one when a multisampled
    attachment moves the invocation to a sample offset, and the resolve of four equal
    samples is this offset. The noise is a function of position only: no time, no seed, so
    two renders of one camera are byte identical and a comparison of two frames stays
    meaningful.

    The table depends on nothing but the size, so it is memoed per size and a hit is the same
    array: read only, like every map this module returns.
    """
    height = int(height)
    width = int(width)
    key = (height, width)
    value = _dither_cache.get(key)
    if value is not None:
        _dither_cache.move_to_end(key)
        _cache_counts["dither_hits"] += 1
        return value
    _cache_counts["dither_misses"] += 1
    value = _compute_dither_offsets(height, width)
    if value.nbytes <= _CACHE_MAX_BYTES:
        _cache_put(_dither_cache, key, value, _DITHER_CACHE_ITEMS)
    return value


def _compute_dither_offsets(height, width) -> np.ndarray:
    """Uncached body of :func:`dither_offsets`; see that function for the contract."""
    columns = (np.arange(int(width), dtype=np.float32) + np.float32(0.5))[None, :]
    rows = (np.arange(int(height), dtype=np.float32) + np.float32(0.5))[:, None]
    dot = columns * np.float32(IGN_A) + rows * np.float32(IGN_B)
    dot = dot - np.floor(dot)
    value = dot * np.float32(IGN_SCALE)
    value = value - np.floor(value)
    return (np.asarray(value, dtype=np.float64) - 0.5) * DITHER_STEP


def expected_bytes(height, width, view=None, proj=None, dither=True):
    """The ``(height, width, 3)`` display referred byte values of a whole frame.

    The mix of the two contract 4.3 colours at the ramp's ``t``, plus the dither, before
    the rounding the 8 bit store does. This is what a byte comparison against a readback
    has to use: ``expected_pixels`` alone is the analytic ramp, and the picture the
    shader paints is that ramp with one step of noise on it.

    Pure in ``(height, width, view, proj, dither)``, and the most expensive thing here, so the
    last couple of maps are kept: a caller that grades several frames from one pose -- the
    controller's pixel evidence, the acceptance tool's per requirement checks -- gets the same
    array back instead of 105 ms of numpy again. A hit shares the object, so the map is read
    only.
    """
    height = int(height)
    width = int(width)
    dither = bool(dither)
    key = (height, width, dither) + _pose_key(view, proj)
    value = _expected_cache.get(key)
    if value is not None:
        _expected_cache.move_to_end(key)
        _cache_counts["expected_hits"] += 1
        return value
    _cache_counts["expected_misses"] += 1
    value = _compute_expected_bytes(height, width, view, proj, dither)
    if value.nbytes <= _CACHE_MAX_BYTES:
        _cache_put(_expected_cache, key, value, _EXPECTED_CACHE_ITEMS)
    return value


def _compute_expected_bytes(height, width, view, proj, dither) -> np.ndarray:
    """Uncached body of :func:`expected_bytes`; see that function for the contract."""
    t = expected_pixels(height, width, view, proj)
    sky = np.asarray(SKY_TOP, dtype=np.float64)
    ground = np.asarray(GROUND_BOTTOM, dtype=np.float64)
    rgb = ground[None, None, :] + (sky - ground)[None, None, :] * t[..., None]
    if dither:
        rgb = rgb + dither_offsets(height, width)[..., None]
    return rgb


def cache_stats() -> Dict[str, Any]:
    """What the two whole frame memos currently hold, for a test or a report.

    The counters are process totals and :func:`clear_caches` does not reset them, so a zero
    reads "nothing has asked this model in this process" rather than "this caller missed". A
    gate should compare deltas across its own calls, which is what the suite does.
    """
    return {
        "expected_entries": len(_expected_cache),
        "expected_limit": _EXPECTED_CACHE_ITEMS,
        "expected_bytes": sum(int(v.nbytes) for v in _expected_cache.values()),
        "expected_hits": _cache_counts["expected_hits"],
        "expected_misses": _cache_counts["expected_misses"],
        "dither_entries": len(_dither_cache),
        "dither_limit": _DITHER_CACHE_ITEMS,
        "dither_bytes": sum(int(v.nbytes) for v in _dither_cache.values()),
        "dither_hits": _cache_counts["dither_hits"],
        "dither_misses": _cache_counts["dither_misses"],
    }


def clear_caches() -> None:
    """Drop both whole frame memos. Public because a test needs the cold path on demand."""
    _expected_cache.clear()
    _dither_cache.clear()


def device_rows(height):
    """The ``(height,)`` device y of every row centre, top row first."""
    rows = np.arange(int(height), dtype=np.float64)
    return 1.0 - (2.0 * rows + 1.0) / float(max(int(height), 1))


def device_columns(width):
    """The ``(width,)`` device x of every column centre, left column first.

    Rows and columns flip differently: image row 0 is the top of the frame, which is
    device y ``+1``, while image column 0 is the left edge, which is device x ``-1``.
    """
    cols = np.arange(int(width), dtype=np.float64)
    return (2.0 * cols + 1.0) / float(max(int(width), 1)) - 1.0


def ray_basis(view, proj):
    """Return ``(up_cam, px, py)`` for a view/projection pair.

    ``up_cam`` is the unit world up axis expressed in camera axes, which is column 1 of
    the view matrix; a view with zero roll has it on the screen's vertical axis.
    ``px`` and ``py`` are the projection's clip scales, so the ray through device
    ``(x, y)`` runs along ``(x / px, y / py, -1)``.
    """
    v = np.asarray(view, dtype=np.float64).reshape(4, 4)
    p = np.asarray(proj, dtype=np.float64).reshape(4, 4)
    up = np.array([v[0, 1], v[1, 1], v[2, 1]], dtype=np.float64)
    length = float(np.linalg.norm(up))
    if length < 1.0e-6:
        up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    else:
        up = up / length
    return up, float(p[0, 0]), float(p[1, 1])


def horizon_ndc_y(view, proj):
    """The device y of the world horizon on the centre column, for a zero roll view.

    The centre column ray is ``(0, y / py, -1)``, and its elevation is zero where
    ``up_cam.y * y / py - up_cam.z == 0``, so ``y = up_cam.z * py / up_cam.y``. Zero for
    a level view, positive looking down, negative looking up. The band model this
    replaces put the whole ramp one screen unit wide around this line; the elevation
    model uses it as the ray equation does anyway, and it is kept because the horizon
    slide is the behaviour the acceptance gates point at.
    """
    up, _px, py = ray_basis(view, proj)
    if abs(up[1]) > 1.0e-6:
        return up[2] * py / up[1]
    return 0.0


def expected_t(height, view=None, proj=None, width=None, column=None):
    """The ``t`` the shader produces for one column, top row first.

    ``view``/``proj`` default to the identity, the pose of a renderer that was never
    given a camera. ``column`` selects the device x to sample, defaulting to the centre
    column, which is what every row-wise gate reads; unlike the band model the ramp now
    varies across the width, because the corner rays are further from the horizon than
    the centre rays are, so a caller that grades off centre columns has to say so.
    """
    v = np.eye(4) if view is None else view
    p = np.eye(4) if proj is None else proj
    up, px, py = ray_basis(v, p)
    ndc_y = device_rows(height)
    ndc_x = 0.0
    if column is not None:
        ndc_x = float(device_columns(int(width) if width else 1)[int(column)])
    elif width:
        ndc_x = float(device_columns(int(width))[int(width) // 2])
    # ray_cam * px * py, a positive multiple of (x / px, y / py, -1) for the
    # positive clip scales this projection always produces.
    ray = np.stack(
        (np.full(ndc_y.shape, ndc_x * py), ndc_y * px, -np.full(ndc_y.shape, px * py)),
        axis=1,
    )
    length = np.linalg.norm(ray, axis=1)
    elev = np.where(length > 1.0e-9, ray.dot(up) / np.maximum(length, 1.0e-9), 0.0)
    return np.clip(0.5 + 0.5 * elev, 0.0, 1.0)


def expected_pixels(height, width, view=None, proj=None):
    """The ``(height, width)`` ``t`` map of a whole frame, for off centre grading."""
    v = np.eye(4) if view is None else view
    p = np.eye(4) if proj is None else proj
    up, px, py = ray_basis(v, p)
    ndc_y = device_rows(height)[:, None]
    ndc_x = device_columns(width)[None, :]
    ray = np.empty((int(height), int(width), 3), dtype=np.float64)
    ray[:, :, 0] = ndc_x * py
    ray[:, :, 1] = ndc_y * px
    ray[:, :, 2] = -px * py
    length = np.maximum(np.linalg.norm(ray, axis=2), 1.0e-9)
    elev = np.where(length > 1.0e-9, (ray * up[None, None, :]).sum(axis=2) / length, 0.0)
    return np.clip(0.5 + 0.5 * elev, 0.0, 1.0)


def expected_rows(height, view=None, proj=None, width=None, column=None):
    """The ``(height, 3)`` rounded byte values of one column, top row first."""
    t = expected_t(height, view, proj, width, column)[:, None]
    sky = np.asarray(SKY_TOP, dtype=np.float64)
    ground = np.asarray(GROUND_BOTTOM, dtype=np.float64)
    return np.round(ground[None, :] * (1.0 - t) + sky[None, :] * t)
