"""The ARP shadow map stage (owner dev4).

What this module owns
---------------------

The shadow attachments and everything that has to be true about them: the light
volume, the adaptive bias that falls out of it, the three filter variants, the
moment blur, and the rule that a frame whose light and scene have not changed does
not redraw the map at all. ``shaders/arp_shadow.wgsl`` is the GPU half of the same
contract; ``shaders/arp_lib_shadow_paint.wgsl`` is what a shading pass includes to sample
the result, and it is the reason the bias numbers packed here have to agree with the
bias the library reads.

Nothing here runs while ARP is off, and nothing here allocates while
``shadow.enable`` is false: the first texture is created by the first
:meth:`ShadowStage.materialise` or :meth:`ShadowStage.paint` call. That is what makes
"off costs nothing" an assertable property instead of an intention.

Attachments
-----------

SPEC section 5.1 says ``context.py`` (dev6) names the textures, and the shading pass binds
*dev6's* view -- ``raster.py``'s group 3 binds ``targets.shadow_depth_view`` -- so dev6's
attachment decides the edge this stage paints: :meth:`ShadowStage.map_edge` reads it off the
frame's own targets and :meth:`ShadowStage._adopt` takes the texture over. When the frame has
no attachment to offer -- a test, an early integration -- the stage allocates its own set at
``shadow.resolution`` and publishes it through :meth:`ShadowStage.views`, so a frame has
exactly one owner per attachment and the shadow map does not depend on another agent landing
first.

The order is not a courtesy. A map painted at an edge other than the sampled attachment's is
two textures for one shadow: the stage's, which nobody binds, and the frame's, which nobody
wrote. An unwritten depth32float answers "closer to the lamp than you" for every receiver, so
the frame does not go back to unshadowed, it goes fully shadowed -- CONTRACT section 10.101's
"an absent map must not carry the opposite number", arrived at from the other direction.

Geometry
--------

The caster list is ``ctx.draws``: dev2's merged vertex buffer, merged index buffer and
``ArpDraw`` table, range by range, with the same ``DrawParams`` row the visibility pass
rasterises. ARP has one geometry source, so a shadow cannot disagree with what is on
screen. The stage only reads that set and reaches every field through ``getattr``, so a
stand-in object in a test works unchanged; the one convention worth naming is
``draw_indexed(..., base_vertex=record.vertex_base)``, which is how a merged buffer
whose indices were copied verbatim from each geometry still addresses the right
attribute records.

CPU timings
-----------

wgpu-py does expose timestamp queries on this wheel -- ``render/gpu_time.py`` runs a
real set on a device of its own -- but not on the device this pass draws with. The
process-wide shared device is asked for ``device.PREFERRED_FEATURES``
(``primitive-index``, nothing else), so ``timestamp-query`` is absent and a query set
here fails validation. Every millisecond in :meth:`stats` therefore brackets Python
calls with ``time.perf_counter``: "how long the app was busy building this pass", not
"how long the GPU spent". That is the same convention ``renderer.py`` documents for
``last_frame_ms``; the device side reading the renderer publishes beside it is one
completion wait for the whole frame, and no stage adds such a number.
"""

from __future__ import annotations

import math
import os
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

import wgpu

from .context import cache_revision_of

#: The ArpShadow block is 32 float lanes / 128 bytes (``arp_abi.wgsl``). The count is a
#: constant here rather than a struct read off disk, because the buffer size has to exist
#: before any shader text is read.
ARP_SHADOW_LANES = 32
ARP_SHADOW_BLOCK_SIZE = ARP_SHADOW_LANES * 4

#: One ``ArpDraw`` record: 16 u32 lanes / 64 bytes, and one ``DrawParams`` row: 128 bytes,
#: of which this pass reads only the four columns of the object -> world matrix.
ARP_DRAW_RECORD_SIZE = 64
ARP_DRAW_PARAMS_SIZE = 128

#: ``params.py`` gives ``shadow.resolution`` this default; restated so a caller with no
#: normalised state yet still gets the shipped map size.
DEFAULT_SHADOW_RESOLUTION = 2048

#: ``params.py`` gives ``shadow.radius`` this default; restated here for the same reason
#: :data:`DEFAULT_SHADOW_RESOLUTION` exists, so a caller with no normalised state yet gets the
#: shipped penumbra and not the one before it.
#:
#: It used to be 1.6, and 1.6 was too small to be a default. Measured on the reference bake at
#: the acceptance framing (1280x720, mesh arm, 146 leaves, ``ground.enable=true``,
#: ``taa.enable=false``, ``shadow.resolution`` 2048, so :data:`SHADOW_RADIUS_REF` makes the
#: kernel exactly the published number), the ground shadow's 25..75 per cent ramp was
#:
#:   radius  0.0   1.6    2.4    3.0    4.0    8.0
#:   width   1.86  2.63   2.98   3.11   3.26   3.60  screen pixels
#:   band   12.45 15.04  15.95  16.24  16.87  18.26  per cent of the ground box
#:   edge   4.043 3.356  3.255  3.215  3.168  3.110  (whole-frame edge energy)
#:
#: strictly monotone in every one of the three columns, and visible in the same order: at 0 the
#: shadow is a binary cut-out whose small far clusters stair-step at the map's own resolution;
#: at 1.6 the stair-stepping is only mostly gone and the boundary is still a line rather than a
#: rim; at 3.0 every cluster has a soft rim and the branch-shaped streaks inside the mass are
#: still readable; at 4.0 the small clusters start merging into one wash; at 8.0 -- the published
#: ceiling -- the internal structure is gone and the shadow reads as a blur with a tree on top.
#:
#: 3.0 is picked from that ladder, not fitted to one picture: it is the smallest published step
#: at which no part of the ground shadow still reads as a hard cut-out, it leaves three whole
#: steps of headroom below it and fifty above it on the 0.0..8.0 slider, and 1.6 was already
#: inside the regime the row's own description warns about ("Zero makes a hard edged mask, which
#: shows the map resolution as stair-stepping") -- a default that sits near the stop whose defect
#: the stop is named for is not a default, it is the hard mask with a nudge applied.
DEFAULT_SHADOW_RADIUS = 3.0

#: The allocation range a map edge is honoured at. ``params.py`` only ever offers the four
#: choices ``(512, 1024, 2048, 4096)``, so the bounds exist for the caller that names a size
#: directly -- an allocation case, a validation entry, a state table from another build. The
#: floor is the smallest map a filter tap still lands inside; the ceiling is the largest depth
#: attachment of this shape a session should be holding per cache key.
SHADOW_EDGE_FLOOR = 16
SHADOW_EDGE_CEILING = 16384

#: The tap counts ``params.py`` allows for ``shadow.samples``. A variant is compiled per
#: pair, so this tuple bounds the pipeline cache in normal use.
SHADOW_TAP_CHOICES = (4, 8, 16, 32)

#: Modes by name and by code. ``params.SHADOW_MODE_CODE`` is the table; this module keeps
#: its own copy of the codes because the codes are also WGSL constants in arp_abi.wgsl and
#: a stage that needs a number must not need the parameter panel to get it.
SHADOW_MODES = ("pcf", "pcss", "vsm")
SHADOW_MODE_CODE = {"pcf": 0, "pcss": 1, "vsm": 2}
ARP_SHADOW_PCF = 0
ARP_SHADOW_PCSS = 1
ARP_SHADOW_VSM = 2

#: Formats, from SPEC section 5.1. The moment map is rg16float because that is the only
#: two channel float format a filter result survives in as a render target; naga refuses
#: rg16float as a *storage* format, which is why the blur is a render pass and not compute.
DEPTH_FORMAT = str(wgpu.TextureFormat.depth32float)
MOMENT_FORMAT = str(wgpu.TextureFormat.rg16float)
#: The scalar field every readback lands in. r32float because a depth32float texture has no
#: COPY_SRC in WebGPU, so the map's contents can only reach the CPU through a compute pass
#: that writes a format which can be copied.
FIELD_FORMAT = str(wgpu.TextureFormat.r32float)

#: The shader name and its include chain, fixed by SPEC section 14. arp_abi is prefixed by
#: the loader, not listed here.
SHADER_NAME = "arp_shadow"
SHADER_INCLUDES = ("arp_lib_shadow_paint",)
SHADER_ENTRY_GEOMETRY = "vs_shadow_geometry"
SHADER_ENTRY_DEPTH = "fs_shadow_depth"
SHADER_ENTRY_MOMENTS = "fs_shadow_moments"
SHADER_ENTRY_FULLSCREEN = "vs_shadow_fullscreen"
SHADER_ENTRY_BLUR = "fs_shadow_blur"
SHADER_ENTRY_COPY = "cs_shadow_copy"
SHADER_ENTRY_ACNE = "cs_shadow_acne"
SHADER_ENTRY_PROBE = "cs_shadow_probe"

#: The two module constants :func:`set_variant_constants` folds. They are named here
#: because the substitution has to match the source exactly: a renamed constant in the
#: shader must fail loudly rather than quietly compile the pcf variant a second time.
VARIANT_FILTER = "ARP_SHADOW_FILTER"
VARIANT_TAPS = "ARP_SHADOW_TAPS"

#: Scratch slots kept for the passes that are not drawing geometry: the two blur axes,
#: the depth copy, the acne map and the filter probe. Slot 0..4 hold their constants and
#: slot 5 onward holds one draw record index each, so one uniform buffer and one bind group
#: serve every pass of a paint.
SHADOW_CONST_SLOTS = 5

#: Beyond this many caster ranges the pass stops drawing and says so in ``notes()``. The
#: per draw scratch is 16 bytes of payload at the device's uniform alignment, so the cap
#: bounds the buffer at a few megabytes on the most generous alignment.
MAX_SHADOW_DRAWS = 65536

#: The compute workgroup edge, mirroring ``@workgroup_size(8, 8, 1)`` in arp_shadow.wgsl.
SHADOW_WORKGROUP = 8

#: The edge of the two stand-in textures that fill a binding lane a pass never reads. One
#: workgroup wide, so the allocation is a rounding error next to the map itself.
DUMMY_SIZE = 8

_SHADER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "shaders")
)

#: Field order of ``ArpShadow`` in arp_abi.wgsl. A test parses the shader and compares
#: this tuple against it, which is what stops a lane move there from silently shifting a
#: pack done here.
ARP_SHADOW_FIELDS = ("light_view_proj", "texel", "fade", "bias", "spare")


class ShadowStageError(RuntimeError):
    """A shadow stage request that cannot be honoured, in one ASCII line."""


def one_line(message: Any) -> str:
    """``message`` as a single printable ASCII line (SPEC section 6.2 rule)."""
    text = str(message)
    kept = []
    for char in text:
        if char in "\r\n\t":
            kept.append(" ")
        elif 0x20 <= ord(char) <= 0x7E:
            kept.append(char)
    return " ".join("".join(kept).split())


# ---------------------------------------------------------------------------
# CPU mirror of the light volume math in arp_lib_shadow_paint.wgsl
# ---------------------------------------------------------------------------
#
# Every function below has a named twin in the library and the same arithmetic. The
# duplication is the point: ArpShadow.light_view_proj is built here, and a shading pass
# that re-derives any part of it in WGSL would put two answers in one frame. The tests in
# tests/test_advrender_shadow.py run these functions without a device, which is also how
# the light direction assertion is analytic rather than a screenshot comparison.


def _float3(value: Sequence[float]) -> Tuple[float, float, float]:
    parts = [float(v) for v in list(value)[:3]]
    while len(parts) < 3:
        parts.append(0.0)
    return (parts[0], parts[1], parts[2])


def normalize3(value: Sequence[float]) -> Tuple[float, float, float]:
    """``value``'s first three components as a unit vector, or an error naming them.

    A zero direction is refused rather than defaulted: the light direction is a user knob
    and a silent (0, 0, 1) would move a shadow nobody asked for.
    """
    parts = _float3(value)
    length = math.sqrt(parts[0] * parts[0] + parts[1] * parts[1] + parts[2] * parts[2])
    if length <= 0.0 or not math.isfinite(length):
        raise ShadowStageError("light direction %s has no length" % (parts,))
    return (parts[0] / length, parts[1] / length, parts[2] / length)


