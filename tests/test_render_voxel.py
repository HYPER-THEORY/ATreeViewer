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

#: Contract 9.2 acceptance limits for the compute versus hardware pair.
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


def shoot(channel, backend, items=None, camera=None, background=False, materials=None):
    """Render one frame with the shared renderer and read it back."""
    renderer = _STATE["renderer"]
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
    return pixels, elapsed


def coverage(pixels):
    """Non background mask of a frame rendered with the background pass off."""
    return pixels[..., 3] > 0


def _interior_pixels(lost, silhouette):
    """Lost pixels that no rasterization edge rule explains.

    A pixel on the boundary of the hardware silhouette can go missing because the two backends
    cover a box by different rules -- the walk owns a rectangle around the projected hexagon,
    the triangles own the hexagon. A pixel with painted neighbours on all four sides cannot: the
    only way to lose it is to hold a cell whose depth was claimed and whose colour never landed,
    which is the failure shape of an unordered or racing publish. Counting these separately is
    what turns "lost pixels" from a tolerance into an attribution.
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


class _StandInRaster:
    """Just enough of ``VoxelComputeRaster`` for :meth:`select` to run without a device.

    ``select`` is the culling and disclosure half of the raster: it reads the boxes, writes
    the visibility counters and appends notes. Nothing in it touches a buffer, so the counts
    a note is built from are testable on a machine with no loader at all.
    """

    def __init__(self):
        self.notes = []
        self._counts = {}
        self._planned = []

    def _note(self, text):
        if text not in self.notes:
            self.notes.append(text)


def _brick_geo(positions, extent, pitch=0.25):
    """A voxel cluster shaped like stored brick rows, with ``extent`` as given.

    ``_fake.brick_voxel_geometry`` derives the extent from occupancy offsets and refuses an
    offset outside the grid a ``PackedBrick`` stores, which is the right rule for a fixture
    that stands in for an asset and the wrong one for a test that wants to ask what the
    shader does with a brick whose extent has collapsed on an axis. This builds the row
    directly.
    """
    count = int(np.asarray(positions).reshape(-1, 3).shape[0])
    return _fake.FakeGeometry(
        cluster=3,
        kind="voxel",
        space="part",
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
        every cluster. The eye test has the same door, and it may not fall back to the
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
        raster = _StandInRaster()
        kept = VoxelComputeRaster.select(raster, jobs, boxes, planes, view=view)
        self.assertEqual(len(kept), 3, "a box inside the near plane was culled away")
        counts = raster._counts
        self.assertEqual(counts["near_plane_ranges"], 2, counts)
        self.assertEqual(counts["eye_ranges"], 1, counts)
        self.assertEqual(counts["near_plane_voxels"], 18, counts)
        self.assertEqual(counts["eye_voxels"], 11, counts)
        self.assertTrue(counts["eye_measured"], counts)
        self.assertEqual(len(raster.notes), 1, raster.notes)
        for phrase in ("declines boxes that reach the eye", "does not clip boxes across",
                       "does not paint them either"):
            self.assertIn(phrase, raster.notes[0])
        self.assertNotIn("hardware path only", raster.notes[0])
        # Without a view the eye counters stay zero and say they were never measured, rather
        # than borrowing the near plane's number.
        raster = _StandInRaster()
        VoxelComputeRaster.select(raster, jobs, boxes, planes)
        self.assertEqual(raster._counts["eye_ranges"], 0, raster._counts)
        self.assertFalse(raster._counts["eye_measured"], raster._counts)
        self.assertEqual(raster._counts["near_plane_ranges"], 2, raster._counts)

    def _job(self, voxels):
        return voxel_compute_module.VoxelJob(
            material_group=None, workgroups=1, voxels=int(voxels),
            params_row=None, material_row=None, node=1, cluster=1)

    def test_the_colour_publish_is_atomic_on_the_branch_where_it_can_race(self):
        """Two workgroups, one pixel, one quantized depth: the tie has to be atomic.

        The publish half of the walk paints a cell whose key it holds, and the key is depth
        alone -- no box index rides in it. A box whose front face is parallel to the image
        plane sits on a single view depth, so two touching bricks (or two ranges, or a
        cluster seen straight on) can answer with the same key for the same pixel, and both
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
        """The head on pose is where the hull bound is tightest, so it is gated.

        ``raster_walk`` skips a pixel whose cell already holds a key nearer than the best this
        footprint can reach. A box with a front face parallel to the image plane sits on one
        view depth, so its pixels answer with the bound itself up to rounding -- close enough
        that an inclusive test in the publish pass discards the voxel that owns the cell and
        leaves the cell holding a depth with no colour. This fixture lands on the far side of
        that rounding, so what is asserted here is that the two dispatches paint the pose the
        hardware path paints, not that the tie was reproduced.
        """
        camera = camera_util.fit_view(
            _STATE["voxels"].bounds, float(WIDTH) / float(HEIGHT),
            direction=(0.0, 0.0, 1.0))[:3]
        hardware, _ms = shoot(NEUTRAL_CHANNEL, "hardware", camera=camera)
        compute, _ms = shoot(NEUTRAL_CHANNEL, "compute", camera=camera)
        a = coverage(hardware)
        b = coverage(compute)
        self.assertGreater(int(a.sum()), 400, "hardware painted nothing head on")
        lost = int(np.count_nonzero(a & ~b))
        self.assertLessEqual(
            lost, int(MAX_COVERAGE_RATIO * max(1, int(a.sum()))),
            "compute lost %d of %d head on pixels: cells the claim pass won and the colour "
            "publish left empty" % (lost, int(a.sum())),
        )
        mad, samples = centre_half_mad(hardware, compute, a & b)
        self.assertLessEqual(
            mad, MAX_CENTRE_MAD_LSB, "head on MAD %s LSB over %d pixels" % (mad, samples))
        print(
            "  head on face: hardware=%d compute=%d lost=%d mad=%.2f LSB"
            % (int(a.sum()), int(b.sum()), lost, mad)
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
            cluster=9, kind="voxel", space="part", lod_error=pitch,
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
        item = RenderItem(geo=uploaded, node=9, cluster=9)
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
    def test_a_camera_inside_a_cluster_declines_every_box_and_says_so(self):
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
        # An eye at the centre of the cluster's box: every range hull contains it, so every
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
        self.assertTrue(visible.get("eye_measured"),
                        "the frame ran the eye test with no view: %s" % visible)
        a = coverage(hardware)
        b = coverage(compute)
        lost = int(np.count_nonzero(a & ~b))
        extra = int(np.count_nonzero(b & ~a))
        print("  camera inside the cluster: hardware=%d compute=%d lost=%d extra=%d "
              "eye_ranges=%d eye_voxels=%d near_plane_ranges=%d"
              % (int(a.sum()), int(b.sum()), lost, extra,
                 visible.get("eye_ranges", -1), visible.get("eye_voxels", -1),
                 visible.get("near_plane_ranges", -1)))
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
              "near_plane_ranges=%d eye_ranges=%d"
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

        Two ways to name the clusters a viewer can see, computed independently in one pose.
        The first is the box the raster really gets: ``voxel_units`` answers a brick's half
        range as ``brick_extent * pitch / 2``, and ``pack_voxel_records`` copies that into the
        record's extent lane, which is the lane ``setup_voxel`` walks. The second is the box
        ``voxel_cull_bounds`` used before the drawn hull was carried: the stored centre span
        grown by half a *cell*, which is the cell rule and not the brick one.

        A single occupied cell at offset ``(3,3,3)`` of a four wide brick puts the centre at
        ``0.35`` and the brick box at ``[0, 0.4]``, so the cull box is short by three cells on
        the low side. The pose here aims a four degree cone at the low part of that brick, so
        the centre box misses it entirely and the brick box is mostly inside it. With the drawn
        hull the cluster is in the job list and paints; with the fallback it is culled and
        paints nothing. Ruling 10.67 measured the shipped assets at zero over-reach per cluster
        because their bricks fill their lattice -- a property of the bake, not a rule, and not
        something a cull may rely on.

        Measured once per granularity, because the two units answer different boxes for one
        cluster: at cell granularity the drawn hull and the inflated centre box are the same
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
        item = RenderItem(geo=brick, node=31, cluster=31)
        try:
            renderer.set_items([])
            before = len(renderer._runtime_notes or ())
            pixels, _ms = shoot(NEUTRAL_CHANNEL, "compute", items=[item], camera=camera)
            visible = renderer._raster.stats()["visible"]
            kept = int(coverage(pixels).sum())
            self.assertEqual(visible["clusters"], 1, visible)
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
              "%d px (clusters %d, culled %d)"
              % (kept, dropped, blind["clusters"], blind["culled"]))
        self.assertGreater(kept, 400, "the brick painted nothing in a cone aimed at it")
        self.assertEqual(blind["clusters"], 0, blind)
        self.assertGreaterEqual(blind["culled"], 1, blind)
        self.assertLess(dropped, kept, "the premature cull cost nothing visible")
        self.assertIn("fell back to a half cell margin",
                      " | ".join(renderer._runtime_notes or ()))
        # The other granularity, same cluster: a cell's box is the centre grown by half an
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
            self.assertEqual(bricks.unit, "voxel_brick", "the entry forgot its unit")
            self.assertEqual(cells.unit, "voxel")
            stats = cache.stats()
            self.assertEqual(stats["entries"], 2, stats)
            again = cache.upload(geo, ident, "voxel")
            self.assertIs(again, cells, "coming back was not a hit")
            self.assertEqual(cache.stats()["uploads"], 2, "a hit allocated buffers")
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
        union = int(np.count_nonzero(a | b))
        ratio = int(np.count_nonzero(a ^ b)) / float(max(1, union))
        mad, samples = centre_half_mad(hardware, compute, a & b)
        self.assertLessEqual(
            ratio, MAX_COVERAGE_RATIO,
            "the two backends disagree on the brick silhouette by %.1f%%" % (ratio * 100.0))
        self.assertLessEqual(mad, MAX_CENTRE_MAD_LSB,
                             "the two backends disagree on brick colour by %s LSB" % mad)
        print("  brick frame: coverage=%.2f%% mad=%.2f LSB over %d px"
              % (ratio * 100.0, mad, samples))
        cell_pixels, _ms = shoot(NEUTRAL_CHANNEL, "hardware",
                                 items=[_STATE["voxel_item"]], camera=camera)
        self.assertLess(
            int(np.count_nonzero(coverage(cell_pixels))), int(a.sum()),
            "the brick picture did not enclose the cell picture it stands for",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
