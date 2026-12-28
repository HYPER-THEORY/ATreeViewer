"""Voxel backend tests for atreeviewer.render (owner: dev2).

Runnable three ways, no pytest:

    python tests/test_render_voxel.py
    python tests/test_render_voxel.py -v
    python -m unittest tests.test_render_voxel

Contract 9.2 gives the voxel path two interchangeable backends: ``hardware``, the CPU
box expansion rendered by ``voxel.wgsl`` through the triangle pipeline, and
``compute``, the screen cell rasterizer
in ``render/voxel_compute.py``. The acceptance rule for the pair is explicit: the
same set of visible channels, a non background coverage difference of at most five
percent and a centre half MAD of at most twelve LSB. Every measured number this
file computes is printed, so the handoff can quote it instead of restating the
tolerance.

A tolerance on its own licenses a silence. A representation whose colour publish rejects
every pixel it owns is a hundred percent loss for that representation, and in a scene with
other geometry it is a rounding error for the frame -- which is how the defect
contract 10.74 names reached a shipped tree with a passing test suite. So every
coverage gate here is paired with a disclosure gate: ``assert_coverage_matches``
accepts a difference beyond the tolerance only while the renderer reported the loss
itself, through ``voxel_fallbacks`` and a note that names voxels, and it demands
that report for a coverage collapse or a cross granularity jump even when the ratio
would have let it through. Widening a tolerance is not a fix available to this file;
naming the loss is.

The frustum and record packing cases need no device, which keeps the CPU side of
the backend covered on a machine where wgpu cannot create one. The pixel cases
skip with a reason in that situation.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import time
import unittest

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.render import _fake, camera_util, channels, offscreen  # noqa: E402
from atreeviewer.render import device as device_util  # noqa: E402
from atreeviewer.render import renderer as renderer_module  # noqa: E402
from atreeviewer.render import geometry as geometry_module  # noqa: E402
from atreeviewer.render.geometry import (  # noqa: E402
    DRAW_PARAMS_LANES,
    DRAW_PARAMS_SIZE,
    DRAW_SPACE_ASSEMBLY,
    DRAW_SPACE_LANES,
    DRAW_SPACE_LOCAL,
    VOXEL_RECORD_FLOATS,
    VOXEL_RECORD_SIZE,
    GeometryUploadError,
    RenderItem,
    build_vertex_block,
    draw_space_lane,
    element_ranges,
    normalize_draw_space,
    pack_draw_params,
    pack_voxel_records,
    transform_for,
)
from atreeviewer.render.renderer import ViewerRenderer  # noqa: E402
from atreeviewer.render.voxel import (  # noqa: E402
    INDICES_PER_VOXEL,
    TRIS_PER_VOXEL,
    voxel_boxes,
)
from atreeviewer.render import voxel as voxel_module  # noqa: E402
from atreeviewer.render import voxel_compute as voxel_compute_module  # noqa: E402
from atreeviewer.render.voxel_compute import (  # noqa: E402
    VoxelComputeRaster,
    aabb_in_frustum,
    frustum_planes,
)

#: Contract 9.2 acceptance limits for the compute versus hardware pair. These are the
#: limits the contract states, and they are not the whole gate: ``assert_coverage_matches``
#: pairs them with the renderer's own disclosure, because a loss the renderer never reported
#: is a defect no tolerance can describe -- an all-or-nothing loss on one of twenty representations
#: of similar size is a five percent frame difference, which is what "inside the limit" means
#: for a whole representation that stopped painting.
MAX_COVERAGE_RATIO = 0.05
MAX_CENTRE_MAD_LSB = 12
#: The channels the consistency matrix walks. ``vertex_tangent`` and ``world_normal``
#: are left out on purpose: the fake voxel representation carries no tangents and no normal
#: map, so those channels have nothing to agree about.
CONSISTENCY_CHANNELS = (
    "vertex_normal", "vertex_color", "material_id", "uv0", "uv1", "base_color",
)
#: The neutral channel the non consistency cases shoot on. Coverage is read from the
#: alpha lane, so the case only needs a channel both backends evaluate identically;
#: ``vertex_color`` is the stored attribute with no shading model in the way.
NEUTRAL_CHANNEL = "vertex_color"

WIDTH = 480
HEIGHT = 300
_STATE = {}


def _device_or_skip():
    try:
        _adapter, dev, _queue = device_util.get_device()
        return dev, None
    except Exception as exc:  # pragma: no cover - environment dependent
        return None, renderer_module.sanitize(str(exc))


def setUpModule():
    device, reason = _device_or_skip()
    if device is None:
        _STATE["skip"] = "no wgpu device: %s" % reason
        return
    _STATE["skip"] = None
    renderer = ViewerRenderer(device, "rgba8unorm", WIDTH, HEIGHT)
    _STATE["renderer"] = renderer
    ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
    voxels = _fake.brick_voxel_geometry(representation_index=2, lod_error=0.12)
    cube = _fake.cube_geometry(representation_index=1, half=0.8, with_uv=4)
    shift = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
    shift[0, 3] = -1.1
    _STATE["voxels"] = voxels
    _STATE["cube"] = cube
    _STATE["voxel_geo"] = renderer.geometry_cache.upload(voxels, ident)
    _STATE["cube_geo"] = renderer.geometry_cache.upload(cube, shift)
    _STATE["voxel_item"] = RenderItem(geo=_STATE["voxel_geo"], node=2, representation_index=2)
    _STATE["cube_item"] = RenderItem(geo=_STATE["cube_geo"], node=1, representation_index=1)
    _STATE["camera"] = camera_util.fit_view(
        voxels.bounds, float(WIDTH) / float(HEIGHT))[:3]
    _STATE["away_camera"] = camera_util.fit_view(
        np.array([[-800.0, -800.0, -800.0], [-700.0, -700.0, -700.0]], np.float32),
        float(WIDTH) / float(HEIGHT),
    )[:3]
    _STATE["materials"] = _fake.material_table(
        count=2, color=(0.85, 0.55, 0.35, 1.0))


def tearDownModule():
    renderer = _STATE.get("renderer")
    if renderer is not None:
        renderer.dispose()
    _STATE.clear()


def gpu(case):
    """Skip a pixel case when the machine has no working device."""

    def wrapper(self, *args, **kwargs):
        if _STATE.get("skip") is not None:
            self.skipTest(_STATE["skip"])
        return case(self, *args, **kwargs)

    wrapper.__doc__ = case.__doc__
    wrapper.__name__ = case.__name__
    return wrapper


def shoot(channel, backend, items=None, camera=None, background=False, materials=None,
          gran=None):
    """Render one frame with the shared renderer and read it back.

    ``gran`` asks for a voxel unit other than the default cell picture -- the caller has to
    have uploaded its geometry at that unit too -- and the previous unit is restored before the
    frame comes back, so one case cannot leave the shared renderer on bricks.
    """
    renderer = _STATE["renderer"]
    previous = renderer.voxel_granularity() if gran else None
    if gran:
        renderer.set_voxel_granularity(gran)
    renderer.set_background_enabled(background)
    renderer.set_channel(channel)
    renderer.set_camera(*(camera if camera is not None else _STATE["camera"]))
    renderer.set_materials(
        materials if materials is not None else _STATE["materials"]
    )
    renderer.set_voxel_backend(backend)
    started = time.perf_counter()
    renderer.set_items(list(items if items is not None else [_STATE["voxel_item"]]))
    pixels = offscreen.render_to_array(renderer)
    elapsed = (time.perf_counter() - started) * 1000.0
    renderer.set_voxel_backend("hardware")
    if gran:
        renderer.set_voxel_granularity(previous)
    return pixels, elapsed


def coverage(pixels):
    """Non background mask of a frame rendered with the background pass off.

    ``alpha > 0`` asks whether *any* sample of the pixel hit geometry. Under contract 10.98
    that is the outer silhouette: the raster owns a ring of partially covered pixels along every
    edge the sample grid cuts, and those pixels carry a blend rather than a colour. Pairing
    backends on this mask charges the compute path for the hardware path's anti-aliasing, so
    every coverage gate in this file reads :func:`painted` instead and uses this one only for
    the outer bound -- "compute invented a pixel no sample of the raster hit".
    """
    return pixels[..., 3] > 0


#: Contract 10.98: voxel geometry writes alpha 1.0 into a target cleared to
#: ``NO_BACKGROUND_CLEAR`` = (0, 0, 0, 0), so the resolve of ``n`` samples leaves the alpha lane
#: holding the pixel's own coverage, ``round(255 * k / n)``. At ``n = 4`` that is 64, 127, 191
#: or 255 and nothing in between -- measured over the whole frame, on both backends. A pixel at or
#: above this bar is a pixel every sample of which hit geometry. The bar sits five steps below the
#: top weight rather than one: the next weight down is 191, so no rounding a resolver can take moves
#: a three of four pixel across it, and five steps of room covers a target that writes a plain 0.98
#: opacity instead of 1.0.
FULL_COVERAGE_ALPHA = 250


def painted(pixels):
    """Mask of the pixels *every* sample of which hit geometry.

    This is the yardstick the pairing gates want. A fully covered pixel carries no blend: its
    colour is the geometry colour and its depth is one surface's, so a missing one is a missing
    piece of geometry, which is the failure the gates exist for. A partially covered pixel is
    the opposite case -- the hardware path paints it and the compute path cannot, because
    ``voxel_resolve.wgsl`` truncates ``@builtin(position)`` to a pixel index and reads one cell
    for all four samples. At one sample per pixel the two masks are the same set, so this is the
    old predicate on a device that refuses 4x, not a softer one.
    """
    return pixels[..., 3] >= FULL_COVERAGE_ALPHA


def ring_pixels(pixels):
    """Partially covered pixels: the anti-aliased edge ring contract 10.98 buys."""
    return (pixels[..., 3] > 0) & (pixels[..., 3] < FULL_COVERAGE_ALPHA)


def coverage_grid(samples):
    """The alpha values a frame resolved from ``samples`` coverage weights can carry.

    ``round(255 * k / n)`` for each ``k``, plus or minus one least significant step. The step is
    the driver's: this device lands 127 where the arithmetic says 127.5, so the ladder is
    {0, 64, 127, 191, 255} measured over every frame in this file. What the gate is about is the
    *size* of the set -- one value per coverage weight, not an arbitrary alpha per pixel -- and one
    step of slack says that without pretending to know how a particular resolver rounds a half.
    """
    out = set()
    for weight in range(samples + 1):
        base = int(round(255.0 * weight / float(samples)))
        out.update(value for value in (base - 1, base, base + 1) if 0 <= value <= 255)
    return out


def _dilate(mask, steps=1):
    """``mask`` grown by ``steps`` pixels on the four cardinal directions.

    A partially covered pixel is never alone: the sample grid either cuts the shape there or it
    does not, and where it does, the neighbouring pixels sit further inside. Growing a ring by
    one is therefore the cheap way to ask "is this disagreement at an edge at all", which is the
    question :func:`_interior_pixels` answers for a lost pixel.
    """
    out = mask
    for _ in range(steps):
        pad = np.zeros((out.shape[0] + 2, out.shape[1] + 2), bool)
        pad[1:-1, 1:-1] = out
        out = pad[1:-1, 1:-1] | (pad[:-2, 1:-1] | pad[2:, 1:-1]
                                 | pad[1:-1, :-2] | pad[1:-1, 2:])
    return out


def _interior_pixels(lost, silhouette):
    """Lost pixels that no rasterization edge rule explains.

    A pixel on the boundary of the hardware silhouette can go missing because the two backends
    cover a box by different rules -- the walk owns a rectangle around the projected hexagon,
    the triangles own the hexagon. A pixel with painted neighbours on all four sides cannot: the
    only way to lose it is to hold a cell whose depth was claimed and whose colour never landed,
    which is the failure shape of an unordered or racing publish. Counting these separately is
    what turns "lost pixels" from a tolerance into an attribution.

    Under contract 10.98 the silhouette handed in is :func:`painted`, which makes the sentence
    stronger rather than weaker: a neighbour that is only *partially* covered no longer shields a
    loss, because the sub-sample grid sits off centre and can cover a pixel on all four samples
    whose centre sample fell in the hairline crack between two coincident boxes. Those losses are
    edge business. A loss ringed by fully covered pixels on all four sides is not.
    """
    if not lost.any():
        return 0
    shield = np.zeros((silhouette.shape[0] + 2, silhouette.shape[1] + 2), bool)
    shield[1:-1, 1:-1] = silhouette
    around = (shield[:-2, 1:-1] & shield[2:, 1:-1]
              & shield[1:-1, :-2] & shield[1:-1, 2:])
    return int(np.count_nonzero(lost & around))


def centre_half_mad(a, b, mask):
    """Median absolute difference over the middle half of ``mask``.

    The corners of a voxel silhouette are exactly where the two coverage rules are
    allowed to disagree, so the contract scores the colour agreement in the middle
    of the shape instead of over the whole frame.
    """
    ys, xs = np.nonzero(mask)
    if not len(xs):
        return 0.0, 0
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    dx = (x1 - x0) // 4
    dy = (y1 - y0) // 4
    window = (slice(y0 + dy, y1 - dy + 1), slice(x0 + dx, x1 - dx + 1))
    inside = mask[window]
    if not inside.any():
        return 0.0, 0
    diff = np.abs(
        a[window][inside].astype(np.int16) - b[window][inside].astype(np.int16)
    )
    return float(np.median(diff)), int(inside.sum())


def disclosure(renderer):
    """What the renderer itself said about the frame it last drew: ``(ranges, notes)``.

    ``voxel_fallbacks`` is the count of voxel ranges the compute path did not finish --
    refused at plan time, or found unwritten afterwards by the coverage witness -- and the
    notes are the same text the CLI reply and the status panel show. Only lines naming voxels
    are returned: runtime notes live for the whole session and deduplicate, so a note left by
    an unrelated case must not read as this frame's disclosure.

    ``stats`` describes the most recent frame, so this belongs to the call right after the
    compute ``shoot``; ``shoot`` switches the backend back to hardware without rendering.
    A lane that reads ``None`` is a row that does not exist -- no raster, no overlay -- and
    so never stated anything, which is a different answer from an empty lane.
    """
    stats = renderer.stats()
    notes = [text
             for group in renderer.fidelity_notes().values()
             for text in (group if group is not None else ()) if "voxel" in text]
    return int(stats.get("voxel_fallbacks", 0)), notes


def assert_coverage_matches(self, hardware, compute, label, renderer=None,
                            require_disclosure=False, min_pixels=400):
    """Gate a compute frame: agree with hardware, or have said that you do not.

    Contract 9.2's tolerance is stated two ways in this file -- pixels hardware painted that
    compute did not, and the symmetric difference over their union -- and both are checked, so
    neither a call that gained silhouette pixels nor one that lost them can borrow the other's
    slack. On top of that sits the second half of the rule. A frame that painted nothing where
    hardware painted, or that lost more than the tolerance, has to have been counted by the
    renderer: ``voxel_fallbacks`` above zero and a note naming voxels. ``require_disclosure``
    tightens that to *any* lost pixel, for the fixtures whose expected loss is exactly zero --
    the head-on poses and the brick unit, where the two paths are the same boxes through the
    same rounding and a disagreement is the defect rather than the silhouette. ``min_pixels``
    is how big the hardware reference has to be for the comparison to mean anything; a lattice
    block of one voxel is a real picture of 144 pixels and needs a smaller bar than an organic
    representation does.

    That ordering is the point. A loss with no note behind it is a defect a percentage cannot
    describe, and it is the shape of the failure this gate exists for: the colour publish
    rejected the owner of every pixel a box covered, the cells kept their depths, and a frame
    holding a dozen similar representations lost one of them at a ratio the tolerance reads as a
    rounding error. This file has no route to widening 9.2; naming the loss is the fix.

    Contract 10.98 decides *which* pixels the two sentences are counted over. The loss side reads
    :func:`painted`, because the hardware path now owns a ring of partially covered pixels the
    compute path cannot have: the resolve truncates a fragment position to a pixel index, so all
    four samples of a cell answer with the same colour and no pixel of a compute frame is ever
    half covered. Scoring the outer mask instead would call that ring a loss and let the
    anti-aliasing a 4x pass exists for eat the ``require_disclosure`` setting -- a 20% "loss" on a
    one voxel block is the ring, not the geometry. The gain side keeps the outer mask, which is
    the honest bound: ``ghost`` is a pixel compute painted that not even one raster sample
    covered, and nothing about the resolve excuses it. Both directions are reported, and so is
    ``ring``, so a run says what the frame is made of rather than only that it agreed.
    """
    renderer = renderer if renderer is not None else _STATE["renderer"]
    samples = int(renderer.sample_count)
    outer, solid, got_mask = coverage(hardware), painted(hardware), coverage(compute)
    want, got = int(outer.sum()), int(got_mask.sum())
    self.assertGreater(want, min_pixels,
                       "%s: the hardware frame painted %d pixels, too few to judge"
                       % (label, want))
    assert_alpha_is_coverage_grid(self, hardware, "%s hardware" % label, samples)
    assert_alpha_is_coverage_grid(self, compute, "%s compute" % label, samples)
    lost_mask = solid & ~got_mask
    lost = int(np.count_nonzero(lost_mask))
    ghost = int(np.count_nonzero(got_mask & ~outer))
    ring = int(np.count_nonzero(ring_pixels(hardware)))
    buried = _interior_pixels(lost_mask, solid)
    want_solid = int(solid.sum())
    union = int(np.count_nonzero(solid | got_mask))
    one_sided = lost / float(max(1, want_solid))
    symmetric = (lost + ghost) / float(max(1, union))
    ranges, notes = disclosure(renderer)
    limit = 0.0 if require_disclosure else MAX_COVERAGE_RATIO
    if got == 0 or one_sided > limit:
        self.assertGreater(
            ranges, 0,
            "%s: compute painted %d pixels against hardware's %d (%d of which every sample hit), "
            "and %d of the fully covered pixels are missing (lost %.2f%% of them) while "
            "voxel_fallbacks was 0 and %d voxel notes were written. The hardware ring of %d "
            "partially covered pixels is not part of that count; the frame lost geometry inside "
            "the silhouette and reported nothing, so no tolerance applies to it yet."
            % (label, got, want, want_solid, lost, one_sided * 100.0, len(notes), ring),
        )
        self.assertTrue(
            notes,
            "%s: %d voxel ranges came back as hardware draws with no note naming the reason"
            % (label, ranges),
        )
    self.assertLessEqual(
        one_sided, MAX_COVERAGE_RATIO,
        "%s: compute lost %d of %d fully covered pixels (%.2f%%, %d of them buried inside the "
        "silhouette), disclosed as %d fallback ranges"
        % (label, lost, want_solid, one_sided * 100.0, buried, ranges),
    )
    self.assertLessEqual(
        symmetric, MAX_COVERAGE_RATIO,
        "%s: the two silhouettes differ over %d pixels (%.2f%%: %d fully covered lost, %d "
        "outside the raster's outer mask) over %d union pixels, disclosed as %d fallback ranges"
        % (label, union, symmetric * 100.0, lost, ghost, union, ranges),
    )
    return {"hardware": want, "compute": got, "lost": lost, "solid": want_solid,
            "ring": ring, "ghost": ghost, "buried": buried,
            "one_sided": one_sided, "symmetric": symmetric, "fallbacks": ranges}


def assert_alpha_is_coverage_grid(self, pixels, label, samples):
    """Every alpha of a resolved frame is one of the ``samples`` coverage weights.

    Contract 10.98 says the multisampled target is cleared to ``NO_BACKGROUND_CLEAR`` and the
    geometry writes alpha 1.0, so a resolved pixel carries ``round(255 * k / n)`` for the ``k``
    of its ``n`` samples that hit, and nothing else. The pairing gates read that ladder as the
    coverage of a pixel -- 255 means "every sample hit", so the colour in that pixel is the
    geometry colour and not a mix -- so the ladder is the thing to check first. A frame that
    lands off it (a blend mode that let partial alpha through, a resolve that skipped) makes
    :func:`painted` mean nothing, and this says so instead of reporting a coverage difference.
    """
    allowed = coverage_grid(samples)
    seen = {int(v) for v in np.unique(pixels[..., 3])}
    self.assertEqual(
        sorted(seen - allowed), [],
        "%s: the alpha lane holds %s, which is not one of the coverage weights a %d sample "
        "resolve can produce (%s): the pairing gates read alpha as sample coverage"
        % (label, sorted(seen - allowed), samples, sorted(allowed)),
    )


def assert_ring_is_coverage_blend(self, pixels, label, slack=1):
    """The ring of a frame is geometry scaled by its own coverage, and nothing else.

    The second half of what contract 10.98 buys. ``NO_BACKGROUND_CLEAR`` is (0, 0, 0, 0) and
    geometry writes alpha 1.0, so the resolve of a pixel whose samples all hit *one* surface is
    that surface's colour times ``k / n`` in both colour and alpha -- the picture is premultiplied
    by its own coverage. Dividing the colour back out must land on a colour the frame also paints
    at full coverage: an edge pixel that un-premultiplies to something else is not anti-aliasing
    but a blend the shading model never produced, which is the shape of a wrong blend mode, a
    resolve that read the wrong texture, or a background that bled into the geometry pass.

    Returns ``(ring, worst)``, where ``worst`` is the largest per channel distance over the ring.
    Measured at 4x on the head on fixtures and the organic head on pose: the alphas are 64 and 191
    and the worst distance is 0 LSB, so the default slack of one leaves the ladder rounding as the
    only room. A frame with no ring returns ``(0, 0.0)`` and proves nothing about the blend, which
    is why the caller that wants the anti aliasing says so about the count itself.
    """
    ring = ring_pixels(pixels)
    count = int(ring.sum())
    if not count:
        return 0, 0.0
    pure = np.unique(pixels[painted(pixels)][:, :3], axis=0).astype(np.float64)
    self.assertLessEqual(
        int(pure.shape[0]), 8,
        "%s: the fully covered part of the frame carries %d colours, so there is no single "
        "geometry colour to un-premultiply the ring against" % (label, int(pure.shape[0])),
    )
    alpha = pixels[..., 3][ring].astype(np.float64)[:, None]
    rgb = pixels[..., :3][ring].astype(np.float64)
    restored = rgb * (255.0 / alpha)
    worst = float(np.abs(restored[:, None, :] - pure[None, :, :]).min(axis=1).max())
    self.assertLessEqual(
        worst, float(slack),
        "%s: a partially covered pixel un-premultiplies to %s LSB away from any colour the frame "
        "paints at full coverage, so the ring is not the resolve of one surface over the cleared "
        "target" % (label, round(worst, 3)),
    )
    return count, worst


def ring_is_edge_only(pixels):
    """``(ring, buried)``: the ring of a frame and how much of it sits inside the silhouette.

    A ring pixel with a bare background pixel on one side is the outline of the shape being
    softened, which is what contract 10.98 buys. A ring pixel whose four neighbours are all
    covered is a blend between two *surfaces* -- an occlusion seam, or two voxels of different
    colour meeting inside one pixel -- which is legitimate on an organic asset but is not an
    outline. A fixture that paints one colour on one convex silhouette can only produce the first
    kind, so ``buried`` is the difference between "the pass resolved its samples" and "something
    mixed inside the shape", and the head on cases gate on it being zero.
    """
    ring = ring_pixels(pixels)
    return int(ring.sum()), _interior_pixels(ring, coverage(pixels))



def face_on(bounds, aspect, distance=2.0, aim=(0.5, 0.5, 0.5)):
    """A camera straight down +Z at a point of ``bounds``, from ``distance`` away.

    ``aim`` is a fraction of the bounds box: ``(0, 0, 0)`` puts the sight line through the
    centre of the first cell, ``(0.5, 0.5, 0.5)`` through the middle of the block. Both are
    face-on -- the view direction is an axis, so every front face sits on one view depth -- and
    they differ in what the rounding of that depth does. That difference is the whole reason
    this helper takes a distance and an aim instead of calling ``fit_view``: measured on the
    unpatched tree, ``fit_view`` aims and frames the 2x2x2 block so that the colour publish
    still lands every pixel even with the hull guard band removed, while the sight line through
    the first cell's centre at a 50 degree field and a 0.01 near plane loses all of them. A
    gate written against one pose cannot tell a correct shader from a lucky one, so the lattice
    cases walk the family and each cell of it has to agree.
    """
    low = np.asarray(bounds[0], np.float32)
    high = np.asarray(bounds[1], np.float32)
    span = (high - low) * np.asarray(aim, np.float32)
    point = (low + span).astype(np.float32)
    eye = (point + np.array([0.0, 0.0, distance], np.float32)).astype(np.float32)
    return (camera_util.look_at(eye, point),
            camera_util.perspective(50.0, aspect, near=0.01, far=40.0), eye)
def _brick_geo(positions, extent, pitch=0.25):
    """A voxel representation shaped like stored brick rows, with ``extent`` as given.

    ``_fake.brick_voxel_geometry`` derives the extent from occupancy offsets and refuses an
    offset outside the grid a ``PackedBrick`` stores, which is the right rule for a fixture
    that stands in for an asset and the wrong one for a test that wants to ask what the
    shader does with a brick whose extent has collapsed on an axis. This builds the row
    directly.
    """
    count = int(np.asarray(positions).reshape(-1, 3).shape[0])
    return _fake.FakeGeometry(
        representation_index=3,
        kind="voxel",
        space=DRAW_SPACE_LOCAL,
        lod_error=float(pitch),
        positions=np.asarray(positions, np.float32).reshape(-1, 3),
        indices=np.zeros((0,), np.uint32),
        normals=np.tile(np.array([0.0, 0.0, 1.0], np.float32), (count, 1)),
        element_material=np.zeros((1,), np.uint32),
        brick_counts=np.array([count], np.int32),
        voxel_brick_index=np.zeros((count,), np.int64),
        brick_origin=np.zeros((1, 3), np.int32),
        brick_extent=np.array([list(extent)], np.int32),
    )


class VoxelComputeLogicTest(unittest.TestCase):
    """CPU side of the compute backend: no device, no wgpu."""

    def test_frustum_planes_face_the_scene(self):
        """A point in front of the camera is inside, one behind is outside."""
        view = camera_util.look_at([0.0, 0.0, 4.0], [0.0, 0.0, 0.0])
        proj = camera_util.perspective(50.0, 1.6, 0.1, 100.0)
        planes = frustum_planes(view, proj)
        self.assertEqual(planes.shape, (6, 4))
        # Unit normals, within float noise, or the signed distance test is junk.
        norms = np.linalg.norm(planes[:, :3], axis=1)
        self.assertTrue(np.allclose(norms, 1.0, atol=1.0e-4), str(norms))
        # The eye sits at ``z = 4`` and ``near`` is ``0.1``, so the near plane is the world
        # plane ``z = 3.9``. ``3.95`` is the case the old ``row3 + row2`` near plane let
        # through: it is inside the slab the hardware path clips away, and the old plane --
        # the OpenGL one, sitting half a ``near`` from the eye -- called it visible.
        for point, want in (((0.0, 0.0, 0.0), True), ((0.0, 0.0, 50.0), False),
                            ((0.0, 0.0, 3.9), True), ((0.0, 0.0, 3.95), False),
                            ((0.0, 0.0, 3.999), False), ((0.0, 0.0, -96.1), False),
                            ((0.0, 0.0, -95.9), True), ((40.0, 0.0, 0.0), False)):
            hom = np.array(list(point) + [1.0], np.float32)
            inside = bool(np.all(hom @ planes.T >= -1.0e-3))
            self.assertEqual(inside, want, "point %s classified as %s" % (point, inside))

    def test_the_depth_planes_sit_at_near_and_far(self):
        """The near plane is ``row2``, because wgpu's NDC depth is ``[0, 1]``.

        ``row3 + row2`` is the OpenGL ``[-1, 1]`` form. It still produces a plane, which is
        why the mistake survived: under ``camera_util.perspective`` it lands
        ``near * far / (2 * far - near)`` in front of the eye, about half of ``near``, so the
        near slab stayed unculled and ``boxes_cross_near`` published ``near_plane_ranges``
        against a plane no rasterizer uses. Only the near row changes; the far row is the
        same ``row3 - row2`` in both conventions, which is what made the pair look consistent.
        """
        view = camera_util.look_at([0.0, 0.0, 4.0], [0.0, 0.0, 0.0])
        eye = np.array([0.0, 0.0, 4.0, 1.0], np.float64)
        for near, far in ((0.1, 100.0), (0.02, 40.0), (0.5, 7.0)):
            planes = frustum_planes(view, camera_util.perspective(50.0, 1.6, near, far))
            # Signed distance to each depth plane, in world units: the planes face inward, so
            # the eye sits exactly ``near`` outside its own near plane and exactly ``far``
            # inside the far one. A plane measured against nothing would read zero here.
            self.assertAlmostEqual(float(planes[4] @ eye), -near, delta=near * 1.0e-3,
                                   msg="near plane of %s/%s" % (near, far))
            self.assertAlmostEqual(float(planes[5] @ eye), far, delta=far * 1.0e-3,
                                   msg="far plane of %s/%s" % (near, far))
            # Exactly on each plane, and inside on neither side of the slab.
            on_near = np.array([0.0, 0.0, 4.0 - near, 1.0], np.float64)
            on_far = np.array([0.0, 0.0, 4.0 - far, 1.0], np.float64)
            self.assertAlmostEqual(float(planes[4] @ on_near), 0.0, delta=near * 1.0e-3)
            self.assertAlmostEqual(float(planes[5] @ on_far), 0.0, delta=far * 1.0e-3)
            inside_slab = np.array([0.0, 0.0, 4.0 - near * 0.5, 1.0], np.float32)
            self.assertLess(float(inside_slab @ planes[4]), 0.0,
                            "a point nearer than near survived the depth cull")
            past_far = np.array([0.0, 0.0, 4.0 - far * 1.5, 1.0], np.float32)
            self.assertLess(float(past_far @ planes[5]), 0.0,
                            "a point beyond far survived the depth cull")

    def test_aabb_in_frustum_follows_the_corners(self):
        """The box test agrees with its own eight corners."""
        view = camera_util.look_at([0.0, 0.0, 4.0], [0.0, 0.0, 0.0])
        proj = camera_util.perspective(50.0, 1.6, 0.1, 100.0)
        planes = frustum_planes(view, proj)
        ident = np.eye(4, dtype=np.float32)
        near = np.array([[-0.5, -0.5, -0.5], [0.5, 0.5, 0.5]], np.float32)
        self.assertTrue(aabb_in_frustum(near, ident, planes), "origin box culled")
        # look_at puts the eye at +z looking down -z, so a box with z above the eye
        # is behind the camera: the near plane test must reject it, not wrap around.
        behind = np.array([[-0.5, -0.5, 4.6], [0.5, 0.5, 5.0]], np.float32)
        self.assertFalse(
            aabb_in_frustum(behind, ident, planes),
            "a box behind the camera survived the cull",
        )

        # Just past the near plane and on axis: this one has to survive.
        infront = np.array([[-0.5, -0.5, 3.6], [0.5, 0.5, 3.8]], np.float32)
        self.assertTrue(
            aabb_in_frustum(infront, ident, planes),
            "a visible box in front of the eye was culled",
        )
        # Beside the frustum at a legal depth, so it is a side plane that rejects it.
        wide = np.array([[-60.0, -2.0, -2.0], [-50.0, 2.0, 2.0]], np.float32)
        self.assertFalse(aabb_in_frustum(wide, ident, planes), "off axis box survived")
        # A model matrix moves the box, so the same bounds become visible.
        pull = np.eye(4, dtype=np.float32)
        pull[0, 3] = 60.0
        self.assertTrue(
            aabb_in_frustum(wide, pull, planes),
            "the transform was ignored",
        )

    def test_unusable_bounds_and_camera_disable_culling_instead_of_guessing(self):
        """The two ``None`` doors in the culling helpers, and the one that must raise.

        Culling is an optimization, so a bounds column or a camera that cannot be read
        returns ``None`` and keeps every representation in the draw list. What it may not do is
        invent a box. A malformed transform is the opposite case: that matrix comes from
        ``transform_for``, so it is a caller bug and it propagates.
        """
        ident = np.eye(4, dtype=np.float32)
        self.assertIsNone(renderer_module.world_aabb(None, ident))
        self.assertIsNone(renderer_module.world_aabb([[0, 0, 0], [1, 1]], ident))
        self.assertIsNone(renderer_module.world_aabb(["a", "b"], ident))
        self.assertIsNone(
            renderer_module.world_aabb([[1, 1, 1], [0, 0, 0]], ident),
            "an inverted box was treated as usable",
        )
        box = renderer_module.world_aabb([[-1.0, -1.0, -1.0], [1.0, 1.0, 1.0]], ident)
        np.testing.assert_allclose(box, [[-1, -1, -1], [1, 1, 1]], atol=1.0e-6)
        self.assertIsNone(renderer_module.frustum_planes_for({}))
        self.assertIsNone(
            renderer_module.frustum_planes_for({"view": "x", "proj": "y"}))
        with self.assertRaises(ValueError):
            renderer_module.world_aabb([[-1.0, -1.0, -1.0], [1.0, 1.0, 1.0]],
                                       np.zeros((2, 2), np.float32))

    def test_records_match_the_box_expansion(self):
        """One record per voxel, holding what the eight box corners repeat."""
        voxels = _STATE.get("voxels") or _fake.brick_voxel_geometry(
            representation_index=2, lod_error=0.12
        )
        records, side = pack_voxel_records(voxels)
        positions = np.asarray(voxels.positions, np.float32).reshape(-1, 3)
        self.assertEqual(records.shape, (positions.shape[0], VOXEL_RECORD_FLOATS))
        self.assertEqual(VOXEL_RECORD_SIZE, VOXEL_RECORD_FLOATS * 4)
        self.assertTrue(np.allclose(records[:, 0:3], positions, atol=1.0e-6))
        # The side is the box edge, and it is the value the shader scales corners by.
        self.assertGreater(float(side), 0.0)
        self.assertTrue(
            np.allclose(records[:, 3], side, atol=1.0e-6),
            "slot 0 must carry the edge length in w",
        )
        normals = np.asarray(voxels.normals, np.float32).reshape(-1, 3)
        self.assertTrue(np.allclose(records[:, 4:7], normals, atol=1.0e-6))
        # The other backend repeats each voxel into eight corners. Recovering the
        # centre and the edge from that expansion and comparing them against the
        # record proves both paths rasterize the same box, which is the whole
        # consistency argument: only the coverage rule can differ after this.
        positions_exp, indices_exp = voxel_boxes(voxels)
        self.assertEqual(int(indices_exp.size), positions_exp.shape[0] // 8 * INDICES_PER_VOXEL)
        corners = np.asarray(positions_exp, np.float32).reshape(-1, 8, 3)
        self.assertEqual(corners.shape[0], records.shape[0])
        centres = corners.mean(axis=1)
        extents = corners.max(axis=1) - corners.min(axis=1)
        self.assertTrue(
            np.allclose(centres, records[:, 0:3], atol=1.0e-5),
            "the box expansion is not centred where the record says",
        )
        self.assertTrue(
            np.allclose(extents[:, 0], side, atol=1.0e-5) and
            np.allclose(extents, extents[:, :1], atol=1.0e-5),
            "the expanded boxes are not cubes of edge %s: %s" % (side, extents[:3]),
        )
        # Attribute slots: what the vertex stages interpolate has to be the record
        # value, because the expansion repeats it over the eight corners.
        self.assertTrue(np.allclose(records[:, 4:7], normals, atol=1.0e-6))

    def test_the_near_plane_and_the_eye_plane_are_two_different_sets(self):
        """The shader declines a box at the eye; the frustum declines it at the near plane.

        ``boxes_cross_near`` used to be reported as the set the compute rasterizer "declines
        to clip", which reads as one set measured twice. It is not: ``setup_voxel`` rejects on
        ``dist_near <= 1.0e-6``, and ``dist_near`` is the distance from the *camera*, because
        the hull under it divides by that distance. The frustum's near plane sits ``near``
        further along the same axis. Two planes and two thresholds, with a slab of the scene
        between them where the answers differ -- a difference in which boxes are counted, not
        in how finely one threshold was rounded.

        Each box below is measured by both functions, so the two cannot be swapped for one
        another without failing here.
        """
        view = camera_util.look_at([0.0, 0.0, 4.0], [0.0, 0.0, 0.0])
        proj = camera_util.perspective(50.0, 1.6, 0.1, 100.0)
        planes = frustum_planes(view, proj)
        # ``look_at`` places the eye at +z looking down -z, so this camera's near plane is the
        # world plane z = 3.9: a point's distance in front of the camera is ``4 - z``. The
        # witness boxes are thin in x and y so they stay inside the side planes; only depth
        # is what this test is about.
        across_near = np.array([[-0.01, -0.01, 3.85], [0.01, 0.01, 3.95]], np.float32)
        across_eye = np.array([[-0.01, -0.01, 3.89], [0.01, 0.01, 4.05]], np.float32)
        ordinary = np.array([[-0.2, -0.2, 2.0], [0.2, 0.2, 3.0]], np.float32)
        boxes = np.stack([across_near, across_eye, ordinary])
        crosses = voxel_compute_module.boxes_cross_near(boxes, planes)
        reaches = voxel_compute_module.boxes_reach_eye(boxes, view)
        # Straddles the near plane, sits wholly in front of the eye: the frustum count names
        # it, the shader rasterizes it and loses only the pixels whose hit lands nearer than
        # the near plane. A box *entirely* inside the slab is culled by the frustum before
        # either count, so this -- the box that survives the cull -- is the case that matters.
        self.assertTrue(bool(crosses[0]), "a box across the near plane went uncounted")
        self.assertFalse(bool(reaches[0]), "a box in front of the eye was called a decline")
        # Reaches the eye: named by both, and the shader paints nothing at all for it.
        self.assertTrue(bool(crosses[1]))
        self.assertTrue(bool(reaches[1]))
        # Neither: an ordinary visible box.
        self.assertFalse(bool(crosses[2]))
        self.assertFalse(bool(reaches[2]))
        self.assertFalse(np.array_equal(crosses, reaches),
                         "the two plane tests agreed, so nothing was measured here")
        self.assertEqual(list(np.nonzero(crosses & ~reaches)[0]), [0],
                         "the near-only box is the whole difference between the two sets")
        self.assertEqual(list(np.nonzero(reaches & ~crosses)[0]), [],
                         "a declined box escaped the near plane count, so neither number "
                         "bounds the other")

    def test_the_eye_count_needs_the_view_it_was_measured_with(self):
        """No view means count nothing, not count the near plane's answer.

        ``frustum_planes_for`` returns ``None`` for a camera it cannot read and the cull keeps
        every representation. The eye test has the same door, and it may not fall back to the
        projection's near plane: that would print a number for a question the shader never
        asked, which is the defect this file exists to keep open.
        """
        view = camera_util.look_at([0.0, 0.0, 4.0], [0.0, 0.0, 0.0])
        boxes = np.array([[[-0.2, -0.2, 3.95], [0.2, 0.2, 4.05]]], np.float32)
        self.assertTrue(bool(voxel_compute_module.boxes_reach_eye(boxes, view)[0]))
        for unusable in (None, "x", np.full((4, 4), np.nan, np.float32)):
            self.assertFalse(
                bool(voxel_compute_module.boxes_reach_eye(boxes, unusable)[0]),
                "an unreadable view counted a box",
            )
        self.assertIsNone(voxel_compute_module.eye_plane("x"))
        self.assertIsNone(voxel_compute_module.eye_plane(None))
        row = voxel_compute_module.eye_plane(view)
        self.assertEqual(row.shape, (4,))
        # The row comes back un-normalised because the shader compares its constant against
        # an un-normalised quantity; normalising here would move the threshold.
        self.assertGreater(abs(float(row[2])), 0.9, "row 2 of a look_at view is the depth axis")

    def test_select_reports_the_two_declines_apart(self):
        """The disclosure carries both numbers, and no longer claims a hardware rescue.

        ``near_plane_ranges`` is the straddle the pass has no clipper for; ``eye_ranges`` is
        the box ``setup_voxel`` returns early on. A note that says the hardware path paints
        either one contradicts ``ViewerRenderer._encode_draws``, which skips a voxel record
        whose job was accepted -- the range has no triangle draw left to fall back to.
        """
        view = camera_util.look_at([0.0, 0.0, 4.0], [0.0, 0.0, 0.0])
        proj = camera_util.perspective(50.0, 1.6, 0.1, 100.0)
        planes = frustum_planes(view, proj)
        boxes = np.array(
            [[[-0.01, -0.01, 3.85], [0.01, 0.01, 3.95]],
             [[-0.01, -0.01, 3.89], [0.01, 0.01, 4.05]],
             [[-0.2, -0.2, 2.0], [0.2, 0.2, 3.0]]], np.float32)
        jobs = [self._job(7), self._job(11), self._job(13)]
        raster = _ReportOnlyRaster()
        kept = VoxelComputeRaster.select(raster, jobs, boxes, planes, view=view)
        self.assertEqual(len(kept), 3, "a box inside the near plane was culled away")
        counts = raster._counts
        self.assertEqual(counts["near_plane_ranges"], 2, counts)
        self.assertEqual(counts["eye_ranges"], 1, counts)
        self.assertEqual(counts["near_plane_voxels"], 18, counts)
        self.assertEqual(counts["eye_voxels"], 11, counts)
        self.assertEqual(len(raster.notes), 1, raster.notes)
        for phrase in ("declines boxes that reach the eye", "does not clip boxes across",
                       "does not paint them either"):
            self.assertIn(phrase, raster.notes[0])
        self.assertNotIn("hardware path only", raster.notes[0])
        # Without a view the eye counters report that nothing was measured rather than
        # borrowing the near plane's number, and a zero would be an answer.
        raster = _ReportOnlyRaster()
        VoxelComputeRaster.select(raster, jobs, boxes, planes)
        self.assertIsNone(raster._counts["eye_ranges"], raster._counts)
        self.assertIsNone(raster._counts["eye_voxels"], raster._counts)
        self.assertEqual(raster._counts["near_plane_ranges"], 2, raster._counts)

    def _job(self, voxels):
        # ``select`` folds both rows into the plan key that decides whether the frame's
        # coverage has to be witnessed, so a stand-in job carries arrays rather than the
        # dataclass default of ``None``; a draw without a row never becomes a job.
        return voxel_compute_module.VoxelJob(
            material_group=None, workgroups=1, voxels=int(voxels),
            params_row=np.zeros(10, np.float32), material_row=np.zeros(4, np.float32),
            node=1, representation_index=1)

    def test_the_colour_publish_is_atomic_on_the_branch_where_it_can_race(self):
        """Two workgroups, one pixel, one quantized depth: the tie has to be atomic.

        The publish half of the walk paints a cell whose key it holds, and the key is depth
        alone -- no box index rides in it. A box whose front face is parallel to the image
        plane sits on a single view depth, so two touching bricks (or two ranges, or a
        representation seen straight on) can answer with the same key for the same pixel, and both
        pass ``current == key``. WGSL calls two plain stores to one location inside one
        dispatch a data race with undefined behaviour, not a last-writer-wins: the second
        ``else if`` branch of ``raster_walk`` was the only cell write that was not atomic,
        while every other store in the file was.

        A barrier would not fix it -- the two writers are different workgroups. This gate is
        on the source, because undefined behaviour is not reliably measurable: the machine
        this file runs on was observed to lose no pixels either way.
        """
        path = os.path.join(
            _ROOT, "atreeviewer", "render", "shaders", "voxel_compute.wgsl")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("var<storage, read_write> Colors: array<atomic<u32>>;", source,
                      "the colour cells are no longer declared atomic")
        # The tie branch, by name: the equality test that lets a box publish on a cell it
        # did not win the claim on is exactly the branch two writers can enter at once.
        self.assertIn("} else if (current == key) {", source,
                      "the publish tie branch is gone, so a parallel face loses its colour")
        branch = source.split("} else if (current == key) {", 1)[1]
        branch = branch.split("\n            }\n", 1)[0]
        self.assertIn("atomicStore(&Colors[idx], painted);", branch,
                      "the tie branch writes the colour cell with a plain store")
        self.assertNotIn("Colors[idx] =", branch,
                         "a plain colour assignment is back inside the tie branch")
        for name in ("Cells", "Colors"):
            plain = [line.strip() for line in source.splitlines()
                     if ("%s[idx] =" % name) in line.replace("atomicStore", "")]
            self.assertEqual(plain, [], "a plain store to %s is back: %s" % (name, plain))
        # Every indexed cell access takes its address, which is what the atomic builtins
        # require: a bare ``Cells[idx]`` in this file would be a plain load or store.
        for name in ("Cells", "Colors"):
            self.assertEqual(source.count("%s[idx]" % name),
                             source.count("&%s[idx]" % name),
                             "a %s cell access is not an atomic builtin call" % name)

    def test_the_resolve_reads_the_atomic_cells_as_plain_after_a_pass_boundary(self):
        """Atomic on one side of the pass boundary, plain load on the other.

        The raster dispatch writes both cell arrays through ``array<atomic<u32>>`` and the
        fullscreen resolve reads them back as ``array<u32>``. wgpu accepts that mix only
        because the two uses are in different usage scopes: an atomic view and a non atomic
        view of the same memory inside one scope is a validation error. If the resolve ever
        gains a write, or the two passes collapse into one, this pair stops being legal and
        the resolve has to bind atomics too.
        """
        here = os.path.join(_ROOT, "atreeviewer", "render", "shaders")
        with open(os.path.join(here, "voxel_compute.wgsl"), "r", encoding="utf-8") as handle:
            raster = handle.read()
        with open(os.path.join(here, "voxel_resolve.wgsl"), "r", encoding="utf-8") as handle:
            resolve = handle.read()
        self.assertIn("var<storage, read_write> Cells: array<atomic<u32>>;", raster)
        self.assertIn("var<storage, read_write> Colors: array<atomic<u32>>;", raster)
        self.assertIn("var<storage, read> DepthCells: array<u32>;", resolve)
        self.assertIn("var<storage, read> ColorCells: array<u32>;", resolve)
        self.assertNotIn("atomic", resolve.split("fn fs_resolve", 1)[1],
                         "the resolve pass touches atomics, so the two views share a scope")

    def test_the_zero_extent_reject_and_the_expansion_are_measured_not_argued(self):
        """What ``all()`` accepts that the mesh cannot paint, and what ``any()`` would lose.

        The compute pass declines a unit whose half extents are all non positive. The choice
        between ``all`` and ``any`` is measured here rather than described, because the two
        spellings are not equivalent and neither is the mesh's own rule. That rule is area:
        the expansion scales the eight corners of ``box_template()`` and a box with two
        collapsed axes has no triangle left with any, while a box with one collapsed axis
        keeps four painted faces.

        So ``all`` over paints the line class and ``any`` under paints the sheet class. The
        shipped spelling is the one that keeps a flat box -- which the mesh really does draw
        -- drawing, and the class it diverges on is the one the API refuses, as
        :meth:`test_both_divergent_extent_classes_are_unreachable_from_a_geometry` checks.
        """
        signs, tris = voxel_module.box_template()
        self.assertEqual(signs.shape, (8, 3))
        triangles = np.asarray(tris, np.int64).reshape(-1, 3)
        self.assertEqual(triangles.shape, (TRIS_PER_VOXEL, 3))

        def painted(extent):
            corners = signs * (2.0 * np.asarray(extent, np.float32))
            first = corners[triangles[:, 0]]
            second = corners[triangles[:, 1]]
            third = corners[triangles[:, 2]]
            area = np.linalg.norm(np.cross(second - first, third - first), axis=-1)
            return int(np.count_nonzero(area > 1.0e-9))

        def declines(extent, spelling):
            half = np.asarray(extent, np.float32)
            test = np.all if spelling == "all" else np.any
            return bool(test(half <= 0.0))

        point, line, sheet = (0.0, 0.0, 0.0), (0.25, 0.0, 0.0), (0.25, 0.25, 0.0)
        self.assertEqual(painted((0.25, 0.25, 0.25)), TRIS_PER_VOXEL, "the template lost a face")
        self.assertEqual(painted(point), 0)
        self.assertEqual(painted(line), 0, "a box with two collapsed axes was paintable")
        self.assertEqual(painted(sheet), 4, "a flat box keeps four faces")
        self.assertTrue(declines(point, "all") and declines(point, "any"))
        # Both flat classes are accepted by ``all`` and refused by ``any``, which is the whole
        # disagreement: the line class is the one the mesh cannot paint and the sheet class is
        # the one it can.
        self.assertFalse(declines(line, "all"))
        self.assertTrue(declines(line, "any"))
        self.assertFalse(declines(sheet, "all"))
        self.assertTrue(declines(sheet, "any"))
        # The two divergences, stated as the direction each spelling gets them in.
        self.assertEqual((painted(line) > 0, declines(line, "all")), (False, False),
                         "all() keeps a box the mesh cannot paint")
        self.assertEqual((painted(sheet) > 0, declines(sheet, "any")), (True, True),
                         "any() declines a box the mesh paints")

    def test_both_divergent_extent_classes_are_unreachable_from_a_geometry(self):
        """The reject's weak spot is closed upstream, and this gate keeps it closed.

        ``_brick_rows`` refuses a brick with a non positive extent on any axis -- both the
        line and the sheet class of the test above -- and a cell record carries the same half
        edge on all three axes, so the only degenerate cell is the point case that both
        spellings reject. Move that refusal and the ``all``/``any`` difference stops being a
        footnote and becomes a visible bug.
        """
        positions = np.array([[0.5, 0.5, 0.5]], np.float32)
        for extent in ((4, 0, 4), (4, 4, 0), (0, 0, 0), (0, 4, 4)):
            with self.assertRaises(ValueError, msg="extent %r was accepted" % (extent,)):
                voxel_module.voxel_units(
                    _brick_geo(positions, extent), "voxel_brick")
        records, side = pack_voxel_records(_brick_geo(positions, (4, 4, 4)), "voxel")
        self.assertGreater(side, 0.0)
        reach = records[:, 24:27]
        self.assertTrue(np.allclose(reach, reach[:, :1]),
                        "a cell record no longer carries the same half edge on three axes: %s"
                        % reach[:3])

    def test_mesh_representations_have_no_records(self):
        records, side = pack_voxel_records(_fake.cube_geometry(representation_index=1))
        self.assertEqual(records.shape, (0, VOXEL_RECORD_FLOATS))
        self.assertEqual(side, 0.0)

    def test_backend_table_stays_importable_without_a_device(self):
        """channels.voxel_backends() may not need wgpu, so it must not import it."""
        names = channels.voxel_backends()
        self.assertEqual(names[:1], ["hardware"])
        self.assertIn("compute", names, "the compute module exists but is not offered")
        self.assertTrue(hasattr(VoxelComputeRaster, "encode_raster"))


class _ReportOnlyRaster(VoxelComputeRaster):
    """The fields :meth:`select` writes and :meth:`stats` reads, with no device behind them.

    The refusal lane and the per-frame visibility block are cpu bookkeeping: they need the
    cull, not a pipeline. Building the real object would need an adapter, and this case has
    to run on a machine where none exists. The list is the cpu half of
    ``VoxelComputeRaster.__init__``; a field added there that ``select`` or ``stats`` reads
    has to appear here too, or these cases raise ``AttributeError`` instead of reporting.
    """

    def __init__(self):
        self._skips = []
        self._counts = {}
        self._planned = []
        self._planned_key = None
        self._buckets = []
        self._last = {}
        self._allocations = 0
        self._width = 1
        self._height = 1
        self._cell_stride = 0
        self._bucket_voxels = 1
        # The coverage witness: ``select`` reads the plan key and the armed flag to decide
        # whether a frame has to be sampled, and ``stats`` reports the whole block, so the
        # cpu half of it lives here even though no buffer does.
        self._witness = []
        self._witness_pool = []
        self._witness_samples = 0
        self._witness_drops = 0
        self._witness_stalled = 0
        self._witness_lag = 0
        self._witness_key = None
        self._witness_zero = False
        self._witness_due = False
        self._witness_unclaimed = 0
        self._zero_writes = 0
        self._encoded_frames = 0
        self._poll_token = None
        self._disposed = False


class VoxelComputeReportScopeTest(unittest.TestCase):
    """Contract 10.72: the compute lane states a limit, capped, and it expires."""

    def setUp(self):
        view = camera_util.look_at([0.0, 0.0, 4.0], [0.0, 0.0, 0.0])
        proj = camera_util.perspective(50.0, 1.6, 0.1, 100.0)
        self.planes = frustum_planes(view, proj)
        #: A box straddling the near plane, so the raster counts it and declines to clip it.
        self.straddle = np.array([[-0.001, -0.001, 3.85], [0.001, 0.001, 3.95]], np.float32)
        #: A box wholly in front of it, which the same frame keeps without a refusal.
        self.clear = np.array([[-0.4, -0.4, 2.0], [0.4, 0.4, 2.8]], np.float32)

    def _job(self, voxels=8):
        # Both rows are part of what ``select`` remembers about a plan: the plan key decides
        # whether this frame's coverage has to be witnessed, and it folds the bytes of each
        # row in. The dataclass default is ``None`` because a draw without a row never
        # becomes a job, so a stand-in job carries arrays of its own.
        return voxel_compute_module.VoxelJob(
            material_group=None, workgroups=1, voxels=voxels, node=0, representation_index=0,
            params_row=np.zeros(10, np.float32), material_row=np.zeros(4, np.float32))

    def test_a_moved_camera_adds_no_new_refusal_sentence(self):
        """The note names the backend's limit; the count of one frame lives in ``visible``.

        The sentence used to carry ``%d ranges (%d voxels)``, so every camera notch wrote a
        new string into a list that never expired, and two totals that contradicted each
        other sat in the same report in the present tense.
        """
        raster = _ReportOnlyRaster()
        raster.select([self._job()], [self.straddle], self.planes)
        stated = list(raster.notes)
        self.assertEqual(len(stated), 1, stated)
        self.assertTrue(any("near plane" in line for line in stated), stated)
        self.assertEqual(
            raster.stats()["visible"]["near_plane_ranges"], 1, raster.stats()["visible"])
        # The same limit, now with three ranges and twice the voxels crossing it.
        raster.select([self._job(16) for _ in range(3)],
                      [self.straddle] * 3, self.planes)
        self.assertEqual(
            raster.notes, stated,
            "a per frame count entered the refusal sentence, so one list now holds two "
            "contradictory totals: %s" % (raster.notes,),
        )
        self.assertEqual(
            raster.stats()["visible"]["near_plane_ranges"], 3, raster.stats()["visible"])
        self.assertEqual(
            raster.stats()["visible"]["near_plane_voxels"], 48, raster.stats()["visible"])
        self.assertTrue(
            all(not any(char.isdigit() for char in line) for line in raster.notes),
            "a per frame number is back inside the standing sentence: %s" % (raster.notes,),
        )

    def test_an_unmeasured_frame_reports_none_and_a_cleared_frame_reports_nothing(self):
        """``None`` is "the test could not run"; an empty block is "no frame was measured".

        Both used to read as a zero: the near plane count was ``0`` when there were no
        planes to test against, and the whole block survived a frame that never reached the
        cull, so a hardware frame published the last compute frame's counts as its own.
        """
        raster = _ReportOnlyRaster()
        self.assertEqual(raster.stats()["visible"], {}, raster.stats())
        raster.select([self._job()], [self.straddle], None)
        visible = raster.stats()["visible"]
        self.assertIsNone(visible["near_plane_ranges"], visible)
        self.assertIsNone(visible["near_plane_voxels"], visible)
        self.assertEqual(raster.notes, [], "an unrunnable test was reported as a refusal")
        raster.select([self._job()], [self.clear], self.planes)
        visible = raster.stats()["visible"]
        self.assertEqual(visible["near_plane_ranges"], 0, visible)
        self.assertEqual(visible["culled"], 0, visible)
        self.assertEqual(
            raster.notes, [],
            "a frame whose ranges stay clear of the near plane stated a refusal",
        )
        raster.clear_frame_report()
        self.assertEqual(raster.stats()["visible"], {}, "the counts survived the frame")

    def test_the_refusal_lane_is_capped_and_expires_with_the_draw_set(self):
        """One ceiling for every session level lane, and a reload empties this one.

        The renderer's runtime lane was capped at 32 while this list carried none, so the
        same audit found both an asymmetric pair of numbers and an unbounded one.  The
        sentences name record buffers of one asset, and an asset reload keeps this raster
        alive, so ``invalidate_jobs`` is the point they stop being true.
        """
        raster = _ReportOnlyRaster()
        for index in range(channels.NOTE_LIMIT + 40):
            raster._note("representation %d has no usable voxel records" % index)
        self.assertEqual(
            len(raster.notes), channels.NOTE_LIMIT,
            "the compute lane grew past the ceiling the other lanes carry",
        )
        self.assertEqual(raster.notes[0], "representation 0 has no usable voxel records")
        self.assertEqual(raster.notes[-1],
                         "representation %d has no usable voxel records" % (channels.NOTE_LIMIT - 1))
        raster._note("representation 0 has no usable voxel records")
        self.assertEqual(len(raster.notes), channels.NOTE_LIMIT, "the lane lost its dedup")
        raster.select([self._job()], [self.straddle], self.planes)
        self.assertTrue(
            raster.stats()["visible"],
            "the fixture measured nothing, so the expiry below proves nothing",
        )
        raster.invalidate_jobs()
        self.assertEqual(raster.notes, [], "the previous asset's refusals outlived its buffers")
        self.assertEqual(
            raster.stats()["visible"], {},
            "the refusals expired with the draw set and the visibility counts did not",
        )


class VoxelComputePixelTest(unittest.TestCase):
    """Contract 9.2 consistency between the two voxel backends."""

    @gpu
    def test_compute_matches_hardware_on_every_channel(self):
        """Same channels, silhouette within tolerance, colours within tolerance.

        The two backends share ``shade_fragment``, so the expectation is stronger
        than the contract asks for: an interior pixel of a voxel is painted from the
        same record the box expansion repeated over its eight corners, which makes
        the colours bit identical. Only the silhouette may differ, because the
        hardware path rasterizes triangles while this one walks exact rays.
        """
        out = os.path.join(_ROOT, "cache", "shots")
        os.makedirs(out, exist_ok=True)
        rows = []
        for channel in CONSISTENCY_CHANNELS:
            hardware, _ms_a = shoot(channel, "hardware")
            compute, ms_b = shoot(channel, "compute")
            self.assertEqual(hardware.shape, compute.shape)
            a = coverage(hardware)
            b = coverage(compute)
            # Contract 9.2 asks for the same *visible* channel set, which for a
            # backend means "a channel that paints here paints there too".
            self.assertGreater(
                int(a.sum()), 400, "%s painted nothing with hardware" % channel
            )
            self.assertGreater(
                int(b.sum()), 400,
                "%s painted nothing with compute: %s" % (channel, _STATE["renderer"]._raster.notes),
            )
            union = int(np.count_nonzero(a | b))
            xor = int(np.count_nonzero(a ^ b))
            ratio = xor / float(max(1, union))
            # ``a`` here is the outer mask, so under contract 10.98 the whole of this ratio is
            # ring business: measured 234 pixels of the 430 pixel ring on every channel, 3.10%
            # against the 5% bar, and all of it pixels the raster covers on some of its samples
            # and the cell walk does not own. The statement that a lost *interior* pixel is a
            # defect is the paired gate below, which counts over ``painted``.
            # The paired gate: contract 9.2's ratio in both directions, and a renderer that
            # reported any loss big enough to matter. The channel loop keeps its own ratio
            # assert below as well, because its failure message carries the rows measured so far
            # and a stopped loop prints no table.
            assert_coverage_matches(self, hardware, compute, "%s channel" % channel)
            # Contract 10.98 moves the pixels this measures, not its bound: the comparison is a
            # colour comparison, and a pixel every sample of which hit geometry holds the geometry
            # colour on both backends, while a ring pixel holds a coverage weight on the hardware
            # side and either that colour or nothing on the compute side. Measured on the six
            # channels, the middle half of the overlap gives the same MAD (0.00 LSB for
            # ``vertex_color``, 1.00 for ``vertex_normal``) over 1997 pixels instead of 2005.
            mad, samples = centre_half_mad(hardware, compute, painted(hardware) & b)
            rows.append((channel, int(a.sum()), int(b.sum()), xor, ratio, mad, ms_b))
            self.assertLessEqual(
                ratio, MAX_COVERAGE_RATIO,
                "%s silhouette differs by %.1f%%: %s" % (channel, ratio * 100.0, rows),
            )
            self.assertLessEqual(
                mad, MAX_CENTRE_MAD_LSB,
                "%s centre MAD is %s LSB over %d pixels: %s"
                % (channel, mad, samples, rows),
            )
        self.assertEqual(len(rows), len(CONSISTENCY_CHANNELS), rows)
        for name, want, got, xor, ratio, mad, ms in rows:
            print(
                "  consistency %-14s hardware=%6d compute=%6d xor=%5d "
                "coverage=%.2f%% mad=%.2f LSB frame=%.1f ms"
                % (name, want, got, xor, ratio * 100.0, mad, ms)
            )
        # The two acceptance images the handoff has to name.
        hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware")
        compute, _ms = shoot(NEUTRAL_CHANNEL, "compute")
        paths = []
        for name, pixels in (("voxel_backend_hardware", hardware),
                             ("voxel_backend_compute", compute)):
            path = offscreen.save_png(pixels, os.path.join(out, "%s.png" % name))
            self.assertTrue(os.path.isfile(path), "no image written for %s" % name)
            self.assertGreater(os.path.getsize(path), 500, "%s is blank" % name)
            paths.append((os.path.relpath(path, _ROOT), os.path.getsize(path),
                          "%dx%d" % (WIDTH, HEIGHT)))
        _STATE["images"] = paths
        for path, size, shape in paths:
            print("  image %s %s bytes %s" % (path, size, shape))

    @gpu
    def test_a_face_parallel_to_the_image_plane_publishes_its_colour(self):
        """The head on pose is where the hull bound is tightest, so it is gated twice.

        ``raster_walk`` skips a pixel whose cell already holds a key nearer than the best this
        footprint can reach. A box with a front face parallel to the image plane sits on one
        view depth, so its pixels answer with the bound itself up to rounding -- close enough
        that an inclusive test in the publish pass discards the voxel that owns the cell and
        leaves the cell holding a depth with no colour. This fixture lands on the far side of
        that rounding, so what is asserted here is that the two dispatches paint the pose the
        hardware path paints, not that the tie was reproduced; the lattice fixtures in
        ``VoxelHeadOnLatticeTest`` are the ones that sit on the near side and reproduce it.

        The pairing is ``require_disclosure``: this is the pose the defect lived in, so a loss
        here is only survivable if the renderer wrote it down. Since contract 10.98 the pairing
        counts the loss over :func:`painted`, and this case keeps the pre MSAA answer exactly --
        zero -- by asking the question of the pixels whose every sample hit, which is the set the
        old mask was when there was one sample per pixel.

        The rest of the case is the other half of that contract, and the reason the pairing alone
        does not prove it. A frame drawn through a 4x target that never resolved would look
        identical to the pairing gate: same silhouette, same colours. So the ring is asserted to
        exist, to sit on the outline rather than inside the shape, and to un-premultiply onto the
        colour the same frame paints where it is fully covered -- the arithmetic of a pixel whose
        samples all hit one surface over a target cleared to nothing.
        """
        camera = camera_util.fit_view(
            _STATE["voxels"].bounds, float(WIDTH) / float(HEIGHT),
            direction=(0.0, 0.0, 1.0))[:3]
        hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware", camera=camera)
        compute, _ms = shoot(NEUTRAL_CHANNEL, "compute", camera=camera)
        gate = assert_coverage_matches(self, hardware, compute, "head on face",
                                      require_disclosure=True)
        # The pre MSAA statement, kept whole: this pose has no expected loss at all, and with the
        # ring out of the count it has none. 4574 fully covered pixels, 0 of them missing from the
        # compute frame, and 0 painted by compute outside the raster's outer mask.
        self.assertEqual(
            gate["lost"], 0,
            "head on face: compute dropped %d of %d pixels the raster covered on every sample "
            "(%d of them with painted neighbours on all four sides) while the fallback count says "
            "%d -- the ring is no longer counted here, so this is geometry and not coverage"
            % (gate["lost"], gate["solid"], gate["buried"], gate["fallbacks"]),
        )
        self.assertEqual(
            gate["ghost"], 0,
            "head on face: compute painted %d pixels that not one sample of the hardware raster "
            "covered, which is geometry the triangle path does not have" % gate["ghost"],
        )
        ring, buried = ring_is_edge_only(hardware)
        samples = int(_STATE["renderer"].sample_count)
        if samples > 1:
            self.assertGreater(
                ring, 0,
                "head on face: at %d samples the hardware frame has no partially covered pixel, "
                "so it resolved the same silhouette one sample per pixel would have painted and "
                "the multisampled target is decorative" % samples,
            )
        else:
            self.assertEqual(
                ring, 0,
                "head on face: one sample per pixel cannot produce a partially covered pixel, so "
                "the %d of them this frame carries came from somewhere other than coverage" % ring,
            )
        self.assertEqual(
            buried, 0,
            "head on face: %d of the %d partially covered pixels have no bare background neighbour, "
            "so they mix two surfaces inside the silhouette instead of softening its outline"
            % (buried, ring),
        )
        assert_ring_is_coverage_blend(self, hardware, "head on face")
        # The compute backend is per sample identical to itself at 1x, because its resolve reads
        # one cell per pixel index for all four samples: no pixel of its frame is half covered,
        # and if one ever is, the walk started writing coverage weighted colours it cannot own.
        self.assertEqual(
            int(np.count_nonzero(ring_pixels(compute))), 0,
            "head on face: the compute frame carries %d partially covered pixels, which its "
            "resolve cannot produce from a cell per pixel index"
            % int(np.count_nonzero(ring_pixels(compute))),
        )
        a, b = painted(hardware), coverage(compute)
        mad, samples = centre_half_mad(hardware, compute, a & b)
        self.assertLessEqual(
            mad, MAX_CENTRE_MAD_LSB, "head on MAD %s LSB over %d pixels" % (mad, samples))
        print(
            "  head on face: hardware=%d solid=%d ring=%d compute=%d lost=%d ghost=%d "
            "fallbacks=%d mad=%.2f LSB"
            % (gate["hardware"], gate["solid"], gate["ring"], gate["compute"], gate["lost"],
               gate["ghost"], gate["fallbacks"], mad)
        )

    @gpu
    def test_two_coincident_boxes_leave_no_hole_in_the_cell_colour(self):
        """The tie the head on pose only nearly reaches, two identical boxes reach fully.

        :meth:`VoxelComputePixelTest.test_a_face_parallel_to_the_image_plane_publishes_its_colour`
        says of itself that it does not reproduce the tie: the hull bound lands a rounding
        step off the keys the pixels actually carry. Two boxes with the same centre and the
        same extent cannot. They are two threads of one dispatch walking the same footprint
        and the same hit depth, so every pixel of that footprint enters ``current == key``
        twice -- the branch that used to write the colour cell with a plain store, which WGSL
        calls a data race with undefined behaviour rather than a last writer winning. One
        workgroup or two is the same argument here: the lanes of a workgroup are not ordered
        against each other without a barrier, and two workgroups never were, which is why the
        publish walk needed an atomic rather than a synchronisation point.

        What is asserted is the shape the race would leave: a cell that holds a depth with no
        colour resolves to nothing, so the pixel is missing *inside* the silhouette, not at its
        edge. The hardware path paints both boxes with one colour, so any interior hole is the
        publish half losing a write, and the count is printed either way because a machine that
        shows no damage is not evidence that the store was legal -- the source gate in
        :meth:`VoxelComputeLogicTest.test_the_colour_publish_is_atomic_on_the_branch_where_it_can_race`
        is what forbids it.
        """
        renderer = _STATE["renderer"]
        pitch = 0.2
        center = np.array([0.5, 0.5, 0.5], np.float32) * pitch
        geo = _fake.FakeGeometry(
            representation_index=9, kind="voxel", space=DRAW_SPACE_LOCAL, lod_error=pitch,
            positions=np.stack([center, center]),
            indices=np.zeros((0,), np.uint32),
            normals=np.tile(np.array([0.0, 0.0, 1.0], np.float32), (2, 1)),
            element_material=np.zeros((2,), np.uint32),
            voxel_size=pitch,
            bounds=np.array([[0.0, 0.0, 0.0], [pitch, pitch, pitch]], np.float32),
        )
        records, side = pack_voxel_records(geo, "voxel")
        self.assertEqual(records.shape[0], 2, "the fixture lost a box")
        self.assertEqual(np.unique(records[:, 0:3], axis=0).shape[0], 1,
                         "the two boxes are not coincident: %s" % records[:, 0:3])
        self.assertTrue(np.allclose(records[:, 24:27], records[0, 24:27]),
                        "the two boxes do not reach the same far face either")
        self.assertGreater(side, 0.0)
        uploaded = renderer.geometry_cache.upload(geo, np.eye(4, dtype=np.float32))
        item = RenderItem(geo=uploaded, node=9, representation_index=9)
        camera = camera_util.fit_view(
            geo.bounds, float(WIDTH) / float(HEIGHT), direction=(0.0, 0.0, 1.0))[:3]
        hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware", items=[item], camera=camera)
        compute, _ms = shoot(NEUTRAL_CHANNEL, "compute", items=[item], camera=camera)
        a = coverage(hardware)
        b = coverage(compute)
        self.assertGreater(int(a.sum()), 200, "the coincident pair painted nothing")
        visible = renderer._raster.stats()["visible"]
        self.assertGreaterEqual(visible["voxels"], 2, visible)
        lost = int(np.count_nonzero(a & ~b))
        holes = _interior_pixels(a & ~b, a)
        mad, samples = centre_half_mad(hardware, compute, a & b)
        print(
            "  coincident pair: hardware=%d compute=%d lost=%d interior=%d mad=%.2f LSB "
            "(voxels %d, workgroups %d)"
            % (int(a.sum()), int(b.sum()), lost, holes, mad,
               visible["voxels"], visible["workgroups"])
        )
        self.assertEqual(holes, 0, "%d pixels vanished inside the silhouette of a box the "
                                  "hardware path paints: a cell claimed and never coloured"
                         % holes)
        self.assertLessEqual(
            lost, int(MAX_COVERAGE_RATIO * max(1, int(a.sum()))),
            "compute lost %d of %d coincident pixels" % (lost, int(a.sum())),
        )
        self.assertLessEqual(mad, MAX_CENTRE_MAD_LSB,
                             "tie MAD %s LSB over %d pixels" % (mad, samples))

    @gpu
    def test_a_camera_inside_a_representation_declines_every_box_and_says_so(self):
        """The eye plane case on a real device: nothing is painted, on either backend.

        With the camera inside the boxes, ``setup_voxel`` declines every voxel of the range and
        the cell resolve paints no pixel at all. The hardware path is not a rescue: the range
        has a job, so ``_encode_draws`` skips its triangles and the frame is empty the same
        way. That makes this a disclosure case rather than a pixel case -- the two backends
        still agree -- and what has to be true is that the numbers say what happened:
        ``eye_ranges`` counts the ranges and the note names both planes without claiming a
        fallback.
        """
        renderer = _STATE["renderer"]
        voxels = _STATE["voxels"]
        # An eye at the centre of the representation's box: every range hull contains it, so every
        # box of the range reaches the plane ``setup_voxel`` declines on. ``fit_view`` keeps
        # the camera outside by construction, which is why this pose is built by hand.
        center = (np.asarray(voxels.bounds[0], np.float32)
                  + np.asarray(voxels.bounds[1], np.float32)) * 0.5
        eye = center.astype(np.float32)
        view = camera_util.look_at(eye, eye + np.array([0.0, 0.0, -1.0], np.float32))
        proj = camera_util.perspective(50.0, float(WIDTH) / float(HEIGHT), 0.1, 100.0)
        camera = (view, proj, eye)
        hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware", camera=camera)
        compute, _ms = shoot(NEUTRAL_CHANNEL, "compute", camera=camera)
        raster = renderer._raster
        visible = raster.stats()["visible"]
        self.assertIsNotNone(visible.get("eye_ranges"),
                             "the frame ran the eye test with no view: %s" % visible)
        a = coverage(hardware)
        b = coverage(compute)
        lost = int(np.count_nonzero(a & ~b))
        extra = int(np.count_nonzero(b & ~a))
        print("  camera inside the representation: hardware=%d compute=%d lost=%d extra=%d "
              "eye_ranges=%s eye_voxels=%s near_plane_ranges=%s"
              % (int(a.sum()), int(b.sum()), lost, extra,
                 visible.get("eye_ranges"), visible.get("eye_voxels"),
                 visible.get("near_plane_ranges")))
        self.assertGreaterEqual(visible["eye_ranges"], 1, visible)
        self.assertGreaterEqual(visible["eye_voxels"], 1, visible)
        # The divergence is symmetric, which is the point of shooting both backends: the
        # pixels the compute pass declines are pixels the triangle path never had either, so
        # this frame agrees with itself and the defect was always the wording of the count.
        self.assertLessEqual(lost, int(MAX_COVERAGE_RATIO * max(1, int(a.sum()))),
                             "compute lost %d of %d pixels" % (lost, int(a.sum())))
        self.assertLessEqual(extra, int(MAX_COVERAGE_RATIO * max(1, int(a.sum()))),
                             "compute gained %d pixels the hardware path never painted" % extra)
        notes = " | ".join(raster.notes or ())
        self.assertIn("declines boxes that reach the eye", notes, notes)
        self.assertNotIn("painted by the hardware path only", notes, notes)

    @gpu
    def test_a_box_across_the_near_plane_is_rasterized_by_the_compute_pass(self):
        """The other half of the two plane tests, measured on the device rather than on paper.

        With the eye ``0.05`` in front of the hull the boxes actually draw -- the centre span
        grown by the half extents of its records, not the stored bounds -- the nearest faces sit
        between the eye and the frustum's near plane. So ``near_plane_ranges`` is the counter
        that is non zero here and ``eye_ranges`` the one that is not. That is the same set
        difference
        :meth:`VoxelComputeLogicTest.test_the_near_plane_and_the_eye_plane_are_two_different_sets`
        pins in numpy, on the real camera and the real records -- and the pixels say what the
        count means: a straddling box is rasterized, losing only the pixels whose hit lands
        nearer than the near plane, which is a coverage difference rather than a decline.
        """
        voxels = _STATE["voxels"]
        center = (np.asarray(voxels.bounds[0], np.float32)
                  + np.asarray(voxels.bounds[1], np.float32)) * 0.5
        near = 0.1
        gap = float(near) * 0.5
        # The eye has to clear the brick margin, or it sits inside the boxes it is meant to
        # be in front of and this frame measures the other plane.
        hull = np.asarray(_STATE["voxel_geo"].box_bounds, np.float32)
        eye = np.array([center[0], center[1], float(hull[1][2]) + gap], np.float32)
        view = camera_util.look_at(eye, np.array([center[0], center[1], center[2]], np.float32))
        proj = camera_util.perspective(50.0, float(WIDTH) / float(HEIGHT), near, 100.0)
        camera = (view, proj, eye)
        hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware", camera=camera)
        compute, _ms = shoot(NEUTRAL_CHANNEL, "compute", camera=camera)
        visible = _STATE["renderer"]._raster.stats()["visible"]
        a = coverage(hardware)
        b = coverage(compute)
        lost = int(np.count_nonzero(a & ~b))
        extra = int(np.count_nonzero(b & ~a))
        print("  eye just outside the near face: hardware=%d compute=%d lost=%d extra=%d "
              "near_plane_ranges=%s eye_ranges=%s"
              % (int(a.sum()), int(b.sum()), lost, extra,
                 visible["near_plane_ranges"], visible["eye_ranges"]))
        self.assertGreaterEqual(visible["near_plane_ranges"], 1, visible)
        self.assertEqual(visible["eye_ranges"], 0,
                         "a box in front of the eye was counted as declined: %s" % visible)
        self.assertGreater(int(a.sum()), 400, "the hardware path painted nothing")
        # The straddle costs pixels at whichever end the two rasterizers disagree about: the
        # hardware path clips the geometry at the near plane, the compute hull projects the
        # whole box and drops the hits outside [0, 1] depth. Both directions are bounded
        # because a decline would show up here as a hole the silhouette cannot explain.
        budget = int(MAX_COVERAGE_RATIO * max(1, int(a.sum())))
        self.assertLessEqual(lost, budget,
                             "the straddling box lost %d of %d pixels, which is a decline "
                             "rather than a clip difference" % (lost, int(a.sum())))
        self.assertLessEqual(extra, budget,
                             "the conservative hull of a straddling box painted %d pixels "
                             "beyond the silhouette the hardware path drew" % extra)
        self.assertEqual(_interior_pixels(a & ~b, a), 0,
                         "a near plane straddle left a hole inside the silhouette")

    @gpu
    def test_cell_buffer_is_only_reallocated_on_resize(self):
        """Nine frames at one size, then a new size: exactly two allocations."""
        renderer = _STATE["renderer"]
        renderer.set_voxel_backend("compute")
        renderer.set_items([_STATE["voxel_item"]])
        renderer.set_channel(NEUTRAL_CHANNEL)
        renderer.set_camera(*_STATE["camera"])
        try:
            offscreen.render_to_array(renderer)
            raster = renderer._raster
            self.assertIsNotNone(raster, "the compute backend built no raster")
            first = raster.allocations
            for _ in range(8):
                renderer.render()
            self.assertEqual(
                raster.allocations, first,
                "the cell buffer was rebuilt inside one size: %s" % raster.stats(),
            )
            self.assertEqual((raster.width, raster.height), (WIDTH, HEIGHT))
            renderer.resize(WIDTH // 2, HEIGHT // 2)
            self.assertEqual(
                raster.allocations, first + 1,
                "a resize allocated the cells a second time or not at all",
            )
            self.assertEqual((raster.width, raster.height), (WIDTH // 2, HEIGHT // 2))
            offscreen.render_to_array(renderer)
            self.assertEqual(raster.allocations, first + 1)
            small = renderer.read_pixels()
            self.assertEqual(small.shape, (HEIGHT // 2, WIDTH // 2, 4))
            self.assertGreater(int(coverage(small).sum()), 100)
        finally:
            renderer.resize(WIDTH, HEIGHT)
            renderer.set_voxel_backend("hardware")

    @gpu
    def test_off_axis_representation_is_culled_and_the_draw_stays_empty(self):
        """Looking away must not rasterize, and the indirect draw stays zero sized."""
        renderer = _STATE["renderer"]
        renderer.set_voxel_backend("compute")
        renderer.set_channel(NEUTRAL_CHANNEL)
        renderer.set_materials(_STATE["materials"])
        renderer.set_items([_STATE["voxel_item"]])
        renderer.set_camera(*_STATE["away_camera"])
        pixels = offscreen.render_to_array(renderer)
        raster = renderer._raster
        visible = raster.stats()["visible"]
        self.assertGreater(
            visible["culled"], 0, "nothing was culled: %s" % raster.stats()
        )
        self.assertEqual(visible["representations"], 0, "a culled representation_index still rasterized")
        self.assertEqual(int(coverage(pixels).sum()), 0, "the frame is not empty")
        counters = raster.read_counters()
        self.assertEqual(counters["voxels"], 0, "counters moved: %s" % counters)
        self.assertEqual(counters["args"][1], 0, "the indirect draw was enabled")
        renderer.set_camera(*_STATE["camera"])
        pixels = offscreen.render_to_array(renderer)
        self.assertGreater(int(coverage(pixels).sum()), 400, "the representation never came back")
        counters = raster.read_counters()
        self.assertGreater(counters["voxels"], 0, str(counters))
        self.assertEqual(counters["args"][:1], [3], "vertex count is not the triangle")
        renderer.set_voxel_backend("hardware")

    @gpu
    def test_mesh_items_are_unaffected_by_the_backend(self):
        """The switch may only change how voxels are drawn, never mesh."""
        hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware", items=[_STATE["cube_item"]])
        compute, _ms = shoot(NEUTRAL_CHANNEL, "compute", items=[_STATE["cube_item"]])
        self.assertTrue(
            np.array_equal(hardware, compute),
            "a mesh representation changed when the voxel backend moved",
        )
        self.assertGreater(int(coverage(hardware).sum()), 1000)

    @gpu
    def test_mixed_scene_keeps_the_mesh_depth_correct(self):
        """Voxels resolved after the mesh must still be occluded by it."""
        items = [_STATE["cube_item"], _STATE["voxel_item"]]
        hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware", items=items)
        compute, _ms = shoot(NEUTRAL_CHANNEL, "compute", items=items)
        a = coverage(hardware)
        b = coverage(compute)
        ratio = int(np.count_nonzero(a ^ b)) / float(max(1, int(np.count_nonzero(a | b))))
        mad, _n = centre_half_mad(hardware, compute, a & b)
        print("  mixed scene coverage=%.2f%% mad=%.2f LSB" % (ratio * 100.0, mad))
        self.assertLessEqual(ratio, MAX_COVERAGE_RATIO)
        self.assertLessEqual(mad, MAX_CENTRE_MAD_LSB)
        # Half the frame is the cube, which the backend switch must not touch.
        column = WIDTH // 8
        self.assertTrue(
            np.array_equal(hardware[:, column], compute[:, column]),
            "the cube changed colour where no voxel can reach",
        )

    def test_backend_switch_validation(self):
        """An unknown backend is an error, and the getter follows the setter."""
        self.assertEqual(tuple(channels.voxel_backends()), ("hardware", "compute"))
        renderer = _STATE.get("renderer")
        if renderer is None:
            self.skipTest(_STATE.get("skip") or "no renderer")
        self.assertEqual(renderer.voxel_backend(), "hardware", "hardware is the default")
        with self.assertRaises(ValueError):
            renderer.set_voxel_backend("nanite")
        self.assertEqual(renderer.voxel_backend(), "hardware")
        renderer.set_voxel_backend("compute")
        self.assertEqual(renderer.voxel_backend(), "compute")
        renderer.set_voxel_backend("hardware")
        self.assertEqual(renderer.voxel_backend(), "hardware")
        self.assertEqual(renderer.stats()["voxel_backend"], "hardware")


#: Reference asset for the material split evidence, and the voxel representation in it the
#: numbers were measured against. Asset D is the smallest shipped tree and loads in
#: about ten milliseconds, so this costs the suite far less than one extra frame.
REAL_ASSET = "D"
REAL_VOXEL_REPRESENTATION = 1
#: Two base colors far enough apart that a pixel can be assigned to one of them by
#: distance alone. ``base_color`` reads the material constant with no lighting term.
SPLIT_COLORS = ((0.90, 0.15, 0.15, 1.0), (0.12, 0.85, 0.25, 1.0))

#: The published fixture writer, imported the way ``tests/test_core_format.py`` imports it:
#: consumed as a black box, never modified here, and only needed by the cases that have to
#: hold a shape no shipped bake carries. The shipped tree stores what it stores, so a rule
#: about a file the format allows but no asset ships is only testable through the writer.
#: It is the format 5 writer: it stamps ``FORMAT_VERSION`` into the header the container
#: module reads, publishes the eleven ``ARRAY_NAMES`` and the 56 byte representation row, and
#: its manifest states one ``attribute_stride`` for the whole file, so a case below can ask
#: what the stream is worth without repeating a byte width.
_FIXTURES_DIR = os.path.join(_HERE, "fixtures")
if _FIXTURES_DIR not in sys.path:
    sys.path.insert(0, _FIXTURES_DIR)


def _synth_assets():
    # type: () -> object
    """``synth_assets`` or ``None`` when the writer is not importable on this interpreter."""
    try:
        import synth_assets
    except ImportError:
        return None
    return synth_assets


SYNTH = _synth_assets()
NeedsSynth = unittest.skipIf(SYNTH is None, "the synthetic asset writer is not importable")


def require_supported_writer():
    # type: () -> int
    """The format version the fixture writer stamps, refused when this build cannot read it.

    A fault asset is written to a temporary directory and handed straight to the reader, so
    the only thing between one of these cases and a green run is the version the writer
    declares. Asking the writer and the container directly, instead of letting the load fail
    deep inside ``read_container``, names the blocker as the fixture layer rather than the
    rule under test. The comparison is against ``SUPPORTED_FORMAT_VERSIONS`` so it moves with
    the library and never needs a number edited here.
    """
    from atreeviewer.core import container as core_container

    import synth_atree

    declared = int(synth_atree.FORMAT_VERSION)
    if declared not in core_container.SUPPORTED_FORMAT_VERSIONS:
        raise AssertionError(
            "the fixture writer declares format version %d and this build reads %s, so no "
            "synthetic shape is decodable; the case is blocked by the writer, not by the "
            "rule it pins"
            % (declared, ", ".join(str(v) for v in core_container.SUPPORTED_FORMAT_VERSIONS))
        )
    return declared


def _real_resource():
    """Open the reference asset once per module run, or skip when it is absent."""
    if _STATE.get("resource") is not None:
        return _STATE["resource"]
    from tests import harness

    if not harness.has_asset(REAL_ASSET):
        raise unittest.SkipTest(
            "asset %s is not under %s"
            % (REAL_ASSET, harness.assets_dir().replace("\\", "/"))
        )
    from atreeviewer.core.resource import AtreeResource

    _STATE["resource"] = AtreeResource.load(harness.asset_file(REAL_ASSET))
    return _STATE["resource"]


def _nearest_color_masks(pixels, colors, mask=None):
    """Assign every covered pixel to the closest of ``colors`` (float rgb tuples).

    Returns ``(mask_a, mask_b, worst_error)`` where ``worst_error`` is the largest
    summed channel distance a pixel in either group had to its own color, which is how
    the caller tells "two materials painted" apart from "one blurred gradient".

    ``mask`` picks the pixels the assignment and the error are read over. It defaults to
    :func:`coverage`, and a caller that wants a colour claim rather than a coverage claim passes
    :func:`painted`: contract 10.98 makes a partially covered pixel hold a weighted mean of the
    surfaces its samples hit, which is a legal mixture of two materials and not a third colour, so
    scoring it against the nearest authored row measures the resolve instead of the mapping.
    """
    want = np.round(np.asarray(colors, np.float32)[:, :3] * 255.0).astype(np.int16)
    rgb = pixels[..., :3].astype(np.int16)
    distance = np.stack(
        [np.abs(rgb - row).sum(axis=2) for row in want], axis=0
    )
    best = np.argmin(distance, axis=0)
    mask = coverage(pixels) if mask is None else mask
    # The error is measured on painted pixels only: the background is a third colour
    # by definition and comparing it to the materials says nothing.
    worst = int(distance.min(axis=0)[mask].max()) if mask.any() else 0
    groups = [int(np.count_nonzero(mask & (best == index))) for index in range(len(want))]
    return groups, worst


def coverage_blend_grid(colors, samples):
    """The pixel values a resolved frame of ``colors`` can hold, as ``(r, g, b)`` rows.

    A pixel whose ``n`` samples split between two surfaces and the cleared target carries
    ``(a * c0 + b * c1) / n`` for every ``a + b <= n``, so the authored colours are the two corners
    of the set and the blends between them -- including the blends with nothing -- are the rest.
    The caller compares decoded bytes against these rows, which is what turns "this pixel is not
    one of the materials" into "this pixel is not a coverage weighting of the materials the
    renderer was given": a third colour, a wrong blend mode, or a material index that landed on the
    wrong brick all fall off the grid, and none of them fall off the nearest material colour.
    """
    want = np.round(np.asarray(colors, np.float32)[:, :3] * 255.0).astype(np.float64)
    rows = []
    for index in range(len(want)):
        for weight in range(1, samples + 1):
            rows.append(want[index] * (weight / float(samples)))
    for first in range(len(want)):
        for second in range(len(want)):
            if first == second:
                continue
            for a in range(1, samples):
                for b in range(1, samples + 1 - a):
                    rows.append((want[first] * a + want[second] * b) / float(samples))
    return np.unique(np.round(np.asarray(rows), 6), axis=0)


def colour_grid_deviation(pixels, grid, mask):
    """Largest summed channel distance a covered pixel has to the nearest row of ``grid``.

    Read over the distinct colours rather than the pixels: a frame has a few hundred, and the
    distance to a fifteen row grid is the same answer either way for a tenth of the arithmetic.
    """
    seen = np.unique(pixels[mask][:, :3], axis=0).astype(np.float64)
    if not len(seen):
        return 0.0
    return float(np.abs(seen[:, None, :] - grid[None, :, :]).sum(axis=2).min(axis=1).max())


class VoxelHeadOnLatticeTest(unittest.TestCase):
    """Contract 10.74: face on lattice blocks, head on, on both voxel units.

    The acceptance fixture the backend has always been scored on is an organic fake representation, and
    no face of it is ever exactly parallel to the image plane -- so it agreed between the two
    paths while a cube of two voxels per edge painted nothing at all. These are the shapes that
    reproduce it: an axis aligned block of occupied cells, seen down an axis, where every front
    face sits on one view depth and the publish pass has to accept a key equal to its own hull
    bound up to rounding. Growing the block is what makes the defect show: one voxel painted,
    two per edge lost the whole representation. Both units are swept, because the brick unit's boxes are
    the ranges the file stored and the same rounding decides them too.

    Each case is asked for the mask the hardware path produced, with the pairing gate on the
    strict setting: the expected loss on these fixtures is zero, so any loss at all has to
    arrive with ``voxel_fallbacks`` above zero and a note that says why.
    """

    PITCH = 0.1
    SHAPES = ((1, 1, 1), (2, 2, 2), (4, 4, 1), (4, 4, 2), (3, 3, 3), (4, 4, 4))
    UNITS = ("voxel", "voxel_brick")
    #: Sight line through the first cell's centre at the measured distance, through the middle
    #: of the block, and the middle again from nearer. The three are the same face-on pose up to
    #: where the rounding of the face depth lands: with the shipped band every one of them
    #: paints, and with the band taken out two of them lose the whole block while the third is
    #: untouched. That split is the reason the family is swept rather than sampled.
    POSES = (((0.0, 0.0, 0.0), 2.0), ((0.5, 0.5, 0.5), 2.0), ((0.5, 0.5, 0.5), 1.0))

    def _block(self, shape, gran):
        """Upload one lattice block as a renderable item at ``gran``.

        The renderer uploads per unit and the unit has to be selected before the frame, so the
        pair is built here rather than in ``shoot``: the geometry cache entry carries the record
        layout the cell raster reads, and asking for bricks of a cell upload would be a
        different picture under the same name.
        """
        renderer = _STATE["renderer"]
        dx, dy, dz = shape
        offsets = [(x, y, z) for x in range(dx) for y in range(dy) for z in range(dz)]
        geo = _fake.brick_voxel_geometry(representation_index=0, lod_error=self.PITCH,
                                        bricks=[((0, 0, 0), offsets)])
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        up = renderer.geometry_cache.upload(geo, ident, gran)
        return RenderItem(geo=up, node=3, representation_index=0)

    @gpu
    def test_a_face_on_block_paints_the_pixels_hardware_paints(self):
        """Every block, on both units, at every face-on pose the family holds.

        Contract 10.98 changed which pixels the pairing counts, not what it demands. The blocks
        are axis aligned cubes down an axis, so the compute path and the hardware path agree
        pixel for pixel wherever every sample of a pixel hit: the hull bound is exact for a face
        parallel to the image plane and the resolve cannot split a pixel that has nothing to
        split. What the contract adds is a ring of partially covered pixels along the four straight
        sides of the outline, which the hardware path paints and the cell walk does not own. The
        old mask read that ring as compute losing 64 of 320 pixels on a one voxel block -- the
        worst case in the family, 20 percent of the reference -- and an assertion that fires on the
        improvement it is meant to allow has stopped being a gate. So the ring is measured,
        reported, and gated on its own: it has to exist on a 4x device, it has to be outline and
        not interior, and it has to un-premultiply onto the single colour these blocks paint.
        """
        rows = []
        rings = []
        for shape in self.SHAPES:
            for gran in self.UNITS:
                item = self._block(shape, gran)
                tag = "x".join(str(s) for s in shape)
                for aim, distance in self.POSES:
                    camera = face_on(item.geo.bounds, float(WIDTH) / float(HEIGHT),
                                     distance=distance, aim=aim)
                    name = "%s %s aim%s d%.1f head on" % (tag, gran, "".join(
                        str(int(a * 2)) for a in aim), distance)
                    hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware", items=[item],
                                          camera=camera, gran=gran)
                    compute, _ms = shoot(NEUTRAL_CHANNEL, "compute", items=[item],
                                         camera=camera, gran=gran)
                    gate = assert_coverage_matches(self, hardware, compute, name,
                                                  require_disclosure=True, min_pixels=25)
                    self.assertEqual(
                        gate["lost"], 0,
                        "%s: compute kept %d of hardware's %d fully covered pixels (of %d "
                        "touched); the hull bound is exact for a face parallel to the image plane, "
                        "so a lost pixel is an owner the publish pass rejected (%s)"
                        % (name, gate["compute"], gate["solid"], gate["hardware"], gate),
                    )
                    self.assertEqual(
                        gate["ghost"], 0,
                        "%s: compute painted %d pixels no sample of the hardware raster covered, "
                        "so the walk reached outside the box the triangles own"
                        % (name, gate["ghost"]),
                    )
                    self.assertEqual(
                        gate["fallbacks"], 0,
                        "%s: %d voxel ranges were handed back to hardware, which means the "
                        "compute path declined a box it is meant to draw"
                        % (name, gate["fallbacks"]),
                    )
                    ring, buried = ring_is_edge_only(hardware)
                    self.assertEqual(
                        buried, 0,
                        "%s: %d of the %d partially covered pixels have no bare neighbour, so they "
                        "blend two surfaces inside the outline of a convex block"
                        % (name, buried, ring),
                    )
                    assert_ring_is_coverage_blend(self, hardware, name)
                    self.assertEqual(
                        int(np.count_nonzero(ring_pixels(compute))), 0,
                        "%s: the compute frame carries %d partially covered pixels, which one cell "
                        "per pixel index does not produce"
                        % (name, int(np.count_nonzero(ring_pixels(compute)))),
                    )
                    rows.append((name, gate["hardware"], gate["compute"], gate["lost"],
                                 gate["fallbacks"], ring, gate["solid"]))
                    rings.append(ring)
        for name, want, got, lost, ranges, ring, solid in rows:
            print("  head on %-34s hardware=%-6d solid=%-6d ring=%-5d compute=%-6d "
                  "lost=%d fallbacks=%d" % (name, want, solid, ring, got, lost, ranges))
        print("  head on family: %d cases, %d pixels lost in total, %d cases with a ring"
              % (len(rows), sum(row[3] for row in rows), sum(1 for r in rings if r)))
        if int(_STATE["renderer"].sample_count) > 1:
            # Every one of these blocks has a slanted outline against the pixel grid at some pose,
            # so a 4x device that resolves produces a ring somewhere in the family (measured: 28 of
            # the 36 cases, from 64 pixels on a one voxel block to 644 on a 4x4x4 seen close; the
            # eight without one are the poses whose outline lands exactly on pixel borders). Zero
            # everywhere means the multisampled target came back as hard aliased as one sample.
            self.assertGreater(
                sum(rings), 0,
                "the whole head on family painted no partially covered pixel at %d samples: the "
                "geometry pass is not anti aliasing anything, so the pairing gate has nothing to "
                "forgive either" % int(_STATE["renderer"].sample_count),
            )
        else:
            self.assertEqual(sum(rings), 0, "one sample per pixel painted a partially covered "
                                            "pixel, which is not a thing coverage can do")

    @gpu
    def test_the_pairing_still_loses_when_the_interior_does(self):
        """The ring is forgiven; a hole is not, and this case is what proves both halves.

        :meth:`test_a_face_on_block_paints_the_pixels_hardware_paints` stopped charging the compute
        backend for the anti aliased ring, which is a 64 pixel "loss" on a one voxel block and used
        to be read as the publish pass rejecting owners. Any change that stops a gate from firing on
        something deserves the question of whether it still fires on the thing it was written for, so
        the two frames of the shipped pair are damaged here in the two ways that matter, and the gate
        is run over each:

        * ring pixels cleared -- the pixels the hardware path owns by coverage and the walk does not.
          That is what the frame already looks like, so the pairing has to stay silent, and the
          silence is the point: it is a *definition* change, not a tolerance raised.
        * an interior window cleared, in the middle of the block, where every neighbour of every
          lost pixel is itself fully covered. The gate has to raise, and raise naming the loss.

        The window is punched into the readback rather than into the shader because the claim under
        test is about the yardstick: whatever made the pixels go missing, the pairing must see a
        covered interior go dark. ``test_an_unwritten_publish_names_itself_and_gives_the_frame_to_hardware``
        and ``test_a_blackout_from_the_hull_bound_is_never_silent`` are the cases that take the shader
        source itself apart, through ``read_shader``, and they cover the disclosure half.
        """
        item = self._block((2, 2, 2), "voxel")
        camera = face_on(item.geo.bounds, float(WIDTH) / float(HEIGHT),
                         distance=2.0, aim=(0.0, 0.0, 0.0))
        hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware", items=[item], camera=camera,
                              gran="voxel")
        compute, _ms = shoot(NEUTRAL_CHANNEL, "compute", items=[item], camera=camera,
                             gran="voxel")
        solid = painted(hardware)
        ring = ring_pixels(hardware)
        gate = assert_coverage_matches(self, hardware, compute, "control pair",
                                      require_disclosure=True, min_pixels=25)
        self.assertEqual((gate["lost"], gate["ghost"], gate["buried"]), (0, 0, 0), str(gate))
        self.assertGreater(
            int(ring.sum()), 0,
            "this fixture has no partially covered pixel, so the first control below proves "
            "nothing; sample count is %d" % int(_STATE["renderer"].sample_count),
        )
        # Control one: take away every pixel the ring explains. The count the gate makes is over the
        # fully covered set, which this does not touch, so a green run here is the predicate
        # separating the two shapes of missing pixel -- and not the tolerance being wide.
        edge_only = compute.copy()
        edge_only[ring] = 0
        quiet = assert_coverage_matches(self, hardware, edge_only, "ring cleared",
                                       require_disclosure=True, min_pixels=25)
        self.assertEqual(
            (int(coverage(compute).sum()) - int(coverage(edge_only).sum())), int(ring.sum()),
            "the ring was not what this frame removed",
        )
        self.assertEqual((quiet["lost"], quiet["ghost"], quiet["buried"]), (0, 0, 0), str(quiet))
        # Control two: the same arithmetic over the middle of the block. Four pixels wide is a
        # quarter of the block's own width on screen, which is what an owner dropped by a tie looks
        # like: a patch, not a fringe.
        ys, xs = np.nonzero(solid)
        centre = (int(np.median(ys)), int(np.median(xs)))
        hole = np.zeros(hardware.shape[:2], bool)
        hole[centre[0] - 2:centre[0] + 2, centre[1] - 2:centre[1] + 2] = True
        hole &= solid
        self.assertGreater(
            int(hole.sum()), 8,
            "the fixture paints %d fully covered pixels, too few to punch an interior window in"
            % int(solid.sum()),
        )
        self.assertEqual(
            int(np.count_nonzero(hole & ring)), 0,
            "the window reaches a partially covered pixel, so it is not an interior control",
        )
        damaged = compute.copy()
        damaged[hole] = 0
        with self.assertRaises(AssertionError) as caught:
            assert_coverage_matches(self, hardware, damaged, "interior window",
                                   require_disclosure=True, min_pixels=25)
        text = str(caught.exception)
        self.assertIn("interior window", text, text)
        self.assertIn("reported nothing", text, text)
        print("  pairing control: %d ring pixels cleared stay silent; a %d pixel interior window "
              "raises (%s)" % (int(ring.sum()), int(hole.sum()), text.splitlines()[0][:96]))

    #: The hull guard band on ``near_key`` is there because a box face parallel to the image
    #: plane answers the publish test with a key a ulp or two past its own hull bound. Taking the
    #: band out re-creates the defect this family is about; whether it bites a given pose is a
    #: question about how that depth rounds, so it is swept rather than asserted once.
    NO_BAND = ("    let guard_depth = near_depth - 256.0 * 5.9604645e-8;",
               "    let guard_depth = near_depth;")
    #: The same signature with nothing left to rounding: the colour pass keeps its walk and its
    #: compare and simply never stores, on every pose and every driver. Cells still get claimed,
    #: so this is the case no claim-side counter can see.
    NO_PUBLISH = ("                } else if (current == key) {",
                  "                } else if (current == key && mode == 0u) {")

    def _defect_frames(self, replace, shape=(2, 2, 2), aim=(0.0, 0.0, 0.0), distance=2.0,
                       limit=12):
        """Paint one lattice block on a throwaway renderer whose compute source is patched.

        ``replace`` is the ``(find, with)`` pair applied to ``voxel_compute``. The file on disk
        stays the shipped one: the raster reads its shader through ``read_shader`` when it builds
        its pipelines, which is the injection ``test_render_channels.py`` uses too.

        A renderer is built here instead of reusing the shared one because the claim under test is
        about disclosure. A fresh renderer's note lists start empty and its fallback count begins
        at zero, so anything this returns can only have come from these frames. One hardware frame
        is drawn first as the reference the covered frame has to match, and compute frames are
        rendered until the coverage witness arms -- the frames before it are the undisclosed window
        contract 10.74 writes down rather than pretends not to exist.

        Returns ``{"hardware": mask, "frames": [(mask, stats), ...], "ranges": int, "notes": [...]}``.
        """
        find, with_ = replace
        original = renderer_module.read_shader
        seen = []

        def patched(name):
            source = original(name).replace("\r\n", "\n")
            if name != "voxel_compute":
                return source
            self.assertIn(find, source,
                          "the compute shader no longer holds the line this case patches: %r"
                          % find.strip())
            seen.append(name)
            return source.replace(find, with_, 1)

        renderer_module.read_shader = patched
        renderer = None
        try:
            renderer = offscreen.make_renderer(
                WIDTH, HEIGHT, device=_STATE["renderer"]._device)
            renderer.set_background_enabled(False)
            renderer.set_channel(NEUTRAL_CHANNEL)
            renderer.set_materials(_fake.material_table(
                colors=[(0.8, 0.2, 0.2, 1.0)], alpha_clip=0.0))
            dx, dy, dz = shape
            offsets = [(x, y, z) for x in range(dx) for y in range(dy) for z in range(dz)]
            geo = _fake.brick_voxel_geometry(representation_index=0, lod_error=self.PITCH,
                                            bricks=[((0, 0, 0), offsets)])
            ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
            renderer.set_voxel_granularity("voxel")
            up = renderer.geometry_cache.upload(geo, ident, "voxel")
            item = RenderItem(geo=up, node=3, representation_index=0)
            renderer.set_camera(*face_on(up.bounds, float(WIDTH) / float(HEIGHT),
                                         distance=distance, aim=aim))
            renderer.set_voxel_backend("hardware")
            renderer.set_items([item])
            hardware = coverage(np.asarray(offscreen.render_to_array(renderer)))
            renderer.set_voxel_backend("compute")
            frames = []
            for _attempt in range(limit):
                renderer.set_items([item])
                frames.append((coverage(np.asarray(offscreen.render_to_array(renderer))),
                               renderer.stats()))
                if frames[-1][1].get("voxel_witness_armed"):
                    break
            ranges, notes = disclosure(renderer)
            renderer.set_voxel_backend("hardware")
            self.assertTrue(seen, "the patched compute source was never read")
            return {"hardware": hardware, "frames": frames, "ranges": ranges, "notes": notes}
        finally:
            renderer_module.read_shader = original
            if renderer is not None:
                renderer.dispose()

    @gpu
    def test_an_unwritten_publish_names_itself_and_gives_the_frame_to_hardware(self):
        """Jobs accepted, colour never written: the frame reports itself instead of going blank.

        The claim pass fills cells and the colour pass stores nothing. That is the one loss on this
        path no claim-side counter can see: the resolve still runs, draws an empty colour lane, and
        the frame simply has no pixels in it. Contract 10.74 says such a frame cannot be silent --
        the coverage witness counts its ranges, a note says the compute pass published no colour,
        and the hardware path draws the frame whole.

        The defect is injected by severing the store (``NO_PUBLISH``) rather than by taking the
        guard band out. Band removal is pose specific: it eats a whole representation only where the front
        face rounds past the record's own bound, so it proves the witness fires at that pose and
        says nothing about the others. A store that cannot happen is the same signature everywhere,
        which is what these assertions need; ``test_a_blackout_from_the_hull_bound_is_never_silent``
        keeps the band removal case for the poses where it does bite.

        The witness is one frame behind, so the first compute frame of a plan is drawn with the
        defect and no report. That window is asserted to exist, not wished away: a gate that only
        fires on frame zero would be measuring the sample rate rather than the loss.
        """
        out = self._defect_frames(self.NO_PUBLISH)
        frames = out["frames"]
        self.assertTrue(frames, "no compute frame was rendered")
        counts = [int(np.count_nonzero(mask)) for mask, _stats in frames]
        want = int(np.count_nonzero(out["hardware"]))
        self.assertEqual(counts[0], 0,
                         "the severed colour pass painted %d pixels against hardware's %d, so "
                         "these frames are not the blackout the witness is meant to catch"
                         % (counts[0], want))
        blind = [stats for _mask, stats in frames
                 if int(stats.get("voxel_witness_ranges", 0)) == 0]
        self.assertTrue(blind, "the witness armed on the very first frame, so no frame was ever "
                                "drawn with the defect and nothing reported")
        self.assertEqual(blind[0].get("voxel_witness_armed"), False,
                         "the frame that counted as undisclosed was already armed: %s" % blind[0])
        mask, stats = frames[-1]
        self.assertTrue(stats.get("voxel_witness_armed"),
                        "the coverage witness never armed on a frame that painted nothing: %s"
                        % [s.get("voxel_compute", {}).get("witness") for _m, s in frames])
        self.assertGreaterEqual(int(stats["voxel_fallbacks"]), 1, stats)
        self.assertEqual(out["ranges"], int(stats["voxel_witness_ranges"])
                         + int(stats.get("voxel_refused_ranges", 0)),
                         "the fallback total does not add up across its two sources: %s" % stats)
        self.assertGreaterEqual(out["ranges"], 1, stats)
        joined = " | ".join(out["notes"])
        self.assertIn("coverage witness", joined,
                      "the frame was handed back to hardware without a note saying so: %s"
                      % out["notes"])
        self.assertIn("published no colour", joined,
                      "the raster's own account of the loss is missing: %s" % out["notes"])
        last = (stats.get("voxel_compute") or {}).get("last") or {}
        witness = (stats.get("voxel_compute") or {}).get("witness") or {}
        self.assertGreater(int(last.get("cells", 0)), 0,
                           "the claim pass wrote no cells either, which is the empty job case and "
                           "not the ownership case: %s" % last)
        self.assertEqual(int(last.get("published", -1)), 0,
                         "the colour pass published %r colours, so the frame is not the signature "
                         "this case is about: %s" % (last.get("published"), last))
        self.assertEqual(int(witness.get("unclaimed", 0)), 0,
                         "the witness fired on a frame that claimed no cell: %s" % witness)
        self.assertEqual(int(np.count_nonzero(out["hardware"] & ~mask)), 0,
                         "the armed frame missed %d of the hardware path's %d pixels"
                         % (int(np.count_nonzero(out["hardware"] & ~mask)), want))
        print("  witness: armed after %d frames, %d undisclosed, voxels=%d cells=%d published=0 "
              "fallbacks=%d hardware=%d pixels"
              % (len(frames), len(blind), int(last.get("voxels", 0)), int(last["cells"]),
                 out["ranges"], want))

    @gpu
    def test_a_blackout_from_the_hull_bound_is_never_silent(self):
        """The measured defect, re-created: take the band back out and the frame has to say so.

        The head-on family is green on the shipped shader at every pose, and it stays green at the
        poses whose face depth rounds inside the hull with the band gone. At the pose where it
        rounds past it -- the sight line through the first cell's centre, the measurement that
        started this work -- the block loses every pixel it had against hardware's 529. What this
        case forbids is a frame like that arriving quietly: whichever poses the un-banded hull
        actually blinds, the blinding has to be counted and handed to the hardware path, and
        whichever poses it does not blind must produce no fallback and no note.

        How many poses land on the wrong side of the rounding is a driver question this repo does
        not control, so the case reports that count instead of requiring it. The invariant is the
        pairing, and it holds in both directions.
        """
        blind_poses = 0
        for aim, distance in self.POSES:
            out = self._defect_frames(self.NO_BAND, aim=aim, distance=distance)
            frames = out["frames"]
            counts = [int(np.count_nonzero(mask)) for mask, _stats in frames]
            want = int(np.count_nonzero(out["hardware"]))
            mask, stats = frames[-1]
            lost = int(np.count_nonzero(out["hardware"] & ~mask))
            name = "aim%s d%.1f" % (aim, distance)
            self.assertGreater(want, 25, "%s: the hardware reference painted %d pixels"
                               % (name, want))
            self.assertEqual(lost, 0,
                             "%s: the last un-banded frame still misses %d of hardware's %d "
                             "pixels with the witness reading armed=%s and %d fallback ranges -- "
                             "a frame the witness arms belongs to the hardware path, so it paints "
                             "it whole" % (name, lost, want,
                                           bool(stats.get("voxel_witness_armed")), out["ranges"]))
            if counts[0] < want:
                blind_poses += 1
                self.assertTrue(stats.get("voxel_witness_armed"),
                                "%s: the un-banded hull lost %d of %d pixels on frame 0 and the "
                                "witness never armed" % (name, want - counts[0], want))
                self.assertGreaterEqual(out["ranges"], 1,
                                        "%s: the un-banded hull lost pixels and no range was "
                                        "handed back: %s" % (name, stats))
                self.assertIn("coverage witness", " | ".join(out["notes"]),
                              "%s: the loss was covered without a note naming it: %s"
                              % (name, out["notes"]))
            else:
                self.assertEqual(out["ranges"], 0,
                                 "%s: the un-banded hull lost nothing here, so the %d fallback "
                                 "ranges came from somewhere else: %s"
                                 % (name, out["ranges"], stats))
                self.assertEqual(out["notes"], [],
                                 "%s: a clean frame wrote voxel notes: %s" % (name, out["notes"]))
            print("  no band %-26s hardware=%-5d frame0=%-5d last=%-5d armed=%s fallbacks=%d"
                  % (name, want, counts[0], counts[-1],
                     bool(stats.get("voxel_witness_armed")), out["ranges"]))
        print("  no band: %d of %d face-on poses lost pixels the shipped band protects; every one "
              "of them was handed to hardware and written down"
              % (blind_poses, len(self.POSES)))


class VoxelMaterialSplitTest(unittest.TestCase):
    """Contract 5.1/5.2: each voxel run keeps the material its brick declared.

    ``core.model.Geometry`` documents ``element_material`` as one id per **brick** for a
    voxel representation, while the renderer draws one box per voxel. Before phase 6 the two
    sizes were compared and, when they disagreed, the whole representation was drawn as
    material 0. The phase-6 note measured that flattening on 17804 voxels of tier D and
    221460 of tier A; both figures belong to the containers shipped then, not the ones in
    ``assets/yoshino_cherry_01`` now, whose voxel totals are 199227 and 1582185
    (``cache/w3_numbers/constants.json`` keys ``D.voxels_from_rows`` and
    ``A.voxels_from_rows``). They are kept as the reason this rule is pinned, not as a
    number any case re-derives: what the cases below assert is the per-brick material
    mapping itself, which does not depend on the bake.
    """

    def test_fake_voxel_fixture_declares_the_brick_layout(self):
        """The fixture must be shaped like a decoded representation, not like a convenient one."""
        import dataclasses

        from atreeviewer.core.model import Geometry

        geo = _fake.brick_voxel_geometry(representation_index=7, lod_error=0.1)
        fake_fields = [f.name for f in dataclasses.fields(geo)]
        core_fields = [f.name for f in dataclasses.fields(Geometry)]
        self.assertEqual(
            fake_fields, core_fields,
            "_fake.FakeGeometry is no longer a field-for-field copy of core Geometry",
        )
        positions = np.asarray(geo.positions).reshape(-1, 3)
        # Two bricks, five voxels: the material column is per brick, so it is the short
        # one. A fixture that repeated it per voxel would hide the bug it is supposed
        # to catch.
        self.assertEqual(positions.shape[0], 5)
        self.assertEqual(geo.brick_count, 2)
        self.assertEqual(list(np.asarray(geo.brick_counts, np.int64)), [2, 3])
        self.assertEqual(list(np.asarray(geo.voxel_brick_index, np.int64)), [0, 0, 1, 1, 1])
        self.assertEqual(int(np.asarray(geo.element_material).size), geo.brick_count)
        self.assertNotEqual(int(np.asarray(geo.element_material).size), positions.shape[0])
        self.assertEqual(int(np.asarray(geo.brick_counts).sum()), positions.shape[0])
        # The two columns agree, which is the fact the renderer is allowed to rely on.
        expanded = np.asarray(geo.element_material, np.uint32)[
            np.asarray(geo.voxel_brick_index, np.int64)
        ]
        np.testing.assert_array_equal(
            expanded,
            np.repeat(np.asarray(geo.element_material, np.uint32),
                      np.asarray(geo.brick_counts, np.int64)),
        )
        view = _fake.as_dict(geo)
        for key in ("brick_counts", "voxel_brick_index"):
            self.assertIn(key, view, "as_dict hides the field the split needs")

    def test_per_brick_column_expands_into_one_range_per_run(self):
        """Two bricks with two materials must become two ElementRanges."""
        geo = _fake.brick_voxel_geometry(representation_index=7, lod_error=0.1)
        positions, indices = voxel_boxes(geo)
        self.assertEqual(indices.size, 5 * INDICES_PER_VOXEL)
        ranges = element_ranges(geo, indices.size)
        self.assertEqual(len(ranges), 2, str(ranges))
        self.assertEqual(
            [(r.first_element, r.count, r.material_index) for r in ranges],
            [(0, 2 * INDICES_PER_VOXEL, 0),
             (2 * INDICES_PER_VOXEL, 3 * INDICES_PER_VOXEL, 1)],
        )
        self.assertEqual(sum(r.count for r in ranges), indices.size)

    def test_both_brick_columns_expand_the_same_way(self):
        """Either description of the layout is enough; only their absence is fatal."""
        geo = _fake.brick_voxel_geometry(representation_index=7, lod_error=0.1)
        positions, indices = voxel_boxes(geo)
        want = [(r.first_element, r.count, r.material_index)
                for r in element_ranges(geo, indices.size)]
        import copy

        only_counts = copy.deepcopy(geo)
        only_counts.voxel_brick_index = np.zeros(0, np.int64)
        only_index = copy.deepcopy(geo)
        only_index.brick_counts = np.zeros(0, np.int32)
        for label, variant in (("brick_counts", only_counts),
                               ("voxel_brick_index", only_index)):
            got = [(r.first_element, r.count, r.material_index)
                   for r in element_ranges(variant, indices.size)]
            self.assertEqual(got, want, "%s alone did not reproduce the split" % label)

    def test_a_column_that_maps_to_nothing_raises(self):
        """No silent material 0: an undecidable split has to be reported.

        Deleting the fallback is the point of the change, so the failure path is
        asserted as a real exception with the representation and both row counts in it.
        """
        import copy

        positions, indices = voxel_boxes(
            _fake.brick_voxel_geometry(representation_index=7, lod_error=0.1)
        )
        broken = copy.deepcopy(_fake.brick_voxel_geometry(representation_index=9, lod_error=0.1))
        broken.element_material = np.asarray([0, 1, 2], np.uint32)
        broken.brick_counts = np.zeros(0, np.int32)
        broken.voxel_brick_index = np.zeros(0, np.int64)
        with self.assertRaises(GeometryUploadError) as caught:
            element_ranges(broken, indices.size)
        text = str(caught.exception)
        self.assertIn("representation 9", text, text)
        self.assertIn("voxel_brick_index", text, text)
        self.assertIn("brick_counts", text, text)
        # A mesh representation keeps the same rule with the triangle as its element.
        mesh = copy.deepcopy(_fake.cube_geometry(representation_index=8))
        mesh.element_material = np.zeros((5,), np.uint32)
        with self.assertRaises(GeometryUploadError) as caught:
            element_ranges(mesh, int(np.asarray(mesh.indices).size))
        self.assertIn("representation 8", str(caught.exception))
        # The one honest single range case: the asset declared no materials at all.
        silent = copy.deepcopy(broken)
        silent.element_material = np.zeros((0,), np.uint32)
        single = element_ranges(silent, indices.size)
        self.assertEqual(len(single), 1)
        self.assertEqual(single[0].material_index, 0)
        self.assertEqual(single[0].count, indices.size)

    @gpu
    def test_upload_refuses_an_undecidable_column(self):
        """The refusal reaches the cache, not just the helper."""
        import copy

        renderer = _STATE["renderer"]
        broken = copy.deepcopy(_fake.brick_voxel_geometry(representation_index=11, lod_error=0.1))
        broken.element_material = np.asarray([0, 1, 2], np.uint32)
        broken.brick_counts = np.zeros(0, np.int32)
        broken.voxel_brick_index = np.zeros(0, np.int64)
        ident = np.eye(4, dtype=np.float32)
        with self.assertRaises(GeometryUploadError):
            renderer.geometry_cache.upload(broken, ident)
        # The same representation with the layout restored uploads, so the guard rejects the
        # shape and not the voxel path.
        good = _fake.brick_voxel_geometry(representation_index=12, lod_error=0.1)
        uploaded = renderer.geometry_cache.upload(good, ident)
        self.assertEqual(len(uploaded.ranges), 2, str(uploaded.ranges))

    @gpu
    def test_real_voxel_representation_paints_two_material_colors(self):
        """The pixel proof: the two runs of a real representation really differ in colour.

        Contract 10.98 changes what a pixel of the hardware frame is allowed to *be*. A brick whose
        four samples split across two voxels of different material now resolves to a weighting of
        both, so "every painted pixel is one of the two authored colours to within 8 LSB summed" --
        the sentence that used to separate a real split from a blur -- reads the resolve as a wrong
        mapping (measured 234 LSB, on a pixel that is exactly half of each material). What the
        mapping still forbids is a colour the renderer was never given, and what it still requires
        is both authored rows appearing whole, so those two are what the case now pins, together
        with the counts it always cared about:

        * every painted pixel sits within 3 LSB summed of a coverage weighting of the two rows
          (measured: hardware 2.0 over all 5898 covered pixels, compute 0.0 over all 4842),
        * the first material's row appears whole on at least half the fully covered pixels and the
          second's on at least twenty, which is the byte level claim the old bound carried,
        * the split keeps its shape: more of material 0 than 1, material 1 between 5 and 25 percent,
          counted over :func:`painted`, which is the only set where the ratio is a ratio of voxels
          rather than of sample coverage.
        """
        resource = _real_resource()
        renderer = _STATE["renderer"]
        geo = resource.geometry(REAL_VOXEL_REPRESENTATION)
        ident = np.eye(4, dtype=np.float32)
        uploaded = renderer.geometry_cache.upload(geo, ident)
        self.assertGreaterEqual(len(uploaded.ranges), 2, str(uploaded.ranges))
        item = RenderItem(geo=uploaded, node=0, representation_index=REAL_VOXEL_REPRESENTATION)
        camera = camera_util.fit_view(uploaded.bounds, float(WIDTH) / float(HEIGHT))[:3]
        materials = _fake.material_table(colors=SPLIT_COLORS, alpha_clip=0.0)
        wanted = [tuple(int(round(c * 255.0)) for c in color[:3]) for color in SPLIT_COLORS]
        grid = coverage_blend_grid(SPLIT_COLORS, int(renderer.sample_count))
        authored = np.round(np.asarray(SPLIT_COLORS, np.float32)[:, :3] * 255.0)
        rows = []
        for backend in ("hardware", "compute"):
            pixels, _ms = shoot(
                "base_color", backend, items=[item], camera=camera,
                materials=materials,
            )
            solid = painted(pixels)
            rgb = pixels[..., :3].astype(np.float64)
            exact = [int(np.count_nonzero(solid & (np.abs(rgb - row).max(axis=2) <= 1.0)))
                     for row in authored]
            deviation = colour_grid_deviation(pixels, grid, coverage(pixels))
            groups, _worst = _nearest_color_masks(pixels, SPLIT_COLORS, mask=solid)
            covered = int(solid.sum())
            self.assertGreater(covered, 2000, "%s painted nothing" % backend)
            self.assertLessEqual(
                deviation, 3.0,
                "%s painted a colour that is no coverage weighting of the two materials: the "
                "worst pixel is %s LSB from the %d row blend grid (wanted %s)"
                % (backend, round(deviation, 2), int(grid.shape[0]), wanted),
            )
            self.assertGreaterEqual(
                exact[0], int(0.5 * covered),
                "%s painted the first material whole on %d of %d fully covered pixels, so the "
                "row it stores is not the authored one: wanted %s got %s"
                % (backend, exact[0], covered, wanted[0], wanted),
            )
            self.assertGreater(
                exact[1], 20,
                "%s painted the second material whole on %d pixels, which is a run that reached "
                "the material table by rounding rather than by mapping" % (backend, exact[1]),
            )
            self.assertGreater(
                groups[1], 0,
                "%s painted no second material pixel: coverage=%d groups=%s wanted=%s"
                % (backend, covered, groups, wanted),
            )
            self.assertGreater(
                groups[0], groups[1],
                "%s runs are the wrong way round: %s" % (backend, groups),
            )
            self.assertGreater(
                groups[0] + groups[1], int(0.9 * covered),
                "%s pixels belonged to neither material: %s of %d"
                % (backend, groups, covered),
            )
            # 69 of 579 voxels carry material 1, so its pixel share sits near 12
            # percent. A split that landed on the wrong run would move this a long way.
            share = groups[1] / float(max(1, covered))
            self.assertGreater(share, 0.05, "%s material 1 share %.3f" % (backend, share))
            self.assertLess(share, 0.25, "%s material 1 share %.3f" % (backend, share))
            rows.append((backend, covered, groups, exact, deviation, share))
        for backend, covered, groups, exact, deviation, share in rows:
            print(
                "  real material split %s: solid=%d mat0=%d mat1=%d exact=%s "
                "grid=%.1f LSB share=%.1f%%"
                % (backend, covered, groups[0], groups[1], exact, deviation, share * 100.0)
            )

    def test_real_asset_degenerate_normals_agree_between_backends(self):
        """On a shipped representation the two backends light each voxel at the same angle.

        The deterministic case above can only prove equality where one voxel is one
        color, because then nothing about how a pixel was resolved shows in the pixel. A
        degenerate voxel is lit by a direction that moves with the ray through it, so the
        hardware path resolves it per fragment and the compute path once per footprint, at
        its centre, and the order in which the two rasterizers resolve coincident surfaces
        becomes visible as well: the compute pass publishes with an atomic over a depth
        key, and for two touching boxes that key is a tie whose winner is whichever lane
        lands first. Measured on this representation, a rerun of the compute pass alone moves a
        handful of pixels of a still frame, which is the floor any cross backend
        comparison here has to sit above.

        So this is an aggregate gate rather than a byte gate: the covered area agrees, and
        the angle between the two directions at a covered pixel stays small. It is small
        because this representation is fitted to the frame, so a voxel is a few pixels wide and
        the centre answer is the fragment answer to within the quantisation the channel
        can show; ``VoxelNormalByteTest.test_voxel_normal_paints_the_visible_mean_of_the_stored_lobe``
        in ``test_render_channels.py`` is the case where the two are deliberately far apart.
        """
        resource = _real_resource()
        renderer = _STATE["renderer"]
        geo = resource.geometry(REAL_VOXEL_REPRESENTATION)
        colors = np.asarray(geo.colors, np.float32).reshape(-1, 4)
        # The encoding's own switch, not a knee fitted on one asset: a byte at or above
        # 0.5 is the case where the mean of the visible half is not the stored axis, which
        # is the half whose answer the two paths produce by different arithmetic.
        broad = float(np.mean(colors[:, 3] >= 0.5))
        ident = np.eye(4, dtype=np.float32)
        uploaded = renderer.geometry_cache.upload(geo, ident)
        item = RenderItem(geo=uploaded, node=0, representation_index=REAL_VOXEL_REPRESENTATION)
        camera = camera_util.fit_view(uploaded.bounds, float(WIDTH) / float(HEIGHT))[:3]
        self.assertGreater(
            broad, 0.05,
            "no voxel of this representation has a byte at or above the encoding's own switch, "
            "so nothing here tests that half of the rule",
        )
        for channel in ("vertex_normal", "world_normal"):
            frames = {}
            for backend in ("hardware", "compute"):
                frames[backend], _ms = shoot(
                    channel, backend, items=[item], camera=camera,
                )
            first = frames["hardware"]
            second = frames["compute"]
            mask_a = painted(first)
            mask_b = coverage(second)
            outer_a = coverage(first)
            overlap = mask_a & mask_b
            self.assertGreater(int(overlap.sum()), 500, str(int(mask_a.sum())))
            # Contract 10.98 splits this count into the part the resolve explains and the part it
            # cannot. The hardware raster now fully covers pixels whose centre sample missed -- the
            # four sub-samples sit off centre, so a hairline between two coincident boxes can catch
            # the centre and miss all four samples -- and the cell walk, which answers one cell per
            # pixel index, still misses them. Those losses have to touch a partially covered pixel,
            # because that is what "the sample grid disagrees with the centre" means; measured on this
            # asset at 4x, 85 fully covered pixels are missing from compute, 65 of them inside that
            # band. What is left over -- plus any pixel compute paints outside the raster's outer mask
            # -- is the old two sided count and keeps the old allowance (2 percent of the overlap,
            # floor 8: measured 20 at 4x, 4 plus 4 at 1x).
            lost = mask_a & ~mask_b
            ghost = mask_b & ~outer_a
            band = _dilate(ring_pixels(first)) & mask_a
            unexplained = int(np.count_nonzero(lost & ~band)) + int(np.count_nonzero(ghost))
            self.assertLessEqual(
                unexplained,
                max(8, int(0.02 * overlap.sum())),
                "the two backends covered different pixels: %d touched, %d fully, %d compute; "
                "%d fully covered losses sit outside the anti aliased band and %d compute pixels "
                "no sample covered"
                % (int(outer_a.sum()), int(mask_a.sum()), int(mask_b.sum()),
                   int(np.count_nonzero(lost & ~band)), int(np.count_nonzero(ghost))),
            )
            # And now the same split on the angle gate. A resolved pixel that mixed two surfaces
            # carries their mean, which is a *shorter* vector than either: ``SINGLE_SURFACE_LENGTH``
            # says which pixels are still one direction, and the gate stays about directions.
            length_a = _normal_lengths(first)
            single = overlap & (length_a >= SINGLE_SURFACE_LENGTH)
            mixed = overlap & ~single
            self.assertGreater(
                int(single.sum()), 500,
                "%s: only %d of %d fully covered pixels decode to a single surface, so the angle "
                "gate would be measuring a remainder rather than the lighting"
                % (channel, int(single.sum()), int(overlap.sum())),
            )
            a = _unit_normals(first[single])
            b = _unit_normals(second[single])
            delta = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", a, b), -1.0, 1.0)))
            mixed_delta = np.degrees(np.arccos(np.clip(
                np.einsum("ij,ij->i", _unit_normals(first[mixed]),
                          _unit_normals(second[mixed])), -1.0, 1.0))) if int(mixed.sum()) else None
            print(
                "  real broad byte %s: broad=%.2f overlap=%d single=%d mixed=%d delta med %.1f "
                "p95 %.1f max %.1f (mixed med %s)"
                % (channel, broad, int(overlap.sum()), int(single.sum()), int(mixed.sum()),
                   float(np.median(delta)),
                   float(np.percentile(delta, 95)), float(delta.max()),
                   "%.1f" % float(np.median(mixed_delta)) if mixed_delta is not None else "-")
            )
            self.assertLessEqual(
                float(np.median(delta)), 8.0,
                "%s: half the pixels differ by more than a voxel's own quantisation"
                % channel,
            )
            self.assertLessEqual(
                float(np.percentile(delta, 95)), 25.0,
                "%s: a twentieth of the pixels differ by %.1f degrees, which is a "
                "different direction, not a different resolution of one"
                % (channel, float(np.percentile(delta, 95))),
            )
            if mixed_delta is not None:
                # The boundary pixels are not free to be anything: an average of two of this asset's
                # own directions still sits inside the spread the asset paints, so the median of the
                # mixed population stays near the old ceiling even though each of its pixels is a
                # different question from the single surface ones. Measured 18.8 degrees at 4x, over
                # 2179 pixels; at one sample per pixel the population is empty and this never runs.
                self.assertLessEqual(
                    float(np.median(mixed_delta)), 25.0,
                    "%s: the pixels the resolve mixed differ by a median of %.1f degrees, which is "
                    "a different lighting rule and not two voxels inside one pixel"
                    % (channel, float(np.median(mixed_delta))),
                )


    @gpu
    def test_an_srgb_target_quantizes_both_backends_on_one_ladder(self):
        """The compute cells may not put their 8 bit step on the linear grid.

        ``rgba_pack`` stores the authored display colour and ``fs_resolve`` linearizes it
        against the attachment it really draws into, which is the one arrangement where the
        cell's step lands on the same ladder as the hardware backend's attachment write.
        Finalizing before the pack instead quantizes on the linear grid, and re-encoded that
        reaches only 183 of the 256 display levels with nothing between pure black and level
        13: a voxel backend that crushes its own shadows while the hardware one keeps them.

        The shared renderer of this module is ``rgba8unorm``, a linear target, where the two
        orders agree byte for byte and the whole defect is invisible. So this case builds its
        own sRGB target rather than reusing ``shoot``, and it compares the two backends to
        each other with the authored byte as the witness that neither answer is vacuous.
        """
        raster = offscreen.make_renderer(
            WIDTH, HEIGHT, sample_format="rgba8unorm-srgb",
            device=device_util.get_device()[1],
        )
        self.addCleanup(raster.dispose)
        ident = np.eye(4, dtype=np.float32)
        geo = raster.geometry_cache.upload(
            _fake.brick_voxel_geometry(representation_index=57, lod_error=0.1), ident)
        item = RenderItem(geo=geo, node=3, representation_index=57)
        camera = camera_util.fit_view(
            geo.bounds, float(WIDTH) / float(HEIGHT))[:3]
        # Display level 5: one step the linear grid does not have. 0.02 linearizes to
        # 0.00155, which packs to byte 0, so a cell built from the finalized value can
        # only ever repaint it as black.
        dark = (0.02, 0.02, 0.02, 1.0)
        frames = {}
        for backend in ("hardware", "compute"):
            raster.set_background_enabled(False)
            raster.set_channel("base_color")
            raster.set_camera(*camera)
            raster.set_materials(_fake.material_table(colors=[dark], alpha_clip=0.0))
            raster.set_voxel_backend(backend)
            raster.set_items([item])
            frames[backend] = offscreen.render_to_array(raster)
        raster.set_voxel_backend("hardware")
        # Contract 10.98: the ladder is a claim about the value of a pixel, and a pixel every sample
        # of which hit the same cell is the only one that has a single value. Measured on this
        # fixture at 4x, 7559 pixels are touched, 7129 of them fully, and the 430 pixel ring is where
        # the whole difference between the two frames lives: fully covered, the hardware frame shows
        # display level 5 and the compute frame shows level 5, which is the equality this case is
        # about. Over the ring the hardware frame additionally shows 1, 3 and 4 -- level 5 linearized
        # and weighted by one, two and three samples, then re encoded -- and the compute frame shows
        # none of them, because one cell per pixel index has nothing to weight.
        solid = painted(frames["hardware"]) & coverage(frames["compute"])
        self.assertGreater(int(solid.sum()), 500,
                           "the two backends barely painted the same pixels: %d"
                           % int(solid.sum()))
        levels = {name: sorted({int(v) for v in frame[solid, :3].reshape(-1)})
                  for name, frame in frames.items()}
        self.assertGreater(
            max(levels["hardware"]), 0,
            "the hardware path painted black, so nothing here proves a level "
            "survived: %s" % levels,
        )
        self.assertEqual(
            levels["compute"], levels["hardware"],
            "the compute backend reached display levels the hardware one did not, "
            "which is a second ladder rather than a second rasterizer: %s" % levels,
        )
        ring = ring_pixels(frames["hardware"])
        blend = sorted({int(v) for v in frames["hardware"][ring, :3].reshape(-1)})
        self.assertEqual(
            sorted(set(levels["hardware"]) | set(blend)),
            sorted({int(v) for v in frames["hardware"][coverage(frames["hardware"]),
                                                  :3].reshape(-1)}),
            "the hardware frame shows a display level that is neither the fully covered ladder %s "
            "nor the coverage weighted ring %s" % (levels["hardware"], blend),
        )
        self.assertEqual(
            sorted({int(v) for v in frames["compute"][coverage(frames["compute"]),
                                                     :3].reshape(-1)}),
            levels["compute"],
            "the compute frame carries a level outside the fully covered ladder, which its resolve "
            "cannot produce from one cell per pixel index: %s against %s"
            % (sorted({int(v) for v in frames["compute"][coverage(frames["compute"]),
                                                        :3].reshape(-1)}), levels["compute"]),
        )
        if int(raster.sample_count) > 1:
            # The ring is the reason this fixture needs 4x at all: a partial pixel of a display level
            # 5 quad is the encoded linear product of 5 and its coverage, so every one of its levels
            # sits strictly below the fully covered one and the set is not empty. No blend levels at
            # all would mean the multisampled target never resolved, and the equality above would then
            # be comparing two hard aliased frames rather than one ladder.
            self.assertGreater(int(ring.sum()), 0,
                               "the sRGB fixture painted no partially covered pixel at %d samples"
                               % int(raster.sample_count))
            self.assertLess(max(blend), min(levels["hardware"]),
                            "the ring of a dark quad reaches display levels %s against a fully "
                            "covered ladder of %s: a blend with nothing is darker, not brighter"
                            % (blend, levels["hardware"]))
        else:
            self.assertEqual(int(ring.sum()), 0, "one sample per pixel painted a partially "
                                                 "covered pixel")
        print("  srgb cell ladder: hardware=%s compute=%s ring=%s over %d solid px of %d touched"
              % (levels["hardware"], levels["compute"], blend, int(solid.sum()),
                 int(coverage(frames["hardware"]).sum())))



def _unit_normals(rgb):
    """Decode the ``n * 0.5 + 0.5`` of a normal channel to unit rows.

    Only the three direction lanes take part. A whole pixel is four wide, and normalizing a
    row that carries its alpha of 1.0 as a fourth component shortens the vector by a factor
    between one and two, which divides every angle measured from it: a pair that really sits
    at 180 degrees reads as exactly 90, and a gate written that way passes the worst picture
    the format can produce. The lane is dropped here rather than at each call so no caller
    can forget it again.
    """
    normal = np.asarray(rgb, np.float64)[..., :3] / 255.0 * 2.0 - 1.0
    return normal / np.maximum(np.linalg.norm(normal, axis=-1, keepdims=True), 1.0e-9)


#: Contract 10.98, read through a normal channel. The channel encodes a direction, so a pixel whose
#: samples all hit one surface decodes to a vector of the length the encoder can store: measured
#: over the whole real asset at one sample per pixel the shortest decode is 0.9937 and the median is
#: 0.9996, and the compute frame -- which cannot mix, because its resolve reads one cell per pixel
#: index -- bottoms out at 0.9940. A pixel that resolved two surfaces holds their mean, and a mean of
#: two different unit directions is strictly shorter: at 4 samples the median over fully covered
#: pixels of this asset is 0.9343, and two thirds of them fall below 0.98. The constant is that floor
#: with room for a resolve that rounds the other way, and it is the selector that keeps the angle
#: gate a statement about directions instead of about averages.
SINGLE_SURFACE_LENGTH = 0.98


def _normal_lengths(pixels):
    """Length of each pixel's decoded direction, before it is normalized.

    The whole point is the length, so the alpha lane is dropped exactly as :func:`_unit_normals`
    drops it: a fourth component of 1.0 would otherwise add a constant to every row.
    """
    normal = pixels[..., :3].astype(np.float64) / 255.0 * 2.0 - 1.0
    return np.linalg.norm(normal, axis=2)


class VoxelSpaceRuleTest(unittest.TestCase):
    """Contract section 4 and docs/FORMAT.md: local places, assembly never does.

    ``core.model.HierarchyIndex.space_name`` raises for a representation no node references,
    and the comment there says why: guessing draws the geometry in the wrong space.  The
    container stores no space column at all -- the 56 byte representation row names the lanes
    in ``core.container.REPRESENTATION_DTYPE`` and none of them is a space -- so the answer is
    derived from who references the row, which is what makes the split measurable rather than
    declared.  Measured on the format 5 bake of asset D, all 150 assembly rows belong to
    interior nodes and 17 of the 167 rows are leaf owned, and those 17 are exactly the rows
    that answer local (``py tools/_mip_scan.py``, which derives the split from the owner rule
    in ``docs/FORMAT.md`` section 6; ``test_real_asset_spaces_follow_the_same_rule`` below
    reads the same split back out of the product reader, and
    ``test_real_asset_refuses_a_node_outside_the_tree`` pins the row and pick counts and
    re-derives each token from its owner rather than trusting a stored field).  Asset A gives
    the same rule at 45 local to 1186 assembly of 1231 rows.  Almost all of the geometry on
    screen depends on this rule being read rather than assumed, which is why an unreadable
    space stays an error and never becomes a default.
    """

    class _Stub:
        """Smallest resource shape ``transform_for`` reads."""

        def __init__(self, space, matrix, error=None, transform_error=None):
            self._space = space
            self._matrix = matrix
            self._error = error
            self._transform_error = transform_error

        def representation_space(self, representation_index):
            if self._error is not None:
                raise RuntimeError(self._error)
            return self._space

        def node_transform(self, node):
            if self._transform_error is not None:
                raise RuntimeError(self._transform_error)
            return self._matrix

    def test_local_representation_takes_the_node_transform(self):
        shift = np.eye(4, dtype=np.float32)
        shift[0, 3] = 1.5
        out = transform_for(self._Stub(DRAW_SPACE_LOCAL, shift), 3, 0)
        self.assertTrue(np.allclose(out, shift), str(out))

    def test_assembly_representation_keeps_the_identity(self):
        """A BVH proxy is already in world coordinates; the node matrix would double it."""
        shift = np.eye(4, dtype=np.float32)
        shift[0, 3] = 1.5
        out = transform_for(self._Stub("assembly", shift), 3, 0)
        np.testing.assert_array_equal(out, np.eye(4, dtype=np.float32))
        # The same rule has to survive into the packed record the shader reads.
        view = pack_draw_params(out, space="assembly").view(np.uint32)
        self.assertEqual(int(view[21]), 1, "assembly is not flagged in DrawParams")
        self.assertTrue(np.allclose(
            pack_draw_params(out, space="assembly").view(np.float32)[:16],
            np.eye(4, dtype=np.float32).T.reshape(-1),
        ))
        local_view = pack_draw_params(out, space=DRAW_SPACE_LOCAL).view(np.uint32)
        self.assertEqual(int(local_view[21]), 0)

    def test_assembly_voxel_fixture_uploads_untransformed(self):
        """The fixture dev2 never had: an assembly space voxel representation."""
        geo = _fake.brick_voxel_geometry(
            representation_index=21, lod_error=0.12, space="assembly"
        )
        self.assertEqual(geo.space, "assembly")
        shift = np.eye(4, dtype=np.float32)
        shift[1, 3] = 7.0
        resource = self._Stub("assembly", shift)
        matrix = transform_for(resource, 5, 21)
        renderer = _STATE.get("renderer")
        if renderer is None:
            self.skipTest(_STATE.get("skip") or "no renderer")
        uploaded = renderer.geometry_cache.upload(geo, matrix)
        self.assertEqual(uploaded.space, "assembly")
        np.testing.assert_array_equal(
            np.asarray(uploaded.transform, np.float32).reshape(4, 4),
            np.eye(4, dtype=np.float32),
            "an assembly representation got the instance matrix",
        )
        params = pack_draw_params(
            uploaded.transform, space=uploaded.space,
            material_index=uploaded.ranges[0].material_index,
        ).view(np.uint32)
        self.assertEqual(int(params[21]), 1, str(params[:24]))

    def test_unknown_space_is_an_error_not_a_guess(self):
        """A representation whose space cannot be read must not default to a transform rule."""
        shift = np.eye(4, dtype=np.float32)
        shift[2, 3] = 3.0
        stub = self._Stub(None, shift, error="representation 77 is not referenced by any node")
        with self.assertRaises(GeometryUploadError) as caught:
            transform_for(stub, 1, 77)
        text = str(caught.exception)
        self.assertIn("representation 77", text, text)
        self.assertIn("no transform rule applies", text, text)
        self.assertNotIn("\n", text)

    def test_a_node_that_cannot_answer_is_an_error_not_an_identity(self):
        """Contract 10.12's rule, now applied to the node transform.

        The shape that used to be swallowed here is the interesting one: a resource
        that raises for this node (core does for an index outside the tree) is a caller
        bug, and returning the identity painted the representation at the world origin,
        where it looks like a representation that belongs there.
        """
        shift = np.eye(4, dtype=np.float32)
        shift[0, 3] = 2.0
        stub = self._Stub(
            DRAW_SPACE_LOCAL, shift, transform_error="node index 999999 out of range")
        with self.assertRaises(GeometryUploadError) as caught:
            transform_for(stub, 999999, 3)
        text = str(caught.exception)
        self.assertIn("node 999999", text, text)
        self.assertIn("out of range", text, text)
        self.assertNotIn("\n", text)

    def test_the_documented_transform_shapes_still_place_a_local(self):
        """(4,4), (3,4) and ``None`` are the answers core is allowed to give."""
        full = np.eye(4, dtype=np.float32)
        full[1, 3] = 4.0
        np.testing.assert_array_equal(transform_for(self._Stub(DRAW_SPACE_LOCAL, full), 1, 3), full)
        affine = np.zeros((3, 4), np.float32)
        affine[0, 0] = affine[1, 1] = affine[2, 2] = 1.0
        affine[2, 3] = -2.0
        out = transform_for(self._Stub(DRAW_SPACE_LOCAL, affine), 1, 3)
        np.testing.assert_array_equal(out[:3, :], affine)
        self.assertEqual(out[3].tolist(), [0.0, 0.0, 0.0, 1.0])
        # ``None`` is the documented "this node has no instance" answer: the origin.
        np.testing.assert_array_equal(
            transform_for(self._Stub(DRAW_SPACE_LOCAL, None), 1, 3), np.eye(4, dtype=np.float32))
        # A list of lists is the same matrix, and core hands over views, not arrays.
        nested = np.eye(4, dtype=np.float32)
        nested[0, 3] = 2.0
        np.testing.assert_array_equal(
            transform_for(self._Stub(DRAW_SPACE_LOCAL, nested.tolist()), 1, 3), nested)

    def test_an_unusable_transform_is_reported_with_the_node_that_caused_it(self):
        """A wrong shape or non numeric text cannot be mistaken for a placement."""
        shift = np.eye(4, dtype=np.float32)
        wrong_shape = np.arange(6, dtype=np.float32).reshape(2, 3)
        with self.assertRaises(GeometryUploadError) as caught:
            transform_for(self._Stub(DRAW_SPACE_LOCAL, wrong_shape), 42, 3)
        self.assertIn("node 42", str(caught.exception), str(caught.exception))
        self.assertIn("(4,4) or (3,4)", str(caught.exception))
        with self.assertRaises(GeometryUploadError) as caught:
            transform_for(self._Stub(DRAW_SPACE_LOCAL, "not a matrix"), 43, 3)
        self.assertIn("node 43", str(caught.exception), str(caught.exception))
        self.assertIn("not numeric", str(caught.exception))
        self.assertNotIn("\n", str(caught.exception))

    def test_real_asset_refuses_a_node_outside_the_tree(self):
        """The failure the old ``except Exception`` hid, measured on the shipped asset."""
        resource = _real_resource()
        count = int(resource.node_count())
        with self.assertRaises(GeometryUploadError) as caught:
            transform_for(resource, count + 1000, 0)
        self.assertIn("no readable transform", str(caught.exception),
                      str(caught.exception))
        self.assertIn("node %d" % (count + 1000), str(caught.exception))
        # The second half of this case used to walk asset D for a representation whose
        # space token fell outside ``DRAW_SPACE_LANES`` and pinned the refusal on it. That
        # premise did not go stale with the re-bake, it went impossible with the format:
        # format 5 stores no space column at all -- ``REPRESENTATION_DTYPE`` has fourteen
        # lanes and none of them is a space -- so the answer is derived from who references
        # the row (``core/model.py`` ``space_name`` -> local for a leaf owner, assembly for
        # an interior owner, and it refuses a row no node reaches). So no format 5 container
        # can answer a third token, and a shipped bake holds no unreferenced row either: the
        # counter-example reviewer2 opened loads and answers, because the refusal is asked
        # for and not read at ``core/resource.py`` ``summary`` time. Two things are pinned
        # instead of a number -- the rows this asset does hold are checked against the rule
        # that produces them, read out of the node table, and the refusal itself is
        # reproduced on a file that can still produce it, in
        # ``test_a_row_no_node_reaches_is_loaded_and_refused_on_request``.
        rows = int(resource.representation_count())
        spread = {}
        unreached = []
        for row in range(rows):
            users = resource.representation_nodes(row)
            if not users:
                unreached.append(row)
                continue
            owner = int(resource.representation_owner_node(row))
            token = str(resource.representation_space(row))
            self.assertIn(token, DRAW_SPACE_LANES, "row %d answers %r" % (row, token))
            spread[token] = spread.get(token, 0) + 1
            # Ownership is the whole of the space answer: a leaf places its row with its
            # instance transform, an internal node's proxy is already in assembly space, a
            # row claimed by both is refused on load (contract 10.86), and the table is
            # filled from the node records by ``core/model.py`` ``_fill_voxel_space``.
            want = DRAW_SPACE_LOCAL if resource.is_leaf(owner) else DRAW_SPACE_ASSEMBLY
            self.assertEqual(
                token, want,
                "row %d is reached from node %d (leaf=%s), which wants %s, and it answers %s"
                % (row, owner, resource.is_leaf(owner), want, token))
        self.assertEqual(unreached, [],
                         "asset %s carries rows no node reaches: %s" % (REAL_ASSET, unreached))
        print("  real %s rows by space: %s" % (REAL_ASSET, spread))
        picks = {}
        for node in range(count):
            rep = resource.default_representation(node)
            self.assertIsNotNone(
                rep, "node %d of %s has no default representation, so the scan below does not "
                     "cover the whole tree" % (node, REAL_ASSET))
            row = int(rep.representation_index)
            token = str(resource.representation_space(row))
            self.assertIn(token, DRAW_SPACE_LANES,
                          "node %d representation %d answers %r" % (node, row, token))
            picks[token] = picks.get(token, 0) + 1
        self.assertEqual(sum(picks.values()), count,
                         "asset %s asked %d nodes and got %d picks"
                         % (REAL_ASSET, count, sum(picks.values())))
        print("  real %s default picks by space: %s" % (REAL_ASSET, picks))

    @NeedsSynth
    def test_a_row_no_node_reaches_is_loaded_and_refused_on_request(self):
        """The refusal the stale premise above used to borrow from the shipped bake.

        A representation no node reaches has no transform rule, so the reader must refuse it
        when something asks, and must not guess ``local``: the guess draws the geometry under
        an instance matrix it was never meant to inherit. What the reader must not do is
        refuse the file. The format allows the row, the container loads it, and every other
        row of the same file keeps working -- which is what the old version of this half got
        backwards when it waited for a load-time error and never got one.

        The file is the fixture writer's published ``unreferenced_representation`` fault and
        its published verdict, so the shape is not invented here:
        ``SHAPE_VERDICTS["bake_orphans"]`` and
        ``FAULT_READER_VERDICTS["unreferenced_representation_raw"]`` both put the answer in
        the model layer, lazily, and the fragment asserted below is their string rather than
        a copy of it. The honest sibling written into the same directory is the control:
        without it, a refusal that came from an unreadable file would look like the rule.
        """
        from atreeviewer.core import container as core_container
        from atreeviewer.core.errors import AtreeFormatError
        from atreeviewer.core.resource import AtreeResource

        require_supported_writer()
        tmp = tempfile.TemporaryDirectory(prefix="atree_orphan_")
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "orphan_raw.atree")
        manifest = SYNTH.write_fault_asset(path, "unreferenced_representation")
        self.assertEqual(manifest["fault_expectation"], "refuse",
                         "the fault table no longer calls an unreferenced row a refusal")
        # The writer and the reader have to agree on the row they are arguing about, and the
        # row is a format 5 fact: it lives in the array the container publishes under
        # ``REPRESENTATION_ARRAY``, at the element width the container's own dtype states, and
        # every one of its rows carries the file's single attribute stride. Nothing below
        # restates a byte count or an array name; each is read off the table the other side
        # parses with, so a rename or a widened row fails here instead of silently passing.
        representation_name = core_container.REPRESENTATION_ARRAY
        self.assertEqual(
            int(core_container.ARRAY_ELEMENT_SIZES[
                list(core_container.ARRAY_NAMES).index(representation_name)]),
            int(core_container.REPRESENTATION_DTYPE.itemsize),
            "the array table says a representation row is %d bytes, the dtype the reader "
            "parses with says %d"
            % (core_container.ARRAY_ELEMENT_SIZES[
                list(core_container.ARRAY_NAMES).index(representation_name)],
               core_container.REPRESENTATION_DTYPE.itemsize),
        )
        rows_written = manifest["arrays"][representation_name]
        self.assertEqual(len(rows_written), int(manifest["counts"][representation_name]),
                         "the manifest names %d representations and laid out %d"
                         % (manifest["counts"][representation_name], len(rows_written)))
        strides = {int(row["attribute_stride"]) for row in rows_written}
        self.assertEqual(
            strides, {int(manifest["attribute_stride"])},
            "the file states one attribute stride (%s) but its rows carry %s -- a second "
            "stream is back" % (manifest["attribute_stride"], sorted(strides)),
        )
        layer, detail = SYNTH.FAULT_READER_VERDICTS["unreferenced_representation_raw"]
        self.assertEqual(layer, "lazy", "the published verdict moved off the lazy answer")
        self.assertTrue(detail.startswith("model:"), detail)
        fragment = detail.split("model:", 1)[1]
        asked = [int(row) for row in manifest["orphan_case"]["orphan_rows"]]
        self.assertTrue(manifest["orphan_case"]["loadable"],
                        "the fixture no longer claims the file is loadable")

        resource = AtreeResource.load(path)
        self.assertTrue(asked, "the writer produced no orphan row to ask about")
        rows = int(resource.representation_count())
        unreached = [row for row in range(rows) if not resource.representation_nodes(row)]
        self.assertEqual(unreached, asked,
                         "the node table reaches nothing at %s, the file was written with "
                         "%s unreferenced" % (unreached, asked))
        for row in unreached:
            self.assertIsNone(resource.representation_owner_node(row),
                              "row %d has no user and an owner at the same time" % row)
            with self.assertRaises(AtreeFormatError) as caught:
                resource.representation_space(row)
            self.assertIn(fragment, str(caught.exception), str(caught.exception))

        # A node the tree really has, so the refusal below is about the row and not about a
        # caller that asked for the transform of nothing.
        reached = [row for row in range(rows) if row not in unreached]
        self.assertTrue(reached, "the fault file lost its referenced rows as well")
        node = int(resource.representation_owner_node(reached[0]))
        for row in unreached:
            with self.assertRaises(GeometryUploadError) as caught:
                transform_for(resource, node, row)
            text = str(caught.exception)
            self.assertIn("no readable space", text, text)
            self.assertIn("no transform rule applies", text, text)
            self.assertIn(str(row), text, text)
            self.assertNotIn("\n", text, text)
        for row in reached:
            token = str(resource.representation_space(row))
            self.assertIn(token, DRAW_SPACE_LANES, "row %d answers %r" % (row, token))
            owner = int(resource.representation_owner_node(row))
            matrix = transform_for(resource, owner, row)
            self.assertEqual(matrix.shape, (4, 4), "row %d placed with %s" % (row, matrix.shape))
        print("  orphan asset: %d rows, %d unreferenced %s, asked from node %d"
              % (rows, len(unreached), unreached, node))

        honest = os.path.join(tmp.name, "honest_raw.atree")
        SYNTH.write_default_asset(honest)
        sibling = AtreeResource.load(honest)
        self.assertEqual(
            [row for row in range(int(sibling.representation_count()))
             if not sibling.representation_nodes(row)], [],
            "the control file carries an unreferenced row too, so nothing above is evidence "
            "about the fault")

    def test_a_space_outside_the_lane_table_has_no_transform_rule(self):
        """The loud branch of the case above, on the only resource that can reach it.

        ``transform_for`` consults the same table ``pack_draw_params`` writes into lane
        21, so a token outside it -- a retired spelling, a truncated reply, a renamed
        constant that missed one call site -- must raise rather than fall through to the
        local branch, which is the fail-open half the docstring at
        ``render/geometry.py:1452`` names. A shipped asset cannot hand one over (see the
        case above), so the producer of the bad token is a stub.
        """
        shift = np.eye(4, dtype=np.float32)
        shift[0, 3] = 4.0
        for bad in ("part", "world", "assembl", "", None):
            with self.assertRaises(GeometryUploadError) as caught:
                transform_for(self._Stub(bad, shift), 7, 3)
            text = str(caught.exception)
            self.assertIn(repr(str(bad)), text, "space %r refused with %s" % (bad, text))
            self.assertIn("is not one of", text, text)
            self.assertIn(DRAW_SPACE_LOCAL, text, text)
            self.assertIn(DRAW_SPACE_ASSEMBLY, text, text)
            self.assertNotIn("\n", text)

    def test_real_asset_spaces_follow_the_same_rule(self):
        """Measured on asset D: assembly proxies get identity, local meshes do not.

        The stub above proves the branch; this one proves it against the tree the renderer
        actually sees, because that is where a wrong answer puts geometry in the wrong space.
        Every row and every default pick of this bake sits inside
        ``geometry.DRAW_SPACE_LANES`` and is reached from the node table -- the two cases
        before it hold the refusal for a token outside the table and for a row nothing
        reaches -- so nothing here can be walked past on the way to an exception the asset
        does not produce. Every node is placed, not one representative per space.
        """
        resource = _real_resource()
        spread = {}
        for representation in range(resource.representation_count()):
            try:
                space = str(resource.representation_space(representation))
            except Exception as exc:
                spread["unreferenced"] = spread.get("unreferenced", 0) + 1
                print("  real %s representation %d refused: %s"
                      % (REAL_ASSET, representation, exc))
                continue
            self.assertIn(space, DRAW_SPACE_LANES,
                          "row %d answers %r, outside the lane table" % (representation, space))
            spread[space] = spread.get(space, 0) + 1
        print("  real %s representations by space: %s" % (REAL_ASSET, spread))
        self.assertGreater(spread.get(DRAW_SPACE_ASSEMBLY, 0),
                           sum(v for k, v in spread.items()
                               if k != DRAW_SPACE_ASSEMBLY),
                           "the asset has no assembly majority to test: %s" % spread)
        self.assertEqual(spread.get("unreferenced", 0), 0,
                         "a representation answered no space: %s" % spread)
        counts = {}
        placed = 0
        for node in range(resource.node_count()):
            rep = resource.default_representation(node)
            self.assertIsNotNone(rep, "node %d has no default representation to place" % node)
            representation_index = int(rep.representation_index)
            space = str(resource.representation_space(representation_index))
            self.assertIn(space, DRAW_SPACE_LANES,
                          "node %d representation %d answers %r"
                          % (node, representation_index, space))
            counts[space] = counts.get(space, 0) + 1
            matrix = transform_for(resource, node, representation_index)
            want = resource.node_transform(node)
            placed += 1
            if space == DRAW_SPACE_ASSEMBLY:
                np.testing.assert_allclose(
                    matrix, np.eye(4, dtype=np.float32), atol=1.0e-6,
                    err_msg="assembly representation %d of node %d got the node transform"
                            % (representation_index, node),
                )
            else:
                np.testing.assert_allclose(
                    matrix, np.asarray(want, np.float32), atol=1.0e-6,
                    err_msg="%s representation %d of node %d ignored the node transform"
                            % (space, representation_index, node),
                )
        print("  real %s default picks placed by space: %s" % (REAL_ASSET, counts))
        self.assertEqual(placed, int(resource.node_count()),
                         "the loop placed %d nodes of %d" % (placed, resource.node_count()))

    def test_indices_per_voxel_is_defined_once(self):
        """One constant, so the hardware and compute paths cannot drift apart."""
        self.assertEqual(INDICES_PER_VOXEL, TRIS_PER_VOXEL * 3)
        self.assertIs(voxel_compute_module.INDICES_PER_VOXEL,
                      voxel_module.INDICES_PER_VOXEL)
        path = os.path.join(
            os.path.dirname(os.path.abspath(voxel_module.__file__)),
            "voxel_compute.py",
        )
        with open(path, "r") as handle:
            source = handle.read()
        self.assertNotIn("INDICES_PER_VOXEL = ", source,
                         "voxel_compute restates the constant instead of importing it")
        self.assertIn("from .voxel import INDICES_PER_VOXEL", source)


class EmptyProxyRepresentationTest(unittest.TestCase):
    """A representation row that stores nothing decodes to an empty geometry, not an error.

    Format 5 stores one representation row per level, holding the mesh, voxel and attribute
    lanes side by side (``core.container.REPRESENTATION_DTYPE``, whose itemsize this class
    reads rather than restates), so a row is genuinely allowed to carry
    ``num_verts = num_tris = num_voxels = num_bricks = 0``: the coarse BVH proxies at the top of
    an assembly tree bound their children and draw nothing of their own. Every shipped bake
    has such rows, and they are the rows the render loop reaches most often, because a node's
    default pick is the coarsest level the error budget allows.

    Refusing them -- or uploading them as a half-initialised buffer -- is the difference between
    a tree that renders and an asset that will not open, so this walks every row of the shipped
    asset, derives the empty set from the table rather than naming an index, and pins three
    separate things: the decode, the upload, and the element ranges the material split reads.
    Nothing here asserts how many proxy rows a bake carries, because that count is a property of
    the bake and not of the format; the walk is what has to hold for whatever rows it finds.
    """

    def empty_rows(self, resource):
        # type: (object) -> list
        """Row indices whose representation stores no vertices, no triangles and no voxels."""
        from atreeviewer.core import container as core_container

        rows = resource.representation_rows
        lanes = ("num_verts", "num_tris", "num_voxels", "num_bricks")
        for lane in lanes:
            self.assertIn(lane, rows.dtype.names,
                          "the representation table lost lane %r: %s" % (lane, rows.dtype.names))
        # The table the product reader hands over and the table the container parses have to be
        # the same row, lane for lane and byte for byte, or "stores nothing" means two things.
        self.assertEqual(
            tuple(rows.dtype.names), tuple(core_container.REPRESENTATION_DTYPE.names),
            "the reader's representation row is %s, the container parses %s"
            % (rows.dtype.names, core_container.REPRESENTATION_DTYPE.names),
        )
        self.assertEqual(
            int(rows.dtype.itemsize), int(core_container.REPRESENTATION_DTYPE.itemsize),
            "the reader's representation row is %d bytes, the container's is %d"
            % (rows.dtype.itemsize, core_container.REPRESENTATION_DTYPE.itemsize),
        )
        mask = np.ones(int(rows.shape[0]), dtype=bool)
        for lane in lanes:
            mask &= np.asarray(rows[lane], dtype=np.int64) == 0
        return [int(i) for i in np.flatnonzero(mask)]


    def test_an_empty_proxy_uploads_as_an_empty_geometry(self):
        # type: () -> None
        """Decode, upload and element ranges all answer "nothing", and none of them raises."""
        resource = _real_resource()
        for row in self.empty_rows(resource):
            geo = resource.geometry(row)
            self.assertEqual(int(geo.vertex_count), 0, "empty proxy %d has vertices" % row)
            self.assertEqual(int(geo.brick_count), 0, "empty proxy %d has bricks" % row)
            self.assertEqual(int(np.asarray(geo.positions).size), 0,
                             "empty proxy %d has position bytes" % row)
            self.assertEqual(int(np.asarray(geo.indices).size), 0,
                             "empty proxy %d has an index stream" % row)
            block, indices, _meta = build_vertex_block(geo)
            self.assertEqual(int(np.asarray(block).nbytes), 0,
                             "empty proxy %d uploaded %d bytes of vertex block"
                             % (row, int(np.asarray(block).nbytes)))
            self.assertEqual(int(np.asarray(indices).size), 0,
                             "empty proxy %d uploaded %d indices" % (row, int(np.asarray(indices).size)))
            ranges = element_ranges(geo, int(np.asarray(indices).size))
            self.assertEqual(
                len(ranges), 1,
                "empty proxy %d answered %d element ranges; the honest answer for a stream of "
                "nothing is one empty run" % (row, len(ranges)),
            )
            self.assertEqual(int(ranges[0].first_element), 0, "empty proxy %d starts elsewhere" % row)
            self.assertEqual(int(ranges[0].count), 0, "empty proxy %d claims elements" % row)
            summary = resource.representation_summary(row)
            for field in ("vertices", "triangles", "indices", "voxels", "bricks", "elements"):
                self.assertEqual(
                    int(summary[field]), 0,
                    "empty proxy %d reports %d in summary field %r" % (row, summary[field], field),
                )

    def test_an_empty_proxy_still_has_a_space_answer(self):
        # type: () -> None
        """An empty row is still a row: the transform rule applies to it like any other.

        Drawing nothing does not exempt a representation from the space law, because the pick
        that reaches it came from a real node, and a proxy that answered with a third token
        would take the ``transform_for`` branch that raises rather than contributing no pixels.
        """
        resource = _real_resource()
        rows = int(resource.representation_count())
        empties = set(self.empty_rows(resource))
        seen = 0
        for row in sorted(empties):
            token = str(resource.representation_space(row))
            self.assertIn(token, DRAW_SPACE_LANES, "empty proxy %d answers %r" % (row, token))
            owner = resource.representation_owner_node(row)
            self.assertIsNotNone(owner, "empty proxy %d is reached by no node" % row)
            matrix = transform_for(resource, int(owner), row)
            self.assertEqual(matrix.shape, (4, 4), "empty proxy %d placed with %s" % (row, matrix.shape))
            if token == DRAW_SPACE_ASSEMBLY:
                np.testing.assert_array_equal(
                    matrix, np.eye(4, dtype=np.float32),
                    "assembly proxy %d got a non identity placement" % row,
                )
            seen += 1
        self.assertEqual(seen, len(empties), "the loop skipped empty proxies")


class DrawSpaceAbiTest(unittest.TestCase):
    """Lane 21 is the space lane, and the field order of ``DrawParams`` is the binding.

    wgpu binds a storage struct by byte offset, not by name: ``shaders/common.wgsl`` reads
    the twenty-second float of the record and calls it ``space``, and
    ``geometry.pack_draw_params`` writes the twenty-second lane from the same table.  So a
    field may be renamed freely and two fields may never be swapped -- the second is a pixel
    diff no CPU test can predict, and the first is how this wave's rename stayed a comment
    change: lane 21 is a token table and the boundary rejects a row that says ``part``, so no
    shader constant moved.  These tests read the shader source and pin the derived lane index
    of every field, which turns "do not reorder" from a comment into a failure.
    """

    #: ``struct DrawParams`` field order and each field's first lane, exactly as the WGSL
    #: declares it.  ``transform`` is a mat4x4 (16 lanes) and ``color`` a vec4 (4), which is
    #: why the scalars start at 20 and not at 18.  This tuple is the frozen ABI; the test
    #: below compares it against the shader, so a reorder has to be written down twice.
    EXPECTED_FIELDS = (
        ("transform", 0, "mat4x4<f32>", 16),
        ("color", 16, "vec4<f32>", 4),
        ("lod_error", 20, "f32", 1),
        ("space", 21, "u32", 1),
        ("two_sided", 22, "u32", 1),
        ("material_index", 23, "i32", 1),
        ("has_tangent", 24, "u32", 1),
        ("has_color", 25, "u32", 1),
        ("vertex_count", 26, "u32", 1),
        ("index_count", 27, "u32", 1),
        ("node", 28, "i32", 1),
        ("representation_index", 29, "i32", 1),
        ("axis_normal", 30, "u32", 1),
        ("color_a_data", 31, "u32", 1),
    )

    @staticmethod
    def _shader_fields():
        """``[(name, first_lane, type, lanes)]`` for ``struct DrawParams`` in the shader."""
        path = os.path.join(
            os.path.dirname(os.path.abspath(geometry_module.__file__)),
            "shaders", "common.wgsl",
        )
        with open(path, "r") as handle:
            text = handle.read()
        found = re.search(r"struct DrawParams \{(.*?)\n\};", text, re.S)
        if found is None:
            raise AssertionError("common.wgsl declares no struct DrawParams")
        widths = {"f32": 1, "u32": 1, "i32": 1, "vec4<f32>": 4, "vec3<f32>": 3,
                  "mat4x4<f32>": 16}
        fields = []
        for line in found.group(1).splitlines():
            line = line.split("//", 1)[0].strip().rstrip(",")
            parts = line.split(":")
            if len(parts) != 2:
                continue
            name = parts[0].strip()
            type_name = parts[1].strip()
            lanes = widths.get(type_name)
            if lanes is None:
                raise AssertionError(
                    "DrawParams field %r has an unaccounted type %r" % (name, type_name))
            first = (fields[-1][1] + fields[-1][3]) if fields else 0
            fields.append((name, first, type_name, lanes))
        return fields

    def test_shader_field_order_is_the_lane_table(self):
        """No field moved: the struct's declaration order is this test's tuple."""
        fields = self._shader_fields()
        self.assertEqual(tuple(fields), tuple(self.EXPECTED_FIELDS),
                         "struct DrawParams reordered or resized: %s" % (fields,))
        total = sum(lanes for _n, _f, _t, lanes in fields)
        self.assertEqual(total, DRAW_PARAMS_LANES,
                         "DrawParams is %d lanes, the packer writes %d" % (total, DRAW_PARAMS_LANES))
        self.assertEqual(DRAW_PARAMS_SIZE, total * 4)
        by_name = dict((name, first) for name, first, _t, _l in fields)
        self.assertEqual(by_name["space"], 21)
        self.assertEqual(by_name["lod_error"], 20)
        self.assertEqual(by_name["representation_index"], 29)
        self.assertEqual(by_name["color_a_data"], 31)

    def test_pack_matches_the_shader_lane_of_each_named_field(self):
        """Every scalar the packer names lands on the lane the struct declares."""
        shift = np.eye(4, dtype=np.float32)
        shift[0, 3] = 1.25
        record = pack_draw_params(
            shift, color=(0.5, 0.25, 0.125, 1.0), lod_error=0.0625,
            space=DRAW_SPACE_ASSEMBLY, two_sided=1, material_index=3,
            has_tangent=1, has_color=0, vertex_count=11, index_count=12,
            node=13, representation_index=14, axis_normal=1, color_a_data=2,
        )
        floats = record.view(np.float32)
        words = record.view(np.uint32)
        np.testing.assert_allclose(floats[0:16], shift.T.reshape(-1), atol=0.0,
                                   err_msg="lane 0..15 is the transform, column major")
        np.testing.assert_allclose(floats[16:20], [0.5, 0.25, 0.125, 1.0],
                                   err_msg="lanes 16..19 are the colour")
        self.assertAlmostEqual(float(floats[20]), 0.0625, places=6)
        self.assertEqual(int(words[20]), np.float32(0.0625).view(np.uint32))
        self.assertEqual(int(words[21]), DRAW_SPACE_LANES[DRAW_SPACE_ASSEMBLY])
        for lane, want in ((22, 1), (23, 3), (24, 1), (25, 0), (26, 11), (27, 12),
                           (30, 1), (31, 2)):
            self.assertEqual(int(words[lane]), want, "lane %d moved" % lane)
        # ``node`` and ``representation`` are signed in the struct, so they are pinned as int32.
        self.assertEqual(int(np.uint32(words[28]).astype(np.int32)), 13)
        self.assertEqual(int(np.uint32(words[29]).astype(np.int32)), 14)

    def test_local_direction_writes_lane_zero_and_assembly_lane_one(self):
        """The pin the order change asked for: lane 21's local value, spelled ``local`` where the
        boundary rejects ``part``.

        The rule and the lane come from one table, so this is also the test that fails if
        someone re-splits them: an assembly proxy must get both the identity transform and
        lane 21 == 1, a local representation both the node transform and lane 21 == 0.
        """
        shift = np.eye(4, dtype=np.float32)
        shift[1, 3] = 2.5

        class _Stub(object):
            def __init__(self, space):
                self._space = space

            def representation_space(self, representation_index):
                return self._space

            def node_transform(self, node):
                return shift

        for space, want_lane in ((DRAW_SPACE_LOCAL, 0), (DRAW_SPACE_ASSEMBLY, 1)):
            matrix = transform_for(_Stub(space), 4, 9)
            record = pack_draw_params(matrix, space=space).view(np.uint32)
            self.assertEqual(int(record[21]), want_lane,
                             "%s is not the lane 21 value the table says" % space)
            want = np.eye(4, dtype=np.float32) if space == DRAW_SPACE_ASSEMBLY else shift
            np.testing.assert_allclose(
                np.asarray(matrix, np.float32), want, atol=1.0e-6,
                err_msg="%s took the wrong transform rule" % space)
        self.assertEqual(
            sorted(DRAW_SPACE_LANES), sorted([DRAW_SPACE_ASSEMBLY, DRAW_SPACE_LOCAL]),
            "the accepted space vocabulary grew without this test being told")

    def test_the_retired_part_token_is_refused(self):  # naming:keep
        """``local`` is not a space this layer knows, so it cannot buy a transform rule.

        The failure is the point: before this change any token at all fell through to the
        local branch, so a renamed constant or a truncated reply drew geometry under a
        transform it was never meant to inherit and nothing said so.
        """
        for bad in ("part", "Part", "PART", "world", "assembl", "part ", "", None, 0):
            with self.assertRaises(GeometryUploadError) as caught:
                pack_draw_params(np.eye(4, dtype=np.float32), space=bad)
            text = str(caught.exception)
            self.assertIn("is not one of assembly, local", text,
                          "space %r refused with the wrong text: %s" % (bad, text))
            self.assertNotIn("\n", text)
        # Surrounding space and letter case are spelling, not vocabulary, so they are
        # folded; a word that is not in the table is refused even when it is close.
        self.assertEqual(normalize_draw_space(" LOCAL "), DRAW_SPACE_LOCAL,
                         "the token is trimmed and case folded, its spelling is not invented")
        self.assertEqual(normalize_draw_space(" Assembly "), DRAW_SPACE_ASSEMBLY)
        self.assertEqual(draw_space_lane(DRAW_SPACE_ASSEMBLY),
                         DRAW_SPACE_LANES[DRAW_SPACE_ASSEMBLY])


class VoxelAxisNormalTest(unittest.TestCase):
    """A voxel's stored normal is an NDF principal axis, so its sign is not orientation.

    ``docs/CONTRACT.md`` 10.54 and ``docs/FORMAT.md`` section 5.1: with the builder's
    ``voxel_ndf`` setting the interpolated mesh normal is overwritten by the axis
    ``SGGX::fitIsotropic`` hands back, and an eigenvector is defined only up to sign.
    Measured on asset A, 0.58 of the trustworthy voxels point along the surface normal
    and 0.36 against it, while neighbours agree with each other 0.86 of the time -- a
    smooth field with no orientation. So the viewer turns a voxel normal toward the eye
    whatever the material's double sided flag says, and one ``DrawParams`` word carries
    that decision from ``pack_draw_params`` to ``shade_fragment``. This case pins the
    word; ``test_render_channels.MaterialReadingTest`` pins the pixels.
    """

    def test_axis_normal_lands_in_the_slot_the_shader_reads(self):
        eye = np.eye(4, dtype=np.float32)
        for value, want in ((0, 0), (1, 1)):
            view = pack_draw_params(eye, axis_normal=value).view(np.uint32)
            self.assertEqual(int(view[30]), want, str(view[28:32]))
        # The default is the mesh answer, so a caller that forgets the argument cannot
        # turn a row's own normals around.
        self.assertEqual(int(pack_draw_params(eye).view(np.uint32)[30]), 0)
        # Still 32 slots: the record is the shader's struct, and a 33rd lane would
        # outgrow the storage binding's min_binding_size and fail every pipeline.
        block = pack_draw_params(eye, axis_normal=1)
        self.assertEqual(block.shape, (32,))
        # The axis bit alone must not describe the colour lane. Both are set from
        # ``geo.is_voxel`` at the pack site but say different things, so a caller
        # that sets one has to get exactly one.
        self.assertEqual(int(block.view(np.uint32)[31]), 0)

    def test_color_a_data_lands_in_the_slot_the_shader_reads(self):
        """``docs/FORMAT.md`` section 5: a voxel reuses ``color.a`` for attribute data.

        ``shade_fragment`` multiplies the vertex colour into the fragment alpha only
        when that lane means opacity. With the real material clip of 0.333 in the way,
        reading the anisotropy byte as alpha discarded 0.30 of every voxel leaf from
        the material channels while the attribute channels kept it, so the same representation
        looked denser on vertex_normal than on world_normal. The two payload codes say
        which of the two a draw carries, and only the anisotropy one lets the normal
        decode read the byte at all.
        """
        eye = np.eye(4, dtype=np.float32)
        for value, want in ((0, 0), (1, 1), (2, 2)):
            view = pack_draw_params(eye, color_a_data=value).view(np.uint32)
            self.assertEqual(int(view[31]), want, str(view[28:32]))
        # The default is the mesh answer again, so a row's own vertex alpha still clips.
        self.assertEqual(int(pack_draw_params(eye).view(np.uint32)[31]), 0)
        # The two voxel words are separate: one is about the normal's sign, the other
        # about what the colour lane holds, and an asset could carry one without the
        # other.
        both = pack_draw_params(eye, axis_normal=1, color_a_data=2).view(np.uint32)
        self.assertEqual((int(both[30]), int(both[31])), (1, 2), str(both[28:32]))
        one = pack_draw_params(eye, color_a_data=2).view(np.uint32)
        self.assertEqual((int(one[30]), int(one[31])), (0, 2), str(one[28:32]))
        # Still 32 slots: the record is the shader's struct, and an extra word
        # would be read as the next draw's transform.
        self.assertEqual(pack_draw_params(eye, color_a_data=2).shape, (32,))

    def test_the_a_lane_codes_are_the_same_numbers_in_both_languages(self):
        """``COLOR_A_*`` decides what Python packs and ``A_DATA_*`` what WGSL reads.

        The two are one vocabulary written twice, and the anisotropy reading only
        reaches the shader where they agree: ``ndf_visible_normal()`` is applied to the
        lanes this draw says carry the byte, so a drift between the pair makes the
        normal rule read a coverage count as a statement about an axis.
        """
        from atreeviewer.render.geometry import (
            COLOR_A_ANISOTROPY,
            COLOR_A_COVERAGE,
            COLOR_A_OPACITY,
        )

        path = os.path.join(
            os.path.dirname(os.path.abspath(voxel_module.__file__)),
            "shaders", "common.wgsl",
        )
        with open(path, "r") as handle:
            source = handle.read()
        found = dict(
            (name, int(value))
            for name, value in re.findall(r"const (A_DATA_\w+): u32 = (\d+)u;", source)
        )
        self.assertEqual(
            found,
            {
                "A_DATA_OPACITY": COLOR_A_OPACITY,
                "A_DATA_COVERAGE": COLOR_A_COVERAGE,
                "A_DATA_ANISOTROPY": COLOR_A_ANISOTROPY,
            },
            "a code means a different number to the shader than to Python",
        )
        # The byte decode is the other half of the handshake. The builder writes
        # ``0.5 * X / Y`` on one side of its branch and ``1 - 0.5 * Y / X`` on the other
        # (docs/FORMAT.md 5.1), and ``ndf_visible_normal`` inverts both to one ratio at
        # the same switch, so a drift here reads a lobe the asset never stored.
        decode = re.search(r"aniso > ([\d.]+)", source)
        self.assertIsNotNone(decode, "the shader lost the anisotropy branch")
        self.assertEqual(float(decode.group(1)), 0.5,
                         "the decode switches the byte where the builder does not")
        self.assertIn("0.5 / max(aniso", source,
                      "the low branch no longer inverts 0.5 * X / Y")
        self.assertIn("2.0 * (1.0 - aniso)", source,
                      "the high branch no longer inverts 1 - 0.5 * Y / X")

    @gpu
    def test_a_voxel_ndf_reaches_the_record_that_shapes_its_normal(self):
        """Only a builder that wrote a distribution may have an anisotropy byte.

        An asset whose voxel colour lane carries coverage holds the same numbers for a
        different reason, and reading them as anisotropy would spread a normal the
        geometry never claimed. The header bit separates them, so it has to survive the
        upload and sit on the record the pack reads. The pixels are gated by
        ``test_render_channels.MaterialReadingTest``.
        """
        renderer = _STATE["renderer"]
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        ndf = _fake.brick_voxel_geometry(representation_index=12, lod_error=0.12)
        plain = _fake.brick_voxel_geometry(representation_index=13, lod_error=0.12, voxel_ndf=0)
        # Both stay referenced: an entry only counts as its geometry while the object
        # behind ``id(geo)`` is still alive.
        keep = [ndf, plain]
        self.assertEqual(int(renderer.geometry_cache.upload(ndf, ident).voxel_ndf), 1,
                         "the distribution bit was dropped on the way to the GPU")
        self.assertEqual(int(renderer.geometry_cache.upload(plain, ident).voxel_ndf), 0,
                         "a coverage asset arrived as if it stored a distribution")
        del keep


class VoxelGranularityTest(unittest.TestCase):
    """Contract 10.67: what one drawn box of a voxel representation stands for.

    ``voxel`` is an occupied cell, ``voxel_brick`` is one stored ``PackedBrick`` at its
    own ``origin .. origin + block_max`` range. The class is the CPU half of that claim
    -- the stored range, the aggregation of the cells inside it, and the record the
    compute backend reads -- and the pixel half sits in
    ``test_the_brick_picture_paints_on_both_backends``.
    """

    def setUp(self):
        self.geo = _fake.brick_voxel_geometry(representation_index=2, lod_error=0.12)
        self.pitch = np.float32(self.geo.voxel_size)
        self.origin = np.asarray(self.geo.brick_origin, np.float32).reshape(-1, 3)
        self.extent = np.asarray(self.geo.brick_extent, np.float32).reshape(-1, 3)

    def test_the_cell_picture_is_untouched_by_the_switch(self):
        """Asking for cells, explicitly or by default, is the expansion that already drew."""
        base_positions, base_indices = voxel_boxes(self.geo)
        for alias in (voxel_module.UNIT_VOXEL, "voxel", "VOXEL", " voxel ", None, ""):
            positions, indices = voxel_boxes(self.geo, alias)
            np.testing.assert_array_equal(
                positions, base_positions, "%s moved a cell corner" % alias)
            np.testing.assert_array_equal(
                indices, base_indices, "%s reordered the cell index run" % alias)
        centers, halves = voxel_module.voxel_units(self.geo, "voxel")
        np.testing.assert_array_equal(
            halves, np.full_like(centers, float(self.pitch) * 0.5),
            "a cell's half extent is no longer half the pitch",
        )
        self.assertEqual(
            int(np.unique(halves).size), 1, "a cell box is cubic at cell granularity")

    def test_an_unknown_unit_is_refused_by_name(self):
        for bad in ("voxel_representation", "brick", "cells", 4, "mesh"):
            with self.assertRaises(ValueError):
                voxel_module.normalize_unit(bad)
        self.assertEqual(
            sorted(voxel_module.VOXEL_UNITS), ["voxel", "voxel_brick"],
            "the unit universe grew without a ruling",
        )

    def test_brick_boxes_are_the_range_the_file_stored(self):
        """The box is the brick's own ``origin .. origin + block_max``, not a tight fit."""
        centers, halves = voxel_module.voxel_units(self.geo, "voxel_brick")
        self.assertEqual(centers.shape, (self.geo.brick_count, 3))
        np.testing.assert_allclose(
            centers, (self.origin + 0.5 * self.extent) * self.pitch, atol=1e-6)
        np.testing.assert_allclose(
            halves, 0.5 * self.extent * self.pitch, atol=1e-6)
        positions, indices = voxel_boxes(self.geo, "voxel_brick")
        self.assertEqual(
            positions.shape[0], self.geo.brick_count * voxel_module.VERTS_PER_VOXEL)
        self.assertEqual(indices.size, self.geo.brick_count * INDICES_PER_VOXEL)
        corners = positions.reshape(-1, voxel_module.VERTS_PER_VOXEL, 3)
        np.testing.assert_allclose(
            corners.min(axis=1), self.origin * self.pitch, atol=1e-5,
            err_msg="a brick box does not start at the stored origin",
        )
        np.testing.assert_allclose(
            corners.max(axis=1), (self.origin + self.extent) * self.pitch, atol=1e-5,
            err_msg="a brick box does not end at the stored block_max",
        )
        # The ranges abut the cells they hold rather than shrinking around them.
        index = np.asarray(self.geo.voxel_brick_index, np.int64)
        positions_by_voxel = np.asarray(self.geo.positions, np.float32).reshape(-1, 3)
        low = self.origin[index] * self.pitch
        high = (self.origin[index] + self.extent[index]) * self.pitch
        self.assertTrue(bool(np.all(positions_by_voxel >= low - 1e-5)),
                        "a cell sits outside its own brick")
        self.assertTrue(bool(np.all(positions_by_voxel <= high + 1e-5)),
                        "a cell sits outside its own brick")

    def test_the_fixture_declares_the_range_the_offsets_imply(self):
        """``_fake`` derives both columns the way ``core.decode`` reads them."""
        counts = np.asarray(self.geo.brick_counts, np.int64)
        index = np.asarray(self.geo.voxel_brick_index, np.int64)
        self.assertEqual(self.origin.shape, self.extent.shape)
        self.assertEqual(int(counts.sum()), int(index.size))
        cells = np.asarray(self.geo.positions, np.float32).reshape(-1, 3) / self.pitch
        for brick in range(int(counts.size)):
            # ``rint`` restores the integer grid offsets the float centers were built
            # from, which is the only way to compare them with a stored origin without a
            # float tolerance argument.
            corners = np.rint(cells[index == brick] - 0.5) - self.origin[brick]
            self.assertTrue(bool(np.all(corners >= 0)),
                            "brick %d starts above one of its own cells" % brick)
            # ``block_max`` is the exclusive upper bound of the occupied cells per axis,
            # the one rule the builder's ``block_bounds`` and this fixture both follow.
            np.testing.assert_array_equal(
                self.extent[brick], corners.max(axis=0) + 1.0,
                err_msg="brick %d is not the tight range its own cells imply" % brick)
            self.assertTrue(bool(np.all(self.extent[brick] <= 4.0)),
                            "brick %d is wider than the grid a PackedBrick holds" % brick)

    def test_the_brick_picture_holds_fewer_boxes_than_the_cell_picture(self):
        cells = voxel_module.unit_count(self.geo, "voxel")
        bricks = voxel_module.unit_count(self.geo, "voxel_brick")
        self.assertEqual(cells, int(np.asarray(self.geo.positions).reshape(-1, 3).shape[0]))
        self.assertEqual(bricks, self.geo.brick_count)
        self.assertLess(bricks, cells, "the fixture no longer separates the two units")

    def test_a_representation_without_brick_rows_refuses_the_brick_unit(self):
        """No invented 4x4x4 and no silent fallback to cells: the shape is reported."""
        import copy

        blind = copy.deepcopy(self.geo)
        blind.brick_origin = np.zeros((0, 3), np.int32)
        blind.brick_extent = np.zeros((0, 3), np.int32)
        with self.assertRaises(ValueError) as caught:
            voxel_module.voxel_units(blind, "voxel_brick")
        message = str(caught.exception)
        self.assertIn("representation 2", message)
        self.assertIn("no brick rows", message)
        mismatched = copy.deepcopy(self.geo)
        mismatched.brick_extent = np.zeros((1, 3), np.int32)
        with self.assertRaises(ValueError):
            voxel_module.voxel_units(mismatched, "voxel_brick")
        zeroed = copy.deepcopy(self.geo)
        zeroed.brick_extent[0] = 0
        with self.assertRaises(ValueError):
            voxel_module.voxel_units(zeroed, "voxel_brick")

    def test_brick_attributes_are_the_mean_of_the_cells_inside(self):
        counts = np.asarray(self.geo.brick_counts, np.int64)
        colors = np.asarray(self.geo.colors, np.float32).reshape(int(counts.sum()), -1)
        got = voxel_module.reduce_to_bricks(self.geo, self.geo.colors)
        self.assertEqual(got.shape[0], int(counts.size))
        starts = np.concatenate(([0], np.cumsum(counts)[:-1])).astype(np.int64)
        for brick in range(int(counts.size)):
            rows = slice(int(starts[brick]), int(starts[brick] + counts[brick]))
            np.testing.assert_allclose(
                got[brick], colors[rows].mean(axis=0), atol=1e-6,
                err_msg="brick %d is not the mean of its cells" % brick,
            )

    def test_an_axis_mean_folds_onto_one_hemisphere(self):
        """10.54: a voxel normal is an axis, so +A and -A are the same direction.

        Averaged as vectors they cancel, and a cancelled normal would light the brick
        from a direction the asset never stored. The fold is what keeps the mean on the
        hemisphere of the brick's first cell, and a brick that still has no length keeps
        that first cell rather than a zero.
        """
        values = np.array(
            [[0.0, 1.0, 0.0], [0.0, -1.0, 0.0],
             [1.0, 0.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]], np.float32)
        got = voxel_module.reduce_to_bricks(self.geo, values, direction=True)
        np.testing.assert_allclose(got[0], [0.0, 1.0, 0.0], atol=1e-6)
        np.testing.assert_allclose(
            got[1], np.array([2.0, 0.0, 1.0]) / np.linalg.norm([2.0, 0.0, 1.0]),
            atol=1e-6)
        for row in got:
            self.assertAlmostEqual(float(np.linalg.norm(row)), 1.0, places=5,
                                   msg="a folded axis stopped being a direction")
        opposite = np.array([[1.0, 0.0, 0.0], [-1.0, 0.0, 0.0],
                             [0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]],
                            np.float32)
        folded = voxel_module.reduce_to_bricks(self.geo, opposite, direction=True)
        self.assertGreater(float(np.linalg.norm(folded[0])), 0.9,
                           "a +X/-X brick cancelled instead of folding")

    def test_a_brick_tangent_folds_the_axis_and_keeps_the_cells_handedness(self):
        """Lane 3 of a tangent is a frame flag, not a fourth direction component.

        ``core/decode.py`` fills it from one stored bit and ``common.wgsl`` reads only its
        sign, so averaging it with the axis is a mean of something the asset never expressed
        as a vector. The measured consequences of doing it anyway are all in the expectations
        below and none of them are derived from the implementation:

        * ``(+X, +1)`` and ``(-X, +1)`` folded in four dimensions agree on the w lane, so the
          hemisphere test sees dot products of 2 and 0, flips neither row and the axes cancel.
          The mean still has length 1 -- from ``w`` alone -- so even the "cancelled axis keeps
          its first row" guard never fires, and the record ships ``(0, 0, 0, 1)``: no axis.
        * a single cell ``(1, 0, 0, -1)`` normalises to ``(0.707, 0, 0, -0.707)``, because the
          length it was divided by counted the flag.
        * ``(+X, +1)`` and ``(+Y, -1)`` answer ``(0.408, -0.408, 0, 0.816)``: the second cell's
          axis was turned to ``-Y`` to match a sign that is not an axis, so the mean points
          between neither.
        """
        import copy

        from atreeviewer.render.geometry import _unit_attributes

        self.assertEqual(np.asarray(self.geo.brick_counts, np.int64).tolist(), [2, 3])
        geo = copy.deepcopy(self.geo)
        geo.tangents = np.array(
            [[1.0, 0.0, 0.0, 1.0],     # brick 0, and its opposite with the same frame
             [-1.0, 0.0, 0.0, 1.0],
             [1.0, 0.0, 0.0, 1.0],     # brick 1, three axes that all stay in the lead's sign
             [0.0, 1.0, 0.0, -1.0],
             [0.0, 0.0, 1.0, 1.0]],
            np.float32,
        )
        _normals, tangents, _colors, _uvs = _unit_attributes(geo, 5, 2, "voxel_brick")
        self.assertEqual(tangents.shape, (2, 4))
        np.testing.assert_allclose(
            np.abs(tangents[0, :3]), [1.0, 0.0, 0.0], atol=1e-6,
            err_msg="a +X/-X brick lost its axis: %s" % (tangents[0].tolist(),),
        )
        # The flag is the brick's own answer, read off the first cell it stores.
        self.assertAlmostEqual(float(tangents[0, 3]), 1.0, places=6)
        diagonal = np.array([1.0, 1.0, 1.0]) / np.sqrt(3.0)
        np.testing.assert_allclose(tangents[1, :3], diagonal, atol=1e-6,
                                   err_msg="brick 1 is not the mean of its three axes")
        self.assertAlmostEqual(float(tangents[1, 3]), 1.0, places=6)
        for row in tangents:
            self.assertAlmostEqual(float(np.linalg.norm(row[:3])), 1.0, places=5,
                                   msg="a brick tangent stopped being an axis: %s" % (row,))
            self.assertIn(float(row[3]), (-1.0, 1.0),
                          msg="the handedness lane is a flag, not a component to average")

        # A brick of one cell keeps its own tangent whole, flag and all, and a brick of
        # several answers with the flag of its first cell rather than its last.
        solo = copy.deepcopy(geo)
        solo.brick_counts = np.array([1, 4], np.int32)
        solo.tangents = np.array(
            [[1.0, 0.0, 0.0, -1.0],   # the whole of brick 0, handedness included
             [1.0, 0.0, 0.0, 1.0],    # brick 1 leads with +1 and ends with -1
             [-1.0, 0.0, 0.0, 1.0],
             [0.0, 1.0, 0.0, -1.0],
             [0.0, 0.0, 1.0, -1.0]],
            np.float32,
        )
        _normals, tangents, _colors, _uvs = _unit_attributes(solo, 5, 2, "voxel_brick")
        np.testing.assert_allclose(tangents[0], [1.0, 0.0, 0.0, -1.0], atol=1e-6,
                                   err_msg="a one cell brick was re-normalised over four lanes")
        self.assertAlmostEqual(float(tangents[1, 3]), 1.0, places=6,
                               msg="brick 1 took a handedness from somewhere but its first cell")

        # The same four columns through the plain mean, which is what the colour lane uses:
        # a tangent asked of the fold with ``direction=False`` still cancels, so the record
        # path has to be the one that separates axis from flag rather than the caller's choice.
        cancelled = voxel_module.reduce_to_bricks(geo, geo.tangents, direction=True)
        self.assertLess(float(np.linalg.norm(cancelled[0, :3])), 0.1,
                        "folding lane 3 as an axis no longer cancels, so the expectations "
                        "above no longer describe the bug")

    def test_an_empty_brick_is_reported_rather_than_averaged(self):
        """A zero count would divide by nothing and put a box on cells that do not exist."""
        import copy

        broken = copy.deepcopy(self.geo)
        broken.brick_counts = np.array([0, 5], np.int32)
        with self.assertRaises(ValueError):
            voxel_module.reduce_to_bricks(broken, self.geo.colors)
        short = copy.deepcopy(self.geo)
        short.brick_counts = np.array([2, 2], np.int32)
        with self.assertRaises(ValueError):
            voxel_module.reduce_to_bricks(short, self.geo.colors)

    def test_brick_tables_that_disagree_are_named_before_numpy_notices(self):
        """``brick_counts`` rows vs ``brick_origin`` rows used to fail as a broadcast error.

        ``voxel_units`` answers one box per row of the origin table while the attribute
        reduction groups by ``brick_counts``, so a ``Geometry`` whose two disagree in row count
        reached the record block and died inside numpy -- "could not broadcast input array from
        shape (3,3) into shape (2,3)". The upload layer owns the claim, so it owns the name.
        """
        import copy

        extra = copy.deepcopy(self.geo)
        extra.brick_counts = np.array([2, 2, 1], np.int32)
        with self.assertRaises(GeometryUploadError) as caught:
            pack_voxel_records(extra, "voxel_brick")
        self.assertIn("representation 2", str(caught.exception))
        self.assertIn("3 bricks", str(caught.exception))
        self.assertIn("2 boxes", str(caught.exception))

        short = copy.deepcopy(self.geo)
        short.brick_counts = np.array([2, 2], np.int32)
        with self.assertRaises(GeometryUploadError) as caught:
            pack_voxel_records(short, "voxel_brick")
        self.assertIn("sum to 4 for 5", str(caught.exception))

        empty = copy.deepcopy(self.geo)
        empty.brick_counts = np.array([0, 5], np.int32)
        with self.assertRaises(GeometryUploadError) as caught:
            pack_voxel_records(empty, "voxel_brick")
        self.assertIn("no occupied voxel", str(caught.exception))
        # The hardware path is the same claim through the other door.
        with self.assertRaises(GeometryUploadError):
            build_vertex_block(empty, "voxel_brick")

    def test_the_brick_record_carries_its_own_half_extent(self):
        """The compute record mirrors the box, because a scalar edge cannot hold a brick."""
        records, side = pack_voxel_records(self.geo, "voxel_brick")
        self.assertEqual(records.shape, (self.geo.brick_count, VOXEL_RECORD_FLOATS))
        self.assertEqual(VOXEL_RECORD_SIZE, VOXEL_RECORD_FLOATS * 4)
        self.assertEqual(VOXEL_RECORD_FLOATS % 4, 0, "a record must stay vec4 aligned")
        np.testing.assert_allclose(
            records[:, 24:27], 0.5 * self.extent * np.float32(side), atol=1e-6,
            err_msg="the extent lane is not the brick's half range",
        )
        np.testing.assert_allclose(
            records[:, 0:3], (self.origin + 0.5 * self.extent) * np.float32(side),
            atol=1e-6, err_msg="the record centre left the brick",
        )
        cell_records, cell_side = pack_voxel_records(self.geo, "voxel")
        np.testing.assert_allclose(
            cell_records[:, 24:27], np.float32(cell_side) * 0.5,
            err_msg="a cell record's extent lane is no longer half its own edge",
        )

    def test_the_shader_struct_mirrors_the_record_lane(self):
        """Two languages, one layout: the WGSL side names the extent it reads."""
        path = os.path.join(
            _ROOT, "atreeviewer", "render", "shaders", "voxel_compute.wgsl")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("extent: vec4<f32>", source, "struct Voxel lost its extent lane")
        self.assertIn("let half = v.extent.xyz;", source,
                      "the slab test no longer reads the record's own extents")
        self.assertIn("if (all(half <= vec3<f32>(0.0))) {", source,
                      "the zero extent reject is no longer the all axes form; see "
                      "test_the_zero_extent_reject_and_the_expansion_are_measured_not_argued "
                      "for what each spelling does to a flat box")
        self.assertIn(
            "// Mirrored by render/geometry.py VOXEL_RECORD_FLOATS.", source,
            "the mirror comment that ties the two layouts together is gone",
        )

    def test_the_brick_picture_keeps_one_material_range_per_brick(self):
        """``element_material`` is already per brick, so no second divisor appears.

        At cell granularity the per brick column has to be expanded before the runs can
        be cut; at brick granularity one box *is* one brick, so the column is read
        directly and every run is exactly one box long.
        """
        positions, indices = voxel_boxes(self.geo, "voxel_brick")
        self.assertEqual(indices.size, self.geo.brick_count * INDICES_PER_VOXEL)
        self.assertEqual(positions.shape[0], self.geo.brick_count * 8)
        ranges = element_ranges(self.geo, indices.size)
        self.assertEqual(len(ranges), self.geo.brick_count, str(ranges))
        self.assertEqual(
            [(int(r.first_element), int(r.count), int(r.material_index))
             for r in ranges],
            [(box * INDICES_PER_VOXEL, INDICES_PER_VOXEL, box)
             for box in range(self.geo.brick_count)],
            "the brick runs were not cut in storage order",
        )
        self.assertEqual(sum(int(r.count) for r in ranges), indices.size)

    @gpu
    def test_a_brick_past_the_half_cell_margin_stays_in_the_frame(self):
        """The cull box has to contain the boxes being drawn, at the unit actually drawn.

        Two ways to name the representations a viewer can see, computed independently in one pose.
        The first is the box the raster really gets: ``voxel_units`` answers a brick's half
        range as ``brick_extent * pitch / 2``, and ``pack_voxel_records`` copies that into the
        record's extent lane, which is the lane ``setup_voxel`` walks. The second is the box
        ``voxel_cull_bounds`` used before the drawn hull was carried: the stored centre span
        grown by half a *cell*, which is the cell rule and not the brick one.

        A single occupied cell at offset ``(3,3,3)`` of a four wide brick puts the centre at
        ``0.35`` and the brick box at ``[0, 0.4]``, so the cull box is short by three cells on
        the low side. The pose here aims a four degree cone at the low end of that brick, so
        the centre box misses it entirely and the brick box is mostly inside it. With the drawn
        hull the representation is in the job list and paints; with the fallback it is culled and
        paints nothing. Ruling 10.67 measured the shipped assets at zero over-reach per representation
        because their bricks fill their lattice -- a property of the bake, not a rule, and not
        something a cull may rely on.

        Measured once per granularity, because the two units answer different boxes for one
        representation: at cell granularity the drawn hull and the inflated centre box are the same
        box, which is what the last block below asserts.
        """
        renderer = _STATE["renderer"]
        pitch = 0.1
        stored = np.array([[3.5, 3.5, 3.5]], np.float32) * pitch
        geo = _brick_geo(stored, (4, 4, 4), pitch=pitch)
        geo.bounds = np.stack([stored[0], stored[0]]).astype(np.float32)
        _cells, cell_half = voxel_module.voxel_units(geo, "voxel")
        _centers, brick_half = voxel_module.voxel_units(geo, "voxel_brick")
        self.assertAlmostEqual(float(cell_half[0][0]), 0.5 * pitch, places=6)
        self.assertAlmostEqual(float(brick_half[0][0]), 2.0 * pitch, places=6,
                               msg="a four wide brick no longer reaches two cells")
        ident = np.eye(4, dtype=np.float32)
        brick = renderer.geometry_cache.upload(geo, ident, unit="voxel_brick")
        hull = np.asarray(brick.box_bounds, np.float32)
        np.testing.assert_allclose(hull, np.array([[0.0, 0.0, 0.0], [0.4, 0.4, 0.4]]),
                                   atol=1.0e-6, err_msg="the drawn hull is not the brick box")
        fallback = np.asarray(
            renderer_module.voxel_cull_bounds(geo.bounds, pitch), np.float32)
        np.testing.assert_allclose(fallback, np.array([[0.3, 0.3, 0.3], [0.4, 0.4, 0.4]]),
                                   atol=1.0e-6,
                                   err_msg="the half cell margin is no longer the centre span "
                                           "grown by half a cell")
        over_reach = float((fallback[0] - hull[0]).max()) / pitch
        print("  single occupied brick: cull box short of the drawn box by %.2f cells"
              % over_reach)
        self.assertGreater(over_reach, 1.0, "the construction stopped over-reaching")
        self.assertTrue(np.array_equal(
            np.asarray(renderer_module.voxel_cull_bounds(
                geo.bounds, pitch, drawn=hull), np.float32), hull),
            "the drawn hull did not win the cull box")

        eye = np.array([3.0, 0.15, 0.2], np.float32)
        view = camera_util.look_at(eye, np.array([0.0, 0.15, 0.2], np.float32))
        proj = camera_util.perspective(4.0, float(WIDTH) / float(HEIGHT), 0.1, 100.0)
        camera = (view, proj, eye)
        # The two boxes answer the frustum differently, or the pose proves nothing.
        planes = frustum_planes(view, proj)
        self.assertTrue(bool(voxel_compute_module.boxes_in_frustum(
            hull[None], planes)[0]), "the drawn box misses the cone")
        self.assertFalse(bool(voxel_compute_module.boxes_in_frustum(
            fallback[None], planes)[0]), "the cull box is inside the cone too")
        item = RenderItem(geo=brick, node=31, representation_index=31)
        try:
            renderer.set_items([])
            before = len(renderer._runtime_notes or ())
            pixels, _ms = shoot(NEUTRAL_CHANNEL, "compute", items=[item], camera=camera)
            visible = renderer._raster.stats()["visible"]
            kept = int(coverage(pixels).sum())
            self.assertEqual(visible["representations"], 1, visible)
            self.assertEqual(visible["culled"], 0, visible)
            # The renderer keeps runtime notes for the whole session, so compare against
            # what this frame added rather than against the whole list.
            notes = " | ".join(renderer._runtime_notes[before:])
            self.assertNotIn("fell back to a half cell margin", notes, notes)
            renderer.set_items([])
            brick.box_bounds = None
            pixels, _ms = shoot(NEUTRAL_CHANNEL, "compute", items=[item], camera=camera)
            blind = renderer._raster.stats()["visible"]
            dropped = int(coverage(pixels).sum())
        finally:
            brick.box_bounds = hull
            renderer.set_items([])
        print("  brick in the cone: with the drawn hull %d px, with the half cell margin "
              "%d px (representations %d, culled %d)"
              % (kept, dropped, blind["representations"], blind["culled"]))
        self.assertGreater(kept, 400, "the brick painted nothing in a cone aimed at it")
        self.assertEqual(blind["representations"], 0, blind)
        self.assertGreaterEqual(blind["culled"], 1, blind)
        self.assertLess(dropped, kept, "the premature cull cost nothing visible")
        self.assertIn("fell back to a half cell margin",
                      " | ".join(renderer._runtime_notes or ()))
        # The other granularity, same representation: a cell's box is the centre grown by half an
        # edge, so the two rules agree and the margin was never wrong here. This is the
        # measurement the shipped assets report as zero over-reach, done on the box rule
        # rather than on the bake.
        renderer.set_items([])
        cell = renderer.geometry_cache.upload(geo, ident, unit="voxel")
        cell_hull = np.asarray(cell.box_bounds, np.float32)
        np.testing.assert_allclose(
            cell_hull,
            np.asarray(renderer_module.voxel_cull_bounds(geo.bounds, pitch), np.float32),
            atol=1.0e-6,
            err_msg="at cell granularity the drawn hull and the half cell margin are "
                    "different boxes, which they should not be",
        )

    def test_the_cache_holds_both_units_of_one_representation(self):
        """Switching granularity is an upload of the other shape, and back is a hit."""
        from atreeviewer.render.geometry import GeometryCache

        adapter, device, queue = device_util.get_device()
        cache = GeometryCache(device)
        geo = _fake.brick_voxel_geometry(representation_index=31, lod_error=0.12)
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        try:
            cells = cache.upload(geo, ident, "voxel")
            bricks = cache.upload(geo, ident, "voxel_brick")
            self.assertIsNot(cells, bricks, "both units share one entry")
            self.assertEqual(
                cells.vertex_count,
                int(np.asarray(geo.positions).reshape(-1, 3).shape[0])
                * voxel_module.VERTS_PER_VOXEL)
            self.assertEqual(
                bricks.vertex_count,
                geo.brick_count * voxel_module.VERTS_PER_VOXEL)
            # Which unit an entry was built for is the key's answer, and the entry reports
            # the picture that follows from it: one record per box, so the box count is the
            # brick count at one granularity and the occupied cell count at the other.
            self.assertEqual(
                [bricks.voxel_count, cells.voxel_count],
                [int(geo.brick_count), int(np.asarray(geo.positions).reshape(-1, 3).shape[0])],
                "an entry forgot what one of its boxes stands for")
            self.assertEqual(
                GeometryCache.key_for(geo, ident, "VOXEL"),
                GeometryCache.key_for(geo, ident, "voxel"),
                "key_for does not normalize, so two spellings are two keys")
            stats = cache.stats()
            self.assertEqual(stats["entries"], 2, stats)
            again = cache.upload(geo, ident, "voxel")
            self.assertIs(again, cells, "coming back was not a hit")
            self.assertEqual(cache.stats()["uploads"], 2, "a hit allocated buffers")
            # A different spelling of the same granularity is the same entry, not a second
            # expansion of the same boxes spending the byte budget twice.
            loud = cache.upload(geo, ident, "VOXEL")
            self.assertIs(loud, cells, "an uppercase spelling allocated a second copy")
            self.assertEqual(cache.stats()["uploads"], 2, "the cache key kept the spelling")
            # The pitch the overlay draws stays the file's cell pitch either way.
            self.assertAlmostEqual(float(bricks.voxel_size), float(cells.voxel_size),
                                   places=6, msg="the grid hint pitch changed with the unit")
        finally:
            cache.clear()
        del adapter, queue

    @gpu
    def test_the_brick_picture_paints_on_both_backends(self):
        """Both rasterizers draw bricks, and they draw the same bricks."""
        renderer = _STATE["renderer"]
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        geo = _STATE["voxels"]
        bricks = renderer.geometry_cache.upload(geo, ident, "voxel_brick")
        item = RenderItem(geo=bricks, node=2, representation_index=2)
        low, high = voxel_module.voxel_aabb(geo, "voxel_brick")
        camera = camera_util.fit_view(
            np.array([low, high], np.float32), float(WIDTH) / float(HEIGHT))[:3]
        renderer.set_voxel_granularity("voxel_brick")
        self.assertEqual(renderer.voxel_granularity(), "voxel_brick",
                         "the renderer forgot the unit it was told")
        with self.assertRaises(ValueError):
            renderer.set_voxel_granularity("voxel_representation")
        frames = {}
        for backend in ("hardware", "compute"):
            pixels, _ms = shoot(NEUTRAL_CHANNEL, backend, items=[item], camera=camera)
            frames[backend] = pixels
            mask = coverage(pixels)
            self.assertGreater(
                int(mask.sum()), 400, "%s painted nothing at brick size" % backend)
        renderer.set_voxel_granularity("voxel")
        hardware, compute = frames["hardware"], frames["compute"]
        a, b = coverage(hardware), coverage(compute)
        gate = assert_coverage_matches(self, hardware, compute, "brick unit")
        mad, samples = centre_half_mad(hardware, compute, a & b)
        self.assertLessEqual(mad, MAX_CENTRE_MAD_LSB,
                             "the two backends disagree on brick colour by %s LSB" % mad)
        print("  brick frame: coverage=%.2f%% lost=%d fallbacks=%d mad=%.2f LSB over %d px"
              % (gate["symmetric"] * 100.0, gate["lost"], gate["fallbacks"], mad, samples))
        cell_pixels, _ms = shoot(NEUTRAL_CHANNEL, "hardware",
                                 items=[_STATE["voxel_item"]], camera=camera)
        self.assertLess(
            int(np.count_nonzero(coverage(cell_pixels))), int(a.sum()),
            "the brick picture did not enclose the cell picture it stands for",
        )