def cross(a: Sequence[float], b: Sequence[float]) -> Tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def dot3(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def hint_axis(n: Sequence[float]) -> Tuple[float, float, float]:
    """Mirror of ``arp_shadow_hint_axis``: the axis least aligned with ``n``."""
    axis = [abs(float(v)) for v in _float3(n)]
    if axis[0] <= axis[1] and axis[0] <= axis[2]:
        return (1.0, 0.0, 0.0)
    if axis[1] <= axis[2]:
        return (0.0, 1.0, 0.0)
    return (0.0, 0.0, 1.0)


def light_basis(light_dir: Sequence[float]) -> List[Tuple[float, float, float]]:
    """Mirror of ``arp_shadow_light_basis``: the rows ``(right, up, back)``.

    ``light_dir`` is the surface -> light direction, so the light looks along
    ``-light_dir`` and ``back`` is ``light_dir`` itself. Three rows rather than an array so
    a caller can read the axis it wants, and the handedness follows the axis pick instead
    of the input, which is what stops a light crossing a pole rolling the map by 180
    degrees between two frames.
    """
    back = normalize3(light_dir)
    right = normalize3(cross(hint_axis(back), back))
    up = cross(back, right)
    return [right, up, back]


def ortho(extent: float, near: float, far: float) -> np.ndarray:
    """Mirror of ``arp_shadow_ortho``: a row major 4x4 acting on column vectors.

    ``near`` and ``far`` are light axis coordinates of the volume's two walls, measured from
    the volume centre along the light direction -- which GROWS toward the light, so the wall
    the light reaches first has the larger value and ``near > far`` is required. A caller
    that gets the pair backwards is refused rather than silently mirrored, because an
    inverted window depth inverts every depth compare downstream and shows up as a shadow
    on the lit side of the scene instead of as an error.

    The window depth maps ``near -> 0`` and ``far -> 1``, growing away from the light, which
    is the convention a WebGPU depth attachment stores in and the convention every filter in
    the library compares against.
    """
    half = max(float(extent), 1.0e-6)
    if not float(near) > float(far):
        raise ShadowStageError(
            "light volume walls are inverted: near %r must exceed far %r" % (near, far)
        )
    span = float(near) - float(far)
    return np.array(
        [
            [1.0 / half, 0.0, 0.0, 0.0],
            [0.0, 1.0 / half, 0.0, 0.0],
            [0.0, 0.0, -1.0 / span, float(near) / span],
            [0.0, 0.0, 0.0, 1.0],
        ],
        np.float32,
    )


def light_view_proj(
    light_dir: Sequence[float],
    center: Sequence[float],
    extent: float,
    near: Optional[float] = None,
    far: Optional[float] = None,
) -> np.ndarray:
    """Mirror of ``arp_shadow_light_matrix``: world -> shadow map clip, row major 4x4.

    The volume is a square of side ``2 * extent`` around ``center``, rotated so its +z axis
    points back at the light. ``near``/``far`` default to ``+/ - extent`` -- the light side
    wall first, per :func:`ortho` -- which centres the depth window on the scene: the wall
    the light hits first lands at window 0 and the far wall at 1.
    """
    basis = light_basis(light_dir)
    middle = _float3(center)
    reach = float(extent)
    if near is None:
        near = reach
    if far is None:
        far = -reach
    view = np.eye(4, dtype=np.float32)
    for row, axis in enumerate(basis):
        view[row, 0] = axis[0]
        view[row, 1] = axis[1]
        view[row, 2] = axis[2]
        view[row, 3] = -dot3(axis, middle)
    return ortho(reach, near, far) @ view


def _depth_row_scale(matrix: np.ndarray) -> float:
    """The magnitude of the projection's depth row: window units per world unit.

    The row is the light axis rotated into world space and scaled, and the rotation is
    orthonormal, so its length is the scale for any light direction. Reading one component
    instead -- the z of a matrix built for a light that has no z -- is how a noon sun would
    report a zero scale and every derived bias would vanish with it.
    """
    row = np.asarray(matrix, np.float64)[2, :3]
    return float(np.linalg.norm(row))


def window_per_world(matrix: np.ndarray) -> float:
    """Mirror of ``arp_shadow_window_per_world``: window depth units per world unit."""
    return _depth_row_scale(matrix)


def light_range(matrix: np.ndarray) -> Tuple[float, float]:
    """Mirror of ``arp_shadow_light_range``: the volume's ``(near, far)`` walls.

    Both are light axis coordinates measured from the WORLD origin -- the centre the volume
    was built around is inside the matrix's translation term and cannot be separated from the
    wall position -- and ``near > far`` because the axis grows toward the light. The span is
    centre independent, which is what :func:`light_distance` uses.
    """
    scale = max(_depth_row_scale(matrix), 1.0e-6)
    span = 1.0 / scale
    near = float(matrix[2, 3]) * span
    return (near, near - span)


def light_distance(matrix: np.ndarray, window: float) -> float:
    """Mirror of ``arp_shadow_light_distance``: distance from the light side wall.

    A directional light has no source point, so a penumbra ratio is taken from the near
    wall of the volume. Measuring from the volume origin instead would put the back half of
    the scene at a negative distance and invert the ratio there.
    """
    near, far = light_range(matrix)
    span = max(near - far, 1.0e-6)
    return min(max(float(window), 0.0), 1.0) * span


def project(matrix: np.ndarray, world: Sequence[float]) -> Tuple[float, float, float]:
    """Mirror of ``arp_shadow_project``: ``(u, v, window depth)`` of a world point.

    ``v`` is flipped the way every ARP attachment is read, so row 0 is the texel nearest the
    light. This is the function an analytic assertion uses to name the texel a shadow must
    have landed in.
    """
    point = np.array(_float3(world) + (1.0,), np.float32)
    clip = matrix @ point
    return (float(clip[0]) * 0.5 + 0.5, 0.5 - float(clip[1]) * 0.5, float(clip[2]))


def depth_slope(normal: Sequence[float], light_dir: Sequence[float]) -> float:
    """Mirror of ``arp_shadow_depth_slope``: texels of depth travel per texel across."""
    n = normalize3(normal)
    l = normalize3(light_dir)
    ndl = abs(dot3(n, l))
    side = math.sqrt(max(1.0 - ndl * ndl, 0.0))
    return side / max(ndl, 1.0e-4)


def pack_shadow(
    matrix: np.ndarray,
    resolution: int,
    fade: Sequence[float],
    bias: Sequence[float],
) -> np.ndarray:
    """Pack the 32 lane ArpShadow block, in the lane order ``arp_abi.wgsl`` documents.

    The matrix goes in column major, which is ``.T.reshape(-1)`` for a row major numpy
    array -- the same move ``geometry.pack_frame_uniform`` makes for its two matrices, so a
    reader who knows one knows the other. Lanes 28..31 stay zero: ``spare`` is where a
    cascade table would live one day and nothing may read it yet.
    """
    res = max(int(resolution), 1)
    array = np.asarray(matrix, np.float32)
    if array.shape != (4, 4):
        raise ShadowStageError("light_view_proj must be a 4x4 matrix")
    block = np.zeros(ARP_SHADOW_LANES, np.float32)
    block[0:16] = array.T.reshape(-1)
    block[16] = 1.0 / float(res)
    block[17] = 1.0 / float(res)
    block[18] = float(res)
    block[19] = 0.0
    fade_pair = [float(v) for v in list(fade)[:2]]
    while len(fade_pair) < 2:
        fade_pair.append(1.0)
    block[20] = fade_pair[0]
    block[21] = fade_pair[1]
    block[22] = 0.0
    block[23] = 0.0
    terms = [float(v) for v in list(bias)[:4]]
    while len(terms) < 4:
        terms.append(0.0)
    block[24:28] = terms[:4]
    return block


#: The smallest depth bias this stage will pack, in map texels. See
#: :class:`ShadowVolume`: the compare the filter makes is per texel, so a bias under one texel
#: cannot bridge the rasterisation error it is meant to cover, and a knob that cannot do its
#: job has to say so rather than look like a setting with no effect. A floor and not a band:
#: ``shadow.bias`` keeps running all the way to the parameter ceiling, which is the property
#: ``tests/test_advrender_acceptance.py`` measures as a monotone frame mean.
SHADOW_BIAS_TEXEL_FLOOR = 1.0

#: The bias range a shadow is expected to live in, in map texels, quoted by ``stats()`` and by
#: the note that fires when the packed bias leaves it. Below the low end the floor of
#: :data:`SHADOW_BIAS_TEXEL_FLOOR` bounds, so the compare is one texel of map error and nothing
#: the knob asked for; above the high end the compare is a slab of depth wider than the map's own
#: quantisation error, which is what lets a receiver the light has not reached answer "lit" behind
#: a caster -- and on a floor plane that reads as the shadow's near edge retreating, so the patch
#: sits further down-sun than the leaf that casts it.
#:
#: The shipped default is inside it by construction, not by luck: :func:`resolve_volume` builds
#: the two depth lanes from :data:`SHADOW_BIAS_TEXELS_PER_UNIT` times the map's own texel, so the
#: row at its published default of 0.04 packs 1.28 texels of depth whatever the asset, the fit or
#: the framing. That is what makes this a budget rather than a wish -- a default that left it was
#: a bug in the law, and the law is this module's, not the caller's.
#:
#: The ceiling still belongs to the user, so the ends stay reported rather than clamped: pushing
#: ``shadow.bias`` past 0.09375 leaves the band upward and the note says so, and a scene the stage
#: cannot measure a feature from is no longer a way to leave it, because the depth lanes read no
#: feature at all. What the band gates is the face-on compare -- the least any receiver in the
#: frame is compared by, because the slope term only ever adds to it. The grazing end of the same
#: law is ``shadow_bias_compare_texels``, the widest compare this stage can pack for any receiver.
SHADOW_BIAS_TEXEL_BUDGET = (1.0, 3.0)

#: Map texels of depth that one unit of ``shadow.bias`` buys, in each of the two depth lanes.
#:
#: This is the unit of the adaptive bias. A depth bias exists to beat one thing: the error a
#: receiver makes when it compares itself against a caster through a map that stores a single
#: depth per texel. That error is measured in texels of the map, so the distance that bridges it
#: has to be too. Sizing it from anything in the scene gets this wrong twice over, and both ways
#: were measured on this bake:
#:
#: * sized from the scene radius, the shipped 0.04 read 18.8 texels on tier D -- a compare wider
#:   than a leaf card, so the leaf's shadow left the leaf;
#: * sized from the caster's thinnest feature (the fix that followed, 0.04 of 0.13833 world
#:   units), the same default read 3.65 texels at the acceptance framing, 2.008 with
#:   ``ground.enable`` on because :func:`shadow_fit` had widened ``half`` and therefore
#:   ``texel_world``, 68.3 at 640x360, and exactly 1.0 on tier A -- where the one texel floor
#:   bound, so ``shadow.bias`` 0.0, 0.01 and 0.04 drew byte-identical frames. A knob whose value
#:   moves with the fit is not a depth control, and a default that lands on a floor is a dead row.
#:
#: Stated in texels, the number is the same at every framing and on every asset, and it is the
#: number the filter compares: halving ``shadow.resolution`` halves the world distance the bias
#: pushes a receiver by, which is correct, because a texel of a coarser map is exactly that much
#: wider and its own quantisation error grew by the same factor. That is the same law this lane
#: already applied to ``shadow.radius`` (see :data:`SHADOW_RADIUS_REF`), and the reason the two
#: rows now agree about what a texel is.
#:
#: 32.0 is chosen from the published row, not fitted to one picture. ``params.py`` publishes
#: ``shadow.bias`` over 0.0..0.5 at step 0.005 with a default of 0.04, so:
#:
#: * the default buys 1.28 texels -- inside :data:`SHADOW_BIAS_TEXEL_BUDGET`, 28 per cent clear of
#:   :data:`SHADOW_BIAS_TEXEL_FLOOR` so the floor does not bind at the default and the row is live
#:   in both directions from it, and the compare the acceptance ground receives at its own slope
#:   of 0.897 is 1.28 * 1.897 = 2.43 texels, still inside the band;
#: * the band itself spans knob 0.03125..0.09375, which is twelve of the published 0.005 steps
#:   (0.035 through 0.090), so a user can walk the whole useful range without falling off either
#:   end of it;
#: * the ceiling of the published domain buys 16 texels, five times the budget, which is the
#:   regime the detach note exists to name -- the shadow does lift off the caster there, and the
#:   row stays monotone all the way to it.
#:
#: Both depth lanes take the same gain because one knob feeds both, which
#: ``tests/test_advrender_acceptance.py`` measures as a monotone frame mean and
#: ``docs/CONTRACT.md`` 10.101 records as a decision: one knob, one distance, no separate dials for
#: "stop self-shadowing" and "lift the projection". The normal offset is NOT scaled by this number:
#: it is a world push along a surface normal, its unit is the caster's own thickness, and a map
#: change must not move where a shadow falls. See :meth:`ShadowVolume.bias_normal_texels`.
SHADOW_BIAS_TEXELS_PER_UNIT = 32.0

#: The receiver slope the depth compare stops growing at, mirroring ``ARP_SHADOW_SLOPE_CAP`` in
#: ``arp_lib_shadow.wgsl``. :func:`depth_slope` is the uncapped tangent, so a surface exactly
#: edge-on to the light would ask for an infinite bias and get this multiple of the slope lane
#: instead. It is the same number :data:`RADIUS_SLOPE_MAX` carries for the kernel, for the same
#: reason, and it is the far end of ``shadow_bias_compare_texels`` -- the widest compare this
#: stage can pack for any receiver in a frame.
SHADOW_SLOPE_CAP = 4.0

#: The smallest moment blur radius that can move a tap, in map texels.
#: ``arp_shadow_blur_axis`` offsets each tap by ``t * radius`` texels and floors the result onto
#: a texel centre, so with ``radius`` under a half texel every tap -- including the two ends,
#: which are the widest -- lands back on the texel it started from and the pass averages the
#: painted map with itself. ``shadow.vsm_blur`` is published from 0.0 to 8.0 at step 0.1, so
#: 0.1 .. 0.4 fall in that band: measured on the reference asset in one session, 0.1, 0.2 and 0.4
#: draw bit identical frames (0 of 900x700x3 channels move) while 0.4 -> 0.5 moves 2948. They are
#: not a gentler blur, they are no blur. A floor quoted and never enforced -- the request is what
#: the pass is told -- and :meth:`ShadowStage._report_blur` is the sentence that says it, on the
#: pattern of :data:`SHADOW_BIAS_TEXEL_FLOOR` above. The zero stop is not in the band it speaks
#: for: ``reach <= 0.0`` takes the kernel's own identity branch before the weights are summed, so
#: it skips the renormalisation the band still pays, and it is the row asking for no blur.
SHADOW_BLUR_TEXEL_FLOOR = 0.5

#: The map size the texel-valued shadow knobs are quoted against, mirrored by
#: ``ARP_SHADOW_RADIUS_REF`` in ``arp_lib_shadow.wgsl``. A texel is not a fixed distance: one
#: map texel is ``(2 * half) / resolution`` world units, and ``half`` moves with
#: ``shadow.extent``, with the caster bounds and with how far :func:`shadow_fit` had to reach to
#: cover where the shadow lands. Measured on the reference bake at what was then the shipped
#: ``shadow.radius`` of 1.6 -- the default is :data:`DEFAULT_SHADOW_RADIUS` now, and that
#: measurement is part of why -- with a low sun that widened the volume to a half of 6.23: the
#: mid-ramp share of the visible ground was 8.57% at 2048, 11.24% at 512 and 7.41% at 4096, so
#: the resolution row was setting the softness and the softness row was worth about three screen
#: pixels. Scaling a texel radius by ``resolution / SHADOW_RADIUS_REF`` makes the published
#: number mean "texels on a map this many edges", which is a fixed world width for a fixed light
#: volume: sharpening the map then buys silhouette alone. 2048 is
#: :data:`DEFAULT_SHADOW_RESOLUTION`, so the shipped state is unchanged by construction and every
#: picture already taken of this lane still describes it. The read-time kernel applies the factor
#: itself, from ``textureDimensions`` rather than from the block, for the reason the library header
#: gives: the attachment is the only source that cannot disagree with itself. :func:`radius_texels`
#: is the same law for the probe entries, and ``shadow.vsm_blur`` is deliberately NOT scaled here,
#: which :meth:`ShadowStage.set_settings` states with the measurement that pins it.
SHADOW_RADIUS_REF = 2048

#: How much a receiver's own slope may widen the read-time kernel, mirroring
#: ``ARP_SHADOW_RADIUS_SLOPE_MAX`` in ``arp_lib_shadow.wgsl``. A shadow of width ``w`` measured
#: across the light lands on a surface tilted by ``theta`` away from the plane normal to the light
#: over a footprint ``w / cos(theta)`` wide, and :func:`slope_spread` takes the tangent the shader
#: already computes. The number is the same cap the slope term of the bias uses for the same
#: reason, stated once in the library header: a tangent at exact grazing is unbounded, and a
#: kernel that grows without bound at every grazing contact in the frame is a blur, not a shadow.
RADIUS_SLOPE_MAX = 4.0

#: The lowest visibility the read library hands back, mirroring ``ARP_SHADOW_FLOOR`` there.
#: A directional light with one radiance value and no extent is exact about this and the answer
#: is 0.0, which is also what turns a cast shadow into a black plate: the receiver keeps its
#: hemisphere ambient and loses the only term with a direction and a hue in it. The floor is the
#: fraction of the direct term a skylit, non-point sun leaves behind, and it is a library constant
#: rather than a ``shadow.*`` row because a switch that decides how dark a dark thing is belongs
#: with the physics of the map, not with the twelve knobs around it.
SHADOW_VISIBILITY_FLOOR = 0.06


def slope_spread(gradient: float) -> float:
    """The kernel multiplier a receiver's slope buys: ``min(sqrt(1 + g*g), RADIUS_SLOPE_MAX)``.

    ``g`` is ``tan(theta)`` between the surface and the plane perpendicular to the light -- the
    quantity the shader's gradient step (``arp_shadow_gradient`` in ``arp_lib_shadow.wgsl``) already
    returns and caps, and what :func:`caster_feature_size` callers already have as a slope. That
    counterpart is quoted by path rather than by a ``:func:`` role because the naming gate resolves
    roles against this tree's Python, and a ``.wgsl`` symbol has no node there to land on. The
    Python half exists so the probe entries sweep the disk the picture is shaded with instead of a
    narrower one; the law itself is pinned against the shader text by
    ``tests/test_advrender_shadowlib.py``.
    """
    g = max(float(gradient), 0.0)
    return min(math.sqrt(1.0 + g * g), RADIUS_SLOPE_MAX)


#: The largest variance a moment map of window depths can hold, in square window-depth units.
#: ``arp_shadow_moments_of`` clamps a depth into 0..1 before it packs ``(d, d*d)``, and both axes of
#: ``arp_shadow_blur_axis`` mix those pairs with positive weights over a summed total, so the
#: ``m.g - m.r*m.r`` ``arp_shadow_vsm`` reads is a variance over values confined to an interval of
#: length one -- which cannot pass a quarter of it, whatever the scene, the caster list or the blur
#: radius is. ``shadow.vsm_max_variance`` is published 0.0..1.0 as the ceiling of that same
#: quantity, so a value at or over this cap cuts nothing: it is not a looser ceiling, it is no
#: ceiling, and 0.25 through 1.0 -- three quarters of the slider, and the shipped default is the
#: first of them -- are one picture. Measured on the reference bake in one session with
#: ``arp taa.enable off``, 0.5, 0.75 and 1.0 move no texel against 0.25 (0 over one luma code, the
#: worst channel a third of one across a four frame average) while 0.05 moves 148 and 0.01 moves
#: 2223. Quoted and never enforced, like the two bias numbers above: the row still sets the one
#: sigma ramp of the Chebyshev tail, which is a real function of it, and a scene whose moment
#: spread stays narrow has that band reach lower than the cap still -- 0.24 is the default's own
#: picture on this bake. ``ARP_SHADOW_VSM_SPAN`` in the library is the ramp's divide guard (1.0e-6,
#: below every published stop) and has nothing to say about where the ceiling stops binding.
#: :meth:`ShadowStage._report_variance` is the sentence, on the pattern of :data:`SHADOW_BIAS_TEXEL_FLOOR`.
SHADOW_VSM_VARIANCE_CAP = 0.25


def texel_world_size(extent: float, scene_radius: float, resolution: int) -> float:
    """One map texel, in world units, for the volume these three numbers describe.

    This is :attr:`ShadowVolume.texel_world` as a function, so a caller that has to size a bias
    before it can build a volume -- :func:`resolve_volume`, which turns ``shadow.bias`` into texels
    of depth -- uses the same arithmetic the volume will. Two copies of ``(2 * half) / resolution``
    is how a knob and a map start disagreeing about what a texel is.
    """
    half = max(float(extent) * max(float(scene_radius), 1.0e-6), 1.0e-6)
    return (2.0 * half) / max(int(resolution), 1)


class ShadowVolume:
    """The resolved light volume for one frame: everything ArpShadow carries.

    Built by :func:`resolve_volume` from a normalised ARP state plus the scene's own size.
    Members are plain floats so a CPU only assertion can compare them, and
    :meth:`texel`/:meth:`window_depth` are how a test names the texel a shadow must be in
    without reimplementing the projection a third time.

    ``bias = (constant, slope scale, normal offset, texel world size)``. The bias lanes are
    given their unit here, once: the first two leave this class as **world units that are a
    number of map texels of depth** -- :data:`SHADOW_BIAS_TEXELS_PER_UNIT` times the knob times
    :attr:`texel_world`, so the distance and the texel it is counted in arrive together and a
    reader that wants the compare amount is the product ``arp_shadow_bias_window`` makes in
    ``arp_lib_shadow.wgsl`` --
    ``(constant + slope_scale * gradient) * window_per_world`` -- and the prepass library
    reaches the window amount from the same world pair, which is what keeps the shading pass
    and the probes answering for one surface. A caller that wants the compare amount for a
    face-on surface takes :attr:`window_scale` rather than scaling these lanes a second
    time, and one that wants it at the graze it can reach takes :attr:`bias_compare_texels`.
    Lane 2 is a world distance of a different kind: the normal offset is measured against the
    feature the stage named -- the smallest thing in frame that casts, which is what an offset
    must not outgrow -- and it is deliberately *not* a multiple of the texel, because a map
    change must not move where a shadow falls. See
    :attr:`bias_normal_texels`. The fourth lane is a map property rather than a bias amount:
    world units per shadow texel, which the PCSS penumbra converts with.

    :attr:`bias_effective` is :attr:`bias` with :data:`SHADOW_BIAS_TEXEL_FLOOR` applied, and it
    is the tuple :attr:`block` carries, so it is what both filter libraries compare with. That is
    the one place a texel enters a bias lane as a *bound* rather than as a unit: the
    compare is made per map texel, so a bias smaller than one texel cannot bridge the
    quantisation error it exists to cover, and the knob would read as a switch that does nothing.
    Under :func:`resolve_volume` the shipped default sits clear of that floor by construction, so
    binding is the narrow end of the published domain rather than the default. :attr:`bias`
    itself keeps the distance the parameter asked for in the unit the parameter is stated in,
    which is what :attr:`bias_floored` compares: at the floor the two answers differ and the stage
    says so. The floor is a lower bound rather than a band, so the parameter stays monotone all the way
    to ``params.py``'s own ceiling, which is what ``tests/test_advrender_acceptance.py`` measures.
    The normal offset keeps no floor: 0.0 is the documented meaning of "do not move the receiver".
    """

    __slots__ = (
        "light_dir",
        "center",
        "extent",
        "scene_radius",
        "half",
        "near",
        "far",
        "resolution",
        "matrix",
        "block",
        "texel_world",
        "window_scale",
        "bias",
        "bias_effective",
        "bias_floored",
        "fade",
        "dir_hash",
    )

    def __init__(
        self,
        light_dir: Sequence[float],
        center: Sequence[float],
        extent: float,
        scene_radius: float,
        resolution: int,
        bias: Sequence[float],
        fade: Sequence[float],
    ) -> None:
        self.light_dir = normalize3(light_dir)
        self.center = _float3(center)
        self.extent = float(extent)
        self.scene_radius = max(float(scene_radius), 1.0e-6)
        self.resolution = max(int(resolution), 1)
        # ``shadow.extent`` is in scene radii, so the orthographic square and the depth
        # span are the same number and a caster on the far side of the scene stays inside.
        self.half = max(self.extent * self.scene_radius, 1.0e-6)
        # The light axis grows toward the light, so the wall the light reaches first is the
        # positive end of the axis. See ortho() for why the order is not interchangeable.
        self.near = self.half
        self.far = -self.half
        self.matrix = light_view_proj(
            self.light_dir, self.center, self.half, self.near, self.far
        )
        # One map texel, in world units, through the same function :func:`resolve_volume` sized
        # the depth lanes with. The PCSS penumbra converts with this directly, and a depth lane is
        # a whole number of these, which is why a texel of bias stays a texel of bias at 512 and
        # at 4096 while the world distance it stands for changes with the map.
        self.texel_world = texel_world_size(self.extent, self.scene_radius, self.resolution)
        self.window_scale = window_per_world(self.matrix)
        terms = [float(v) for v in list(bias)[:4]]
        while len(terms) < 4:
            terms.append(0.0)
        self.bias = (terms[0], terms[1], terms[2], self.texel_world)
        # The floor, in the one unit it is allowed to be stated in, and on the packed tuple only.
        # Lane 2 is the normal offset, where 0.0 is a request rather than a mistake, so it keeps
        # its value exactly in both tuples.
        floor = SHADOW_BIAS_TEXEL_FLOOR * self.texel_world
        self.bias_floored = bool(terms[0] < floor or terms[1] < floor)
        self.bias_effective = (
            max(terms[0], floor),
            max(terms[1], floor),
            terms[2],
            self.texel_world,
        )
        self.fade = (float(fade[0]), float(fade[1]))
        self.block = pack_shadow(
            self.matrix, self.resolution, self.fade, self.bias_effective
        )
        # Quantised at 1e-5: two slider steps that round to the same hundred thousandth must
        # not force a repaint, and no light change a user can see hides inside that.
        self.dir_hash = tuple(int(round(part * 100000.0)) for part in self.light_dir)

    @property
    def bias_texels(self) -> Tuple[float, float]:
        """The two packed depth lanes as map texels: ``(constant, slope scale)``.

        The quantity the floor and the budget are both stated in, which is why it reads
        :attr:`bias_effective` rather than :attr:`bias`: the number a knob asked for is not the
        number the map compares once the floor has had its say. Under :func:`resolve_volume` the
        two agree, because the lane was built from this unit in the first place, and the division
        here is the check rather than the law. A caller that builds a volume by hand -- a
        validation entry, a test, a probe -- still packs a world distance, so this is the only way
        to read back how many texels of depth that distance buys.
        """
        return (
            self.bias_effective[0] / self.texel_world,
            self.bias_effective[1] / self.texel_world,
        )

    @property
    def bias_compare_texels(self) -> Tuple[float, float]:
        """The compare depth in map texels, at the two ends a receiver's slope can put it.

        ``(face-on, grazing)``. ``arp_shadow_bias_window`` scales lane 1 by the receiver's own
        gradient and caps that gradient at :data:`SHADOW_SLOPE_CAP`, so the same packed pair buys
        :attr:`bias_texels` on a surface square to the light and
        ``constant + slope * SHADOW_SLOPE_CAP`` at exact grazing -- this much wider,
        with no further term. :data:`SHADOW_BIAS_TEXEL_BUDGET` gates the first of the two, which is
        the least any receiver in the frame is compared by; this is the property the budget note
        points at, and it is reported so a bias that reads in band face-on cannot hide how much it
        grows where the light rakes.
        """
        constant, slope = self.bias_texels
        return (float(constant), float(constant) + float(slope) * SHADOW_SLOPE_CAP)

    @property
    def bias_normal_texels(self) -> float:
        """The normal offset in map texels, for the report only.

        Unfloored and un-budgeted by design: :data:`SHADOW_BIAS_TEXEL_FLOOR` bounds the depth
        compare, and a receiver slid along its own normal is a different distance with a
        documented zero.
        """
        return self.bias[2] / self.texel_world

    def window_depth(self, world: Sequence[float]) -> float:
        """The window depth a surface at ``world`` writes into the map."""
        return project(self.matrix, world)[2]

    def texel(self, world: Sequence[float]) -> Tuple[int, int]:
        """The map texel a world point lands on, or ``(-1, -1)`` outside the volume."""
        u, v, _window = project(self.matrix, world)
        if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
            return (-1, -1)
        res = self.resolution
        return (min(int(u * res), res - 1), min(int(v * res), res - 1))


def _param_value(state: Dict[str, Any], key: str, fallback: Any) -> Any:
    """One parameter: from ``state`` if it names it, else from the shipped table.

    The table import is late and guarded rather than module level so that a stage built in
    a tree without ``advrender`` at all still resolves the volume it was handed.
    """
    if key in state:
        return state[key]
    try:
        from . import params as params_module

        return params_module.default(key)
    except Exception:
        return fallback


def _positive_or_none(value: Any) -> Optional[float]:
    """``value`` as a float when it is a finite positive number, else ``None``.

    A measured size that arrives as 0.0, a NaN or a string is not a measurement, and taking it
    as one would pack a zero bias and report nothing.
    """
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0.0:
        return None
    return number


def caster_feature_size(draws: Any) -> Optional[float]:
    """The smallest thing this frame's caster list paints, in world units, or ``None``.

    This is the size ``shadow.normal_bias`` is a fraction of. An offset exists to move a receiver
    off the surface it is fighting with, and how far is safe is a fraction of the *caster*, not of
    the scene: a 0.14 unit leaf card and a 1.3 unit canopy ball need the same relative offset and
    wildly different absolute ones. Sized from the scene radius the whole canopy is 9x the leaf,
    which is how a scene-radius-sized depth bias ended up 18.8 map texels wide -- a distance
    bigger than the leaf itself, so the leaf's shadow leaves the leaf and lands on the branch
    behind it.

    The minimum over the caster boxes is the honest statistic because it is the smallest thing
    that must stay attached to its own shadow: one 20 mm scale card in a 40 m tree decides how
    far an offset may reach before the picture starts to float. Rows with no geometry (the analytic
    ground plane, which receives and never casts) and rows whose box is absent are skipped, so a
    set of nothing but ground answers ``None`` and the caller falls back to the scene radius.

    The two depth lanes read no number from here. :func:`resolve_volume` sizes them from the map,
    and :data:`SHADOW_BIAS_TEXELS_PER_UNIT` keeps the history of why: this measurement, which is
    what the fit and the framing decide, was the reason one knob value meant 3.65 texels on one
    framing, 2.008 on another and 68.3 at a third size.
    """
    records = getattr(draws, "records", None) or ()
    smallest: Optional[float] = None
    for record in records:
        if getattr(record, "analytic", False):
            continue
        if not int(getattr(record, "index_count", 0) or 0):
            continue
        box = getattr(record, "world_box", None)
        if box is None:
            continue
        try:
            array = np.asarray(box, np.float64)
            extent = array[1] - array[0]
            thickness = float(np.min(extent))
        except Exception:  # noqa: BLE001 - a box that will not subtract is no measurement
            continue
        if not np.isfinite(thickness) or thickness <= 0.0:
            continue
        if smallest is None or thickness < smallest:
            smallest = thickness
    return smallest


def resolve_volume(
    state: Optional[Dict[str, Any]] = None,
    *,
    light_dir: Optional[Sequence[float]] = None,
    center: Optional[Sequence[float]] = None,
    scene_radius: Optional[float] = None,
    resolution: Optional[int] = None,
    bias_radius: Optional[float] = None,
    bias_feature: Optional[float] = None,
) -> ShadowVolume:
    """Build the light volume a frame paints with.

    Each argument may be overridden, because the validation entries need a volume whose
    light direction is not the panel's, and a test needs a scene radius that has nothing to
    do with an asset. Anything missing comes from ``params.py``, so the defaults here are
    the shipped defaults rather than a second opinion on them.

    ``bias_feature`` is :func:`caster_feature_size` for the list this frame paints, and it is the
    unit of ``shadow.normal_bias`` only: a receiver slid along its own normal is pushed a distance
    measured against the thing that casts, and a map change must not move where that shadow falls.
    When it is ``None`` the normal offset is a fraction of ``bias_radius`` (the asset's own radius)
    as it has always been, which is all a caller without a measured caster list can ask for. The two
    depth lanes read neither number -- see :data:`SHADOW_BIAS_TEXELS_PER_UNIT` -- so a bias is the
    compare the filter makes, in map texels, whatever the asset and whatever the framing.
    """
    values = dict(state or {})
    direction = light_dir
    if direction is None:
        direction = _param_value(values, "light.dir", (0.466, 0.744, 0.478))
    extent = float(_param_value(values, "shadow.extent", 1.2))
    res = resolution if resolution is not None else _param_value(
        values, "shadow.resolution", DEFAULT_SHADOW_RESOLUTION
    )
    radius = float(scene_radius) if scene_radius is not None else 1.0
    # Two sizes, because :func:`shadow_fit` widens the first one and must not widen the
    # second. ``radius`` is how far the window reaches, which includes the floor a caster's
    # shadow lands on; ``unit`` is what the normal offset is a fraction *of*, and it is the
    # measured feature the frame cast with when there is one and the asset itself when there is
    # not. A long shadow therefore does not buy a long offset. The two depth lanes are sized by
    # the map instead of by either number, which is what the next comment is about.
    unit = float(bias_radius) if bias_radius is not None else radius
    feature = _positive_or_none(bias_feature)
    if feature is not None:
        unit = feature
    middle = center if center is not None else (0.0, 0.0, 0.0)
    # One depth bias control feeds both lanes: the constant term, which keeps a face-on
    # surface from shadowing itself, and the slope coefficient, which is the term that has
    # to grow where the light rakes across. A user gets one knob and the acne metric moves
    # monotonically with it. What it is a fraction *of* is the map: the compare this stage
    # buys is expressed in map texels of depth, at the volume's own texel size, so the row
    # value says the number the filter applies and no scene measurement stands between the two.
    # Sizing it from ``unit`` made the same default read 3.65 texels on one framing and 68.3 on
    # another, which is the history :data:`SHADOW_BIAS_TEXELS_PER_UNIT` carries.
    texel = texel_world_size(extent, radius, int(res))
    constant = (
        float(_param_value(values, "shadow.bias", 0.04)) * SHADOW_BIAS_TEXELS_PER_UNIT * texel
    )
    # The normal offset is in the scene unit ``unit`` names, and it becomes world units for
    # arp_shadow_shift_along_normal().
    normal_bias = float(_param_value(values, "shadow.normal_bias", 0.02)) * max(unit, 1.0e-6)
    # The fade window is not a parameter: there is nothing for a user to set it to, and the
    # number that matters is "start dissolving the shadow before the far wall", which is a
    # property of the volume rather than of the scene.
    fade_start = float(_param_value(values, "shadow.fade_start", 0.75))
    return ShadowVolume(
        direction,
        middle,
        extent,
        radius,
        int(res),
        (constant, constant, normal_bias, 0.0),
        (fade_start, 1.0),
    )


#: How far down-light the volume will follow a caster's shadow, in multiples of the caster
#: radius. A sun near the horizon throws the shadow a long way, and a volume that stretched
#: to meet it would spend every map texel on empty floor, so the fit stops here and the
#: shadow is cut rather than smeared. :meth:`ShadowStage._fit_bounds` says so in ``notes()``
#: when it is the cap and not the geometry that decided the size.
SHADOW_FIT_REACH_CAP = 8.0


def shadow_fit(
    center: Sequence[float],
    radius: float,
    light_dir: Sequence[float],
    floor_y: Optional[float] = None,
    floor_half: Optional[float] = None,
) -> Tuple[Tuple[float, float, float], float, float]:
    """The ball a frame has to paint, which is bigger than the ball the casters occupy.

    ``resolve_volume`` squares a volume around the caster ball, and for a scene with a floor
    that is the wrong region. The receiver a viewer looks at is the floor, and the floor
    point a caster shades sits ``drop * side / rise`` world units down-light of it, where
    ``drop`` is how far the top of the caster ball stands above the plane and ``rise`` and
    ``side`` are the vertical and horizontal parts of the light direction. A seventeen
    degree sun puts that four caster radii away, so a volume fitted to the casters alone
    answers "outside the light volume" for every receiver in frame and the shadow switch
    paints nothing -- the failure this fit exists to make impossible.

    Returns ``(center, radius, reach)``: the ball covering both the caster ball and the
    point where the caster's own top edge lands on the floor, with ``reach`` the down-light
    distance it moved in world units. ``shadow.extent`` keeps its meaning of "how much
    larger than the fitted region the window is" because the fit feeds the radius it scales.

    ``reach`` is 0.0, and the ball comes back as given, whenever there is nothing to fit: no
    floor, a light at or below the horizon (the shadow is at infinity), a sun straight
    overhead (the shadow is under the caster, already inside the ball), or a caster whose
    top is below the plane.
    """
    middle = _float3(center)
    base = max(float(radius), 1.0e-6)
    parts = normalize3(light_dir)
    side = math.sqrt(parts[0] * parts[0] + parts[2] * parts[2])
    reach = 0.0
    if floor_y is not None and floor_half is not None and parts[1] > 0.0 and side > 0.0:
        drop = (middle[1] + base) - float(floor_y)
        if drop > 0.0:
            reach = min(
                drop * side / parts[1],
                SHADOW_FIT_REACH_CAP * base,
                max(float(floor_half), 0.0),
            )
    if reach <= 0.0:
        return middle, base, 0.0
    # The ray runs from the top of the caster ball along -light_dir; `reach` is how far it
    # travelled sideways, so dividing by the horizontal part recovers the parameter along it.
    travel = reach / side
    tip = (
        middle[0] - parts[0] * travel,
        middle[1] + base - parts[1] * travel,
        middle[2] - parts[2] * travel,
    )
    span = math.sqrt(
        (tip[0] - middle[0]) ** 2 + (tip[1] - middle[1]) ** 2 + (tip[2] - middle[2]) ** 2
    )
    return ((middle[0] + tip[0]) * 0.5, (middle[1] + tip[1]) * 0.5,
            (middle[2] + tip[2]) * 0.5), base + span * 0.5, reach


def mode_code(mode: Any) -> int:
    """``"pcf" | "pcss" | "vsm"`` (or a code already) as the WGSL variant constant."""
    if isinstance(mode, bool):
        raise ShadowStageError("shadow mode must be a name or a code, not a bool")
    if isinstance(mode, int):
        if mode not in (ARP_SHADOW_PCF, ARP_SHADOW_PCSS, ARP_SHADOW_VSM):
            raise ShadowStageError("unknown shadow mode code %d" % int(mode))
        return int(mode)
    key = str(mode).strip().lower()
    if key not in SHADOW_MODE_CODE:
        raise ShadowStageError("unknown shadow mode %s" % key)
    return SHADOW_MODE_CODE[key]


def mode_name(code: int) -> str:
    """The display name of a mode code, for labels, notes and pipeline names."""
    for name, value in SHADOW_MODE_CODE.items():
        if value == int(code):
            return name
    return "pcf"


def clamp_taps(taps: Any) -> int:
    """The nearest allowed ``shadow.samples`` value.

    A stray integer is rounded rather than refused, because the value arrives from a slider
    and a variant compiled for 15 taps would be a fourth pipeline nothing ever asks for.
    """
    try:
        value = int(taps)
    except (TypeError, ValueError):
        return 16
    if value in SHADOW_TAP_CHOICES:
        return value
    return min(SHADOW_TAP_CHOICES, key=lambda choice: (abs(choice - value), choice))


# ---------------------------------------------------------------------------
# Shader source
# ---------------------------------------------------------------------------


def read_source(name: str = SHADER_NAME, includes: Sequence[str] = SHADER_INCLUDES) -> str:
    """``arp_abi.wgsl`` + ``includes`` + ``<name>.wgsl``, concatenated in that order.

    ``advrender.loader`` (dev1) owns this job, and its cache: when the module is present
    this defers to it, because a shared loader is what stops two agents each holding their
    own copy of the same text. When it is not, the same order and the same ASCII rule are
    reproduced here from the same flat directory. The contract is the order, not the route.
    """
    try:
        from . import loader as loader_module
    except ImportError:
        loader_module = None
    if loader_module is not None and hasattr(loader_module, "read_arp_source"):
        try:
            return str(loader_module.read_arp_source(name, tuple(includes)))
        except Exception as exc:
            # The same translation hiz.read_source makes: the fallback route below refuses a
            # duplicated include with ShadowStageError, so the loader route has to as well or
            # the error a caller catches depends on which route was importable.
            raise ShadowStageError("shadow source assembly refused: %s" % one_line(exc)) from exc
    chunks = [_read_file("arp_abi")]
    seen = set()
    for include in includes:
        if include in seen:
            raise ShadowStageError("arp shader %s includes %s twice" % (name, include))
        seen.add(include)
        chunks.append(_read_file(include))
    chunks.append(_read_file(name))
    return "\n".join(chunks)


def _read_file(name: str) -> str:
    path = os.path.join(_SHADER_DIR, "%s.wgsl" % name)
    if not os.path.isfile(path):
        raise ShadowStageError("arp shader source missing: %s" % name)
    with open(path, "rb") as handle:
        raw = handle.read()
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ShadowStageError(
            "arp shader %s is not pure ASCII at byte %d" % (name, int(exc.start))
        ) from exc


def set_variant_constants(source: str, filt: int, taps: int) -> str:
    """Fold the two variant constants into ``source``, refusing to guess.

    WGSL has no include and a naga ``override`` cannot bound a loop, so compile time
    specialisation here is a text substitution on the two lines arp_shadow.wgsl declares.
    Each pattern must match exactly once. Zero matches means the shader renamed or removed
    the constant, and compiling the unsubstituted source would hand every variant the pcf
    kernel silently -- which is the failure this raises on instead of noting.
    """
    filt = int(filt)
    taps = int(taps)
    if filt not in (ARP_SHADOW_PCF, ARP_SHADOW_PCSS, ARP_SHADOW_VSM):
        raise ShadowStageError("unknown shadow filter variant %d" % filt)
    if taps < 1 or taps > 4096:
        raise ShadowStageError("shadow tap count %d is out of range" % taps)
    body = source
    for name, value in ((VARIANT_FILTER, filt), (VARIANT_TAPS, taps)):
        # Anchored to the start of a line, with only blanks before `const`, so the header
        # comment that documents the two constants does not read as a second declaration.
        pattern = r"(?m)^([ \t]*const[ \t]+%s[ \t]*:[ \t]*u32[ \t]*=[ \t]*)[^;\n]+(;)" % name
        body, hits = re.subn(
            pattern,
            lambda match, constant=value: "%s%du%s" % (match.group(1), constant, match.group(2)),
            body,
        )
        if hits != 1:
            raise ShadowStageError(
                "shader %s declares %s %d times, expected exactly 1"
                % (SHADER_NAME, name, hits)
            )
    return body


# ---------------------------------------------------------------------------
# Small device helpers
# ---------------------------------------------------------------------------


def _align_of(device: Any, key: str, fallback: int) -> int:
    """One device limit, read defensively.

    ``device.limits`` spells its keys with dashes in wgpu-py 0.33 and an object attribute
    spelling is not guaranteed, so both are tried before the fallback. The fallback is the
    WebGPU floor of 256 rather than this adapter's 64: a stage built against a stub must
    over align an offset, never under align it.
    """
    for name in (key, key.replace("-", "_")):
        try:
            value = device.limits[name]
        except Exception:
            value = getattr(device, name, None)
        if value:
            try:
                return max(1, int(value))
            except (TypeError, ValueError):
                pass
    return int(fallback)


def _f32_bits(value: float) -> int:
    """The u32 bit pattern of a float32, for the lanes a scratch record carries as bits."""
    return int(np.float32(value).view(np.uint32))


def _destroy(resource: Any) -> None:
    """Release one wgpu object, tolerating a second release.

    ``geometry.py`` records that a destroy of an already released buffer raises while a
    destroy of a released texture is a silent no-op; a teardown that turned either into a
    frame failure would be worse than the leak it is trying to avoid.
    """
    if resource is None:
        return
    try:
        resource.destroy()
    except Exception:
        pass


def _size_matches(texture: Any, res: int) -> bool:
    """Whether a foreign texture is exactly ``res`` on a side."""
    size = getattr(texture, "size", None)
    if size is None:
        return False
    try:
        return int(size[0]) == int(res) and int(size[1]) == int(res)
    except (TypeError, ValueError, IndexError):
        return False


def _texture_edge(texture: Any) -> int:
    """One side of an attachment, or 0 when there is nothing there to measure.

    :func:`_size_matches` answers "is this the map I wanted", which is only useful once
    something has decided what the map should be. This answers "what map is it", and 0 is kept
    separate from 16: a frame with no shadow attachment has no opinion, while a frame with one
    has already made it, and the stage has to tell those apart.
    """
    size = getattr(texture, "size", None)
    if size is None:
        return 0
    try:
        edge = int(size[0])
    except (TypeError, ValueError, IndexError, KeyError):
        return 0
    return edge if edge > 0 else 0


def _edge_number(value: Any) -> int:
    """A requested map edge as a plain number, or 0 when the value names none.

    ``params.py`` hands an int, a table from another build can hand a float or a string, and an
    absent key hands ``None``. Zero means "no answer" here for the same reason it does in
    ``ArpTargetPool.acquire``, which reads ``state.get("shadow.resolution") or ...``: a falsy
    request has to fall back to the shipped edge on both sides of the pool, or the stage clamps
    it to the floor while the pool builds the default, and the two end up holding two textures
    for one shadow.
    """
    if value is None or isinstance(value, bool):
        return 0
    try:
        edge = int(value)
    except (TypeError, ValueError):
        return 0
    return edge if edge > 0 else 0


def _clamp_edge(value: Any) -> int:
    """:func:`_edge_number` inside the allocation range, 0 for "no request".

    One function so that :meth:`ShadowStage.set_settings`, :meth:`ShadowStage.materialise` and
    :meth:`ShadowStage.map_edge` cannot each invent their own answer for ``shadow.resolution``
    999 -- three clamps written three ways is a split ownership with a nicer name.
    """
    edge = _edge_number(value)
    if not edge:
        return 0
    return max(SHADOW_EDGE_FLOOR, min(edge, SHADOW_EDGE_CEILING))


#: What failing to adopt a lane costs the *frame*, which is the clause the adoption note ends
#: with. "The stage kept its own map" is a fact about the stage; what a report owes the reader
#: is the picture, because CONTRACT section 10.101 makes an ineffective switch explain what the
#: frame read instead. The numbers are the driver's zero fill, not the pass's clear value: an
#: untouched depth lane would read 1.0 after a paint pass cleared it, and an attachment nobody
#: opened reads 0.0.
_ADOPT_CONSEQUENCE = {
    "depth": (
        "the shading pass binds the pool's shadow_depth_view, so it samples an attachment this "
        "frame never painted, and an unwritten depth32float sits nearer than every receiver: "
        "the whole picture falls into shadow while the map that was painted is sampled by "
        "nobody, which reads as a shadow.resolution that does nothing rather than as a size "
        "the stage and the pool disagree about"
    ),
    "moments": (
        "a vsm shading pass binds the pool's shadow_moments_view, so it filters a moment map "
        "this frame never painted, and zero moments are a blocker at the near plane: the "
        "picture is fully shadowed and the blurred map the stage wrote is sampled by nobody"
    ),
    "ping": (
        "the blur pings into the stage's own scratch instead, so the sampled map is still the "
        "one that was painted and the cost is one allocation the pool is paying for twice"
    ),
}


# ---------------------------------------------------------------------------
# The stage
# ---------------------------------------------------------------------------


class ShadowStage:
    """The shadow prepass, its moment blur and its two validation readbacks.

    The contract shape is SPEC section 6.2: ``ensure`` prepares, ``encode`` records,
    ``notes`` degrades, ``stats`` counts, ``reset`` forgets the reuse cache, ``dispose``
    releases. Every method is safe to call more than once and safe to call alone, because
    ``pipeline.py`` may drop this stage out of a frame after another one failed, and may
    retry a frame after a drop.
    """

    def __init__(self, device: Any, adapter: Any = None) -> None:
        if device is None:
            raise ShadowStageError("ShadowStage needs a wgpu device")
        self._device = device
        self._adapter = adapter
        # The stage writes its own uniforms, so it needs the queue. wgpu-py hangs it off the
        # device, and a device that hides it is a device this stage cannot feed anyway.
        self._queue = getattr(device, "queue", None)

        # -- resolved settings, refreshed by ensure() and set_settings() --
        self._enabled = True
        self._res_wanted = DEFAULT_SHADOW_RESOLUTION
        self._filter = ARP_SHADOW_PCF
        self._taps = 16
        self._radius = DEFAULT_SHADOW_RADIUS
        self._spread = 1.0
        self._blur_radius = 2.0
        self._min_variance = 0.002
        self._max_variance = 0.25
        self._volume: Optional[ShadowVolume] = None

        # -- attachments, owned unless dev6 supplied matching ones -------
        self._res = 0
        self._depth_tex: Optional[Any] = None
        self._depth_view: Optional[Any] = None
        self._moments_tex: Optional[Any] = None
        self._moments_view: Optional[Any] = None
        self._ping_tex: Optional[Any] = None
        self._ping_view: Optional[Any] = None
        self._blurred = False
        self._field_tex: Optional[Any] = None
        self._field_view: Optional[Any] = None
        self._dummy_depth_tex: Optional[Any] = None
        self._dummy_depth_view: Optional[Any] = None
        self._dummy_float_tex: Optional[Any] = None
        self._dummy_float_view: Optional[Any] = None
        self._adopted: Dict[str, bool] = {}

        # -- uniform buffers ---------------------------------------------
        self._block_buffer: Optional[Any] = None
        self._scratch_buffer: Optional[Any] = None
        self._scratch_stride = 0
        self._scratch_slots = 0
        self._scratch_draws = -1
        self._const_values = (0, 0, 0, 0)
        self._dummy_table: Optional[Any] = None
        self._dummy_params: Optional[Any] = None
        # The material stand-in of :meth:`_material_standby`, kept as three lists so dispose
        # can destroy each object it made rather than only the bind group that names them.
        self._standby_textures: List[Any] = []
        self._standby_samplers: List[Any] = []
        self._standby_buffers: List[Any] = []

        # -- compiled state ----------------------------------------------
        self._modules: Dict[Tuple[int, int], Any] = {}
        self._pipelines: Dict[Tuple[Tuple[int, int], str], Any] = {}
        self._layouts: Dict[str, Any] = {}
        self._groups: Dict[str, Any] = {}
        self._group_owner: Tuple[Any, ...] = ()

        # -- the reuse cache, SPEC section 5.3 ---------------------------
        self._painted_for: Optional[Tuple[Any, ...]] = None

        # The caster-feature cache behind ``shadow.normal_bias``'s unit. The walk under
        # :func:`caster_feature_size` is O(records) with an ``np.asarray`` and a ``np.min``
        # per record, which at the shipped 292-caster scene measures ~1.0 ms of every
        # encode -- and its answer is a function of the caster set alone, so it is memoised
        # against the same inputs the map cache trusts, with the light joined on because a
        # light change must invalidate. :meth:`_caster_feature` owns the key; ``reset`` and
        # :meth:`dispose` drop the pair the way they drop the map key.
        self._feature_cache: Optional[Tuple[Tuple[Any, ...], Optional[float]]] = None
        self._feature_walks = 0
        self._feature_hits = 0
        self._feature_ms = 0.0

        # -- accounting --------------------------------------------------
        self._paints = 0
        self._reuses = 0
        # Whether the ENCODE that just ran painted. ``shadow_paints`` is cumulative over the
        # renderer's life, so a caller that brackets a handful of frames sees one paint in the
        # delta and cannot say from that number whether it landed inside the bracket or in the
        # warm-up frames before it -- which is exactly how a still map came to be reported as a
        # repainting one. This is the per-frame half of the same fact: 1 on a frame that opened
        # the paint pass, 0 on a reuse and on a frame the stage skipped.
        self._paints_last = 0
        # The bytes last written to the GPU ``ArpShadowBlock``, so :meth:`_publish_block_buffer`
        # can skip a write that would put the same 128 bytes in the same place. Empty means the
        # buffer holds nothing this stage would vouch for, which is the state right after it is
        # created or re-created.
        self._block_bytes = b""
        self._draw_calls = 0
        self._draw_calls_last = 0
        self._skipped_draws = 0
        self._blurs = 0
        # The blur report: the radius the resident map was actually blurred with, and whether
        # that radius could move a tap. ``_blur_painted_for`` is None while no map holds a blur
        # -- before the first paint, and after a release -- so a caller can tell "blurred at 0"
        # from "never blurred" the way 10.71 wants an empty answer spelled out.
        self._blur_painted_for: Optional[float] = None
        self._blur_floored = False
        # The variance report: whether the ceiling ``shadow.vsm_max_variance`` asked for can cut
        # anything on this map (``_variance_inert``) and whether the filter took the floor instead
        # (``_variance_raised``). Both are set by :meth:`_report_variance` and read out of stats().
        self._variance_inert = False
        self._variance_raised = False
        self._probes = 0
        self._rebuilds = 0
        self._released = 0
        self._truncations = 0
        self._texture_creations = 0
        # The bias report: how big the packed depth compare actually is on this map, in texels at
        # both ends of the slope law, and what the normal offset was a fraction of.
        # ``shadow_bias_unit`` is None until a frame resolves one.
        self._bias_texels: Tuple[float, float] = (0.0, 0.0)
        self._bias_compare_texels: Tuple[float, float] = (0.0, 0.0)
        self._bias_normal_texels: float = 0.0
        self._bias_unit: Optional[float] = None
        self._bias_sized_by: Optional[str] = None
        self._bias_floored = False
        self._ensure_ms = 0.0
        self._encode_ms = 0.0
        self._paint_ms = 0.0
        self._blur_ms = 0.0
        self._probe_ms = 0.0
        self._notes: List[str] = []
        self._disposed = False

    # -- read only surface ------------------------------------------------

    @property
    def device(self) -> Any:
        return self._device

    @property
    def resolution(self) -> int:
        """The map edge that exists now; 0 before the first allocation."""
        return int(self._res)

    @property
    def enabled(self) -> bool:
        return bool(self._enabled)

    @property
    def variant(self) -> Tuple[int, int]:
        """The variant in force, as ``(filter_code, taps)``."""
        return (int(self._filter), int(self._taps))

    @property
    def volume(self) -> Optional[ShadowVolume]:
        """The light volume the map was last painted with, or ``None``."""
        return self._volume

    @property
    def painted_for(self) -> Optional[Tuple[Any, ...]]:
        """The key the current map contents answer to, ``None`` when there is no map."""
        return self._painted_for

    @property
    def block_buffer(self) -> Optional[Any]:
        """The ArpShadow uniform buffer, for a pass that wants it in its own group."""
        return self._block_buffer

    @property
    def owns_attachments(self) -> bool:
        """Whether the map textures are this stage's to destroy."""
        return bool(self._depth_tex is not None) and not self._adopted.get("depth", False)

    def shadow_block(self) -> Optional[np.ndarray]:
        """The 32 lane ArpShadow block the map was painted with, for dev6 to publish."""
        if self._volume is None:
            return None
        return np.array(self._volume.block, np.float32)

    def views(self) -> Dict[str, Any]:
        """The section 5.1 shadow keys and the textures and views behind them.

        ``context.py`` copies this into ``ArpTargets``. A key is present with value ``None``
        when that attachment does not exist -- the moment pair in a pcf frame, for
        instance -- so a reader never has to guess whether the dictionary is stale.
        """
        return {
            "shadow_depth": self._depth_tex,
            "shadow_depth_view": self._depth_view,
            "shadow_moments": self._moments_tex,
            "shadow_moments_view": self._moments_view,
            # The separable blur ping pongs the pair and lands its result back on the
            # attachment it started from, so a blurred vsm frame reports the moments texture
            # under the blurred key too. There is no third texture, and nothing downstream
            # needs the un blurred moments once the blur has run.
            "shadow_blurred": self._moments_tex if self._blurred else None,
            "shadow_blurred_view": self._moments_view if self._blurred else None,
            "shadow_moment_ping": self._ping_tex,
            "shadow_moment_ping_view": self._ping_view,
            "shadow_field": self._field_tex,
            "shadow_field_view": self._field_view,
        }

    def sample_views(self) -> Dict[str, Any]:
        """What a shading pass binds to sample the map, by name.

        ``moments`` is the moment attachment, which after a vsm frame holds the *blurred*
        result -- the blur writes back into it -- so a caller that samples this lane gets the
        filtered moments rather than the light leak the blur exists to remove.
        """
        return {
            "depth": self._depth_view,
            "moments": self._moments_view,
            "resolution": self._res,
            "mode": mode_name(self._filter),
        }

    def set_settings(
        self,
        state: Optional[Dict[str, Any]] = None,
        *,
        mode: Any = None,
        taps: Any = None,
    ) -> Dict[str, Any]:
        """Read ``shadow.*`` out of a normalised state, with explicit overrides.

        Returns the resolved dict so a caller can log what it asked for. Nothing is
        allocated here: :meth:`ensure` and :meth:`materialise` are what build anything, and
        a caller that only wants the derived bias never touches a texture.
        """
        values = dict(state or {})
        if "shadow.enable" in values:
            self._enabled = bool(values["shadow.enable"])
        # Read through the same fallback the pool uses (see :func:`_edge_number`): this key is
        # what ``ArpTargetPool.acquire`` sizes the sampled attachment from, so a value the two
        # of them interpret differently is a split ownership written straight back into the
        # frame.
        res = _edge_number(_param_value(values, "shadow.resolution", DEFAULT_SHADOW_RESOLUTION))
        self._res_wanted = _clamp_edge(res) or DEFAULT_SHADOW_RESOLUTION
        filt = mode_code(mode if mode is not None else _param_value(values, "shadow.mode", "pcf"))
        self._filter = filt
        self._taps = clamp_taps(taps if taps is not None else _param_value(values, "shadow.samples", 16))
        self._radius = float(_param_value(values, "shadow.radius", DEFAULT_SHADOW_RADIUS))
        self._spread = float(_param_value(values, "shadow.blocker", 1.0))
        # ``shadow.vsm_blur`` is NOT rescaled the way :data:`SHADOW_RADIUS_REF` rescales
        # ``shadow.radius``, and that is a measured boundary rather than an omission. The blur is
        # paid at paint time by ``arp_shadow_blur_axis``, which takes the number straight out of
        # the pass slot, and the row's dead band is pinned in map texels by
        # ``ShadowBlurSwitchTest.test_03_the_sub_texel_band_is_said_out_loud``: at
        # ``shadow.resolution`` 1024 a radius of 0.3 and one of 0.4 draw the identical frame and
        # 0.5 does not, which is only true while the published number IS the texel count. Scaling
        # it would move that boundary to 1.0 at 1024 and make a row the panel quotes in one unit
        # answer in another. What the choice costs is that a vsm penumbra does track the map edge
        # -- sharpening the map narrows it -- which is the mirror image of what
        # :data:`SHADOW_RADIUS_REF` buys ``shadow.radius``, and is written up as a description
        # change in ``cache/handoff/dev6.md`` rather than papered over here.
        self._blur_radius = float(_param_value(values, "shadow.vsm_blur", 2.0))
        self._min_variance = float(_param_value(values, "shadow.vsm_min_variance", 0.002))
        self._max_variance = float(_param_value(values, "shadow.vsm_max_variance", 0.25))
        return {
            "enable": self._enabled,
            "resolution": self._res_wanted,
            "mode": mode_name(filt),
            "filter": filt,
            "samples": self._taps,
            "radius": self._radius,
            "blur": self._blur_radius,
            "blocker_spread": self._spread,
            "min_variance": self._min_variance,
            "max_variance": self._max_variance,
        }

    # -- the frame's map edge ---------------------------------------------

    def map_edge(self, targets: Any = None, resolution: Optional[int] = None) -> int:
        """The edge this frame's map is painted at, decided once and in one place.

        The shading pass binds ``targets.shadow_depth_view`` -- ``raster.py``'s group 3 -- and
        the pool builds that texture from ``shadow.resolution`` in ``ArpTargetPool.acquire``, so
        the sampled attachment *is* the map the picture reads. Painting at any other edge buys
        two textures for one shadow: this stage's, which nobody binds, and the frame's, which
        nobody wrote. Hence the order of authority:

        1. the frame's own shadow attachment, read off ``targets``;
        2. ``resolution``, for a caller that names a size for one paint with no pool to answer
           for it -- the allocation cases, a validation entry;
        3. ``shadow.resolution`` as :meth:`set_settings` read it, which is the very key step 1
           was built from and serves a frame the pool has not sized yet;
        4. the map that already exists, then :data:`DEFAULT_SHADOW_RESOLUTION`.

        Clamped between :data:`SHADOW_EDGE_FLOOR` and :data:`SHADOW_EDGE_CEILING`. Step 1
        outranking an explicit request is deliberate: the request is a wish, the attachment is a
        texture that already exists, and the frame is only correct when the one it samples is
        the one that was painted. A request that cannot be met is not swallowed -- :meth:`paint`
        and :meth:`_adopt` each say which edge they overruled and what the picture read as a
        result, which is CONTRACT section 10.101's rule for a switch that does not reach it.
        """
        for candidate in (_texture_edge(getattr(targets, "shadow_depth", None)),
                          _texture_edge(getattr(targets, "shadow_depth_view", None)),
                          _clamp_edge(resolution),
                          _clamp_edge(self._res_wanted),
                          _clamp_edge(self._res)):
            if candidate > 0:
                return candidate
        return DEFAULT_SHADOW_RESOLUTION

    # -- stage contract ---------------------------------------------------

    def ensure(self, ctx: Any) -> None:
        """Prepare for one frame of ``ctx``. Allocates nothing while ``shadow`` is off.

        ``shadow.resolution`` arrives through ``ctx.state`` and through nothing else. It used to
        have a second channel here: ``ctx.shadow_resolution``, which no caller in the tree ever
        set, so the branch it guarded never ran while ``ArpTargetPool.acquire`` was reading the
        same request out of the same state table and building a new map. The stage then painted
        the edge it already had, :meth:`_adopt` refused the pool's texture over the size
        disagreement, and the shading pass was left binding an attachment no pass had written: a
        wrong picture rather than an inert control. One source, read once, applied where it is
        honoured -- :meth:`map_edge` decides the frame's edge, and :meth:`materialise` releases
        the old attachments and drops the reuse key when that edge moved, which is SPEC section
        5.3's invalidation rule for this stage: the map is either the map the frame wants or it
        is gone.
        """
        started = time.perf_counter()
        try:
            if self._disposed:
                raise ShadowStageError("shadow stage is disposed")
            state = getattr(ctx, "state", None) or {}
            settings = self.set_settings(state, mode=state.get("shadow.mode"), taps=state.get("shadow.samples"))
            if not self._enabled:
                # Off means off: no texture, no buffer, no shader module. Anything a previous
                # frame left behind goes back, because a stage holding its map resident is
                # indistinguishable from a stage that is still running.
                if self._depth_tex is not None or self._block_buffer is not None:
                    self._release("disabled")
                self._res = 0
                self._painted_for = None
                return
            self._ensure_block_buffer()
        finally:
            self._ensure_ms += (time.perf_counter() - started) * 1000.0

    # -- fitting ----------------------------------------------------------

    def _fit_bounds(
        self, ctx: Any, state: Dict[str, Any]
    ) -> Tuple[Optional[Tuple[float, float, float]], float, float]:
        """``_scene_bounds`` widened to the floor the casters shade, when there is one.

        Only a plane that both exists and receives shadow moves the fit: with
        ``ground.shadow`` off the floor is deliberately outside the answer, and inflating
        the volume for a receiver that ignores it would cost map resolution for nothing.
        The returned radius is what ``shadow.extent`` scales, so the knob stays a coverage
        dial rather than a second name for the scene size.
        """
        center, radius = _scene_bounds(ctx)
        unit = max(float(radius), 1.0e-6)
        if not _param_value(state, "ground.enable", False):
            return center, radius, unit
        if not _param_value(state, "ground.shadow", False):
            return center, radius, unit
        direction = _param_value(state, "light.dir", None)
        if direction is None:
            return center, radius, unit
        try:
            from .raster import ground_plane_lanes

            floor_y, floor_half, _cx, _cz = ground_plane_lanes(
                state, getattr(ctx, "scene_aabb", None), radius
            )
        except Exception as exc:  # noqa: BLE001 - a floor the raster cannot name is no floor
            self._note_once(
                "ground plane lanes unavailable, shadow volume fitted to casters only (%s)"
                % one_line(exc)
            )
            return center, radius, unit
        fitted, fitted_radius, reach = shadow_fit(
            center or (0.0, 0.0, 0.0), radius, direction, floor_y, floor_half
        )
        if reach >= SHADOW_FIT_REACH_CAP * unit:
            self._note_once(
                "shadow reach capped at %.3f scene radii, the far end of the shadow falls "
                "outside the map" % (SHADOW_FIT_REACH_CAP,)
            )
        return fitted, fitted_radius, unit

    def _caster_feature(
        self, draws: Any, ctx: Any, state: Dict[str, Any]
    ) -> Optional[float]:
        """:func:`caster_feature_size` for this frame's casters, memoised against its inputs.

        The walk is O(records) with an ``np.asarray`` and a ``np.min`` per record, which at
        the shipped 292-caster scene is about a millisecond of every encode on this machine
        -- the largest single addressable line item in the ARP host frame -- and its answer
        is a function of the caster list alone. So the value is cached behind change
        detection in the shape the visibility stage's plan cache uses: a key naming the
        draw set, the content revision, the draw signature and the light, and the cached
        pair replaced wholesale on a miss.

        The key is deliberately at least as strong as the map reuse key's scene half.
        ``cache_revision_of(ctx)`` and ``_draw_signature(draws)`` are the two members
        :meth:`_cache_key` trusts for "the casters changed", so a scene change this cache
        could miss is a scene change the map cache would miss too -- there is no failure
        here that the shipped covenant does not already own -- and ``_draw_signature``
        holding the buffers keeps an ``id(draws)`` from being answered by an unrelated later
        allocation that reused the address. The light direction is joined even though a
        caster's box does not depend on it: a light change repaints the map anyway, so
        re-deriving the feature on the frames that already pay for a paint costs nothing,
        and it makes "a light change invalidates" a property of the code rather than of an
        argument about geometry.

        The seam stays honest: :meth:`encode` reaches the walk only through this method, and
        this method reaches it through the module name, so an instrument that wraps
        :func:`caster_feature_size` still sees every walk the stage does and none of the
        frames it now skips. ``shadow_feature_walks`` and ``shadow_feature_hits`` count the
        two outcomes and ``shadow_feature_ms`` brackets the walks.
        """
        direction = _param_value(state, "light.dir", None)
        if direction is None:
            light: Optional[Tuple[Any, ...]] = None
        else:
            try:
                # The same 1e-5 quantisation ``ShadowVolume.dir_hash`` uses, so a state that
                # hands the direction back at a different float spelling still hits.
                light = tuple(
                    int(round(float(part) * 100000.0)) for part in direction
                )
            except (TypeError, ValueError):
                light = (str(direction),)
        key = (
            id(draws),
            cache_revision_of(ctx),
            _draw_signature(draws),
            light,
        )
        cached = self._feature_cache
        if cached is not None and cached[0] == key:
            self._feature_hits += 1
            return cached[1]
        started = time.perf_counter()
        value = caster_feature_size(draws)
        self._feature_ms += (time.perf_counter() - started) * 1000.0
        self._feature_walks += 1
        self._feature_cache = (key, value)
        return value

    def encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        """Record one frame's shadow work into ``encoder``.

        This is the reuse point. When the content revision, the resolution, the light, the
        volume extent, the variant -- filter, tap count and, for vsm, the moment blur radius --
        and the caster count are all unchanged, no pass is
        opened, no draw is issued and no buffer is written, and ``stats()["shadow_reused"]``
        grows instead. The draw count is what makes that provable rather than asserted: a
        cache hit leaves ``shadow_draw_calls`` where it was.

        The revision named in the key is ``cache_revision_of(ctx)``, not ``scene_revision``.
        A depth map is painted along the light axis over the caster set; ``paint`` reads no
        viewer matrix, and nothing in :meth:`_cache_key` is derived from one -- the light
        trio, the extent, the fit centre and the draw signature are all scene state. The
        whole-block counter moves for a camera push as well, because the camera shares the
        frame uniform the renderer derives it from, and keying on it made an orbit repaint a
        map whose bytes were provably identical. A context that reports no content revision
        falls back to the scene one, so a hand-made frame keeps the wider behaviour.
        """
        started = time.perf_counter()
        try:
            # "This encode painted" is a per frame claim, so it is cleared before anything can
            # decide not to paint: an early return for a disabled stage has to read 0 too.
            self._paints_last = 0
            if not self._enabled:
                return
            state = getattr(ctx, "state", None) or {}
            self.set_settings(state)
            if not self._enabled:
                return
            center, radius, unit = self._fit_bounds(ctx, state)
            draws = getattr(ctx, "draws", None)
            feature = self._caster_feature(draws, ctx, state)
            # One edge for the whole frame. The reuse key, the volume the shading pass reads and
            # the attachments that get painted are all decided from this number, because a key
            # built on the request and a map built on the old allocation is exactly how a
            # resolution change came to miss the cache, repaint, and repaint the size it had
            # already had.
            edge = self.map_edge(targets)
            # Before the cache decision, not after: the row is inert on a sub-texel radius
            # whether or not this frame goes on to paint, and a note that only the paint route
            # could add would be silent for exactly the frames a still session spends.
            self._report_blur(edge)
            self._report_variance()
            key = self._cache_key(
                cache_revision_of(ctx),
                state,
                center,
                radius,
                draws,
                unit,
                edge,
            )
            if key is not None and key == self._painted_for:
                # A reuse issued no draws, and "last" means this encode. Leaving the previous
                # frame's count here would make section 5.3 unprovable: the whole point of the
                # counter is that a cache hit can be *seen*, and a stale 2 reads exactly like a
                # map that was quietly repainted.
                self._draw_calls_last = 0
                self._reuses += 1
                # Nothing about the map changed, but the block the shading pass reads is this
                # stage's volume, and ``shadow.bias``, ``shadow.normal_bias`` and the fade window
                # live only in that block -- they are not part of the key because repainting a
                # map for a compare amount would repaint it for nothing. Re-resolving is CPU
                # work on numbers the key already pinned (resolution, light, extent, centre), so
                # the transform cannot drift, and it is what keeps a bias slider a switch instead
                # of a setting that takes effect whenever something else happens to repaint.
                self._volume = resolve_volume(
                    state,
                    center=center,
                    scene_radius=radius,
                    resolution=edge,
                    bias_radius=unit,
                    bias_feature=feature,
                )
                self._report_bias(self._volume, feature)
                # The map did not change, and neither should the block the prepass binds. This
                # is the half that used to be missing: the bias lanes are not in the key, so a
                # frame that only moved ``shadow.bias`` reused the map AND kept the buffer the
                # last paint filled.
                self._publish_block_buffer()
                self._publish_block(ctx)
                return
            painted = self.paint(
                encoder,
                state=state,
                center=center,
                scene_radius=radius,
                bias_radius=unit,
                bias_feature=feature,
                draws=draws,
                targets=targets,
                resolution=edge,
            )
            if painted:
                self._painted_for = key
                self._paints_last = 1
            self._publish_block(ctx)
        finally:
            self._encode_ms += (time.perf_counter() - started) * 1000.0

    def _publish_block(self, ctx: Any) -> None:
        """Leave ``ctx`` carrying the transform this frame's map was painted with.

        The seam hands the frame the block the stage held at context build time, which is
        last frame's volume whenever the light moved. That is one frame of a map read through
        the wrong transform -- the same class of defect as packing two different light bases,
        and it is invisible in the report because nothing failed. This stage owns the volume,
        ``shadow`` is the first slot of SPEC section 5's frame order and ``shading`` is after
        it, and the shading pass reads ``ctx.shadow`` at its own encode time, so publishing
        here is what makes "the bytes the shading pass sees are the bytes the map was painted
        with" true inside one frame instead of one frame late.
        """
        if self._volume is None:
            return
        try:
            ctx.shadow = np.array(self._volume.block, np.float32)
        except Exception as exc:  # noqa: BLE001 - a context that refuses the lane is a wiring fault
            self._notes.append(
                "frame context would not take the shadow block, so the shading pass reads "
                "the previous one (%s)" % one_line(exc)
            )

    def _publish_block_buffer(self) -> bool:
        """Put the resolved volume into the GPU ``ArpShadowBlock``, and say whether it changed.

        :meth:`_publish_block` covers the frame uniform the shading pass reads. This covers the
        stage's own uniform buffer, which every prepass entry binds: the blur, the copy, the acne
        map and the filter probe. It used to be written from :meth:`paint` and from nowhere else,
        and the bias lanes are deliberately not part of the reuse key -- a map does not change
        when the compare does -- so moving ``shadow.bias`` or ``shadow.normal_bias`` on a still
        scene left the buffer holding the bias the last paint happened to use. Nothing in the
        shipped picture noticed, because the shading pass reads the frame lane, but the two
        readback entries that exist to answer "is this bias acne or is it peter panning" both
        take ``ArpShadowBlock``, so they measured a number the panel had not asked for and every
        bias sweep run through them came back flat. Measured on the reference bake at 2048,
        ``shadow.bias`` 0.0, 0.02, 0.04, 0.12 and 0.30 -- 1.0 to 15.1 map texels of packed
        constant lane at the sizing this file had then -- returned the identical acne field to six
        figures, which is the shape of an instrument that is not reading its input.

        The write is skipped when the 128 bytes are unchanged, so a steady frame costs a
        comparison and no submission. Returns whether anything was written.
        """
        if self._block_buffer is None or self._volume is None:
            return False
        try:
            packed = np.asarray(self._volume.block, np.float32).tobytes()
        except Exception as exc:  # noqa: BLE001 - a block that will not pack is no block
            self._note_once(
                "shadow block would not pack for the prepass buffer, so the filter probes read "
                "the previous one (%s)" % one_line(exc)
            )
            return False
        if packed == self._block_bytes:
            return False
        try:
            self._write(self._block_buffer, packed)
        except Exception as exc:  # noqa: BLE001 - a block that will not upload costs a note
            self._note_once(
                "shadow block would not reach the prepass buffer, so the filter probes read the "
                "previous one (%s)" % one_line(exc)
            )
            return False
        self._block_bytes = packed
        return True

    def _cache_key(
        self,
        revision: int,
        state: Dict[str, Any],
        center: Tuple[float, float, float],
        radius: float,
        draws: Any,
        bias_radius: Optional[float] = None,
        edge: Optional[int] = None,
    ) -> Tuple[Any, ...]:
        """The section 5.3 identity of a map's contents.

        ``(revision, res, dir_hash, extent)`` is the contract's tuple, on the *content*
        revision (``context.cache_revision_of``) because that is the half of the frame the
        tuple's other members are a function of; the variant and the
        caster count are added because both change what the map holds -- a vsm frame needs
        the moment pair painted, and a draw set that gained a range gained a caster. The blur
        radius joins the variant for the same reason and no other: it is a value the vsm map is
        painted *with*, so a key that left it out described a map the frame was not holding.
        :meth:`_report_blur` is where a radius too small for the kernel to act is stated, and
        ``stats()`` carries both numbers, so an inert tick of the row is visible without pixels.
        """
        volume = resolve_volume(
            state,
            center=center,
            scene_radius=radius,
            # The frame's edge, not the request: a key that names one size while the map is
            # painted at another is a cache that can never hit on the texture it describes.
            resolution=edge or self.map_edge(),
            bias_radius=bias_radius,
        )
        return (
            revision,
            volume.resolution,
            volume.dir_hash,
            round(volume.extent, 6),
            # ``extent`` alone is the knob; ``half`` is what the knob was multiplied by, and
            # the centre is where the fit moved the window to. A fit that changed either
            # without these two would reuse a map painted for a different region of floor.
            # Quantised at 1e-3 world units, well under one map texel at any resolution.
            round(volume.half, 3),
            tuple(int(round(part * 1000.0)) for part in volume.center),
            # ``shadow.vsm_blur`` rides here as the third member of the variant pair because
            # the radius reaches the map through the blur pass inside :meth:`paint` and through
            # nothing else: a key that did not name it let a still frame reuse a map blurred with
            # the previous value, which made the row inert until the light, the scene, the edge,
            # the mode or the tap count happened to move. Read only for the vsm filter -- pcf and
            # pcss never open the blur, so for them the tuple member is a constant and a radius
            # the map cannot read costs no repaint. Quantised at 1e-3, an order under the row's
            # 0.1 step: a table that hands back 2.3000000000000003 for 2.3 must not repaint.
            (self._filter, self._taps,
             round(float(self._blur_radius), 3) if self._filter == ARP_SHADOW_VSM else 0.0),
            _draw_signature(draws),
        )

    def _report_bias(self, volume: ShadowVolume, feature: Optional[float]) -> None:
        """Record what the bias knobs actually bought on this map, and say so when they did not.

        Three conditions are worth a sentence, and none of them is an error:

        * no caster size, so the normal offset is a fraction of a scene radius and a canopy-sized
          offset can be an order of magnitude wider than the leaf it is supposed to hug;
        * the one texel floor bound a depth lane, so the knob cannot lower the compare any further
          and the map compares a number the panel did not ask for. At the shipped default this does
          not bind, and the note existing at all is the reason: a row whose stops below 0.03125 all
          pack the same texel count has to say which end of the domain is live;
        * a packed depth lane left :data:`SHADOW_BIAS_TEXEL_BUDGET`, which is the arithmetic form
          of "this bias is wider than the map's own error it exists to bridge".

        The budget bullet is a dead-man switch on the shipped asset, not a live warning:
        nine measured combinations all packed a constant 1.280 map texels, inside the
        1.0-to-3.0 budget, so the ``worst > high`` note cannot fire there. The floor
        bullets above keep their explanation, and the note stays armed for an asset or
        a resolution that actually packs past the budget.
        """
        constant, slope = volume.bias_texels
        self._bias_texels = (float(constant), float(slope))
        self._bias_compare_texels = tuple(volume.bias_compare_texels)
        self._bias_normal_texels = float(volume.bias_normal_texels)
        self._bias_unit = float(feature) if feature else float(volume.scene_radius)
        self._bias_sized_by = "caster feature" if feature else "scene radius"
        self._bias_floored = bool(volume.bias_floored)
        low, high = SHADOW_BIAS_TEXEL_BUDGET
        if not feature:
            self._note_once(
                "no caster carries a world box, so shadow.normal_bias is a fraction of the scene "
                "radius (%.4f) rather than of the caster's own feature" % volume.scene_radius
            )
        if volume.bias_floored:
            self._note_once(
                "shadow.bias is under one map texel, so the floor of %.6f world units was packed "
                "in its place: the knob cannot lower the depth compare any further, and only a "
                "larger shadow.bias moves it, because at shadow.resolution %d a larger map makes "
                "the texel the compare is counted in finer by the same factor"
                % (SHADOW_BIAS_TEXEL_FLOOR * volume.texel_world, volume.resolution)
            )
        worst = max(constant, slope)
        if worst > high:
            self._note_once(
                "shadow.bias is %.1f map texels, past the %g to %g texel budget: the depth "
                "compare is wider than the map's own quantisation error, so a receiver the light "
                "has not reached yet answers lit and a shadow sits further down-sun than what "
                "casts it" % (worst, low, high)
            )

    def _report_blur(self, resolution: int) -> None:
        """Record what ``shadow.vsm_blur`` bought on this map, and say so when it bought nothing.

        Two conditions, one sentence. The row is read by :meth:`_blur_pass` only, and only when
        the filter is vsm, so a pcf or pcss frame has nothing to report -- ``params.py`` already
        gates the row on the mode and the panel says why. For a vsm frame the one unreachable
        part of the published range is the sub-texel band: the blur offsets every tap by a
        fraction of ``radius`` texels and floors the result onto a texel centre, so under
        :data:`SHADOW_BLUR_TEXEL_FLOOR` the pass runs, writes the map back, and writes the same
        texels it read. That is the contract 10.101 shape -- the pass encoded, the counters moved
        and no pixel changed -- so it is stated instead of left to the reader.

        The radius is quoted in map texels, which is what the row says it is, so this floor is
        the same at every ``shadow.resolution``. What a coarser map changes is how *little*
        screen area half a texel of it covers, and the note names the map size so that the two
        readings of "it still looks hard edged" can be told apart.
        """
        radius = float(self._blur_radius)
        self._blur_floored = False
        if self._filter != ARP_SHADOW_VSM:
            return
        # Zero is excluded on purpose: it is the row asking for no blur, the kernel takes its
        # documented identity branch, and the switch did exactly what it was told. The dead band
        # is the one that asks for a blur and cannot get one.
        if not 0.0 < radius < SHADOW_BLUR_TEXEL_FLOOR:
            return
        self._blur_floored = True
        self._note_once(
            "shadow.vsm_blur is %.2f map texels, under the %.1f the blur kernel floors a tap "
            "step to: every tap lands back on the texel it started from, so the pass averages "
            "the painted map with itself and any stop in the band gives the same picture. At "
            "shadow.resolution %d the row cannot soften an edge until it reaches %.1f"
            % (radius, SHADOW_BLUR_TEXEL_FLOOR, int(resolution), SHADOW_BLUR_TEXEL_FLOOR)
        )

    def _report_variance(self) -> None:
        """Record what ``shadow.vsm_max_variance`` can ceiling, and say so when it cannot.

        Two dead bands, one sentence each, both on the :meth:`_report_blur` shape. The row is read
        by the vsm filter alone -- ``params.py`` gates it on ``shadow.mode``, and the panel already
        says why a pcf or pcss frame ignores it -- so this method has nothing to report there.

        * at or above :data:`SHADOW_VSM_VARIANCE_CAP` the ceiling is out of the moment map's reach:
          both moments are built from depths confined to the 0..1 window, so their variance cannot
          pass a quarter of it and ``clamp(m.g - m.r*m.r, floor, ceiling)`` answers the raw variance
          for every stop in the band. The shipped default is the bottom of that band, which is the
          shape the audit filed against the row;
        * below ``shadow.vsm_min_variance`` the library takes the larger of the two knobs, so the
          stop 0.0 -- which the CLI does accept, since the row is published from 0.0 -- packs the
          floor rather than a ceiling of nothing.

        Between them the row is effective and measurably so: 0.01 against the default moves 2223
        texels on the reference bake and 0.05 moves 148, while 0.5, 0.75 and 1.0 move none.
        """
        ceiling = float(self._max_variance)
        floor = float(self._min_variance)
        self._variance_inert = False
        self._variance_raised = False
        if self._filter != ARP_SHADOW_VSM:
            return
        if ceiling < floor:
            self._variance_raised = True
            self._note_once(
                "shadow.vsm_max_variance %.4f is under shadow.vsm_min_variance %.4f, so the filter "
                "takes the larger of the two: the ceiling on the map is %.4f, which is the floor's "
                "own setting rather than a wider band of softness" % (ceiling, floor, floor)
            )
        if ceiling >= SHADOW_VSM_VARIANCE_CAP:
            default = float(_param_value({}, "shadow.vsm_max_variance",
                                         SHADOW_VSM_VARIANCE_CAP))
            self._variance_inert = True
            self._note_once(
                "shadow.vsm_max_variance is %.2f, past the %.2f that is all a moment map of 0..1 "
                "window depths can carry, so from %.2f up -- the shipped default %g among them -- "
                "the ceiling cuts nothing. The Chebyshev tail's one sigma ramp still reads it: a "
                "receiver %.2f window depths behind the mean is where a texel first moves; below "
                "%.2f the ceiling binds"
                % (ceiling, SHADOW_VSM_VARIANCE_CAP, SHADOW_VSM_VARIANCE_CAP, default,
                   ceiling ** 0.5, SHADOW_VSM_VARIANCE_CAP)
            )

    def notes(self) -> List[str]:
        """Degrade notes given this round, oldest first. Read, not consumed."""
        return list(self._notes)

    def fidelity_notes(self) -> List[str]:
        """Every shadow switch that cannot move this frame's picture, with the reason.

        :meth:`notes` is the degrade lane: it says what went wrong. This is the fidelity lane: it
        says what is *asking for nothing*, so that a row which leaves the frame alone reads as a
        row with a stated reach rather than as a broken switch. Each line names the parameter, the
        setting that decides it has no effect, and the mechanism, because "inert" without the
        mechanism cannot be told apart from a wiring fault from the outside.

        Three sources, in the order a reader is likely to need them:

        * the filter in force -- the mode is a compile time branch, so a lane only one branch
          loads is a lane the other two never read;
        * the dead bands the reporters already measured: a blur radius that cannot move a tap, a
          variance ceiling above what a moment map can hold, a bias under one texel;
        * ``shadow.enable`` off, which is the whole lane asking for nothing and the one case where
          the answer is a single sentence rather than eleven.

        Read only, and rebuilt per call: the flags it consults are written by
        :meth:`_report_bias`, :meth:`_report_blur` and :meth:`_report_variance` on every encode,
        so a list assembled here cannot outlive the frame that produced it.
        """
        if not self._enabled:
            return ["shadow.enable is off, so no shadow row can change the picture"]
        mode = mode_name(self._filter)
        out: List[str] = []
        if self._filter == ARP_SHADOW_VSM:
            out.append(
                "shadow.mode is %s, which reads the moment map and no depth kernel, so "
                "shadow.bias and shadow.radius reach nothing: the blur radius and the variance "
                "pair are the softness controls here" % mode
            )
        else:
            out.append(
                "shadow.mode is %s, which filters the depth map at read time, so "
                "shadow.vsm_blur, shadow.vsm_min_variance and shadow.vsm_max_variance reach "
                "nothing" % mode
            )
            if self._filter != ARP_SHADOW_PCSS:
                out.append(
                    "shadow.mode is %s, which takes a fixed kernel, so shadow.blocker reaches "
                    "nothing: only pcss searches for blockers and scales the search with it" % mode
                )
        if self._filter == ARP_SHADOW_VSM:
            out.append(
                "shadow.mode is %s, so shadow.samples is the tap count of the moment blur "
                "rather than of a read time kernel: it widens the blur footprint, it does not "
                "smooth the edge by itself" % mode
            )
        if self._blur_floored:
            out.append(
                "shadow.vsm_blur %.2f is under the %.1f texel a tap step is floored to, so "
                "every tap lands back on the texel it started from and the band gives one "
                "picture" % (float(self._blur_radius), SHADOW_BLUR_TEXEL_FLOOR)
            )
        if self._variance_inert:
            out.append(
                "shadow.vsm_max_variance %.3f is at or over the %.2f a moment map of window "
                "depths can hold, so the ceiling cuts nothing above it"
                % (float(self._max_variance), SHADOW_VSM_VARIANCE_CAP)
            )
        if self._variance_raised:
            out.append(
                "shadow.vsm_max_variance %.3f is under shadow.vsm_min_variance, so the filter "
                "takes the floor and the stop packs a number the row did not ask for"
                % float(self._max_variance)
            )
        if self._bias_floored:
            out.append(
                "shadow.bias is under one map texel at shadow.resolution %d, so the floor is "
                "packed in its place and the row cannot lower the depth compare any further"
                % int(self._res)
            )
        return out

    def _note_once(self, text: str) -> None:
        """Record a condition that will still be true next frame, at most once.

        ``ArpPipeline.notes()`` drops a repeated line on the way out, but the stage owns
        ``self._notes`` for the life of the session, and a fit that caps its reach or a
        caster that never gains an index range would add a sentence per frame.
        """
        line = one_line(text)
        if line and line not in self._notes:
            self._notes.append(line)

    def stats(self) -> Dict[str, Any]:
        """Counts and CPU milliseconds.

        ``shadow_reused`` is SPEC section 5.3's name for the cache hit. Every ``*_ms`` entry
        brackets Python calls -- the device this pass draws on carries no
        ``timestamp-query``, so there is no GPU timestamp to read here -- and a big number
        means the app was busy, not that the map was expensive.
        """
        return {
            "enabled": self._enabled,
            "resolution": self._res,
            "mode": mode_name(self._filter),
            "samples": self._taps,
            "shadow_paints": self._paints,
            "shadow_paints_last": int(self._paints_last),
            "shadow_reused": self._reuses,
            # The caster-feature cache: walks (misses), hits (frames the walk was skipped
            # on), the CPU milliseconds the walks cost, and the value itself so a reader
            # can check a cached answer against a fresh derivation without wrapping the
            # module seam. ``shadow_bias_unit``/``shadow_bias_sized_by`` remain the pair
            # that says what the value was spent on.
            "shadow_feature_walks": self._feature_walks,
            "shadow_feature_hits": self._feature_hits,
            "shadow_feature_ms": round(self._feature_ms, 4),
            "shadow_feature": (
                None if self._feature_cache is None
                else None if self._feature_cache[1] is None
                else round(float(self._feature_cache[1]), 6)
            ),
            "shadow_draw_calls": self._draw_calls,
            "shadow_draw_calls_last": self._draw_calls_last,
            "shadow_skipped_draws": self._skipped_draws,
            "shadow_blurs": self._blurs,
            "shadow_probes": self._probes,
            "shadow_rebuilds": self._rebuilds,
            "shadow_released": self._released,
            "shadow_textures": self._texture_creations,
            "shadow_truncations": self._truncations,
            "shadow_painted_for": self._painted_for,
            "shadow_scratch_slots": self._scratch_slots,
            "shadow_variants": len(self._modules),
            # The bias, as the size it actually is: the packed depth lanes and the normal offset,
            # each in map texels, the world distance the normal offset is a fraction of, and which
            # of the two answers that number. ``shadow_bias_compare_texels`` is the face-on and the
            # grazing end of the same packed pair, so a bias in band face-on cannot hide how far it
            # grows where the light rakes. ``shadow_bias_floored`` is the one case where the packed
            # value is not the value the parameter asked for, and ``shadow_bias_texel_budget`` is the
            # range this stage expects a bias to live in -- quoted, never enforced.
            "shadow_bias_texels": round(float(self._bias_texels[0]), 3),
            "shadow_bias_slope_texels": round(float(self._bias_texels[1]), 3),
            "shadow_bias_compare_texels": [round(float(v), 3)
                                           for v in self._bias_compare_texels],
            "shadow_bias_normal_texels": round(float(self._bias_normal_texels), 3),
            "shadow_bias_unit": (
                None if self._bias_unit is None else round(float(self._bias_unit), 6)
            ),
            "shadow_bias_sized_by": self._bias_sized_by,
            "shadow_bias_floored": bool(self._bias_floored),
            "shadow_bias_texel_budget": [float(SHADOW_BIAS_TEXEL_BUDGET[0]),
                                         float(SHADOW_BIAS_TEXEL_BUDGET[1])],
            # The two constants the bias law is made of, so a reader can go from a knob value to the
            # compare without the source open: the gain per unit, and the slope the grazing end of
            # ``shadow_bias_compare_texels`` used.
            "shadow_bias_texels_per_unit": float(SHADOW_BIAS_TEXELS_PER_UNIT),
            "shadow_bias_slope_cap": float(SHADOW_SLOPE_CAP),
            "shadow_ensure_ms": round(self._ensure_ms, 4),
            "shadow_encode_ms": round(self._encode_ms, 4),
            "shadow_paint_ms": round(self._paint_ms, 4),
            "shadow_blur_ms": round(self._blur_ms, 4),
            # The blur, as the map has it: the radius in force this frame, the radius the
            # resident map was painted with, whether that radius could move a tap, and the floor
            # the answer was measured against. ``shadow_blur`` != ``shadow_blur_painted`` on a vsm
            # frame reads as a stale map, which is the exact shape this row used to have.
            "shadow_blur": round(float(self._blur_radius), 4),
            "shadow_blur_painted": (
                None if self._blur_painted_for is None
                else round(float(self._blur_painted_for), 4)
            ),
            "shadow_blur_floored": bool(self._blur_floored),
            "shadow_blur_texel_floor": float(SHADOW_BLUR_TEXEL_FLOOR),
            # The read-time kernel as the map has it, which is NOT the published row: the frame
            # scales shadow.radius by the resident edge over SHADOW_RADIUS_REF and again by the
            # receiver's slope, so a sweep that quotes the row cannot say what the disk was. These
            # are the two ends of that law, and the floor every mode is lifted to.
            "shadow_radius": round(float(self._radius), 4),
            "shadow_radius_texels": round(self.radius_texels(), 4),
            "shadow_radius_ref": int(SHADOW_RADIUS_REF),
            "shadow_radius_slope_max": float(RADIUS_SLOPE_MAX),
            "shadow_visibility_floor": float(SHADOW_VISIBILITY_FLOOR),
            # The variance ceiling as the map has it: the number the row asked for, the cap the two
            # moments put on it, and the two answers that say whether it binds. Both flags are vsm
            # only, both are spoken on the note lane, and an operator who parks the row at 1.0 can
            # read from ``shadow_variance_inert`` that the picture is the one 0.25 already gives.
            "shadow_max_variance": round(float(self._max_variance), 4),
            "shadow_variance_cap": float(SHADOW_VSM_VARIANCE_CAP),
            "shadow_variance_inert": bool(self._variance_inert),
            "shadow_variance_raised": bool(self._variance_raised),
            "shadow_probe_ms": round(self._probe_ms, 4),
            # The fidelity lane, beside the degrade lane: which rows cannot move this frame and the
            # mechanism that says so. A caller that sees a row parked on a value it cannot read
            # off the picture should find the sentence here rather than infer a fault.
            "shadow_fidelity_notes": self.fidelity_notes(),
        }

    def reset(self, reason: str) -> None:
        """Drop the reuse cache so the next frame repaints. Contents stay resident.

        A cache-dropping action only, under the split in ``pipeline._sync_state``: a frame
        that moved the camera and nothing else does not reach here. That is the correct
        reach, not a licence -- the map this key describes is painted along the light axis
        over the caster set, and :meth:`_cache_key` reads no viewer quantity and no
        ``camera_revision``, so the entry that survives the orbit is the entry the orbit
        would have repainted byte for byte. The note is what keeps the claim checkable: it is
        appended only when a key was actually dropped, so a session that only turned the
        camera leaves no "cache dropped" line in ``notes()`` to be read as one.
        """
        if self._painted_for is not None:
            self._notes.append("shadow map cache dropped: %s" % one_line(reason)[:96])
        self._painted_for = None
        # The feature cache rides the same covenant as the map key: an action that refuses
        # to vouch for the map's contents cannot vouch for the walk's either, and the cost
        # of one re-derivation on a frame that is about to repaint is nothing.
        self._feature_cache = None

    def dispose(self) -> None:
        """Release every texture, buffer, layout, bind group and pipeline made here."""
        if self._disposed:
            return
        self._disposed = True
        self._release("dispose")
        for buffer in (self._block_buffer, self._scratch_buffer, self._dummy_table, self._dummy_params):
            _destroy(buffer)
        self._block_buffer = None
        self._scratch_buffer = None
        self._dummy_table = None
        self._dummy_params = None
        self._scratch_slots = 0
        self._scratch_draws = -1
        self._groups.clear()
        self._group_owner = ()
        # The material stand-in is the one group this stage makes that :meth:`_release` never
        # touches -- it belongs to no resolution -- so its own objects are destroyed here. A
        # sampler has no destroy(): ``_destroy`` takes the AttributeError that raises as the
        # second release it is not, and the object goes with the device.
        for lane in (self._standby_textures, self._standby_buffers, self._standby_samplers):
            for resource in lane:
                _destroy(resource)
        self._standby_textures = []
        self._standby_buffers = []
        self._standby_samplers = []
        # The pipeline layout is dropped with the pipelines: wgpu-py does not take ownership
        # of the layout object, so a rebuilt pipeline leaves one reachable from nowhere else.
        self._layouts.clear()
        self._pipelines.clear()
        self._modules.clear()
        self._volume = None
        self._painted_for = None
        self._feature_cache = None

    # -- allocation -------------------------------------------------------

    def materialise(self, resolution: Optional[int] = None) -> int:
        """Build the map, the field and the uniform buffers for ``resolution``.

        Public because a section 5.3 cache is only interesting once the map exists, and because a
        test that measures "the 2048 texture is gone after a 1024 request" needs the
        allocation to happen outside a frame. Idempotent at the same size; a different size
        releases the old set first, which is the rebuild the contract asks for.

        With no argument this allocates the *requested* map and not the one that happens to be
        resident: ``_res_wanted`` outranks ``_res`` inside :meth:`map_edge`. A frame that has an
        attachment to paint into asks :meth:`map_edge` for the pool's size instead and reaches
        this method through :meth:`paint` with that number already chosen.
        """
        if self._disposed:
            raise ShadowStageError("shadow stage is disposed")
        res = self.map_edge(None, resolution)
        if res != self._res:
            if self._res:
                self._notes.append(
                    "shadow map rebuilt at %d texels (was %d)" % (res, self._res)
                )
            self._release("resolution")
            self._res = res
            self._rebuilds += 1
            self._painted_for = None
        self._ensure_block_buffer()
        self._ensure_depth()
        self._ensure_field()
        return res

    def _ensure_depth(self) -> None:
        if self._depth_tex is not None:
            return
        usage = int(wgpu.TextureUsage.RENDER_ATTACHMENT) | int(wgpu.TextureUsage.TEXTURE_BINDING)
        self._depth_tex = self._make_texture(
            "arp-shadow-depth", (self._res, self._res, 1), DEPTH_FORMAT, usage
        )
        self._depth_view = self._depth_tex.create_view(label="arp-shadow-depth-view")

    def _ensure_field(self) -> None:
        """The r32float readback field, which is also a float dummy for unused bindings.

        Sized to the map so ``cs_shadow_copy`` can write one texel per map texel, and it is
        the texture a pcf or pcss pass binds at g3/1 and g3/2 where the shader still declares
        a moment lane. Nothing in that variant reads it, and a second dummy texture for the
        same purpose would be a larger allocation to say the same thing.
        """
        if self._field_tex is not None:
            return
        usage = (
            int(wgpu.TextureUsage.STORAGE_BINDING)
            | int(wgpu.TextureUsage.COPY_SRC)
            | int(wgpu.TextureUsage.TEXTURE_BINDING)
        )
        self._field_tex = self._make_texture(
            "arp-shadow-field", (self._res, self._res, 1), FIELD_FORMAT, usage
        )
        self._field_view = self._field_tex.create_view(label="arp-shadow-field-view")

    def _ensure_moments(self) -> None:
        """The rg16float pair, which only a vsm frame needs."""
        if self._res <= 0:
            self._res = self._res_wanted or DEFAULT_SHADOW_RESOLUTION
        usage = int(wgpu.TextureUsage.RENDER_ATTACHMENT) | int(wgpu.TextureUsage.TEXTURE_BINDING)
        if self._moments_tex is None:
            self._moments_tex = self._make_texture(
                "arp-shadow-moments", (self._res, self._res, 1), MOMENT_FORMAT, usage
            )
            self._moments_view = self._moments_tex.create_view(label="arp-shadow-moments-view")
        if self._ping_tex is None:
            self._ping_tex = self._make_texture(
                "arp-shadow-moment-ping", (self._res, self._res, 1), MOMENT_FORMAT, usage
            )
            self._ping_view = self._ping_tex.create_view(label="arp-shadow-moment-ping-view")

    def _make_texture(self, label: str, size: Tuple[int, int, int], fmt: str, usage: int) -> Any:
        texture = self._device.create_texture(
            label=label,
            size=size,
            usage=usage,
            dimension=str(wgpu.TextureDimension.d2),
            format=fmt,
            mip_level_count=1,
            # ARP is single sample by contract. The count is a literal and there is no
            # probe: device.msaa_sample_count answers the shipped path's question, once, and
            # a second opinion here is exactly how two code paths start disagreeing.
            sample_count=1,
        )
        self._texture_creations += 1
        return texture

    def _release(self, reason: str) -> None:
        """Destroy what the stage owns and forget the groups that named it.

        Adopted attachments -- dev6's textures -- are dropped from the cache rather than
        destroyed: this stage did not make them and cannot unmake them.
        """
        for name in ("depth", "moments", "ping", "field", "dummy_depth", "dummy_float"):
            texture = getattr(self, "_%s_tex" % name)
            if texture is None:
                continue
            if not self._adopted.get(name):
                _destroy(texture)
                self._released += 1
            setattr(self, "_%s_tex" % name, None)
            setattr(self, "_%s_view" % name, None)
        self._adopted.clear()
        self._groups.clear()
        self._group_owner = ()
        self._blurred = False
        # No attachments, so no blurred map to account for. Left as None rather than the last
        # radius: the next frame has to paint, and a number that outlives the texture it
        # describes is a report of something that is not there.
        self._blur_painted_for = None
        if reason == "disabled":
            self._notes.append("shadow map released: shadow.enable is off")

    def _ensure_block_buffer(self) -> None:
        if self._block_buffer is not None:
            return
        self._block_buffer = self._device.create_buffer(
            label="arp-shadow-block",
            size=ARP_SHADOW_BLOCK_SIZE,
            usage=int(wgpu.BufferUsage.UNIFORM) | int(wgpu.BufferUsage.COPY_DST),
        )
        # A buffer that has never been written holds whatever the driver handed out, not the
        # block this stage last resolved, so the byte memo starts empty and the next publish
        # writes for real.
        self._block_bytes = b""

    def _ensure_scratch(self, draws: int) -> int:
        """Grow the per draw scratch to ``draws`` ranges plus the pass constants.

        Slot ``SHADOW_CONST_SLOTS + i`` holds ``vec4<u32>(i, 0, 0, 0)``: the vertex stage
        reads lane 0 as the index of its ``ArpDraw`` record. One buffer and one bind group
        therefore serve a whole caster list, with the record index arriving as a dynamic
        offset instead of one bind group per range. Slots 0..4 hold the constants of the
        blur, copy, acne and probe entries.

        The table is written when it is (re)allocated and not again per paint, because its
        contents depend only on how many slots there are.
        """
        stride = max(16, _align_of(self._device, "min-uniform-buffer-offset-alignment", 256))
        need = SHADOW_CONST_SLOTS + max(0, int(draws))
        if self._scratch_buffer is not None and self._scratch_slots >= need and stride == self._scratch_stride:
            return self._scratch_stride
        if self._scratch_buffer is not None:
            _destroy(self._scratch_buffer)
            self._released += 1
            self._groups.pop("g0", None)
            self._group_owner = ()
        capacity = need + max(1, need // 2)
        lanes = max(4, stride // 4)
        data = np.zeros((capacity, lanes), np.uint32)
        # Row SHADOW_CONST_SLOTS + i holds the index i, not i + SHADOW_CONST_SLOTS: the vertex
        # stage reads the lane as an offset into ArpDraws, so the run of record indices starts
        # at zero one row after the last constants slot.
        if capacity > SHADOW_CONST_SLOTS:
            data[SHADOW_CONST_SLOTS:, 0] = np.arange(
                capacity - SHADOW_CONST_SLOTS, dtype=np.uint32
            )
        # Row 0 is the constants slot, so its lanes carry the pass parameters instead of the
        # record index. Restating them here is what keeps a grow from wiping the values the
        # blur or a probe wrote into a slot that outlived the buffer.
        for index, value in enumerate(self._const_values[:4]):
            data[0, index] = int(value) & 0xFFFFFFFF
        self._scratch_buffer = self._device.create_buffer(
            label="arp-shadow-scratch",
            size=stride * capacity,
            usage=int(wgpu.BufferUsage.UNIFORM) | int(wgpu.BufferUsage.COPY_DST),
        )
        self._write(self._scratch_buffer, data.reshape(-1).tobytes())
        self._scratch_stride = stride
        self._scratch_slots = capacity
        self._scratch_draws = int(draws)
        return stride

    def _write(self, buffer: Any, payload: bytes) -> None:
        if self._queue is None:
            raise ShadowStageError("the device exposes no queue to write uniforms with")
        self._queue.write_buffer(buffer, 0, payload)

    def _write_slot(self, row: int, values: Sequence[int]) -> None:
        """Put one ``vec4<u32>`` into scratch row ``row``.

        A row per pass, not one row rewritten per pass, because two queue writes to the same
        bytes before a single submit leave the buffer holding only the last of them: the row
        and column blur passes would both run with the column radius. Row 0 is the constants
        slot the copy, acne and probe entries read at offset 0; rows 1 and 2 are the two blur
        axes; row 3 onward is reserved for a future entry and rows 5 and up hold draw indices.
        """
        if self._queue is None:
            raise ShadowStageError("the device exposes no queue to write uniforms with")
        stride = self._ensure_scratch(0)
        record = np.zeros(4, np.uint32)
        for index, value in enumerate(list(values)[:4]):
            record[index] = int(value) & 0xFFFFFFFF
        if int(row) == 0:
            self._const_values = tuple(int(part) for part in record)
        self._queue.write_buffer(self._scratch_buffer, stride * int(row), record.tobytes())

    def _write_const(self, values: Sequence[int]) -> None:
        """The constants slot (row 0): what a pass bound at dynamic offset 0 reads."""
        self._write_slot(0, values)

    # -- geometry plumbing ------------------------------------------------

    def _draw_range(self, record: Any) -> Optional[Tuple[int, int, int]]:
        """``(index_count, first_index, base_vertex)`` of one record, or ``None``.

        ``first_index`` is ``index_base``: dev2's merged index buffer holds the source
        ranges back to back, so the offset into it is where this range starts.
        ``base_vertex`` is ``vertex_base``: the indices themselves were copied verbatim, so
        they still name records inside their own geometry, and the fixed function add is
        what turns one into an offset into the merged buffer. A record with no range is
        skipped and counted rather than guessed at, because a zero length draw is how a
        wrong offset turns into a stall instead of a note.
        """
        if record is None:
            return None
        count = int(getattr(record, "index_count", 0) or 0)
        if count <= 0:
            count = int(getattr(record, "prim_count", 0) or 0) * 3
        if count <= 0:
            return None
        first = int(getattr(record, "index_base", 0) or 0)
        return (count, first, int(getattr(record, "vertex_base", 0) or 0))

    # -- pipelines --------------------------------------------------------

    def _module(self, filt: int, taps: int) -> Any:
        """The compiled shader for one variant, cached by pair.

        The cache is the section 5.3 "a slider that changes only a radius costs no compile"
        property: the radius is a scratch lane, so it never reaches here at all.
        """
        key = (int(filt), int(taps))
        cached = self._modules.get(key)
        if cached is not None:
            return cached
        source = set_variant_constants(read_source(), key[0], key[1])
        try:
            module = self._device.create_shader_module(
                label="arp-shadow-%s-%d" % (mode_name(filt), taps), code=source
            )
        except Exception as exc:
            raise ShadowStageError(
                "shadow variant %s/%d failed to compile: %s"
                % (mode_name(filt), taps, one_line(exc))
            ) from exc
        self._modules[key] = module
        return module

    def _layout(self, which: str) -> Any:
        """One of the stage's four bind group layouts, built once and cached."""
        cached = self._layouts.get(which)
        if cached is not None:
            return cached
        all_stages = int(
            wgpu.ShaderStage.VERTEX | wgpu.ShaderStage.FRAGMENT | wgpu.ShaderStage.COMPUTE
        )
        vertex_only = int(wgpu.ShaderStage.VERTEX)
        read_stages = int(wgpu.ShaderStage.FRAGMENT | wgpu.ShaderStage.COMPUTE)
        # The draw table is read by the vertex stage for its transform row and by the fragment
        # stage for the two lanes the alpha cutout asks about, so it cannot stay vertex only.
        geometry_stages = int(wgpu.ShaderStage.VERTEX | wgpu.ShaderStage.FRAGMENT)
        uniform = str(wgpu.BufferBindingType.uniform)
        storage = str(wgpu.BufferBindingType.read_only_storage)
        if which == "g0":
            entries = [
                {
                    "binding": 2,
                    "visibility": all_stages,
                    "buffer": {
                        "type": uniform,
                        "has_dynamic_offset": False,
                        "min_binding_size": ARP_SHADOW_BLOCK_SIZE,
                    },
                },
                {
                    "binding": 4,
                    "visibility": geometry_stages,
                    "buffer": {
                        "type": storage,
                        "has_dynamic_offset": False,
                        "min_binding_size": ARP_DRAW_RECORD_SIZE,
                    },
                },
                {
                    "binding": 5,
                    "visibility": all_stages,
                    "buffer": {
                        "type": uniform,
                        # The dynamic offset is the per draw record index. Without it the
                        # stage would build one bind group per caster range per paint.
                        "has_dynamic_offset": True,
                        "min_binding_size": 16,
                    },
                },
            ]
        elif which == "g3":
            entries = [
                {
                    "binding": 0,
                    "visibility": read_stages,
                    # A depth sample type is the only legal entry for a depth32float view.
                    # There is no "texture_type" key in a bind group layout entry -- the view
                    # the caller binds says whether it is depth -- so the three real fields
                    # are all that appear here.
                    "texture": {
                        "sample_type": str(wgpu.TextureSampleType.depth),
                        "view_dimension": str(wgpu.TextureViewDimension.d2),
                        "multisampled": False,
                    },
                },
                {
                    "binding": 1,
                    "visibility": read_stages,
                    # Unfilterable float, not float: rg16float and r32float are both non
                    # filterable formats in WebGPU, and a layout that asks for the filterable
                    # sample type is rejected against either view. WGSL's texture_2d<f32> is
                    # binding compatible with both spellings, and the library only ever
                    # textureLoads these lanes, never samples them, so nothing is lost.
                    "texture": {
                        "sample_type": str(wgpu.TextureSampleType.unfilterable_float),
                        "view_dimension": str(wgpu.TextureViewDimension.d2),
                    },
                },
                {
                    "binding": 2,
                    "visibility": read_stages,
                    # Unfilterable float, not float: rg16float and r32float are both non
                    # filterable formats in WebGPU, and a layout that asks for the filterable
                    # sample type is rejected against either view. WGSL's texture_2d<f32> is
                    # binding compatible with both spellings, and the library only ever
                    # textureLoads these lanes, never samples them, so nothing is lost.
                    "texture": {
                        "sample_type": str(wgpu.TextureSampleType.unfilterable_float),
                        "view_dimension": str(wgpu.TextureViewDimension.d2),
                    },
                },
                {
                    "binding": 3,
                    "visibility": vertex_only,
                    "buffer": {
                        "type": storage,
                        "has_dynamic_offset": False,
                        "min_binding_size": ARP_DRAW_PARAMS_SIZE,
                    },
                },
            ]
        elif which == "g2":
            from ..geometry import MATERIAL_SIZE

            # The shipped material group, entry for entry, because the groups bound here are the
            # ones ``materials_gpu`` built for the shading pass and wgpu 0.33 matches a bind
            # group's layout against the pipeline's structurally (measured, and the same argument
            # ``raster._material_layout`` makes for the pass that shades). The mask is the
            # library's FRAGMENT | COMPUTE rather than this stage's FRAGMENT for exactly that
            # reason: a narrower copy of a wider layout is not a match, and the objects being
            # bound were made against the wide one.
            #
            # ``ctx`` is not consulted for the layout object the way the shading pass is: this
            # stage runs before anything has packed a frame group to borrow, and the seam hands
            # no material layout over in ``ArpFrameContext`` at all.
            entries = [
                {
                    "binding": 0,
                    "visibility": read_stages,
                    "sampler": {"type": str(wgpu.SamplerBindingType.filtering)},
                },
                {
                    "binding": 1,
                    "visibility": read_stages,
                    "texture": {
                        "sample_type": str(wgpu.TextureSampleType.float),
                        "view_dimension": str(wgpu.TextureViewDimension.d2),
                        "multisampled": False,
                    },
                },
                {
                    "binding": 2,
                    "visibility": read_stages,
                    "texture": {
                        "sample_type": str(wgpu.TextureSampleType.float),
                        "view_dimension": str(wgpu.TextureViewDimension.d2),
                        "multisampled": False,
                    },
                },
                {
                    "binding": 3,
                    "visibility": read_stages,
                    "buffer": {
                        "type": storage,
                        "has_dynamic_offset": False,
                        "min_binding_size": MATERIAL_SIZE,
                    },
                },
            ]
        elif which == "g4":
            entries = [
                {
                    "binding": 0,
                    "visibility": read_stages,
                    "storage_texture": {
                        "format": FIELD_FORMAT,
                        "view_dimension": str(wgpu.TextureViewDimension.d2),
                        # write_only is the enum's spelling; the WGSL side says `write` in
                        # texture_storage_2d<r32float, write>. Two names, one access mode.
                        "access": str(wgpu.StorageTextureAccess.write_only),
                    },
                }
            ]
        else:
            raise ShadowStageError("unknown shadow bind group layout %s" % which)
        layout = self._device.create_bind_group_layout(
            label="arp-shadow-%s-layout" % which, entries=entries
        )
        self._layouts[which] = layout
        return layout

    def _empty_layout(self, index: int) -> Any:
        """An entry less bind group layout, for a group this pass does not use.

        A pipeline layout is a list indexed by group, so reaching group 3 from group 0 means
        naming groups 1 and 2, and wgpu-py takes no ``None`` placeholder there. wgpu-core then
        treats every named layout as one that must be bound, even an empty one, which is why
        :meth:`_empty_group` exists next to it: an unbound empty group is a rejected draw.

        Group 1 -- the shipped frame block -- is the only hole left since the prepass started
        reading a material: the cutout needs the record's own ``Material`` row and nothing the
        camera knows, so group 2 is a real layout now and the frame block stays a pass the
        shadow map has no use for.
        """
        key = "empty%d" % index
        cached = self._layouts.get(key)
        if cached is not None:
            return cached
        layout = self._device.create_bind_group_layout(
            label="arp-shadow-empty-g%d-layout" % index, entries=[]
        )
        self._layouts[key] = layout
        return layout

    def _empty_group(self, index: int) -> Any:
        """The bind group that satisfies one empty layout."""
        key = "empty_group%d" % index
        cached = self._layouts.get(key)
        if cached is not None:
            return cached
        group = self._device.create_bind_group(
            label="arp-shadow-empty-g%d" % index, layout=self._empty_layout(index), entries=[]
        )
        self._layouts[key] = group
        return group

    def _pipeline_layout(self) -> Any:
        cached = self._layouts.get("pipeline")
        if cached is not None:
            return cached
        layout = self._device.create_pipeline_layout(
            label="arp-shadow-layout",
            bind_group_layouts=[
                self._layout("g0"),
                self._empty_layout(1),
                self._layout("g2"),
                self._layout("g3"),
                self._layout("g4"),
            ],
        )
        self._layouts["pipeline"] = layout
        return layout

    def _material_standby(self) -> Any:
        """The group bound at group 2 by a pass that evaluates no material.

        Three callers need it. Every blur, copy, acne and probe pass shares this stage's one
        pipeline layout -- one WGSL module is one layout -- and that layout now names a material
        group the entry points in question never read, so something has to sit in the slot. The
        second is a paint whose caster list came back empty: the pass still exists to clear the
        map, and wgpu wants the groups a pipeline names bound even behind zero draws. The third is
        one caster row of a live paint that carries no ``material_group``: the cutout is answered
        for it as "cut nothing" -- the conservative direction, the same one a material row with no
        threshold of its own takes -- and :meth:`_paint_pass` says so in ``notes()`` rather than
        letting a denser-than-screen shadow arrive without a sentence.

        The row is ``pack_material((1, 1, 1, 1), 0.0, 0, 0)`` -- opaque, no maps, the standard
        model -- and the threshold is ``0.0`` rather than :data:`ALPHA_CLIP_UNSET` on purpose.
        0.0 is the value the material API reserves for "discard no fragments", which is the
        honest statement for a stand-in; the negative sentinel means "ask the frame", and this
        stage binds no frame block to ask. The two placeholder views are what
        ``materials_gpu`` binds for a material whose map file is missing, in 1x1 form: a
        complete group, not a partial one.
        """
        cached = self._layouts.get("standby_group")
        if cached is not None:
            return cached
        from ..geometry import MATERIAL_SIZE, pack_material

        white = np.zeros((1, 1, 4), np.uint8)
        white[:, :] = (255, 255, 255, 255)
        binding = int(wgpu.TextureUsage.TEXTURE_BINDING) | int(wgpu.TextureUsage.COPY_DST)
        views = []
        for name in ("bc", "nm"):
            texture = self._device.create_texture(
                label="arp-shadow-%s-placeholder" % name,
                size=(1, 1, 1),
                sample_count=1,
                dimension=str(wgpu.TextureDimension.d2),
                format="rgba8unorm",
                usage=binding,
            )
            self._queue.write_texture(
                {"texture": texture, "mip_level": 0, "origin": (0, 0, 0)},
                white.tobytes(),
                {"bytes_per_row": 4, "rows_per_image": 1},
                (1, 1, 1),
            )
            views.append(texture.create_view(label="arp-shadow-%s-placeholder-view" % name))
            self._standby_textures.append(texture)
        buffer = self._device.create_buffer(
            label="arp-shadow-material-placeholder",
            size=MATERIAL_SIZE,
            usage=int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_DST),
        )
        self._queue.write_buffer(
            buffer, 0, pack_material((1.0, 1.0, 1.0, 1.0), 0.0, 0, 0).tobytes()
        )
        self._standby_buffers.append(buffer)
        sampler = self._device.create_sampler(
            label="arp-shadow-map-sampler",
            address_mode_u="clamp-to-edge",
            address_mode_v="clamp-to-edge",
        )
        self._standby_samplers.append(sampler)
        group = self._device.create_bind_group(
            label="arp-shadow-standby-g2",
            layout=self._layout("g2"),
            entries=[
                {"binding": 0, "resource": sampler},
                {"binding": 1, "resource": views[0]},
                {"binding": 2, "resource": views[1]},
                {"binding": 3, "resource": {"buffer": buffer, "offset": 0, "size": MATERIAL_SIZE}},
            ],
        )
        self._layouts["standby_group"] = group
        return group

    def _bind_holes(self, pass_obj: Any) -> None:
        """Bind the groups a pass names in its layout without drawing anything that reads them.

        One helper because every pass in this stage owes the same binds, and a pass that forgets
        one fails at draw time with a message that does not say which group.
        """
        # No dynamic offsets: an empty layout has no dynamic binding to offset, and wgpu
        # counts the offsets it is given against the layout rather than ignoring extras.
        pass_obj.set_bind_group(1, self._empty_group(1), ())
        pass_obj.set_bind_group(2, self._material_standby(), ())

    def _vertex_state(self) -> List[Dict[str, Any]]:
        """Eight float32x4 slots, stride 128 -- dev2's merged vertex record.

        Delegated to ``geometry.vertex_attributes`` for the reason the renderer delegates:
        the offsets must not drift from ``pack_vertices``. The struct in arp_shadow.wgsl is
        named apart (``ArpShadowVertex``) but is layout identical.
        """
        from ..geometry import VERTEX_STRIDE, vertex_attributes

        return [
            {
                "array_stride": int(VERTEX_STRIDE),
                "step_mode": str(wgpu.VertexStepMode.vertex),
                "attributes": vertex_attributes(),
            }
        ]

    def _pipeline(self, filt: int, taps: int, role: str) -> Any:
        """Build or fetch one pipeline of one variant. ``role`` picks the entry points."""
        key = ((int(filt), int(taps)), role)
        cached = self._pipelines.get(key)
        if cached is not None:
            return cached
        module = self._module(filt, taps)
        layout = self._pipeline_layout()
        label = "arp-shadow-%s-%s-%d" % (role, mode_name(filt), taps)
        multisample = {"count": 1, "mask": 0xFFFFFFFF, "alpha_to_coverage_enabled": False}
        try:
            if role == "paint":
                # The pcf and pcss maps ARE the depth attachment, so the pass has no colour
                # target at all and the fragment stage returns nothing. vsm writes (d, d*d)
                # beside it, through the same triangles and the same depth test.
                targets: List[Dict[str, Any]] = []
                entry = SHADER_ENTRY_DEPTH
                if filt == ARP_SHADOW_VSM:
                    targets = [{"format": MOMENT_FORMAT}]
                    entry = SHADER_ENTRY_MOMENTS
                pipeline = self._device.create_render_pipeline(
                    label=label,
                    layout=layout,
                    vertex={
                        "module": module,
                        "entry_point": SHADER_ENTRY_GEOMETRY,
                        "buffers": self._vertex_state(),
                    },
                    fragment={"module": module, "entry_point": entry, "targets": targets},
                    primitive={
                        "topology": str(wgpu.PrimitiveTopology.triangle_list),
                        "front_face": str(wgpu.FrontFace.ccw),
                        # Nothing is culled: a leaf quad whose winding is wrong still has to
                        # occlude, and two sided material is a shading decision.
                        "cull_mode": str(wgpu.CullMode.none),
                    },
                    depth_stencil={
                        "format": DEPTH_FORMAT,
                        "depth_write_enabled": True,
                        "depth_compare": str(wgpu.CompareFunction.less),
                    },
                    multisample=multisample,
                )
            elif role == "blur":
                pipeline = self._device.create_render_pipeline(
                    label=label,
                    layout=layout,
                    vertex={
                        "module": module,
                        "entry_point": SHADER_ENTRY_FULLSCREEN,
                        "buffers": [],
                    },
                    fragment={
                        "module": module,
                        "entry_point": SHADER_ENTRY_BLUR,
                        "targets": [{"format": MOMENT_FORMAT}],
                    },
                    primitive={
                        "topology": str(wgpu.PrimitiveTopology.triangle_list),
                        "front_face": str(wgpu.FrontFace.ccw),
                        "cull_mode": str(wgpu.CullMode.none),
                    },
                    # No depth state: the blur reads and writes colour images only, and an
                    # attachment here would be a cleared depth nobody samples.
                    multisample=multisample,
                )
            elif role in ("copy", "acne", "probe"):
                entry = {
                    "copy": SHADER_ENTRY_COPY,
                    "acne": SHADER_ENTRY_ACNE,
                    "probe": SHADER_ENTRY_PROBE,
                }[role]
                # The compute descriptor is a dict under `compute`, unlike a render
                # pipeline's separate vertex/fragment keys: same fields, one more level.
                pipeline = self._device.create_compute_pipeline(
                    label=label,
                    layout=layout,
                    compute={"module": module, "entry_point": entry},
                )
            else:
                raise ShadowStageError("unknown shadow pass role %s" % role)
        except ShadowStageError:
            raise
        except Exception as exc:
            raise ShadowStageError("shadow pipeline %s failed: %s" % (label, one_line(exc))) from exc
        self._pipelines[key] = pipeline
        return pipeline

    # -- bind groups ------------------------------------------------------

    def _ensure_dummies(self) -> None:
        """Two small textures that stand in for a lane a pass never reads.

        wgpu records a usage for every binding a pass is handed, not only for the ones its
        shader touches, so a texture cannot be both attached and bound as a sample in one
        pass. The paint pass writes the depth map and the blur passes write a moment map, and
        both of the layout's texture lanes still have to name something -- hence a small depth
        texture and a small float texture, allocated once next to the map and never written.
        """
        if self._dummy_depth_tex is None:
            self._dummy_depth_tex = self._make_texture(
                "arp-shadow-dummy-depth",
                (DUMMY_SIZE, DUMMY_SIZE, 1),
                DEPTH_FORMAT,
                int(wgpu.TextureUsage.TEXTURE_BINDING),
            )
            self._dummy_depth_view = self._dummy_depth_tex.create_view(
                label="arp-shadow-dummy-depth-view"
            )
        if self._dummy_float_tex is None:
            self._dummy_float_tex = self._make_texture(
                "arp-shadow-dummy-float",
                (DUMMY_SIZE, DUMMY_SIZE, 1),
                FIELD_FORMAT,
                int(wgpu.TextureUsage.TEXTURE_BINDING),
            )
            self._dummy_float_view = self._dummy_float_tex.create_view(
                label="arp-shadow-dummy-float-view"
            )

    def _group(self, label: str, depth: Any, moments: Any, source: Any, params: Any) -> Any:
        """One group 3, spelled out so each pass names exactly the views it may read."""
        return self._device.create_bind_group(
            label=label,
            layout=self._layout("g3"),
            entries=[
                {"binding": 0, "resource": depth},
                {"binding": 1, "resource": moments},
                {"binding": 2, "resource": source},
                {"binding": 3, "resource": params},
            ],
        )

    def _bind_groups(self, draws: Any) -> Dict[str, Any]:
        """The stage's bind groups, rebuilt whenever a resource inside them changes.

        The owner tuple is the identity of every object the groups reference, and the objects
        are kept in it, which is what makes the comparison sound: a bare ``id()`` cache can be
        fooled by a freed object whose address came back, and holding the reference is exactly
        how that address is kept from coming back.

        There is one group 3 per pass rather than one shared group, because a pass may not
        sample a texture it is also writing -- see :meth:`_ensure_dummies` for the lanes that
        no shader reads and still have to be bound.
        """
        self._ensure_dummies()
        table = getattr(draws, "table_buffer", None)
        params = getattr(draws, "params_buffer", None)
        owner = (
            self._depth_tex,
            self._moments_tex,
            self._ping_tex,
            self._field_tex,
            self._dummy_depth_tex,
            self._dummy_float_tex,
            self._block_buffer,
            self._scratch_buffer,
            table,
            params,
        )
        if self._groups and owner == self._group_owner:
            return self._groups
        if table is None:
            table = self._fallback_table()
        if params is None:
            params = self._fallback_params()
        moments = self._moments_view
        if self._filter != ARP_SHADOW_VSM:
            # A pcf or pcss frame never fills a moment pair, and the layout declares the lane
            # because the shader declares it. The dummy is the honest stand in: no compiled
            # branch of that variant can read it.
            moments = self._dummy_float_view
        groups = {
            "g0": self._device.create_bind_group(
                label="arp-shadow-g0",
                layout=self._layout("g0"),
                entries=[
                    {"binding": 2, "resource": self._block_buffer},
                    {"binding": 4, "resource": table},
                    # The dynamic lane names ONE row, not the whole buffer: wgpu computes the
                    # largest legal dynamic offset as "buffer size minus the bound size", so an
                    # entry that binds all of the scratch leaves offset 0 as the only legal
                    # value and every draw after the first would be rejected at draw time.
                    {
                        "binding": 5,
                        "resource": {
                            "buffer": self._scratch_buffer,
                            "offset": 0,
                            "size": self._scratch_stride,
                        },
                    },
                ],
            ),
            # The caster pass: the depth map is its attachment, so nothing here may sample it.
            "g3_paint": self._group(
                "arp-shadow-g3-paint",
                self._dummy_depth_view,
                self._dummy_float_view,
                self._dummy_float_view,
                params,
            ),
            "g4": self._device.create_bind_group(
                label="arp-shadow-g4",
                layout=self._layout("g4"),
                entries=[{"binding": 0, "resource": self._field_view}],
            ),
            # The readback entries: the map and the moments are samples here, never targets.
            "g3_read": self._group(
                "arp-shadow-g3-read",
                self._depth_view,
                moments,
                self._dummy_float_view,
                params,
            ),
        }
        if self._filter == ARP_SHADOW_VSM:
            # One group per blur axis: the source lane is the only difference, and each axis
            # writes the texture the other one reads. A single group with a dynamic offset
            # cannot express a swapped attachment.
            groups["g3_x"] = self._group(
                "arp-shadow-g3-blur-x",
                self._dummy_depth_view,
                self._dummy_float_view,
                self._moments_view,
                self._fallback_params(),
            )
            groups["g3_y"] = self._group(
                "arp-shadow-g3-blur-y",
                self._dummy_depth_view,
                self._dummy_float_view,
                self._ping_view,
                self._fallback_params(),
            )
        self._groups = groups
        self._group_owner = owner
        return groups

    def _fallback_table(self) -> Any:
        """A one record, all zero ``ArpDraw`` array.

        The layout declares binding 4, so wgpu wants something there even in a frame that
        has no draw set. One zeroed record is the honest content: the record would describe
        a zero length range, and the paint loop never gets that far.
        """
        if self._dummy_table is None:
            self._dummy_table = self._device.create_buffer(
                label="arp-shadow-empty-table",
                size=ARP_DRAW_RECORD_SIZE,
                usage=int(wgpu.BufferUsage.STORAGE),
            )
        return self._dummy_table

    def _fallback_params(self) -> Any:
        """A one row ``DrawParams`` array holding the identity matrix, for the same reason."""
        if self._dummy_params is None:
            row = np.zeros(ARP_DRAW_PARAMS_SIZE // 4, np.float32)
            matrix = np.eye(4, dtype=np.float32)
            row[0:16] = matrix.T.reshape(-1)
            self._dummy_params = self._device.create_buffer(
                label="arp-shadow-empty-params",
                size=ARP_DRAW_PARAMS_SIZE,
                usage=int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_DST),
            )
            self._write(self._dummy_params, row.tobytes())
        return self._dummy_params

    # -- painting ---------------------------------------------------------

    def paint(
        self,
        encoder: Any,
        *,
        state: Optional[Dict[str, Any]] = None,
        center: Optional[Sequence[float]] = None,
        scene_radius: Optional[float] = None,
        light_dir: Optional[Sequence[float]] = None,
        resolution: Optional[int] = None,
        draws: Any = None,
        targets: Any = None,
        bias_radius: Optional[float] = None,
        bias_feature: Optional[float] = None,
    ) -> bool:
        """Record the prepass, and the blur if the variant is vsm.

        Always paints; :meth:`encode` is what consults the reuse cache first. Returns True
        when a pass was opened. ``draws`` is dev2's ``ArpDrawSet`` or any object with the
        same five attributes. ``bias_feature`` is the caster size ``shadow.normal_bias`` is a
        fraction of -- :func:`caster_feature_size` of the same list, normally -- and ``None`` keeps
        the scene radius as that unit. The depth lanes take no size from here.

        ``resolution`` is a request and not a verdict: :meth:`map_edge` honours the frame's own
        attachment when there is one, so the volume, the attachments and the texture the shading
        pass binds are all the same size, and a request that cannot be met is reported instead of
        painted into an orphan map.
        """
        if self._disposed:
            raise ShadowStageError("shadow stage is disposed")
        started = time.perf_counter()
        edge = self.map_edge(targets, resolution)
        asked = _edge_number(resolution)
        if asked and asked != edge:
            self._notes.append(
                "shadow.paint was handed a %d texel request beside a frame that samples a %d "
                "texel attachment, so the map was painted at %d: the shading pass binds the "
                "attachment, so a map at the requested size is one it would never sample and "
                "the one it does sample would arrive unpainted" % (asked, edge, edge)
            )
        volume = resolve_volume(
            state or {},
            light_dir=light_dir,
            center=center,
            scene_radius=scene_radius,
            resolution=edge,
            bias_radius=bias_radius,
            bias_feature=bias_feature,
        )
        self._volume = volume
        self._report_bias(volume, bias_feature)
        self._report_blur(volume.resolution)
        self._report_variance()
        self.materialise(volume.resolution)
        self._adopt(targets)
        if self._filter == ARP_SHADOW_VSM:
            self._ensure_moments()
        records = list(getattr(draws, "records", ()) or ())
        count = min(len(records), MAX_SHADOW_DRAWS)
        if len(records) > MAX_SHADOW_DRAWS:
            self._truncations += 1
            self._notes.append(
                "shadow casters truncated at %d of %d ranges" % (MAX_SHADOW_DRAWS, len(records))
            )
        self._blurred = False
        self._publish_block_buffer()
        stride = self._ensure_scratch(count)
        groups = self._bind_groups(draws)
        drawn = self._paint_pass(encoder, groups, records[:count], stride, draws)
        if self._filter == ARP_SHADOW_VSM:
            self._blur_pass(encoder, groups)
            # The map that exists now was blurred with this radius, and :meth:`encode` will not
            # reuse it for any other. Recorded as measured rather than read back off the state
            # table: ``stats()`` can then show a disagreement as ``shadow_blur`` differing from
            # ``shadow_blur_painted`` instead of hiding it behind one number.
            self._blur_painted_for = float(self._blur_radius)
        else:
            self._blur_painted_for = None
        self._paints += 1
        self._paint_ms += (time.perf_counter() - started) * 1000.0
        return drawn >= 0

    def _paint_pass(
        self,
        encoder: Any,
        groups: Dict[str, Any],
        records: Sequence[Any],
        stride: int,
        draws: Any = None,
    ) -> int:
        """One render pass over the whole caster list; returns the ranges drawn."""
        vsm = self._filter == ARP_SHADOW_VSM
        colors: List[Dict[str, Any]] = []
        if vsm:
            colors.append(
                {
                    "view": self._moments_view,
                    "resolve_target": None,
                    # (1, 1) is what arp_shadow_moment_load documents as "nothing stored
                    # here": the far plane and its own square, so an untouched texel reads as
                    # fully lit instead of as a blocker that lights the whole map.
                    "load_op": str(wgpu.LoadOp.clear),
                    "store_op": str(wgpu.StoreOp.store),
                    "clear_value": (1.0, 1.0, 0.0, 0.0),
                }
            )
        render_pass = encoder.begin_render_pass(
            label="arp-shadow-paint",
            color_attachments=colors,
            depth_stencil_attachment={
                "view": self._depth_view,
                "depth_load_op": str(wgpu.LoadOp.clear),
                "depth_store_op": str(wgpu.StoreOp.store),
                "depth_clear_value": 1.0,
            },
        )
        drawn = 0
        # :meth:`_bind_holes` opens the pass with the stand-in material, so the bookkeeping below
        # starts from that object: the first record with a material of its own is the one that has
        # to change the slot, and the first without one has to leave it alone.
        standby = self._material_standby()
        bound_material = standby
        try:
            render_pass.set_pipeline(self._pipeline(self._filter, self._taps, "paint"))
            self._bind_holes(render_pass)
            render_pass.set_bind_group(3, groups["g3_paint"], ())
            render_pass.set_bind_group(4, groups["g4"], ())
            if records:
                # The merged buffers live on the draw set: one vertex buffer and one index
                # buffer for the whole caster list, which is what makes a range a pair of
                # offsets instead of a rebinding. A set that carries no merged stream paints
                # nothing at all, and says so once: rebinding per range would need a second
                # pipeline layout, and the stage would rather report an empty map than guess
                # its way into a validation error.
                vertex_buffer = getattr(draws, "vertex_buffer", None) or getattr(records[0], "vertex_buffer", None)
                index_buffer = getattr(draws, "index_buffer", None) or getattr(records[0], "index_buffer", None)
                set_buffers = vertex_buffer is not None and index_buffer is not None
                if set_buffers:
                    render_pass.set_vertex_buffer(0, vertex_buffer, 0, 0)
                    render_pass.set_index_buffer(
                        index_buffer, str(wgpu.IndexFormat.uint32), 0, 0
                    )
                else:
                    self._note_once(
                        "shadow paint drew nothing: the draw set carries no merged vertex or "
                        "index buffer, so a range has nothing to offset into"
                    )
                for position, record in enumerate(records):
                    shape = self._draw_range(record)
                    if shape is None:
                        self._skipped_draws += 1
                        self._note_once(
                            "shadow paint skipped caster row %d (index_count %d, prim_count "
                            "%d): a range with no indices has nothing to project"
                            % (position, int(getattr(record, "index_count", 0) or 0),
                               int(getattr(record, "prim_count", 0) or 0))
                        )
                        continue
                    if not set_buffers:
                        self._skipped_draws += 1
                        continue
                    index_count, first_index, base_vertex = shape
                    # Group 2 is the draw's own material, because the alpha cutout reads it: a
                    # leaf card has to lose the same holes in the map that it loses on screen.
                    # A row that carries no group gets the stand-in rather than the previous
                    # row's -- the bound group survives to the next draw, so an omitted bind here
                    # would cut one caster with another one's material.
                    material_group = getattr(record, "material_group", None)
                    if material_group is None:
                        self._note_once(
                            "a shadow caster row carries no material group, so the prepass cuts "
                            "it with the stand-in row: its shadow is its geometry silhouette"
                        )
                    group = standby if material_group is None else material_group
                    if group is not bound_material:
                        render_pass.set_bind_group(2, group, ())
                        bound_material = group
                    render_pass.set_bind_group(
                        0, groups["g0"], (stride * (SHADOW_CONST_SLOTS + position),)
                    )
                    render_pass.draw_indexed(index_count, 1, first_index, base_vertex, 0)
                    drawn += 1
            else:
                # A paint with no casters still has to bind the group it declared: the pass
                # exists to clear the map, and an unbound group is a validation error even
                # behind zero draws.
                render_pass.set_bind_group(0, groups["g0"], (0,))
        finally:
            render_pass.end()
        self._draw_calls += drawn
        self._draw_calls_last = drawn
        return drawn

    def _blur_pass(self, encoder: Any, groups: Dict[str, Any]) -> None:
        """Two fullscreen render passes: the separable moment blur, one axis each.

        The blur cannot be a compute pass because rg16float is not a storage format here, so
        the pair of attachments trades places: the row pass reads the painted moments and
        writes the blurred copy, the column pass comes back. A zero radius still runs both --
        the identity kernel -- because the map a vsm frame samples has to be the blurred one
        either way, and skipping the pass would leave last frame's contents behind.
        """
        started = time.perf_counter()
        pipeline = self._pipeline(self._filter, self._taps, "blur")
        stride = self._scratch_stride or 16
        plan = (
            (0, 1, "g3_x", self._ping_view),
            (1, 2, "g3_y", self._moments_view),
        )
        for axis, slot, group_name, destination in plan:
            if destination is None:
                continue
            self._write_slot(slot, (axis, _f32_bits(self._blur_radius), self._taps, 0))
            render_pass = encoder.begin_render_pass(
                label="arp-shadow-blur-%s" % ("row" if axis == 0 else "column"),
                color_attachments=[
                    {
                        "view": destination,
                        "resolve_target": None,
                        "load_op": str(wgpu.LoadOp.load),
                        "store_op": str(wgpu.StoreOp.store),
                    }
                ],
            )
            try:
                render_pass.set_pipeline(pipeline)
                render_pass.set_bind_group(0, groups["g0"], (stride * slot,))
                self._bind_holes(render_pass)
                render_pass.set_bind_group(3, groups[group_name], ())
                render_pass.set_bind_group(4, groups["g4"], ())
                render_pass.draw(3, 1, 0, 0)
            finally:
                render_pass.end()
            self._blurs += 1
        self._blurred = True
        self._blur_ms += (time.perf_counter() - started) * 1000.0

    def _adopt(self, targets: Any) -> None:
        """Take dev6's attachments when they are there and are the size the map needs.

        :meth:`map_edge` is what makes the size test below pass on an ordinary frame: the stage
        now paints at the edge this pool set was built with, so a refused adoption means the
        frame and the request genuinely disagree -- a pool that has not reacted, a caller that
        handed :meth:`paint` a size of its own, an attachment from another extent. Those are
        rare, and none of them is silent: the note names both edges *and* what the picture reads
        as a result, because "the stage kept its own map" is only half of a bug whose other half
        is a shading pass sampling a texture no pass wrote. A mismatched size is still refused
        rather than adopted and rescaled: painting into a map whose edge is not the edge
        ``ArpShadow.texel`` describes would make every bias, radius and penumbra in the filter
        wrong by the ratio of the two.
        """
        if targets is None:
            return
        wanted = (
            ("depth", getattr(targets, "shadow_depth", None), getattr(targets, "shadow_depth_view", None), DEPTH_FORMAT),
            ("moments", getattr(targets, "shadow_moments", None), getattr(targets, "shadow_moments_view", None), MOMENT_FORMAT),
            ("ping", getattr(targets, "shadow_moment_ping", None), getattr(targets, "shadow_moment_ping_view", None), MOMENT_FORMAT),
        )
        changed = False
        for name, texture, view, fmt in wanted:
            if view is None:
                continue
            if not _size_matches(texture, self._res):
                if texture is not None:
                    self._notes.append(
                        "shadow %s attachment is %d texels and this frame paints its map at "
                        "%d, so the pool's texture was not adopted: %s"
                        % (name, _texture_edge(texture), self._res,
                           _ADOPT_CONSEQUENCE.get(name, "the sampled attachment is not the "
                                                        "painted one"))
                    )
                continue
            if getattr(texture, "format", fmt) != fmt:
                self._notes.append(
                    "shadow %s attachment is %s, not %s, so it was not adopted"
                    % (name, getattr(texture, "format", "?"), fmt)
                )
                continue
            holder = "_%s_tex" % name
            current = getattr(self, holder)
            if current is not None and current is not texture and not self._adopted.get(name):
                _destroy(current)
                self._released += 1
                setattr(self, "_%s_view" % name, None)
            setattr(self, holder, texture)
            setattr(self, "_%s_view" % name, view)
            self._adopted[name] = True
            changed = True
        if changed:
            self._groups.clear()
            self._group_owner = ()

    # -- readback and probes ---------------------------------------------

    def readback(
        self,
        entry: str = "copy",
        *,
        scratch: Optional[Sequence[int]] = None,
        queue: Any = None,
        timeout_s: float = 5.0,
    ) -> Optional[np.ndarray]:
        """Run one readback entry, copy the field out, and hand back a float array.

        Not part of a frame: it opens its own encoder, submits it and blocks on the map.
        That is the only way any of this reaches an assertion, since a depth32float
        attachment has no COPY_SRC in WebGPU. ``entry`` is ``"copy"`` for the stored depth
        field, ``"acne"`` for ``1 - arp_shadow_self_shadow`` and ``"probe"`` for the
        variant's filter over a flat receiver. ``None`` means the map does not exist, which
        is the honest answer for a stage that has never painted.
        """
        if self._depth_tex is None or self._field_tex is None:
            return None
        queue = queue or self._queue
        if queue is None:
            raise ShadowStageError("shadow readback needs a queue to submit to")
        started = time.perf_counter()
        if scratch is not None:
            self._write_const(scratch)
        pipeline = self._pipeline(self._filter, self._taps, entry)
        groups = self._bind_groups(None)
        encoder = self._device.create_command_encoder(label="arp-shadow-readback-%s" % entry)
        compute = encoder.begin_compute_pass(label="arp-shadow-%s" % entry)
        res = self._res
        try:
            compute.set_pipeline(pipeline)
            compute.set_bind_group(0, groups["g0"], (0,))
            self._bind_holes(compute)
            compute.set_bind_group(3, groups["g3_read"], ())
            compute.set_bind_group(4, groups["g4"], ())
            cells = (res + SHADOW_WORKGROUP - 1) // SHADOW_WORKGROUP
            compute.dispatch_workgroups(cells, cells, 1)
        finally:
            compute.end()
        stride = _row_stride(res)
        buffer = self._device.create_buffer(
            label="arp-shadow-field-read",
            size=stride * res,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
        )
        encoder.copy_texture_to_buffer(
            {"texture": self._field_tex, "mip_level": 0, "origin": (0, 0, 0)},
            {"buffer": buffer, "offset": 0, "bytes_per_row": stride, "rows_per_image": res},
            (res, res, 1),
        )
        queue.submit([encoder.finish()])
        try:
            _map_and_read(buffer, timeout_s)
            raw = np.frombuffer(buffer.read_mapped()[: stride * res], np.uint8)
            wide = raw.reshape(res, stride // 4, 4)
            field = np.ascontiguousarray(wide[:, :res, :]).view(np.float32)[:, :, 0].copy()
        finally:
            try:
                buffer.unmap()
            except Exception:
                pass
            _destroy(buffer)
            self._released += 1
        self._probes += 1
        self._probe_ms += (time.perf_counter() - started) * 1000.0
        return field

    def radius_texels(self, value: Optional[float] = None) -> float:
        """``shadow.radius`` as the kernel the read library actually walks, in map texels.

        The published row is a penumbra quoted against a map of :data:`SHADOW_RADIUS_REF`
        edges, because a texel is a distance that moves with the fit and with
        ``shadow.resolution`` while the softness a caller asked for does not.
        ``arp_lib_shadow.wgsl`` applies that factor to the same number for the frame; this is the
        probe's half of the law, so an acne or filter sweep measures the kernel the picture is
        shaded with instead of a different one. ``value`` lets a caller sweep the row directly,
        and it is scaled the same way: the entry is about the map, not about the parameter.
        """
        param = float(self._radius if value is None else value)
        edge = int(self._res or self._res_wanted or DEFAULT_SHADOW_RESOLUTION)
        return max(param, 0.0) * float(edge) / float(SHADOW_RADIUS_REF)

    def probe_scratch(
        self,
        *,
        receiver: float = 1.0,
        radius: Optional[float] = None,
        min_variance: Optional[float] = None,
        max_variance: Optional[float] = None,
    ) -> Tuple[int, int, int, int]:
        """The four scratch lanes ``cs_shadow_probe`` wants.

        Kept apart from :meth:`readback` so an assertion prints what it asked the filter for
        instead of hiding four bit casts, and so a receiver depth taken from a known world
        point is one ``volume.window_depth`` call away rather than arithmetic in a test.
        """
        return (
            _f32_bits(receiver),
            _f32_bits(self.radius_texels(radius)),
            _f32_bits(self._min_variance if min_variance is None else min_variance),
            _f32_bits(self._max_variance if max_variance is None else max_variance),
        )

    def acne_scratch(self, radius: float, taps: int = 0) -> Tuple[int, int, int, int]:
        """Scratch for ``cs_shadow_acne``: lane 0 the radius, lane 1 the tap override."""
        return (_f32_bits(radius), int(taps) & 0xFFFFFFFF, 0, 0)


# ---------------------------------------------------------------------------
# Small helpers used by more than one method
# ---------------------------------------------------------------------------


def _row_stride(res: int) -> int:
    """WebGPU's 256 byte ``bytes_per_row`` alignment for ``res`` float32 texels."""
    return ((res * 4 + 255) // 256) * 256


def _scene_bounds(ctx: Any) -> Tuple[Optional[Tuple[float, float, float]], float]:
    """The volume centre and radius of ``ctx``, from the fields section 6.1 names.

    ``scene_aabb`` wins over ``scene_radius`` for the centre because a model whose origin is
    not its middle otherwise puts half the geometry outside the light volume; neither is
    required to be there, in which case the volume is the unit sphere the defaults describe.
    """
    center: Optional[Tuple[float, float, float]] = None
    radius = float(getattr(ctx, "scene_radius", 0.0) or 0.0)
    aabb = getattr(ctx, "scene_aabb", None)
    if aabb:
        try:
            low = np.asarray(aabb[0], np.float64).reshape(-1)
            high = np.asarray(aabb[1], np.float64).reshape(-1)
            if low.size >= 3 and high.size >= 3:
                center = ((low[:3] + high[:3]) * 0.5).tolist()
                if radius <= 0.0:
                    radius = float(np.linalg.norm((high[:3] - low[:3]) * 0.5))
        except (TypeError, ValueError):
            center = None
    return center, radius


def _draw_signature(draws: Any) -> Tuple[Any, ...]:
    """The identity of a caster list, without asking dev2 for a hash.

    The record count and the buffer identities are what a shadow depends on: the same
    ranges over the same buffers produce the same map, and a rebuilt ``ArpDrawSet`` is a
    different object even when the counts match. The buffers are held in the tuple, which is
    what keeps the ids from being reused by an unrelated allocation.
    """
    if draws is None:
        return (0, None, None, None)
    records = getattr(draws, "records", ()) or ()
    return (
        len(records),
        getattr(draws, "table_buffer", None),
        getattr(draws, "vertex_buffer", None),
        getattr(draws, "index_buffer", None),
    )


def _map_and_read(buffer: Any, timeout_s: float) -> None:
    """Block until ``buffer`` is mapped.

    ``map_sync`` is what ``renderer.read_pixels`` uses and is preferred; a binding layer
    that only offers ``map_async`` needs the promise pumped by hand, and that loop is
    bounded so a lost device fails a test instead of parking one.
    """
    if hasattr(buffer, "map_sync"):
        buffer.map_sync(int(wgpu.MapMode.READ))
        return
    promise = buffer.map_async(int(wgpu.MapMode.READ))
    device = getattr(buffer, "_device", None)
    deadline = time.perf_counter() + max(0.1, float(timeout_s))
    while time.perf_counter() < deadline:
        try:
            if device is not None and hasattr(device, "poll"):
                device.poll()
        except Exception:
            pass
        try:
            promise.sync_wait()
        except Exception:
            time.sleep(0.001)
            continue
        return
    raise ShadowStageError("shadow readback did not map within %.1f s" % timeout_s)
