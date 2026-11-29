"""Voxel backend tests for atreeviewer.render (owner: dev2).

Runnable three ways, no pytest:

    python tests/test_render_voxel.py
    python tests/test_render_voxel.py -v
    python -m unittest tests.test_render_voxel

Contract 9.2 gives the voxel path two interchangeable backends: ``boxes``, the CPU
expansion rendered by ``voxel.wgsl``, and ``compute``, the screen cell rasterizer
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
    RenderItem,
    pack_voxel_records,
)
from atreeviewer.render.renderer import ViewerRenderer  # noqa: E402
from atreeviewer.render.voxel import INDICES_PER_VOXEL, voxel_boxes  # noqa: E402
from atreeviewer.render.voxel_compute import (  # noqa: E402
    VoxelComputeRaster,
    aabb_in_frustum,
    frustum_planes,
)

#: Contract 9.2 acceptance limits for the compute versus boxes pair.
MAX_COVERAGE_RATIO = 0.05
MAX_CENTRE_MAD_LSB = 12
#: The channels the consistency matrix walks. ``vertex_tangent`` and
#: ``detailed_normal`` are left out on purpose: the fake voxel cluster carries no
#: tangents and no normal map, so those channels have nothing to agree about.
CONSISTENCY_CHANNELS = (
    "shade", "vertex_normal", "vertex_color", "uv0", "uv1", "base_color",
)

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


def shoot(channel, backend, items=None, camera=None, background=False):
    """Render one frame with the shared renderer and read it back."""
    renderer = _STATE["renderer"]
    renderer.set_background_enabled(background)
    renderer.set_channel(channel)
    renderer.set_camera(*(camera if camera is not None else _STATE["camera"]))
    renderer.set_materials(_STATE["materials"])
    renderer.set_voxel_backend(backend)
    started = time.perf_counter()
    renderer.set_items(list(items if items is not None else [_STATE["voxel_item"]]))
    pixels = offscreen.render_to_array(renderer)
    elapsed = (time.perf_counter() - started) * 1000.0
    renderer.set_voxel_backend("boxes")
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
        # Attribute slots: what the vertex stages interpolate over a box face has to
        # be the record value, because the expansion repeats it per corner.
        self.assertTrue(np.allclose(records[:, 4:7], normals, atol=1.0e-6))

    def test_mesh_clusters_have_no_records(self):
        records, side = pack_voxel_records(_fake.cube_geometry(cluster=1))
        self.assertEqual(records.shape, (0, VOXEL_RECORD_FLOATS))
        self.assertEqual(side, 0.0)

    def test_backend_table_stays_importable_without_a_device(self):
        """channels.voxel_backends() may not need wgpu, so it must not import it."""
        names = channels.voxel_backends()
        self.assertEqual(names[:1], ["boxes"])
        self.assertIn("compute", names, "the compute module exists but is not offered")
        self.assertTrue(hasattr(VoxelComputeRaster, "encode_raster"))


class VoxelComputePixelTest(unittest.TestCase):
    """Contract 9.2 consistency between the two voxel backends."""

    @gpu
    def test_compute_matches_boxes_on_every_channel(self):
        """Same channels, silhouette within tolerance, colours within tolerance.

        The two backends share ``shade_fragment``, so the expectation is stronger
        than the contract asks for: an interior pixel of a voxel is painted from the
        same record the box expansion repeated over its eight corners, which makes
        the colours bit identical. Only the silhouette may differ, because the box
        path rasterizes triangles while this one walks exact rays.
        """
        out = os.path.join(_ROOT, "cache", "shots")
        os.makedirs(out, exist_ok=True)
        rows = []
        for channel in CONSISTENCY_CHANNELS:
            boxes, _ms_a = shoot(channel, "boxes")
            compute, ms_b = shoot(channel, "compute")
            self.assertEqual(boxes.shape, compute.shape)
            a = coverage(boxes)
            b = coverage(compute)
            # Contract 9.2 asks for the same *visible* channel set, which for a
            # backend means "a channel that paints here paints there too".
            self.assertGreater(
                int(a.sum()), 400, "%s painted nothing with boxes" % channel
            )
            self.assertGreater(
                int(b.sum()), 400,
                "%s painted nothing with compute: %s" % (channel, _STATE["renderer"]._raster.notes),
            )
            union = int(np.count_nonzero(a | b))
            xor = int(np.count_nonzero(a ^ b))
            ratio = xor / float(max(1, union))
            mad, samples = centre_half_mad(boxes, compute, a & b)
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
                "  consistency %-14s boxes=%6d compute=%6d xor=%5d "
                "coverage=%.2f%% mad=%.2f LSB frame=%.1f ms"
                % (name, want, got, xor, ratio * 100.0, mad, ms)
            )
        # The two acceptance images the handoff has to name.
        boxes, _ms = shoot("shade", "boxes")
        compute, _ms = shoot("shade", "compute")
        paths = []
        for name, pixels in (("voxel_backend_boxes", boxes),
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
    def test_cell_buffer_is_only_reallocated_on_resize(self):
        """Nine frames at one size, then a new size: exactly two allocations."""
        renderer = _STATE["renderer"]
        renderer.set_voxel_backend("compute")
        renderer.set_items([_STATE["voxel_item"]])
        renderer.set_channel("shade")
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
            renderer.set_voxel_backend("boxes")

    @gpu
    def test_off_axis_cluster_is_culled_and_the_draw_stays_empty(self):
        """Looking away must not rasterize, and the indirect draw stays zero sized."""
        renderer = _STATE["renderer"]
        renderer.set_voxel_backend("compute")
        renderer.set_channel("shade")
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
        self.assertEqual(counters["draws"], 0, "counters moved: %s" % counters)
        self.assertEqual(counters["args"][1], 0, "the indirect draw was enabled")
        renderer.set_camera(*_STATE["camera"])
        pixels = offscreen.render_to_array(renderer)
        self.assertGreater(int(coverage(pixels).sum()), 400, "the cluster never came back")
        counters = raster.read_counters()
        self.assertGreater(counters["draws"], 0, str(counters))
        self.assertEqual(counters["args"][:1], [3], "vertex count is not the triangle")
        renderer.set_voxel_backend("boxes")

    @gpu
    def test_mesh_items_are_unaffected_by_the_backend(self):
        """The switch may only change how voxels are drawn, never mesh."""
        boxes, _ms = shoot("shade", "boxes", items=[_STATE["cube_item"]])
        compute, _ms = shoot("shade", "compute", items=[_STATE["cube_item"]])
        self.assertTrue(
            np.array_equal(boxes, compute),
            "a mesh cluster changed when the voxel backend moved",
        )
        self.assertGreater(int(coverage(boxes).sum()), 1000)

    @gpu
    def test_mixed_scene_keeps_the_mesh_depth_correct(self):
        """Voxels resolved after the mesh must still be occluded by it."""
        items = [_STATE["cube_item"], _STATE["voxel_item"]]
        boxes, _ms = shoot("shade", "boxes", items=items)
        compute, _ms = shoot("shade", "compute", items=items)
        a = coverage(boxes)
        b = coverage(compute)
        ratio = int(np.count_nonzero(a ^ b)) / float(max(1, int(np.count_nonzero(a | b))))
        mad, _n = centre_half_mad(boxes, compute, a & b)
        print("  mixed scene coverage=%.2f%% mad=%.2f LSB" % (ratio * 100.0, mad))
        self.assertLessEqual(ratio, MAX_COVERAGE_RATIO)
        self.assertLessEqual(mad, MAX_CENTRE_MAD_LSB)
        # Half the frame is the cube, which the backend switch must not touch.
        column = WIDTH // 8
        self.assertTrue(
            np.array_equal(boxes[:, column], compute[:, column]),
            "the cube changed colour where no voxel can reach",
        )

    def test_backend_switch_validation(self):
        """An unknown backend is an error, and the getter follows the setter."""
        self.assertEqual(tuple(channels.voxel_backends()), ("boxes", "compute"))
        renderer = _STATE.get("renderer")
        if renderer is None:
            self.skipTest(_STATE.get("skip") or "no renderer")
        self.assertEqual(renderer.voxel_backend(), "boxes", "boxes is the default")
        with self.assertRaises(ValueError):
            renderer.set_voxel_backend("nanite")
        self.assertEqual(renderer.voxel_backend(), "boxes")
        renderer.set_voxel_backend("compute")
        self.assertEqual(renderer.voxel_backend(), "compute")
        renderer.set_voxel_backend("boxes")
        self.assertEqual(renderer.voxel_backend(), "boxes")
        self.assertEqual(renderer.stats()["voxel_backend"], "boxes")


if __name__ == "__main__":
    unittest.main(verbosity=2)