class VoxelBoxFaceCullTest(unittest.TestCase):
    """The hardware voxel pipeline draws a box's three near faces, not its six.

    Contract 10.61 says the shipped leaf material is literally named
    ``TwoSided_Material`` and the renderer picks the pipeline from that flag. A mesh draw
    has to honour it -- a leaf card is a sheet whose back is on screen -- but a voxel draw
    carries a box, and a box is closed: the material's answer about its own surface says
    nothing about whether the inside of the stand in should be rasterized. These cases
    hold the two halves of that claim, the winding the cull depends on and the picture it
    must not change.
    """

    def test_the_box_template_winds_every_face_outward(self):
        """Every triangle's normal points away from its own box centre.

        ``front_face="ccw"`` plus ``cull_mode="back"`` only removes the far half of a box
        if the expansion winds outward; a single inward face would punch a hole in that
        box instead. The sign of ``cross(b - a, c - a)`` against the face centroid is the
        whole test, and it is the precondition the renderer's rule names.
        """
        corners, indices = voxel_module.box_template()
        self.assertEqual(int(indices.size), INDICES_PER_VOXEL)
        self.assertEqual(int(indices.size // 3), TRIS_PER_VOXEL)
        inward = []
        for step in range(TRIS_PER_VOXEL):
            a, b, c = (corners[int(v)] for v in indices[step * 3:step * 3 + 3])
            normal = np.cross(b - a, c - a)
            centroid = (a + b + c) / np.float32(3.0)
            if float(np.dot(normal, centroid)) <= 0.0:
                inward.append(step)
        self.assertEqual(inward, [], "box faces wound inward, so a back face cull would "
                                     "delete the visible half: triangles %s" % inward)

    def test_cull_mode_follows_the_material_for_meshes_and_not_for_boxes(self):
        """``_cull_mode`` is the one place the two answers are kept apart.

        Built on a bare instance because the rule is a lookup, not a device: a real
        pipeline would need an adapter, and this has to answer on a machine without one.
        """
        cull = renderer_module.wgpu.CullMode
        probe = object.__new__(ViewerRenderer)
        probe._voxel_cull_back = True
        self.assertEqual(probe._cull_mode("voxel", True), cull.back,
                         "a two sided material still drew the inside of every voxel box")
        self.assertEqual(probe._cull_mode("voxel", False), cull.back)
        self.assertEqual(probe._cull_mode("mesh", True), cull.none,
                         "the sheet a leaf is made of lost its back side")
        self.assertEqual(probe._cull_mode("mesh", False), cull.back)
        self.assertEqual(probe._cull_mode("highlight", True), cull.none)
        self.assertEqual(probe._cull_mode("background", True), cull.none)
        probe._voxel_cull_back = False
        self.assertEqual(probe._cull_mode("voxel", True), cull.none,
                         "the switch does not hand the frame back to the old rule")

    @gpu
    def test_culling_the_far_faces_leaves_the_frame_alone(self):
        """The culled half of a closed box was never the pixel anyone saw.

        Both frames are the same boxes through the same shaders with the same camera; the
        only difference is which triangles the rasterizer is told to keep. Any real
        difference here is either a face that should not have been culled -- an inward
        winding, which the case above refuses -- or a fragment the alpha clip threw away
        and the interior wall used to fill, and on a solid voxel record neither happens.
        """
        renderer = _STATE["renderer"]
        item = _STATE["voxel_item"]
        previous = bool(renderer._two_sided_default)
        previous_cull = bool(renderer._voxel_cull_back)
        renderer.set_two_sided(True)

        def frame(cull_back):
            renderer._voxel_cull_back = bool(cull_back)
            for key in [k for k in renderer._pipelines if k[0] == "voxel"]:
                renderer._pipelines.pop(key)
            return shoot(NEUTRAL_CHANNEL, "hardware", items=[item],
                         camera=_STATE["camera"], background=False)

        try:
            kept = frame(True)[0]
            whole = frame(False)[0]
        finally:
            renderer._voxel_cull_back = previous_cull
            for key in [k for k in renderer._pipelines if k[0] == "voxel"]:
                renderer._pipelines.pop(key)
            renderer.set_two_sided(bool(previous))
        a, b = coverage(kept), coverage(whole)
        self.assertTrue(np.array_equal(a, b),
                        "cull changed the silhouette: %d pixels only with the cull, %d only "
                        "without" % (int((a & ~b).sum()), int((b & ~a).sum())))
        mad, samples = centre_half_mad(kept, whole, a & b)
        self.assertLessEqual(mad, 1, "the culled faces were carrying colour: %s LSB" % mad)
        print("  box face cull: %d covered px, colour difference %s LSB over %d px"
              % (int(a.sum()), mad, samples))


if __name__ == "__main__":
    unittest.main(verbosity=2)
