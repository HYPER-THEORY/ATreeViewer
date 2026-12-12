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

A tolerance on its own licenses a silence. A cluster whose colour publish rejects
every pixel it owns is a hundred percent loss for that cluster, and in a scene with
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
from atreeviewer.render.geometry import (  # noqa: E402
    VOXEL_RECORD_FLOATS,
    VOXEL_RECORD_SIZE,
    GeometryUploadError,
    RenderItem,
    build_vertex_block,
    element_ranges,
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
#: is a defect no tolerance can describe -- an all-or-nothing loss on one of twenty clusters
#: of similar size is a five percent frame difference, which is what "inside the limit" means
#: for a whole cluster that stopped painting.
MAX_COVERAGE_RATIO = 0.05
MAX_CENTRE_MAD_LSB = 12
#: The channels the consistency matrix walks. ``vertex_tangent`` and ``world_normal``
#: are left out on purpose: the fake voxel cluster carries no tangents and no normal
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
    voxels = _fake.brick_voxel_geometry(cluster=2, lod_error=0.12)
    cube = _fake.cube_geometry(cluster=1, half=0.8, with_uv=4)
    shift = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
    shift[0, 3] = -1.1
    _STATE["voxels"] = voxels
    _STATE["cube"] = cube
    _STATE["voxel_geo"] = renderer.geometry_cache.upload(voxels, ident)
    _STATE["cube_geo"] = renderer.geometry_cache.upload(cube, shift)
    _STATE["voxel_item"] = RenderItem(geo=_STATE["voxel_geo"], node=2, cluster=2)
    _STATE["cube_item"] = RenderItem(geo=_STATE["cube_geo"], node=1, cluster=1)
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
    """Non background mask of a frame rendered with the background pass off."""
    return pixels[..., 3] > 0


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
    A lane that reads ``None`` is a part that does not exist -- no raster, no overlay -- and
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
    cluster does.

    That ordering is the point. A loss with no note behind it is a defect a percentage cannot
    describe, and it is the shape of the failure this gate exists for: the colour publish
    rejected the owner of every pixel a box covered, the cells kept their depths, and a frame
    holding a dozen similar clusters lost one of them at a ratio the tolerance reads as a
    rounding error. This file has no route to widening 9.2; naming the loss is the fix.
    """
    renderer = renderer if renderer is not None else _STATE["renderer"]
    a, b = coverage(hardware), coverage(compute)
    want, got = int(a.sum()), int(b.sum())
    self.assertGreater(want, min_pixels,
                       "%s: the hardware frame painted %d pixels, too few to judge"
                       % (label, want))
    lost = int(np.count_nonzero(a & ~b))
    union = int(np.count_nonzero(a | b))
    one_sided = lost / float(max(1, want))
    symmetric = int(np.count_nonzero(a ^ b)) / float(max(1, union))
    ranges, notes = disclosure(renderer)
    limit = 0.0 if require_disclosure else MAX_COVERAGE_RATIO
    if got == 0 or one_sided > limit:
        self.assertGreater(
            ranges, 0,
            "%s: compute painted %d pixels against hardware's %d (lost %.2f%%) while "
            "voxel_fallbacks was 0 and %d voxel notes were written. The frame lost geometry "
            "and reported nothing, so no tolerance applies to it yet."
            % (label, got, want, one_sided * 100.0, len(notes)),
        )
        self.assertTrue(
            notes,
            "%s: %d voxel ranges came back as hardware draws with no note naming the reason"
            % (label, ranges),
        )
    self.assertLessEqual(
        one_sided, MAX_COVERAGE_RATIO,
        "%s: compute lost %d of %d pixels (%.2f%%), disclosed as %d fallback ranges"
        % (label, lost, want, one_sided * 100.0, ranges),
    )
    self.assertLessEqual(
        symmetric, MAX_COVERAGE_RATIO,
        "%s: the two silhouettes differ over %d pixels (%.2f%%), disclosed as %d fallback "
        "ranges" % (label, union, symmetric * 100.0, ranges),
    )
    return {"hardware": want, "compute": got, "lost": lost,
            "one_sided": one_sided, "symmetric": symmetric, "fallbacks": ranges}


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
        for point, want in (((0.0, 0.0, 0.0), True), ((0.0, 0.0, 50.0), False),
                            ((0.0, 0.0, 3.9), True), ((40.0, 0.0, 0.0), False)):
            hom = np.array(list(point) + [1.0], np.float32)
            inside = bool(np.all(hom @ planes.T >= -1.0e-3))
            self.assertEqual(inside, want, "point %s classified as %s" % (point, inside))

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
        returns ``None`` and keeps every cluster in the draw list. What it may not do is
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
            cluster=2, lod_error=0.12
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

    def test_mesh_clusters_have_no_records(self):
        records, side = pack_voxel_records(_fake.cube_geometry(cluster=1))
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
            material_group=None, workgroups=1, voxels=voxels, node=0, cluster=0,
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
            raster._note("cluster %d has no usable voxel records" % index)
        self.assertEqual(
            len(raster.notes), channels.NOTE_LIMIT,
            "the compute lane grew past the ceiling the other lanes carry",
        )
        self.assertEqual(raster.notes[0], "cluster 0 has no usable voxel records")
        self.assertEqual(raster.notes[-1],
                         "cluster %d has no usable voxel records" % (channels.NOTE_LIMIT - 1))
        raster._note("cluster 0 has no usable voxel records")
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
            # The paired gate: contract 9.2's ratio in both directions, and a renderer that
            # reported any loss big enough to matter. The channel loop keeps its own ratio
            # assert below as well, because its failure message carries the rows measured so far
            # and a stopped loop prints no table.
            assert_coverage_matches(self, hardware, compute, "%s channel" % channel)
            mad, samples = centre_half_mad(hardware, compute, a & b)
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
        here is only survivable if the renderer wrote it down.
        """
        camera = camera_util.fit_view(
            _STATE["voxels"].bounds, float(WIDTH) / float(HEIGHT),
            direction=(0.0, 0.0, 1.0))[:3]
        hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware", camera=camera)
        compute, _ms = shoot(NEUTRAL_CHANNEL, "compute", camera=camera)
        gate = assert_coverage_matches(self, hardware, compute, "head on face",
                                      require_disclosure=True)
        a, b = coverage(hardware), coverage(compute)
        mad, samples = centre_half_mad(hardware, compute, a & b)
        self.assertLessEqual(
            mad, MAX_CENTRE_MAD_LSB, "head on MAD %s LSB over %d pixels" % (mad, samples))
        print(
            "  head on face: hardware=%d compute=%d lost=%d fallbacks=%d mad=%.2f LSB"
            % (gate["hardware"], gate["compute"], gate["lost"], gate["fallbacks"], mad)
        )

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
    def test_off_axis_cluster_is_culled_and_the_draw_stays_empty(self):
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
        self.assertEqual(visible["clusters"], 0, "a culled cluster still rasterized")
        self.assertEqual(int(coverage(pixels).sum()), 0, "the frame is not empty")
        counters = raster.read_counters()
        self.assertEqual(counters["voxels"], 0, "counters moved: %s" % counters)
        self.assertEqual(counters["args"][1], 0, "the indirect draw was enabled")
        renderer.set_camera(*_STATE["camera"])
        pixels = offscreen.render_to_array(renderer)
        self.assertGreater(int(coverage(pixels).sum()), 400, "the cluster never came back")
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
            "a mesh cluster changed when the voxel backend moved",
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


#: Reference asset for the material split evidence, and the voxel cluster in it the
#: numbers were measured against. Asset D is the smallest shipped tree and loads in
#: about ten milliseconds, so this costs the suite far less than one extra frame.
REAL_ASSET = "D"
REAL_VOXEL_CLUSTER = 1
#: Two base colors far enough apart that a pixel can be assigned to one of them by
#: distance alone. ``base_color`` reads the material constant with no lighting term.
SPLIT_COLORS = ((0.90, 0.15, 0.15, 1.0), (0.12, 0.85, 0.25, 1.0))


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


def _nearest_color_masks(pixels, colors):
    """Assign every covered pixel to the closest of ``colors`` (float rgb tuples).

    Returns ``(mask_a, mask_b, worst_error)`` where ``worst_error`` is the largest
    summed channel distance a pixel in either group had to its own color, which is how
    the caller tells "two materials painted" apart from "one blurred gradient".
    """
    want = np.round(np.asarray(colors, np.float32)[:, :3] * 255.0).astype(np.int16)
    rgb = pixels[..., :3].astype(np.int16)
    distance = np.stack(
        [np.abs(rgb - row).sum(axis=2) for row in want], axis=0
    )
    best = np.argmin(distance, axis=0)
    mask = coverage(pixels)
    # The error is measured on painted pixels only: the background is a third colour
    # by definition and comparing it to the materials says nothing.
    worst = int(distance.min(axis=0)[mask].max()) if mask.any() else 0
    groups = [int(np.count_nonzero(mask & (best == index))) for index in range(len(want))]
    return groups, worst


class VoxelHeadOnLatticeTest(unittest.TestCase):
    """Contract 10.74: face on lattice blocks, head on, on both voxel units.

    The acceptance fixture the backend has always been scored on is an organic fake cluster, and
    no face of it is ever exactly parallel to the image plane -- so it agreed between the two
    paths while a cube of two voxels per edge painted nothing at all. These are the shapes that
    reproduce it: an axis aligned block of occupied cells, seen down an axis, where every front
    face sits on one view depth and the publish pass has to accept a key equal to its own hull
    bound up to rounding. Growing the block is what makes the defect show: one voxel painted,
    two per edge lost the whole cluster. Both units are swept, because the brick unit's boxes are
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
        geo = _fake.brick_voxel_geometry(cluster=0, lod_error=self.PITCH,
                                        bricks=[((0, 0, 0), offsets)])
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        up = renderer.geometry_cache.upload(geo, ident, gran)
        return RenderItem(geo=up, node=3, cluster=0)

    @gpu
    def test_a_face_on_block_paints_the_pixels_hardware_paints(self):
        """Every block, on both units, at every face-on pose the family holds."""
        rows = []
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
                        "%s: compute kept %d of hardware's %d pixels; the hull bound is exact "
                        "for a face parallel to the image plane, so a lost pixel is an owner "
                        "the publish pass rejected (%s)"
                        % (name, gate["compute"], gate["hardware"], gate),
                    )
                    self.assertEqual(
                        gate["fallbacks"], 0,
                        "%s: %d voxel ranges were handed back to hardware, which means the "
                        "compute path declined a box it is meant to draw"
                        % (name, gate["fallbacks"]),
                    )
                    rows.append((name, gate["hardware"], gate["compute"], gate["lost"],
                                 gate["fallbacks"]))
        for name, want, got, lost, ranges in rows:
            print("  head on %-34s hardware=%-6d compute=%-6d lost=%d fallbacks=%d"
                  % (name, want, got, lost, ranges))
        print("  head on family: %d cases, %d pixels lost in total"
              % (len(rows), sum(row[3] for row in rows)))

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
            geo = _fake.brick_voxel_geometry(cluster=0, lod_error=self.PITCH,
                                            bricks=[((0, 0, 0), offsets)])
            ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
            renderer.set_voxel_granularity("voxel")
            up = renderer.geometry_cache.upload(geo, ident, "voxel")
            item = RenderItem(geo=up, node=3, cluster=0)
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
        guard band out. Band removal is pose specific: it eats a whole cluster only where the front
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
    voxel cluster, while the renderer draws one box per voxel. Before phase 6 the two
    sizes were compared and, when they disagreed, the whole cluster was drawn as
    material 0. On asset D that silently flattened 17804 of 198670 voxels (9.0 percent)
    and on asset A 221460 of 1574331 (14.1 percent) into one colour.
    """

    def test_fake_voxel_fixture_declares_the_brick_layout(self):
        """The fixture must be shaped like a decoded cluster, not like a convenient one."""
        import dataclasses

        from atreeviewer.core.model import Geometry

        geo = _fake.brick_voxel_geometry(cluster=7, lod_error=0.1)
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
        geo = _fake.brick_voxel_geometry(cluster=7, lod_error=0.1)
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
        geo = _fake.brick_voxel_geometry(cluster=7, lod_error=0.1)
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
        asserted as a real exception with the cluster and both row counts in it.
        """
        import copy

        positions, indices = voxel_boxes(
            _fake.brick_voxel_geometry(cluster=7, lod_error=0.1)
        )
        broken = copy.deepcopy(_fake.brick_voxel_geometry(cluster=9, lod_error=0.1))
        broken.element_material = np.asarray([0, 1, 2], np.uint32)
        broken.brick_counts = np.zeros(0, np.int32)
        broken.voxel_brick_index = np.zeros(0, np.int64)
        with self.assertRaises(GeometryUploadError) as caught:
            element_ranges(broken, indices.size)
        text = str(caught.exception)
        self.assertIn("cluster 9", text, text)
        self.assertIn("voxel_brick_index", text, text)
        self.assertIn("brick_counts", text, text)
        # A mesh cluster keeps the same rule with the triangle as its element.
        mesh = copy.deepcopy(_fake.cube_geometry(cluster=8))
        mesh.element_material = np.zeros((5,), np.uint32)
        with self.assertRaises(GeometryUploadError) as caught:
            element_ranges(mesh, int(np.asarray(mesh.indices).size))
        self.assertIn("cluster 8", str(caught.exception))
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
        broken = copy.deepcopy(_fake.brick_voxel_geometry(cluster=11, lod_error=0.1))
        broken.element_material = np.asarray([0, 1, 2], np.uint32)
        broken.brick_counts = np.zeros(0, np.int32)
        broken.voxel_brick_index = np.zeros(0, np.int64)
        ident = np.eye(4, dtype=np.float32)
        with self.assertRaises(GeometryUploadError):
            renderer.geometry_cache.upload(broken, ident)
        # The same cluster with the layout restored uploads, so the guard rejects the
        # shape and not the voxel path.
        good = _fake.brick_voxel_geometry(cluster=12, lod_error=0.1)
        uploaded = renderer.geometry_cache.upload(good, ident)
        self.assertEqual(len(uploaded.ranges), 2, str(uploaded.ranges))

    @gpu
    def test_real_voxel_cluster_paints_two_material_colors(self):
        """The pixel proof: the two runs of a real cluster really differ in colour."""
        resource = _real_resource()
        renderer = _STATE["renderer"]
        geo = resource.geometry(REAL_VOXEL_CLUSTER)
        ident = np.eye(4, dtype=np.float32)
        uploaded = renderer.geometry_cache.upload(geo, ident)
        self.assertGreaterEqual(len(uploaded.ranges), 2, str(uploaded.ranges))
        item = RenderItem(geo=uploaded, node=0, cluster=REAL_VOXEL_CLUSTER)
        camera = camera_util.fit_view(uploaded.bounds, float(WIDTH) / float(HEIGHT))[:3]
        materials = _fake.material_table(colors=SPLIT_COLORS, alpha_clip=0.0)
        wanted = [tuple(int(round(c * 255.0)) for c in color[:3]) for color in SPLIT_COLORS]
        rows = []
        for backend in ("hardware", "compute"):
            pixels, _ms = shoot(
                "base_color", backend, items=[item], camera=camera,
                materials=materials,
            )
            groups, worst = _nearest_color_masks(pixels, SPLIT_COLORS)
            covered = int(coverage(pixels).sum())
            self.assertGreater(covered, 2000, "%s painted nothing" % backend)
            self.assertLessEqual(
                worst, 8,
                "%s pixels are not the material colors but something near them: %s"
                % (backend, worst),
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
            rows.append((backend, covered, groups, worst, share))
        for backend, covered, groups, worst, share in rows:
            print(
                "  real material split %s: coverage=%d mat0=%d mat1=%d worst=%d LSB "
                "share=%.1f%%"
                % (backend, covered, groups[0], groups[1], worst, share * 100.0)
            )

    def test_real_asset_degenerate_normals_agree_between_backends(self):
        """On a shipped cluster the two backends light each voxel at the same angle.

        The deterministic case above can only prove equality where one voxel is one
        color, because then nothing about how a pixel was resolved shows in the pixel. A
        degenerate voxel is lit by a direction that moves with the ray through it, so the
        hardware path resolves it per fragment and the compute path once per footprint, at
        its centre, and the order in which the two rasterizers resolve coincident surfaces
        becomes visible as well: the compute pass publishes with an atomic over a depth
        key, and for two touching boxes that key is a tie whose winner is whichever lane
        lands first. Measured on this cluster, a rerun of the compute pass alone moves a
        handful of pixels of a still frame, which is the floor any cross backend
        comparison here has to sit above.

        So this is an aggregate gate rather than a byte gate: the covered area agrees, and
        the angle between the two directions at a covered pixel stays small. It is small
        because this cluster is fitted to the frame, so a voxel is a few pixels wide and
        the centre answer is the fragment answer to within the quantisation the channel
        can show; ``VoxelNormalByteTest.test_voxel_normal_paints_the_visible_mean_of_the_stored_lobe``
        in ``test_render_channels.py`` is the case where the two are deliberately far apart.
        """
        resource = _real_resource()
        renderer = _STATE["renderer"]
        geo = resource.geometry(REAL_VOXEL_CLUSTER)
        colors = np.asarray(geo.colors, np.float32).reshape(-1, 4)
        # The encoding's own switch, not a knee fitted on one asset: a byte at or above
        # 0.5 is the case where the mean of the visible half is not the stored axis, which
        # is the half whose answer the two paths produce by different arithmetic.
        broad = float(np.mean(colors[:, 3] >= 0.5))
        ident = np.eye(4, dtype=np.float32)
        uploaded = renderer.geometry_cache.upload(geo, ident)
        item = RenderItem(geo=uploaded, node=0, cluster=REAL_VOXEL_CLUSTER)
        camera = camera_util.fit_view(uploaded.bounds, float(WIDTH) / float(HEIGHT))[:3]
        self.assertGreater(
            broad, 0.05,
            "no voxel of this cluster has a byte at or above the encoding's own switch, "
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
            mask_a = coverage(first)
            mask_b = coverage(second)
            overlap = mask_a & mask_b
            self.assertGreater(int(overlap.sum()), 500, str(int(mask_a.sum())))
            self.assertLessEqual(
                int((mask_a & ~mask_b).sum()) + int((mask_b & ~mask_a).sum()),
                max(8, int(0.02 * overlap.sum())),
                "the two backends covered different pixels: %d and %d"
                % (int(mask_a.sum()), int(mask_b.sum())),
            )
            a = _unit_normals(first[overlap])
            b = _unit_normals(second[overlap])
            delta = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", a, b), -1.0, 1.0)))
            print(
                "  real broad byte %s: broad=%.2f overlap=%d delta med %.1f "
                "p95 %.1f max %.1f"
                % (channel, broad, int(overlap.sum()), float(np.median(delta)),
                   float(np.percentile(delta, 95)), float(delta.max()))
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
            _fake.brick_voxel_geometry(cluster=57, lod_error=0.1), ident)
        item = RenderItem(geo=geo, node=3, cluster=57)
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
        overlap = coverage(frames["hardware"]) & coverage(frames["compute"])
        self.assertGreater(int(overlap.sum()), 500,
                           "the two backends barely painted the same pixels: %d"
                           % int(overlap.sum()))
        levels = {name: sorted({int(v) for v in frame[overlap, :3].reshape(-1)})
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
        print("  srgb cell ladder: hardware=%s compute=%s over %d px"
              % (levels["hardware"], levels["compute"], int(overlap.sum())))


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


class VoxelSpaceRuleTest(unittest.TestCase):
    """Contract section 4 and docs/FORMAT.md: part places, assembly never does.

    ``core.hierarchy.space_name`` raises for a cluster no node references, and the
    comment there says why: guessing draws the geometry in the wrong space. Measured on
    asset D, 147 of its 167 clusters (88 percent) are assembly space and 20 are part
    space, so almost all of the geometry on screen depends on this rule being read
    rather than assumed.
    """

    class _Stub:
        """Smallest resource shape ``transform_for`` reads."""

        def __init__(self, space, matrix, error=None, transform_error=None):
            self._space = space
            self._matrix = matrix
            self._error = error
            self._transform_error = transform_error

        def cluster_space(self, cluster):
            if self._error is not None:
                raise RuntimeError(self._error)
            return self._space

        def node_transform(self, node):
            if self._transform_error is not None:
                raise RuntimeError(self._transform_error)
            return self._matrix

    def test_part_cluster_takes_the_node_transform(self):
        shift = np.eye(4, dtype=np.float32)
        shift[0, 3] = 1.5
        out = transform_for(self._Stub("part", shift), 3, 0)
        self.assertTrue(np.allclose(out, shift), str(out))

    def test_assembly_cluster_keeps_the_identity(self):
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
        part_view = pack_draw_params(out, space="part").view(np.uint32)
        self.assertEqual(int(part_view[21]), 0)

    def test_assembly_voxel_fixture_uploads_untransformed(self):
        """The fixture dev2 never had: an assembly space voxel cluster."""
        geo = _fake.brick_voxel_geometry(
            cluster=21, lod_error=0.12, space="assembly"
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
            "an assembly cluster got the instance matrix",
        )
        params = pack_draw_params(
            uploaded.transform, space=uploaded.space,
            material_index=uploaded.ranges[0].material_index,
        ).view(np.uint32)
        self.assertEqual(int(params[21]), 1, str(params[:24]))

    def test_unknown_space_is_an_error_not_a_guess(self):
        """A cluster whose space cannot be read must not default to part space."""
        shift = np.eye(4, dtype=np.float32)
        shift[2, 3] = 3.0
        stub = self._Stub(None, shift, error="cluster 77 is not referenced by any node")
        with self.assertRaises(GeometryUploadError) as caught:
            transform_for(stub, 1, 77)
        text = str(caught.exception)
        self.assertIn("cluster 77", text, text)
        self.assertIn("no transform rule applies", text, text)
        self.assertNotIn("\n", text)

    def test_a_node_that_cannot_answer_is_an_error_not_an_identity(self):
        """Contract 10.12's rule, now applied to the node transform.

        The shape that used to be swallowed here is the interesting one: a resource
        that raises for this node (core does for an index outside the tree) is a caller
        bug, and returning the identity painted the part at the world origin, where it
        looks like a part that belongs there.
        """
        shift = np.eye(4, dtype=np.float32)
        shift[0, 3] = 2.0
        stub = self._Stub(
            "part", shift, transform_error="node index 999999 out of range")
        with self.assertRaises(GeometryUploadError) as caught:
            transform_for(stub, 999999, 3)
        text = str(caught.exception)
        self.assertIn("node 999999", text, text)
        self.assertIn("out of range", text, text)
        self.assertNotIn("\n", text)

    def test_the_documented_transform_shapes_still_place_the_part(self):
        """(4,4), (3,4) and ``None`` are the answers core is allowed to give."""
        full = np.eye(4, dtype=np.float32)
        full[1, 3] = 4.0
        np.testing.assert_array_equal(transform_for(self._Stub("part", full), 1, 3), full)
        affine = np.zeros((3, 4), np.float32)
        affine[0, 0] = affine[1, 1] = affine[2, 2] = 1.0
        affine[2, 3] = -2.0
        out = transform_for(self._Stub("part", affine), 1, 3)
        np.testing.assert_array_equal(out[:3, :], affine)
        self.assertEqual(out[3].tolist(), [0.0, 0.0, 0.0, 1.0])
        # ``None`` is the documented "this node has no instance" answer: the origin.
        np.testing.assert_array_equal(
            transform_for(self._Stub("part", None), 1, 3), np.eye(4, dtype=np.float32))
        # A list of lists is the same matrix, and core hands over views, not arrays.
        nested = np.eye(4, dtype=np.float32)
        nested[0, 3] = 2.0
        np.testing.assert_array_equal(
            transform_for(self._Stub("part", nested.tolist()), 1, 3), nested)

    def test_an_unusable_transform_is_reported_with_the_node_that_caused_it(self):
        """A wrong shape or non numeric text cannot be mistaken for a placement."""
        shift = np.eye(4, dtype=np.float32)
        wrong_shape = np.arange(6, dtype=np.float32).reshape(2, 3)
        with self.assertRaises(GeometryUploadError) as caught:
            transform_for(self._Stub("part", wrong_shape), 42, 3)
        self.assertIn("node 42", str(caught.exception), str(caught.exception))
        self.assertIn("(4,4) or (3,4)", str(caught.exception))
        with self.assertRaises(GeometryUploadError) as caught:
            transform_for(self._Stub("part", "not a matrix"), 43, 3)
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
        # The same call for a node the asset really has still places the part.
        picked = None
        for node in range(count):
            rep = resource.default_representation(node)
            if rep is None:
                continue
            cluster = int(rep.cluster)
            if str(resource.cluster_space(cluster)) == "part":
                picked = (node, cluster)
                break
        self.assertIsNotNone(
            picked, "asset %s has no part space representation to place" % REAL_ASSET)
        node, cluster = picked
        matrix = transform_for(resource, node, cluster)
        self.assertEqual(tuple(np.asarray(matrix).shape), (4, 4))
        self.assertTrue(bool(np.all(np.isfinite(matrix))))
        np.testing.assert_allclose(
            matrix, np.asarray(resource.node_transform(node), np.float32),
            atol=1.0e-6, err_msg="part cluster %d ignored the node transform" % cluster)

    def test_real_asset_spaces_follow_the_same_rule(self):
        """Measured on asset D: assembly proxies get identity, part meshes do not.

        The stub above proves the branch; this one proves the branch against the tree
        the renderer actually sees, because that is where a wrong answer puts geometry
        in the wrong space.
        """
        resource = _real_resource()
        spread = {}
        for cluster in range(resource.cluster_count()):
            try:
                space = str(resource.cluster_space(cluster))
            except Exception:
                space = "unreferenced"
            spread[space] = spread.get(space, 0) + 1
        print("  real %s clusters by space: %s" % (REAL_ASSET, spread))
        self.assertGreater(spread.get("assembly", 0), spread.get("part", 0),
                           "the asset has no assembly majority to test: %s" % spread)
        self.assertEqual(spread.get("unreferenced", 0), 0,
                         "a cluster answered no space: %s" % spread)
        counts = {"part": 0, "assembly": 0}
        picks = {}
        for node in range(resource.node_count()):
            rep = resource.default_representation(node)
            if rep is None:
                continue
            cluster = int(rep.cluster)
            try:
                space = str(resource.cluster_space(cluster))
            except Exception:
                continue
            counts[space] = counts.get(space, 0) + 1
            picks.setdefault(space, (node, cluster))
        print("  real %s representations by space: %s" % (REAL_ASSET, counts))
        self.assertGreater(
            sum(counts.values()), 0, "the asset answered no space at all")
        for space, (node, cluster) in sorted(picks.items()):
            matrix = transform_for(resource, node, cluster)
            want = resource.node_transform(node)
            if space == "assembly":
                np.testing.assert_allclose(
                    matrix, np.eye(4, dtype=np.float32), atol=1.0e-6,
                    err_msg="assembly cluster %d got the node transform" % cluster,
                )
            else:
                np.testing.assert_allclose(
                    matrix, np.asarray(want, np.float32), atol=1.0e-6,
                    err_msg="part cluster %d ignored the node transform" % cluster,
                )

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
        # turn a part's own normals around.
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
        the material channels while the attribute channels kept it, so the same cluster
        looked denser on vertex_normal than on world_normal. The two payload codes say
        which of the two a draw carries, and only the anisotropy one lets the normal
        decode read the byte at all.
        """
        eye = np.eye(4, dtype=np.float32)
        for value, want in ((0, 0), (1, 1), (2, 2)):
            view = pack_draw_params(eye, color_a_data=value).view(np.uint32)
            self.assertEqual(int(view[31]), want, str(view[28:32]))
        # The default is the mesh answer again, so a part's own vertex alpha still clips.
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
        ndf = _fake.brick_voxel_geometry(cluster=12, lod_error=0.12)
        plain = _fake.brick_voxel_geometry(cluster=13, lod_error=0.12, voxel_ndf=0)
        # Both stay referenced: an entry only counts as its geometry while the object
        # behind ``id(geo)`` is still alive.
        keep = [ndf, plain]
        self.assertEqual(int(renderer.geometry_cache.upload(ndf, ident).voxel_ndf), 1,
                         "the distribution bit was dropped on the way to the GPU")
        self.assertEqual(int(renderer.geometry_cache.upload(plain, ident).voxel_ndf), 0,
                         "a coverage asset arrived as if it stored a distribution")
        del keep


class VoxelGranularityTest(unittest.TestCase):
    """Contract 10.67: what one drawn box of a voxel cluster stands for.

    ``voxel`` is an occupied cell, ``voxel_brick`` is one stored ``PackedBrick`` at its
    own ``origin .. origin + block_max`` range. The class is the CPU half of that claim
    -- the stored range, the aggregation of the cells inside it, and the record the
    compute backend reads -- and the pixel half sits in
    ``test_the_brick_picture_paints_on_both_backends``.
    """

    def setUp(self):
        self.geo = _fake.brick_voxel_geometry(cluster=2, lod_error=0.12)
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
        for bad in ("voxel_cluster", "brick", "cells", 4, "mesh"):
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

    def test_a_cluster_without_brick_rows_refuses_the_brick_unit(self):
        """No invented 4x4x4 and no silent fallback to cells: the shape is reported."""
        import copy

        blind = copy.deepcopy(self.geo)
        blind.brick_origin = np.zeros((0, 3), np.int32)
        blind.brick_extent = np.zeros((0, 3), np.int32)
        with self.assertRaises(ValueError) as caught:
            voxel_module.voxel_units(blind, "voxel_brick")
        message = str(caught.exception)
        self.assertIn("cluster 2", message)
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
        self.assertIn("cluster 2", str(caught.exception))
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
                      "a box with no extent is being inflated instead of painted nothing")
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
    def test_the_cache_holds_both_units_of_one_cluster(self):
        """Switching granularity is an upload of the other shape, and back is a hit."""
        from atreeviewer.render.geometry import GeometryCache

        adapter, device, queue = device_util.get_device()
        cache = GeometryCache(device)
        geo = _fake.brick_voxel_geometry(cluster=31, lod_error=0.12)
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
        item = RenderItem(geo=bricks, node=2, cluster=2)
        low, high = voxel_module.voxel_aabb(geo, "voxel_brick")
        camera = camera_util.fit_view(
            np.array([low, high], np.float32), float(WIDTH) / float(HEIGHT))[:3]
        renderer.set_voxel_granularity("voxel_brick")
        self.assertEqual(renderer.voxel_granularity(), "voxel_brick",
                         "the renderer forgot the unit it was told")
        with self.assertRaises(ValueError):
            renderer.set_voxel_granularity("voxel_cluster")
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
