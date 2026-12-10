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
from atreeviewer.render.geometry import (
    source_surface,  # noqa: E402
    _plane_slot_free,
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
    VERTS_PER_VOXEL,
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
        self.assertEqual(counters["draws"], 0, "counters moved: %s" % counters)
        self.assertEqual(counters["args"][1], 0, "the indirect draw was enabled")
        renderer.set_camera(*_STATE["camera"])
        pixels = offscreen.render_to_array(renderer)
        self.assertGreater(int(coverage(pixels).sum()), 400, "the cluster never came back")
        counters = raster.read_counters()
        self.assertGreater(counters["draws"], 0, str(counters))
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


def _leaf_with_surface_mesh(res):
    """The first node that has both a mesh cluster and a voxel ladder, or skip.

    The transfer needs a leaf: a node drawn as voxels with no mesh of its own to ask. Node
    numbering is asset specific, so the test finds one rather than naming it.
    """
    for node in range(int(res.node_count())):
        try:
            mesh = res.node_mesh_cluster(node)
        except Exception:
            continue
        if mesh is None or int(mesh) < 0:
            continue
        voxels = res.node_voxel_clusters(node)
        if voxels and int(np.asarray(res.geometry(voxels[-1]).positions).reshape(-1, 3).shape[0]) > 200:
            return int(node)
    raise unittest.SkipTest("no leaf node with a mesh and voxels in this asset")


def _asset_materials(res):
    """The material table the app would draw this asset with, two sided flags included.

    The module table is a fake whose rows all say ``two_sided=False``, and the shipped asset's
    leaves are literally named ``TwoSided_Material``. That is not a cosmetic difference: the
    renderer chooses the pipeline per draw from it, so a one sided table draws the mesh with
    ``CullMode.back`` and the comparison scores the voxel field against the front half of a
    surface the application never shows. A single sided fixture is the right thing for a
    material split test and the wrong thing for a ring.
    """
    names = [str(n) for n in (getattr(res, "material_names", None) or [])]
    if not names:
        raise unittest.SkipTest("this asset declares no material names")
    entries = channels.material_entries([{"name": n} for n in names])
    table = _fake.material_table(count=len(entries))
    for row, entry in zip(table.materials, entries):
        row.name = str(entry["name"])
        row.two_sided = bool(entry["double_sided"])
    return table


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
        can show; ``test_a_degenerate_voxel_normal_is_shown_by_its_own_plane`` in
        ``test_render_channels.py`` is the case where the two are deliberately far apart.
        """
        resource = _real_resource()
        renderer = _STATE["renderer"]
        geo = resource.geometry(REAL_VOXEL_CLUSTER)
        colors = np.asarray(geo.colors, np.float32).reshape(-1, 4)
        degenerate = float(np.mean(colors[:, 3] >= 0.21))
        ident = np.eye(4, dtype=np.float32)
        uploaded = renderer.geometry_cache.upload(geo, ident)
        item = RenderItem(geo=uploaded, node=0, cluster=REAL_VOXEL_CLUSTER)
        camera = camera_util.fit_view(uploaded.bounds, float(WIDTH) / float(HEIGHT))[:3]
        self.assertGreater(
            degenerate, 0.05,
            "no voxel of this cluster is degenerate, so nothing here tests that rule",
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
                "  real degenerate %s: degenerate=%.2f overlap=%d delta med %.1f "
                "p95 %.1f max %.1f"
                % (channel, degenerate, int(overlap.sum()), float(np.median(delta)),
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

    def test_a_mesh_transferred_cluster_still_agrees_between_backends(self):
        """What the transfer decides on the CPU, both backends have to draw.

        The signed normal array is computed once during the upload and written into the
        expanded box vertices and into the per voxel records from the same array, which is the
        only reason the two paths can be expected to agree. A difference here means one of them
        packed the attribute off ``geo`` again instead of taking what the transfer produced.
        """
        resource = _real_resource()
        node = _leaf_with_surface_mesh(resource)
        cluster = resource.node_voxel_clusters(node)[-1]
        geo = resource.geometry(cluster)
        mesh = source_surface(resource, node, geo)
        self.assertIsNotNone(mesh, "the leaf node handed back no source surface")
        renderer = _STATE["renderer"]
        ident = np.eye(4, dtype=np.float32)
        item = RenderItem(
            geo=renderer.geometry_cache.upload(geo, ident, mesh=mesh),
            node=node, cluster=cluster,
        )
        camera = camera_util.fit_view(
            item.geo.bounds, float(WIDTH) / float(HEIGHT))[:3]
        frames = {}
        for backend in ("hardware", "compute"):
            frames[backend], _ms = shoot("vertex_normal", backend, items=[item],
                                         camera=camera)
        overlap = coverage(frames["hardware"]) & coverage(frames["compute"])
        self.assertGreater(int(overlap.sum()), 500,
                           str(int(coverage(frames["hardware"]).sum())))
        a = _unit_normals(frames["hardware"][overlap])
        b = _unit_normals(frames["compute"][overlap])
        delta = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", a, b), -1.0, 1.0)))
        print("  transferred cluster %d of node %d: %d pixels, backend delta med %.2f "
              "p95 %.2f" % (cluster, node, int(overlap.sum()), float(np.median(delta)),
                            float(np.percentile(delta, 95))))
        self.assertLessEqual(
            float(np.median(delta)), 1.5,
            "the two backends drew different normals from one transfer",
        )
        self.assertLessEqual(
            float(np.percentile(delta, 95)), 14.0,
            "the two backends disagree by %.2f degrees at the ninety fifth percentile while"
            " the median is %.2f: a small share of pixels draws another direction entirely,"
            " and the share this gate tolerates is the one measured, not one invented here"
            % (float(np.percentile(delta, 95)), float(np.median(delta))),
        )

    def test_a_cluster_with_full_uv_lanes_agrees_between_backends(self):
        """A lane the asset is using cannot be read as a plane.

        The hardware path lends the plane to the ``uv1`` vertex slot, whose third and
        fourth floats are padding, so a cluster that really ships a second uv set leaves
        that slot's last float nonzero only if the pack wrote one. The compute record has
        no padding -- it packs uv sets end to end -- so the same floats hold texture
        coordinates, and reading them as a direction and a flag made one backend light a
        voxel by a normal and the other by a uv: 123 levels on a pixel of the four uv CLI
        fixture, 15.4 LSB of mean across its centre against the 12 that gate allows.

        So the flag is ``normal.w``, which the pack leaves zero unless it wrote a plane,
        and this checks both halves of what that buys: the record still carries the
        asset's own uv where a plane would have gone, and the two backends draw one
        answer.
        """
        cells = [(x, y, 0) for x in range(4) for y in range(4)]
        geo = _fake.brick_voxel_geometry(
            cluster=91, lod_error=0.2, bricks=[((0, 0, 0), cells)]
        )
        geo.normals[:, :] = np.float32([1.0, 0.0, 0.0])
        geo.colors[:, 3] = 1.0
        rows = int(geo.normals.shape[0])
        geo.uv_sets = [
            np.zeros((rows, 2), np.float32),
            np.tile(np.float32([0.9, 0.8]), (rows, 1)),
            np.tile(np.float32([0.7, 1.0]), (rows, 1)),
            np.zeros((rows, 2), np.float32),
        ]
        self.assertFalse(
            _plane_slot_free(geo),
            "the fixture no longer occupies the lanes the plane borrows, so it tests "
            "nothing about reading them",
        )
        records, _side = pack_voxel_records(geo)
        self.assertTrue(
            bool(np.all(records[:, 7] == 0.0)),
            "a cluster with no plane lane still flagged one: normal.w holds %s"
            % records[:3, 7],
        )
        np.testing.assert_allclose(records[:, 18:20], geo.uv_sets[1], rtol=0.0, atol=1e-6)
        np.testing.assert_allclose(records[:, 20:22], geo.uv_sets[2], rtol=0.0, atol=1e-6)
        renderer = _STATE["renderer"]
        item = RenderItem(
            geo=renderer.geometry_cache.upload(geo, np.eye(4, dtype=np.float32)),
            node=91, cluster=91,
        )
        camera = camera_util.fit_view(
            item.geo.bounds, float(WIDTH) / float(HEIGHT))[:3]
        frames = {}
        for backend in ("hardware", "compute"):
            frames[backend], _ms = shoot("vertex_normal", backend, items=[item],
                                         camera=camera)
        overlap = coverage(frames["hardware"]) & coverage(frames["compute"])
        self.assertGreater(int(overlap.sum()), 200,
                           "the two backends barely covered the same pixels")
        a = _unit_normals(frames["hardware"][overlap])
        b = _unit_normals(frames["compute"][overlap])
        delta = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", a, b), -1.0, 1.0)))
        print("  occupied uv lanes, cluster 91: %d pixels, backend delta med %.2f "
              "p95 %.2f" % (int(overlap.sum()), float(np.median(delta)),
                            float(np.percentile(delta, 95))))
        self.assertLessEqual(
            float(np.median(delta)), 2.0,
            "the backends drew %.1f degrees apart on a cluster whose plane lane the asset "
            "is using, so one of them is reading uv data as a normal"
            % float(np.median(delta)),
        )

    def test_the_transfer_pulls_the_voxel_channel_toward_the_mesh_over_a_ring(self):
        """Measured the way the comparison is made in the app: by turning the tree.

        One pose flatters any rule that depends on the view, so this draws a leaf node's mesh
        representation and its voxel ladder around the node and scores the two against each
        other on the vertex normal channel. Four numbers come out of every pose and each of
        them closes off a different way of looking fixed:

        ``error``   the median angle between the two directions at the pixels both drew.
        ``swing``   how much that error moves as the camera goes round. A rule that reads the
                    answer off the eye is exact at the pose it was written for, so this is the
                    gate the single view comparison never had.
        ``turn``    the one rotation that best lines the voxel field up with the mesh's. A
                    normal lane rotated by the wrong matrix -- an inverse transpose missing,
                    part space against assembly space -- shows here and nowhere else, because
                    every per pixel error statistic still reads as ordinary noise.
        ``texture`` the median angle between neighbouring pixels of one picture. A voxel draw
                    of a leaf is a mosaic and the mesh is not, so this is the difference
                    between the two that a human calls the colours not matching even when the
                    average direction is right.

        The scene is the one the app draws: a node contributes a single cluster, the finest of
        its ladder, not every level stacked on top of each other. On the reference asset that
        is 8.2 degrees of median error, 3.0 of swing, a 1.0 degree turn, and a texture 2.05 times
        the mesh's own; the same cluster without the transfer is 48.6, 77.5, 62.3 and 1.35. The
        thresholds sit above the measurement, and the swing threshold far below the number the
        untransferred field produces, which is what makes the four of them a ring rather than a
        single view that flatters whatever rule it was written under. The untransferred field is
        the *smoother* of the two pictures -- turning every voxel toward the eye makes neighbours
        agree -- so the texture ratio is not a gate on the transfer itself; it holds the line at
        what one direction per voxel costs, which is the solid voxels' 90 degree steps rather
        than anything the lane does, and is left with room because a driver that lands texel
        centres differently moves it.
        """
        resource = _real_resource()
        node = _leaf_with_surface_mesh(resource)
        materials = _asset_materials(resource)
        mesh_cluster = int(resource.node_mesh_cluster(node))
        clusters = resource.node_voxel_clusters(node)
        renderer = _STATE["renderer"]
        rec = resource.nodes[node]
        bounds = np.vstack([[float(rec["bounds_min"][i]) for i in range(3)],
                            [float(rec["bounds_max"][i]) for i in range(3)]])
        items = {"mesh": [RenderItem(
            geo=renderer.geometry_cache.upload(
                resource.geometry(mesh_cluster),
                transform_for(resource, node, mesh_cluster).astype(np.float32)),
            node=node, cluster=mesh_cluster)]}
        for tag, use in (("lattice", False), ("transfer", True)):
            cluster = int(clusters[-1])
            geo = resource.geometry(cluster)
            surface = source_surface(resource, node, geo) if use else None
            items[tag] = [RenderItem(
                geo=renderer.geometry_cache.upload(
                    geo, transform_for(resource, node, cluster).astype(np.float32),
                    mesh=surface),
                node=node, cluster=cluster)]

        stats = {}
        for tag in ("lattice", "transfer"):
            rows = []
            for step in range(6):
                t = np.radians(60.0 * step)
                p = np.radians(25.0 if step % 2 == 0 else -15.0)
                camera = camera_util.fit_view(
                    bounds, float(WIDTH) / float(HEIGHT),
                    direction=(np.cos(p) * np.cos(t), np.cos(p) * np.sin(t),
                               np.sin(p)))[:3]
                ref, _ms = shoot("vertex_normal", "hardware", items=items["mesh"],
                                 camera=camera, materials=materials)
                got, _ms = shoot("vertex_normal", "hardware", items=items[tag],
                                 camera=camera, materials=materials)
                both = coverage(ref) & coverage(got)
                union = coverage(ref) | coverage(got)
                self.assertGreater(
                    int(both.sum()), 500,
                    "pose %d left only %d comparable pixels" % (step * 60, int(both.sum())),
                )
                # The two representations of one node have to be drawn over one another, or
                # the angle statistic is comparing a petal with whatever is behind it.
                self.assertGreaterEqual(
                    float(both.sum()) / float(max(int(union.sum()), 1)), 0.45,
                    "pose %d: the mesh drew %d pixels and the voxels %d, and they share only "
                    "%d, so this is not the same ground twice"
                    % (step * 60, int(coverage(ref).sum()), int(coverage(got).sum()),
                       int(both.sum())),
                )
                a = _unit_normals(ref[both])
                b = _unit_normals(got[both])
                err = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", a, b), -1.0, 1.0)))
                rows.append({
                    "med": float(np.median(err)),
                    "over45": float(np.mean(err > 45.0)),
                    "turn": _best_turn(a, b),
                    "voxel": _field_texture(got),
                    "mesh": _field_texture(ref),
                })
            stats[tag] = rows
            print("  %s vs the same cluster's mesh over six poses: %s | median %.1f,"
                  " swing %.1f, over45 %.3f, turn %.1f, texture %.1f against the mesh's %.1f"
                  % (tag, " ".join("%3.0f" % r["med"] for r in rows),
                     float(np.median([r["med"] for r in rows])),
                     max(r["med"] for r in rows) - min(r["med"] for r in rows),
                     float(np.mean([r["over45"] for r in rows])),
                     float(np.median([r["turn"] for r in rows])),
                     float(np.median([r["voxel"] for r in rows])),
                     float(np.median([r["mesh"] for r in rows]))))
        here = float(np.median([r["med"] for r in stats["transfer"]]))
        there = float(np.median([r["med"] for r in stats["lattice"]]))
        self.assertLessEqual(
            here, 20.0,
            "the voxel channel sits %.1f degrees from the mesh it was made from" % here,
        )
        self.assertLess(
            here, there - 5.0,
            "asking the source mesh changed the comparison by only %.1f degrees"
            % (there - here),
        )
        swing = max(r["med"] for r in stats["transfer"]) - min(r["med"] for r in stats["transfer"])
        self.assertLessEqual(
            swing, 18.0,
            "the mismatch moves %.1f degrees as the tree turns, so the answer depends on "
            "where the camera is rather than on the surface" % swing,
        )
        turn = float(np.median([r["turn"] for r in stats["transfer"]]))
        self.assertLessEqual(
            turn, 12.0,
            "one rotation of %.1f degrees lines the whole voxel field up with the mesh, which"
            " is a normal lane transformed differently on the two paths, not a rough surface"
            % turn,
        )
        ratio = float(np.median([r["voxel"] / max(r["mesh"], 1.0e-6)
                                 for r in stats["transfer"]]))
        self.assertLessEqual(
            ratio, 2.6,
            "the voxel picture varies %.1f times as fast from pixel to pixel as the mesh of "
            "the same leaf, so the two read as different colours whatever their mean is"
            % ratio,
        )


def _best_turn(a, b):
    """The angle of the one rotation that best lines ``b`` up with ``a``, in degrees.

    Orthogonal Procrustes over the paired directions: the rotation that maximises the agreement
    between the two fields as whole. A surface can be sampled coarsely and still be the same
    surface, and every per pixel angle statistic calls that noise. A lane transformed by the
    wrong matrix is not noise -- the whole field is the other field turned, and this is the
    only measurement that says so whatever the camera is doing.
    """
    cross = a.T @ b / float(max(a.shape[0], 1))
    left, _values, right = np.linalg.svd(cross)
    mirror = np.sign(np.linalg.det(left @ right))
    rot = left @ np.diag([1.0, 1.0, mirror]) @ right
    return float(np.degrees(np.arccos(np.clip((float(np.trace(rot)) - 1.0) / 2.0,
                                              -1.0, 1.0))))


def _field_texture(pixels):
    """Median angle between neighbouring painted pixels of one normal channel, in degrees.

    How fast a picture changes, measured inside itself. A leaf drawn as a mesh is a smooth
    gradient, and the same leaf drawn as boxes is a mosaic of flat tiles; the two can share a
    mean direction and still look nothing alike, so the texture is the half of the comparison
    an error statistic cannot see.
    """
    painted = coverage(pixels)
    rows = _unit_normals(pixels[..., :3])
    out = []
    for axis in (0, 1):
        first = np.take(rows, np.arange(rows.shape[axis] - 1), axis=axis)
        second = np.take(rows, np.arange(1, rows.shape[axis]), axis=axis)
        shared = np.take(painted, np.arange(painted.shape[axis] - 1), axis=axis)
        shared &= np.take(painted, np.arange(1, painted.shape[axis]), axis=axis)
        if not bool(shared.any()):
            continue
        dot = np.clip(np.einsum("...j,...j->...", first, second), -1.0, 1.0)
        out.append(np.degrees(np.arccos(dot))[shared])
    if not out:
        return 0.0
    return float(np.median(np.concatenate(out)))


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
        reaches the shader where they agree. The knee is the other half of that
        handshake: ``render.voxel.NDF_ISOTROPIC`` picks the voxels a plane is fitted
        for and the shader constant of the same name picks the ones that ignore it, so
        a drift between the pair draws one thing on the CPU and another on the GPU.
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
        knee = re.search(r"const NDF_ISOTROPIC: f32 = ([\d.eE+-]+);", source)
        self.assertIsNotNone(knee, "the shader lost the isotropic knee")
        self.assertEqual(float(knee.group(1)), float(voxel_module.NDF_ISOTROPIC),
                         "the two backends divide the voxels at different anisotropies")

    @gpu
    def test_a_voxel_ndf_reaches_the_record_that_shapes_its_normal(self):
        """Only a builder that wrote a distribution may have an anisotropy byte.

        An asset whose voxel colour lane carries coverage holds the same numbers for a
        different reason, and reading them as anisotropy would veto a plane the
        geometry earned. The header bit separates them, so it has to survive the upload
        and sit on the record the pack reads. The pixels are gated by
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


class VoxelSurfacePlaneTest(unittest.TestCase):
    """``render.voxel.surface_planes`` reads the sheet a lattice lies in, without a camera.

    ``docs/CONTRACT.md`` 10.59. A degenerate voxel stores an axis that lies inside its own
    surface, so the normal is one of the directions at right angles to it and the container
    names none of them. The fit takes the shape of the voxel's neighbourhood as the answer:
    the direction the occupied cells vary least along, searched over the circle perpendicular
    to the stored axis. That is a statement about the geometry, so nothing here needs a
    device and nothing here can depend on where the viewer is standing -- which is the
    property the previous rule lacked and the reason it looked right from one angle only.

    The gates below are the three things the rule has to get right at once: it answers on a
    sheet and a curved branch, it says nothing when the neighbourhood is a blob or when the
    stored axis already is the normal, and it does not touch an isotropic voxel whose axis is
    trustworthy.
    """

    def _voxels(self, cells, axis, aniso=1.0, cluster=70, side=0.1):
        geo = _fake.brick_voxel_geometry(
            cluster=cluster, lod_error=side, bricks=[((0, 0, 0), cells)]
        )
        geo.normals[:, :] = np.asarray(axis, np.float32)
        geo.colors[:, 3] = float(aniso)
        return geo

    def test_a_flat_sheet_fits_to_its_own_normal_exactly(self):
        cells = [(x, y, 0) for x in range(9) for y in range(9)]
        dirs, ok = voxel_module.surface_planes(self._voxels(cells, (1, 0, 0)))
        defined = ok.reshape(-1) >= voxel_module.PLANE_PRESENT
        self.assertEqual(
            int(defined.sum()), len(cells),
            "a one cell sheet lost %d of its voxels" % (len(cells) - int(defined.sum())),
        )
        self.assertTrue(
            bool(np.all(dirs[~defined] == 0.0)), "a refused voxel carries a direction"
        )
        # Every cell of a plane at z constant has no variance along Z at all, so the
        # smallest eigen direction is Z exactly. A loose tolerance here would let a fit
        # that leaned toward the eye through.
        self.assertLess(float(np.max(np.abs(dirs[defined, :2]))), 1.0e-3)
        self.assertLess(float(np.max(np.abs(np.abs(dirs[defined, 2]) - 1.0))), 1.0e-3)
        length = np.linalg.norm(dirs[defined], axis=1)
        self.assertLess(float(np.max(np.abs(length - 1.0))), 1.0e-3, "directions are unit")

    def test_a_curved_branch_fits_to_the_radius_and_not_the_axis(self):
        """A tube of voxels is the stem case, and its normal is radial, not along it."""
        radius, centre = 8.0, 20.0
        ring = []
        for step in range(64):
            a = 2.0 * np.pi * step / 64.0
            cell = (int(round(centre + radius * np.cos(a))),
                    int(round(centre + radius * np.sin(a))))
            if cell not in ring:
                ring.append(cell)
        cells = [(x, y, z) for (x, y) in ring for z in range(6)]
        geo = self._voxels(cells, (0, 0, 1))
        dirs, ok = voxel_module.surface_planes(geo)
        defined = ok.reshape(-1) >= voxel_module.PLANE_PRESENT
        self.assertGreater(
            float(defined.mean()), 0.95,
            "the fit refused %.2f of a tube, which is a branch drawn one colour"
            % (1.0 - float(defined.mean())),
        )
        positions = np.asarray(geo.positions, np.float64) / 0.1
        radial = positions[:, :2] - np.array([centre + 0.5, centre + 0.5])
        radial = np.concatenate(
            [radial / np.maximum(np.linalg.norm(radial, axis=1, keepdims=True), 1.0e-9),
             np.zeros((radial.shape[0], 1))], axis=1)
        # Cells sit on the lattice, so the ring is bumpy by half a cell and the local
        # least variance direction tilts by a few degrees with it. Measured worst tilt is
        # well inside the 90 degrees that the stored axis would give, which is the failure
        # this whole change is about: lighting a stem by its own axis paints it flat.
        agree = np.abs(np.einsum("ij,ij->i", dirs[defined], radial[defined]))
        print("  tube fit: defined %.3f, radial agreement min %.3f median %.3f"
              % (float(defined.mean()), float(agree.min()), float(np.median(agree))))
        self.assertGreater(
            float(np.percentile(agree, 5)), 0.95,
            "a fifth of a tube was lit %.1f degrees off the radius"
            % float(np.degrees(np.arccos(min(float(np.percentile(agree, 5)), 1.0)))),
        )
        self.assertLess(
            float(np.max(np.abs(dirs[defined, 2]))), 0.20,
            "the fit drifted onto the stem axis it was constrained away from"
        )

    def test_a_fit_with_no_sheet_falls_back_to_the_frame_axis(self):
        """Where the neighbourhood has no sheet, the box axis answers instead of nothing.

        The solid cube varies as much along every axis as along any other, so a smallest
        eigen direction exists only by luck of the weights. The second fixture is the case a
        real leaf's isotropic voxels are in: the container stored the surface normal, which
        is perpendicular to the sheet the fit would search, so every direction in that plane
        varies equally and the ratio test refuses it.

        Refusing used to mean the voxel drew with its stored axis, which for a degenerate
        voxel lies in the surface and so shows a line where the mesh shows a face: measured
        across six poses around the shipped node, 71.5 degrees of median disagreement with
        the mesh draw. Snapping to the frame axis at right angles to the stored one brings
        that to 49.8 with the fit and 47.9 on its own, which is why the default changed. On a
        real leaf a third source usually beats both: where the node carries the mesh the voxels
        were sampled from, the direction transfers from it and lands near 34 degrees. These
        fixtures have no mesh beside them, so they exercise the fallback that answers when
        there is not. The two claims stay distinguishable, because the evidence report records
        the fit separately from what ships, and separately again from the trust lane: a box
        frame axis is a direction the shader may light with and a side it may not read, so it
        ships at ``TRUST_LATTICE`` rather than at ``TRUST_MESH``.
        """
        cube = [(x, y, z) for x in range(3) for y in range(3) for z in range(3)]
        report = {}
        geo = self._voxels(cube, (1, 0, 0), cluster=71)
        dirs, ok = voxel_module.surface_planes(geo, report)
        defined = ok.reshape(-1) >= voxel_module.PLANE_PRESENT
        self.assertTrue(bool(defined.all()), "a thin voxel was left with nothing to draw")
        self.assertLess(
            float(report["fit"].reshape(-1).mean()), 0.34,
            "an isotropic block was credited with a fitted sheet: %.2f"
            % float(report["fit"].reshape(-1).mean()),
        )
        self.assertTrue(
            bool(np.all(defined)),
            "the payload lane must not carry a direction the flag denies",
        )
        unit = np.abs(dirs[defined])
        self.assertTrue(
            bool(np.all(unit.max(axis=1) > 0.999) and np.all(unit.min(axis=1) < 1.0e-6)),
            "the fallback is a frame axis, got %s" % str(dirs[defined][:4]),
        )
        # A sheet whose stored axis is already its normal: the search circle is the sheet
        # itself, every direction in it varies equally, and the fit has nothing to say.
        sheet_report = {}
        dirs, ok = voxel_module.surface_planes(
            self._voxels([(x, y, 0) for x in range(9) for y in range(9)], (0, 0, 1),
                         cluster=72),
            sheet_report,
        )
        self.assertLess(
            float(sheet_report["fit"].reshape(-1).mean()), 0.05,
            "a fit with nothing left to choose still claimed %.2f of a sheet"
            % float(sheet_report["fit"].reshape(-1).mean()),
        )
        # Asked not to guess, the same geometry goes back to refusing.
        dirs, ok = voxel_module.surface_planes(
            self._voxels([(x, y, 0) for x in range(9) for y in range(9)], (0, 0, 1),
                         cluster=72),
            thin_fallback="axis",
        )
        self.assertLess(float(ok.reshape(-1).mean()), 0.05)
        self.assertLess(float(np.max(np.abs(dirs[ok.reshape(-1) < voxel_module.PLANE_PRESENT]))),
                        1.0e-6)
        with self.assertRaises(ValueError):
            voxel_module.surface_planes(geo, thin_fallback="nearest")

    def test_an_isotropic_voxel_is_left_out_of_the_fit(self):
        """Below the anisotropy byte's threshold the stored axis is the normal (10.56).

        ``NDF_ISOTROPIC`` divides the trustworthy case from the degenerate one, and fitting
        a neighbourhood to answer a question the container already answered would replace a
        good normal with an inferred one. The geometry here is the flat sheet the first case
        fits exactly, with the byte dropped: the payload has to stay empty.
        """
        cells = [(x, y, 0) for x in range(9) for y in range(9)]
        for aniso in (0.0, 0.20):
            dirs, ok = voxel_module.surface_planes(
                self._voxels(cells, (1, 0, 0), aniso=aniso, cluster=73)
            )
            self.assertEqual(
                float(ok.max()), 0.0,
                "alpha %.2f was treated as degenerate" % aniso,
            )
            self.assertEqual(float(np.abs(dirs).max()), 0.0)

    def test_a_lone_voxel_and_an_empty_cluster_answer_nothing(self):
        """Support is a gate, not a courtesy: one cell has no neighbourhood to fit.

        A single voxel's own delta set is empty, so its covariance is zero and both rows of
        ``cov - low * I`` vanish. That is the same arithmetic as a perfect isotropic ball,
        which is the reason the direction is chosen from whichever row survives rather than
        from a fixed one -- and the reason a fit with no support is refused rather than
        normalised out of a zero vector.
        """
        report = {}
        dirs, ok = voxel_module.surface_planes(
            self._voxels([(0, 0, 0)], (1, 0, 0), cluster=74), report
        )
        # One cell has no neighbourhood, so the fit refuses it; the frame axis still answers,
        # and it answers with the axis the stored direction has least of.
        self.assertEqual(float(report["fit"].reshape(-1).max()), 0.0, str(report["fit"]))
        # It answers at the middle trust step, not the top one: the direction is the frame
        # axis at right angles to the stored one, so its sign is an eigenvector's and the
        # shader still has to turn it toward the eye rather than read a surface from it.
        self.assertEqual(float(ok.reshape(-1).max()), voxel_module.TRUST_LATTICE, str(dirs))
        self.assertLess(float(ok.reshape(-1).max()), voxel_module.TRUST_MESH)
        self.assertGreater(abs(float(dirs.reshape(-1, 3)[0, 1])), 0.999, str(dirs))
        dirs, ok = voxel_module.surface_planes(
            self._voxels([(0, 0, 0)], (1, 0, 0), cluster=74), thin_fallback="axis"
        )
        self.assertEqual(float(ok.reshape(-1).max()), 0.0, str(dirs))
        empty = _fake.brick_voxel_geometry(cluster=75, lod_error=0.1,
                                           bricks=[((0, 0, 0), [(0, 0, 0)])])
        empty.positions = np.zeros((0, 3), np.float32)
        empty.normals = np.zeros((0, 3), np.float32)
        empty.colors = np.zeros((0, 4), np.float32)
        dirs, ok = voxel_module.surface_planes(empty)
        self.assertEqual(dirs.shape, (0, 3))
        self.assertEqual(ok.shape, (0, 1))

    def test_a_mesh_cluster_gets_no_payload(self):
        """The lane is a voxel's; a mesh already has the normal the attribute carries."""
        geo = _fake.cube_geometry(cluster=76)
        self.assertEqual(getattr(geo, "kind", "mesh"), "mesh")
        dirs, ok = voxel_module.surface_planes(geo)
        self.assertEqual(int(ok.reshape(-1).size), int(geo.positions.shape[0]))
        self.assertEqual(float(np.abs(dirs).max()), 0.0)
        self.assertEqual(float(np.abs(ok).max()), 0.0)

    def test_the_reference_asset_yields_a_unit_direction_where_it_answers(self):
        """On shipped data the fit must be defined, finite, and never hand back a long one.

        Cluster 1 of asset D is 475 voxels with 0.73 of them degenerate and 0.73 of the
        whole cluster inside the isotropic byte's threshold at once, so it is the smallest
        real sample that can still regress: a changed weight, a broken cell key aliasing a
        neighbour, or a missing renormalisation after the cluster transform all show up
        here as a direction that is not a direction.
        """
        resource = _real_resource()
        geo = resource.geometry(REAL_VOXEL_CLUSTER)
        dirs, ok = voxel_module.surface_planes(geo)
        colors = np.asarray(geo.colors, np.float32).reshape(-1, 4)
        degenerate = float(np.mean(colors[:, 3] >= voxel_module.NDF_ISOTROPIC))
        defined = ok.reshape(-1) >= voxel_module.PLANE_PRESENT
        print("  reference plane fit: degenerate=%.2f defined=%.2f of %d voxels"
              % (degenerate, float(defined.mean()), int(dirs.shape[0])))
        self.assertGreater(degenerate, 0.05, "no voxel of this cluster is degenerate")
        self.assertGreater(
            float(defined.sum()) / max(degenerate * dirs.shape[0], 1.0), 0.10,
            "the fit answered for almost none of the voxels that need one",
        )
        self.assertTrue(bool(np.all(np.isfinite(dirs))))
        length = np.linalg.norm(dirs[defined], axis=1)
        self.assertLess(float(np.max(np.abs(length - 1.0))), 1.0e-3, str(length[:4]))
        # An isotropic voxel must not be spoken for: the byte says the axis is the normal.
        self.assertEqual(float(ok[colors[:, 3] < voxel_module.NDF_ISOTROPIC].max()), 0.0)


class VoxelMeshTransferTest(unittest.TestCase):
    """The mesh a voxel cluster was made from is asked first, and it settles the sign.

    Every estimate built from the voxel lattice alone is a guess about a surface the container
    only describes as a distribution: the sheet fit reaches 22 degrees but answers a fourth of
    the degenerate voxels, the frame axis snap reaches 52 everywhere, the stored axis is 90 off
    by construction on a degenerate voxel and points into the leaf on two fifths of the solid
    ones. The voxels are samples of a mesh, and a leaf node carries both, so the mesh is asked.
    Six poses around node 11 of the shipped asset: 49.8 degrees of median disagreement with the
    mesh draw becomes 34.0 on the hardware path and 34.3 on the compute one, and the worst pose
    comes down from 60.1 to 45.8. Those figures were read before ``docs/CONTRACT.md`` 10.60
    corrected the angle helper and put one cluster rather than the whole ladder in the frame;
    the ring case in ``VoxelMaterialSplitTest`` carries the numbers that stand today.
    """

    def _sheet(self, side=1.0, span=5, offset=0.3):
        """Two faces of a plane at plus and minus ``offset``, a voxel side apart in xy."""
        centers = np.array([(x, y, 0.0) for x in range(span) for y in range(span)],
                           np.float64)
        cen, nrm = [], []
        for x in range(span):
            for y in range(span):
                for z, n in ((offset, (0.0, 0.0, 1.0)), (-offset, (0.0, 0.0, -1.0))):
                    cen.append((x + 0.5, y + 0.5, z))
                    nrm.append(n)
        return centers, side, np.array(cen, np.float64), np.array(nrm, np.float64)

    def test_a_tie_between_two_faces_settles_no_side(self):
        """Which way a sheet faces is only the mesh's answer when the mesh holds one face.

        A leaf modelled as a closed solid has a front and a back about seven tenths of a voxel side
        apart, and the nearest triangle flips between them from voxel to voxel. The balance lane says
        how lopsided each neighbourhood was, so a tie says so instead of lending a side it chose by a
        fraction of a millimetre (``docs/CONTRACT.md`` 10.62).
        """
        centers, side, cen, nrm = self._sheet()
        ev = {}
        _dirs, found = voxel_module.mesh_surfaces(centers, side, cen, nrm, evidence=ev)
        self.assertTrue(bool(found.all()), "a voxel between two faces was answered nothing")
        both = np.asarray(ev["mesh_side"], np.float64).reshape(-1)
        self.assertLess(
            float(both.max()), 0.05,
            "a neighbourhood holding both faces claimed one of them outright: %s"
            % str(both[:4]),
        )
        front = np.asarray(nrm)[:, 2] > 0.0
        one = {}
        _d2, found2 = voxel_module.mesh_surfaces(centers, side, cen[front], nrm[front],
                                                evidence=one)
        self.assertTrue(bool(found2.all()))
        self.assertGreater(
            float(np.asarray(one["mesh_side"], np.float64).reshape(-1)[found2].min()), 0.99,
            "a surface that holds one face was reported as a tie",
        )

    def test_a_tied_voxel_carries_the_lattice_trust_and_a_won_face_the_mesh(self):
        """The graded lane, from both sides of the gate.

        The flag is what stops the shader turning this voxel toward the eye, so a leaf drawn as two
        sheets has to read ``TRUST_LATTICE`` and the same sheet drawn once ``TRUST_MESH``. Both
        cases reach the mesh, so the difference between them is only the balance.
        """
        side = 1.0
        geo = _fake.brick_voxel_geometry(
            cluster=71, lod_error=side,
            bricks=[((0, 0, 0), [(x, y, 0) for x in range(5) for y in range(5)])])
        geo.colors[:, 3] = 1.0
        geo.normals[:, :] = np.array([1.0, 0.0, 0.0], np.float32)
        centers = np.asarray(geo.positions, np.float32).reshape(-1, 3).astype(np.float64)
        cen, nrm = [], []
        for c in centers:
            for z, n in ((0.3 * side, (0.0, 0.0, 1.0)), (-0.3 * side, (0.0, 0.0, -1.0))):
                cen.append((c[0], c[1], c[2] + z))
                nrm.append(n)
        cen = np.array(cen, np.float64)
        nrm = np.array(nrm, np.float64)
        area = np.ones(len(cen), np.float64)
        tied = {}
        _dirs, ok = voxel_module.surface_planes(geo, tied, thin_fallback="box",
                                                mesh=(cen, nrm, area))
        self.assertTrue(bool(np.asarray(tied["mesh_found"]).all()),
                        "the sheet between two faces reached none of its voxels")
        self.assertFalse(bool(np.asarray(tied["mesh_settled"]).any()),
                         "a tie settled a side")
        flat = ok.reshape(int(centers.shape[0]), -1)[:, 0]
        self.assertLess(float(flat.max()), voxel_module.TRUST_MESH,
                        "the shader was told to trust a side the mesh never chose: %s"
                        % str(flat[:4]))
        front = nrm[:, 2] > 0.0
        won = {}
        _dirs2, ok2 = voxel_module.surface_planes(geo, won, thin_fallback="box",
                                                 mesh=(cen[front], nrm[front], area[front]))
        self.assertTrue(bool(np.asarray(won["mesh_settled"]).all()),
                        "the one face a voxel can see did not settle its side")
        self.assertGreaterEqual(
            float(ok2.reshape(int(centers.shape[0]), -1)[:, 0].max()), voxel_module.TRUST_MESH,
            "the face that held the neighbourhood was not trusted with the side",
        )

    def test_the_lane_average_keeps_every_direction_on_its_own_side(self):
        """Averaging the lane across neighbours must not be a way to cross a surface.

        The sign is what the user sees as confetti, and it is settled by the mesh and the gate above.
        This pass only makes the sheet smoother, so it has to leave the hemisphere alone, refuse an
        isolated voxel, and refuse a neighbour that is on another sheet rather than on the same one
        twice.
        """
        cells = [(x, y, 0) for x in range(9) for y in range(9)]
        centers = np.array([(float(x), float(y), 0.0) for x, y, _z in cells], np.float64)
        side = 1.0
        lattice = voxel_module._lattice(None, centers, side)
        self.assertIsNotNone(lattice)
        index = {(int(c[0]), int(c[1])): i for i, c in enumerate(centers)}
        dirs = np.zeros((len(centers), 3), np.float32)
        for i, c in enumerate(centers):
            lean = np.array([0.25 * (c[0] / 8.0 - 0.5), 0.0, 1.0])
            dirs[i] = (lean / np.linalg.norm(lean)).astype(np.float32)
        want = np.arange(len(centers), dtype=np.int64)
        got = voxel_module.shared_planes(centers, want, dirs, lattice, side)
        self.assertEqual(got.shape, dirs.shape)
        dot = np.einsum("ij,ij->i", dirs.astype(np.float64), got.astype(np.float64))
        self.assertGreater(
            float(dot.min()), 0.99,
            "the average carried a direction over a side: %s" % str(dot[:6]),
        )

        def rough(field):
            u = field.astype(np.float64)
            out = []
            for a, b in ((index[(x, y)], index[(x + 1, y)]) for x in range(8) for y in range(9)):
                out.append(float(np.abs(u[a] @ u[b])))
            for a, b in ((index[(x, y)], index[(x, y + 1)]) for x in range(9) for y in range(8)):
                out.append(float(np.abs(u[a] @ u[b])))
            return float(np.median(np.degrees(np.arccos(np.clip(out, -1.0, 1.0)))))

        before = rough(dirs)
        after = rough(got)
        self.assertLessEqual(
            after, before,
            "the average made the sheet rougher: %.1f against %.1f" % (before, after),
        )
        lone = voxel_module.shared_planes(
            np.array([(0.0, 0.0, 0.0)], np.float64), np.array([0], np.int64), dirs[:1],
            voxel_module._lattice(None, np.array([(0.0, 0.0, 0.0)], np.float64), side), side)
        self.assertTrue(bool(np.allclose(lone, dirs[:1], atol=1.0e-6)),
                        "a voxel with no neighbours was given one: %s" % str(lone[0]))
        # Two sheets at right angles: the gate refuses the other one, so each keeps its own line.
        cross = np.array([(0.0, 1.0, 0.0), (0.0, 0.0, 1.0)], np.float32)
        two = np.array([(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)], np.float64)
        held = voxel_module.shared_planes(
            two, np.array([0, 1], np.int64), cross, voxel_module._lattice(None, two, side), side)
        self.assertTrue(
            bool(np.allclose(np.abs(held), np.abs(cross), atol=1.0e-6)),
            "a fold averaged two sheets into one: %s" % str(held),
        )
        empty = voxel_module.shared_planes(centers, np.zeros(0, np.int64), dirs, lattice, side)
        self.assertTrue(bool(np.allclose(empty, dirs)))

    def test_two_faces_of_a_sheet_do_not_cancel(self):
        centers, side, cen, nrm = self._sheet()
        dirs, found = voxel_module.mesh_surfaces(centers, side, cen, nrm)
        self.assertTrue(bool(found.all()), "a voxel on a sheet was answered nothing")
        along = np.abs(dirs @ np.array([0.0, 0.0, 1.0]))
        self.assertGreater(
            float(along.min()), 0.99,
            "the two faces averaged out to the plane instead of through it: %s"
            % str(dirs[:3]),
        )
        self.assertLess(float(np.linalg.norm(dirs, axis=1).max() - 1.0), 1.0e-5)

    def test_a_distant_triangle_is_not_an_answer(self):
        centers, side, cen, nrm = self._sheet()
        away = np.array([(40.0, 40.0, 0.0)])
        dirs, found = voxel_module.mesh_surfaces(away, side, cen, nrm)
        self.assertEqual(int(found.sum()), 0, str(dirs))
        self.assertEqual(float(np.abs(dirs).max()), 0.0)

    def test_an_empty_mesh_answers_nothing_without_raising(self):
        centers, side, _cen, _nrm = self._sheet()
        empty = np.zeros((0, 3), np.float64)
        dirs, found = voxel_module.mesh_surfaces(centers, side, empty, empty)
        self.assertEqual(int(found.sum()), 0)
        self.assertEqual(dirs.shape, (centers.shape[0], 3))

    def test_a_facet_outvotes_the_slivers_along_it(self):
        """Candidates count for the surface they cover, not for being triangles.

        The voxel is one side wide and its neighbourhood holds two triangles: a facet pointing
        through the sheet, and a sliver pointing along it that sits closer than the facet does.
        Counting triangles equally, the sliver wins the average and the voxel is lit 45 degrees
        off the surface it lies in. Counting areas, which is what ``source_surface`` now ships
        beside the centres and the normals, the facet wins and the answer is the sheet.
        """
        centers = np.array([(0.5, 0.5, 0.5)], np.float64)
        cen = np.array([(0.5, 0.5, 0.9), (0.5, 0.5, 0.6)], np.float64)
        nrm = np.array([(0.0, 0.0, 1.0), (1.0, 0.0, 0.0)], np.float64)
        area = np.array([4.0, 0.01], np.float64)
        flat, _found = voxel_module.mesh_surfaces(centers, 1.0, cen, nrm)
        self.assertGreater(
            float(np.abs(flat[0, 0])), 0.60,
            "the unweighted mean did not let the nearer sliver tie the facet: %s"
            % str(flat[0]),
        )
        dirs, found = voxel_module.mesh_surfaces(centers, 1.0, cen, nrm, tri_area=area)
        self.assertTrue(bool(found.all()))
        self.assertGreater(
            float(dirs[0, 2]), 0.999,
            "a triangle a hundred times smaller than the facet it shares a voxel with still "
            "won the average: %s" % str(dirs[0]),
        )
        self.assertLess(float(np.abs(dirs[0, 0])), 0.01)
        # A surface handed over without the lane is averaged as it always was, so the third
        # element stays optional for every caller that has not been updated.
        same = voxel_module.mesh_surfaces(centers, 1.0, cen, nrm, tri_area=None)
        self.assertTrue(bool(np.allclose(same[0], flat, atol=1.0e-6)))

    def test_signed_axes_flips_only_the_inward_ones_it_was_shown(self):
        side = 0.1
        geo = _fake.brick_voxel_geometry(
            cluster=80, lod_error=side,
            bricks=[((0, 0, 0), [(x, y, 0) for x in range(3) for y in range(3)])])
        count = int(geo.normals.shape[0])
        geo.normals[:, :] = np.array([0.0, 0.0, -1.0], np.float32)
        geo.colors[:, 3] = 0.0
        ref = np.zeros((count, 3), np.float32)
        ref[:, 2] = 1.0
        found = np.ones(count, bool)
        signed = voxel_module.signed_axes(geo, ref, found)
        self.assertIsNotNone(signed, "an inward axis was left alone")
        self.assertGreater(float(signed[:, 2].min()), 0.99)
        self.assertLess(float(np.asarray(geo.normals)[:, 2].max()), -0.99,
                        "the caller's geometry was rewritten")
        same = voxel_module.signed_axes(geo, -ref, found)
        self.assertIsNone(same, "nothing to flip still produced an array")
        # A degenerate voxel's axis lies in the surface, so its dot with the normal says
        # nothing about which way it faces and must be left as the file has it.
        geo.colors[:, 3] = 1.0
        self.assertIsNone(voxel_module.signed_axes(geo, ref, found))
        self.assertIsNone(voxel_module.signed_axes(geo, None, None))
        # And the flag it was handed is the mesh's *certainty*, not its reach: an axis facing the
        # way the nearest triangle does, in a neighbourhood the two faces of a leaf tie, keeps the
        # sign the file carries, because the shader turns that voxel by the eye anyway.
        geo.colors[:, 3] = 0.0
        self.assertIsNone(
            voxel_module.signed_axes(geo, ref, np.zeros(count, bool)),
            "an unsettled side was read as the surface's",
        )

    def test_the_reference_asset_transfer_reaches_most_voxels(self):
        res = _real_resource()
        node = _leaf_with_surface_mesh(res)
        cluster = res.node_voxel_clusters(node)[-1]
        mesh = source_surface(res, node, res.geometry(cluster))
        self.assertIsNotNone(mesh, "the leaf node carries no mesh to ask")
        self.assertEqual(
            len(mesh), 3,
            "the source surface stopped carrying the lane the transfer weights itself by",
        )
        self.assertGreater(
            float(np.median(np.asarray(mesh[2], np.float64))), 0.0,
            "the areas lane is all zeros, so every voxel would be answered by nothing",
        )
        geo = res.geometry(cluster)
        centers = np.asarray(geo.positions, np.float32).reshape(-1, 3)
        side = float(geo.voxel_size)
        dirs, found = voxel_module.mesh_surfaces(centers, side, mesh[0], mesh[1],
                                                 tri_area=mesh[2])
        share = float(found.mean())
        self.assertGreater(
            share, 0.75, "the source mesh answered only %.3f of the voxels" % share)
        along = np.abs(dirs[found])
        self.assertGreater(float(np.median(along.max(axis=1))), 0.5,
                           "a transferred normal is not a direction")
        report = {}
        plain, plain_ok = voxel_module.surface_planes(geo, report)
        filled, filled_ok = voxel_module.surface_planes(geo, None, mesh=mesh)
        self.assertGreaterEqual(
            float((filled_ok.reshape(-1) >= voxel_module.PLANE_PRESENT).sum()),
            float((plain_ok.reshape(-1) >= voxel_module.PLANE_PRESENT).sum()),
            "handing over the mesh lost voxels rather than gaining them",
        )
        self.assertGreaterEqual(
            float(report["transfer"].reshape(-1).sum()), 0.0,
            "the evidence report must record the transfer")

    def test_source_surface_refuses_what_cannot_answer(self):
        res = _real_resource()
        node = _leaf_with_surface_mesh(res)
        mesh_cluster = res.node_mesh_cluster(node)
        voxels = res.node_voxel_clusters(node)[-1]
        self.assertIsNone(
            source_surface(res, node, res.geometry(mesh_cluster)),
            "a mesh cluster has no surface to be handed its own triangles",
        )
        self.assertIsNone(source_surface(None, node, res.geometry(voxels)))
        self.assertIsNone(source_surface(res, None, res.geometry(voxels)))
        stranger = _fake.brick_voxel_geometry(
            cluster=81, lod_error=0.1, bricks=[((0, 0, 0), [(0, 0, 0)])])
        self.assertIsNone(source_surface(res, 400000, stranger))


if __name__ == "__main__":
    unittest.main(verbosity=2)
