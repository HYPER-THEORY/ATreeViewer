"""Debug overlay tests for atreeviewer.render (owner: dev2).

Runnable three ways, no pytest:

    python tests/test_render_debug.py
    python tests/test_render_debug.py -v
    python -m unittest tests.test_render_debug

Contract 9.2 freezes the layer list as exactly ``bvh_box``, ``lod_sphere``,
``representation_bounds``, ``mip_label``, ``selection_hull`` and ``voxel_grid_hint``, and
requires ``mip_label`` to draw text from a Pillow generated ASCII 32..126 bitmap
atlas of about 13 px, white, with the accent ``#00E5A0`` for selected nodes. The
atlas and the layer geometry are pure CPU and asserted here without a device; the
pixel class then puts every layer on screen and counts pixels that changed against
a plain frame, so a layer that builds vertices but never rasterizes cannot pass.

Comparing against the plain frame instead of counting raw colour hits is what makes
the assertions stable: scene geometry is allowed to sit near a layer hue, a pixel
that moved to that hue is not.

The GPU cases skip with a reason when wgpu cannot create a device, which keeps the
CPU half of the contract covered on such a machine. ``tests.selftest`` is the place
that must treat an unavailable renderer as a failure.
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

from atreeviewer.render import _fake, camera_util, channels, debug_font
from atreeviewer.render import debug_overlay as overlay_module
from atreeviewer.render import device as device_util
from atreeviewer.render import renderer as renderer_module
from atreeviewer.render.debug_overlay import (
    GRID_MAX_STEPS_PER_AXIS,
    LAYER_COLORS,
    SPHERE_SEGMENTS,
    VERTEX_FLOATS,
    VERTS_PER_GLYPH,
    box_lines,
    build_scene,
    corner_ticks,
    grid_lines,
    nodes_of,
    sphere_lines,
    status_text,
)
from atreeviewer.render.geometry import RenderItem
from atreeviewer.render.renderer import ViewerRenderer

WIDTH, HEIGHT = 320, 200
#: ``rgba8unorm`` rounds the float colour, so an exact hit is a two LSB match.
LSB_TOLERANCE = 2
#: Distance in LSB at which a changed pixel still counts as one layer's own.
FAMILY_TOLERANCE = 24
#: Contract 9.2 asks for about 13 px text; the cell has to stay in that band.
MAX_GLYPH_CELL_HEIGHT = 20
_STATE = {}

LAYER_NAMES = list(channels.debug_layers())
BACKGROUND_COLORS = ((0.741, 0.765, 0.780), (0.173, 0.243, 0.314))
#: Vertices of one selection hull: twelve box edges plus eight corner ticks.
HULL_VERTS = (12 + 8) * 2
#: Measured atlas geometry, so the uv assertions use the real numbers instead of a
#: copy that can drift away from the font module.
ATLAS_WIDTH, ATLAS_HEIGHT, GLYPH_CELL_WIDTH = debug_font.atlas_bytes()[:3]
ATLAS = (float(ATLAS_WIDTH), float(ATLAS_HEIGHT))
CELL = (float(GLYPH_CELL_WIDTH), float(ATLAS_HEIGHT))


class _DrawStub:
    """The five attributes ``build_scene`` reads off a resolved draw record."""

    def __init__(self, node, representation_index, bounds, model, voxel=False, voxel_size=0.0):
        self.node = int(node)
        self.representation_index = int(representation_index)
        self.bounds = bounds
        self.model = model
        self.voxel = bool(voxel)
        self.voxel_size = float(voxel_size)


def _identity():
    return np.eye(4, dtype=np.float32)


def _box(lo=-1.0, hi=1.0):
    return np.array([[lo, lo, lo], [hi, hi, hi]], np.float32)


def _stub_draws(with_voxel=True):
    draws = [_DrawStub(1, 1, _box(-0.8, 0.8), _identity())]
    if with_voxel:
        draws.append(
            _DrawStub(2, 2, _box(-1.0, 1.0), _identity(), voxel=True, voxel_size=0.25)
        )
    return draws


def _scene_layers(name):
    """Mapping with exactly one layer on, which is how the tests isolate a layer."""
    return {key: key == name for key in LAYER_NAMES}


_only = _scene_layers


def _rows(vertices):
    """Reshape a flat vertex stream into ``(vertices, 16)`` rows."""
    return np.asarray(vertices, np.float32).reshape(-1, VERTEX_FLOATS)


def _gaps(values):
    """Successive differences of a sorted list of coordinates."""
    return [b - a for a, b in zip(values, values[1:])]


def _colors(vertices):
    if not vertices:
        return np.zeros((0, 4), np.float32)
    return _rows(vertices)[:, 8:12]


def _match_color(vertices, name):
    want = np.asarray(LAYER_COLORS[name], np.float32)
    have = _colors(vertices)
    if have.size == 0:
        return 0
    return int(np.count_nonzero(np.all(np.abs(have - want) <= 1.0e-3, axis=-1)))


def _color_mask(pixels, rgb, tolerance):
    want = np.asarray(rgb, np.float32)[:3] * 255.0
    have = pixels[..., :3].astype(np.float32)
    return np.all(np.abs(have - want) <= tolerance, axis=-1)


def _layer_pixels(pixels, plain, name, tolerance=FAMILY_TOLERANCE):
    """Pixels that changed against ``plain`` and carry ``name`` colour."""
    changed = np.any(pixels != plain, axis=-1)
    return int(np.count_nonzero(changed & _color_mask(pixels, LAYER_COLORS[name], tolerance)))


def _overlay_mask(pixels, plain):
    """Changed pixels that belong to any layer hue."""
    changed = np.any(pixels != plain, axis=-1)
    mask = np.zeros(pixels.shape[:2], bool)
    for name in LAYER_NAMES:
        mask |= changed & _color_mask(pixels, LAYER_COLORS[name], FAMILY_TOLERANCE)
    return mask


def _iou(first, second):
    both = int(np.count_nonzero(first & second))
    either = int(np.count_nonzero(first | second))
    return 1.0 if either == 0 else both / float(either)


def _without_grid_thinning(notes):
    """Overlay notes minus the ``voxel_grid_hint`` plane-cap disclosure.

    The hint thins its lattice to ``GRID_MAX_STEPS_PER_AXIS`` planes per axis, which is the
    layer working as designed on any representation bigger than that -- so the disclosure travels
    with the layer a person switched on, and the "a healthy asset stays quiet" pins below
    are about complaints.  The thinning note is still asserted where it belongs, in
    :meth:`OverlayGeometryTest.test_a_thinned_grid_says_so`.
    """
    return [note for note in notes or () if "drawn thinner than the lattice" not in note]


def _write_png(path, pixels):
    from PIL import Image

    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    Image.frombytes("RGBA", (pixels.shape[1], pixels.shape[0]), pixels.tobytes()).save(path)


def _gpu(case):
    """Skip a whole GPU test class with a reason when there is no device."""

    @unittest.skipIf(bool(_STATE.get("skip")), "no wgpu device: %s" % _STATE.get("skip"))
    class _Test(case):
        pass

    _Test.__name__ = case.__name__
    _Test.__qualname__ = case.__qualname__
    return _Test


def setUpModule():
    try:
        _adapter, device, _queue = device_util.get_device()
    except Exception as exc:  # pragma: no cover - environment dependent
        _STATE["skip"] = renderer_module.sanitize(str(exc))
        return
    _STATE["skip"] = None
    _STATE["device"] = device
    renderer = ViewerRenderer(device, "rgba8unorm", WIDTH, HEIGHT)
    (cube, voxels), transforms, materials, _flags = _fake.fake_scene()
    cube_geo = renderer.geometry_cache.upload(cube, transforms[0])
    voxel_geo = renderer.geometry_cache.upload(voxels, transforms[1])
    renderer.set_materials(materials)
    renderer.set_items(
        [
            RenderItem(geo=cube_geo, node=1, representation_index=1),
            RenderItem(geo=voxel_geo, node=2, representation_index=2),
        ]
    )
    bounds = _fake.transformed_bounds([cube, voxels], transforms)
    camera = camera_util.fit_view(bounds, WIDTH / HEIGHT)[:3]
    renderer.set_camera(*camera)
    # The background gradient would blend with the glyph coverage. With it off an
    # untouched pixel stays exactly the clear value, which is what makes a changed
    # pixel a reliable overlay signal.
    renderer.set_background_enabled(False)
    renderer.set_debug_source(_fake.node_table())
    _STATE["camera"] = camera
    _STATE["renderer"] = renderer
    _STATE["node_table"] = _STATE["renderer"].debug_source()
    _STATE["shots"] = os.path.join(_ROOT, "cache", "shots")


def tearDownModule():
    real = _STATE.get("real")
    if real is not None:
        real["renderer"].dispose()
    renderer = _STATE.get("renderer")
    if renderer is not None:
        renderer.dispose()
    _STATE.clear()


class DebugFontAtlasTest(unittest.TestCase):
    """The Pillow atlas mip_label draws from, asserted without a device."""

    @classmethod
    def setUpClass(cls):
        cls.width, cls.height, cls.cell_w, cls.data, cls.info = debug_font.atlas_bytes()

    def test_glyph_range_is_printable_ascii(self):
        self.assertEqual(debug_font.FONT_FIRST, 32)
        self.assertEqual(debug_font.FONT_LAST, 126)
        self.assertEqual(debug_font.GLYPH_COUNT, 95)
        self.assertEqual(debug_font.TARGET_PIXEL_HEIGHT, 13)
        self.assertEqual(self.info["glyph_count"], debug_font.GLYPH_COUNT)
        self.assertEqual(self.info["first"], 32)
        self.assertEqual(self.info["last"], 126)
        self.assertEqual(self.info["format"], "r8unorm")

    def test_atlas_bytes_are_deterministic(self):
        other = debug_font.atlas_bytes()
        self.assertEqual(other[0], self.width)
        self.assertEqual(other[1], self.height)
        self.assertEqual(other[2], self.cell_w)
        self.assertEqual(other[3], self.data)

    def test_row_pitch_is_upload_aligned(self):
        # A texture copy needs a multiple of 256 bytes per row and the atlas is one
        # channel, so the padding lives in the width instead of a stride argument.
        self.assertEqual(self.width % debug_font.ROW_ALIGN, 0)
        self.assertEqual(len(self.data), self.width * self.height)
        self.assertGreaterEqual(self.cell_w, 4)
        self.assertLessEqual(self.height, MAX_GLYPH_CELL_HEIGHT)
        self.assertLessEqual(self.info["cell_height"], MAX_GLYPH_CELL_HEIGHT)
        self.assertGreaterEqual(self.info["cell_height"], 9)
        self.assertEqual(self.info["cell_width"], self.cell_w)
        # About 13 px per contract 9.2: the cell is the default font line height, so
        # it never grows past the glyph box it is built from.
        self.assertGreaterEqual(self.info["cell_height"], debug_font.TARGET_PIXEL_HEIGHT)
        self.assertLessEqual(
            self.info["cell_height"],
            debug_font.TARGET_PIXEL_HEIGHT + 2 * debug_font.CELL_PAD + 2,
        )

    def test_every_visible_glyph_has_coverage(self):
        coverage = debug_font.samples_with_coverage(
            self.data, self.width, self.height, self.cell_w
        )
        self.assertEqual(len(coverage), debug_font.GLYPH_COUNT)
        # Cell 0 is the space: deliberately empty, the layout skips it anyway.
        self.assertEqual(coverage[debug_font.glyph_index(" ")], 0)
        blank = []
        for index in range(debug_font.GLYPH_COUNT):
            char = debug_font.glyph_char(index)
            if char != " " and coverage[index] <= 0:
                blank.append(char)
        self.assertEqual(blank, [], "glyph cells with no coverage")
        for char in "MW@~":
            self.assertGreater(
                coverage[debug_font.glyph_index(char)], 8, "%s drew nothing" % char
            )

    def test_index_and_char_round_trip(self):
        for code in range(32, 127):
            char = chr(code)
            self.assertEqual(debug_font.glyph_char(debug_font.glyph_index(char)), char)
        self.assertEqual(debug_font.glyph_index("\t"), 0)
        self.assertEqual(debug_font.glyph_index(chr(9999)), debug_font.GLYPH_COUNT - 1)
        self.assertEqual(debug_font.printable("a\tb"), "a b")
        self.assertEqual(debug_font.text_cells("A A"), [
            debug_font.glyph_index("A"), 0, debug_font.glyph_index("A")
        ])

    def test_layout_skips_blanks_and_splits_lines(self):
        rows = debug_font.layout("A B\nC", self.cell_w)
        self.assertEqual(
            [row[0] for row in rows],
            [
                debug_font.glyph_index("A"),
                debug_font.glyph_index("B"),
                debug_font.glyph_index("C"),
            ],
        )
        self.assertEqual([row[1] for row in rows], [0, 2 * self.cell_w, 0])
        self.assertEqual(rows[0][2], 0)
        self.assertGreater(rows[2][2], 0)
        self.assertEqual(debug_font.layout("  ", self.cell_w), [])
        width, height = debug_font.text_size("AB\nCD", self.cell_w, self.height)
        self.assertEqual(width, 2 * self.cell_w)
        self.assertEqual(height, 2 * self.height)

    def test_load_or_build_equals_generated_atlas(self):
        width, height, cell_w, data, info = debug_font.load_or_build(
            None, save_when_missing=False
        )
        self.assertEqual((width, height, cell_w), (self.width, self.height, self.cell_w))
        self.assertEqual(data, self.data)
        self.assertIn(info["loaded_from"], ("file", "generated"))
        self.assertEqual(info["cell_width"], self.cell_w)

    def test_load_or_build_accepts_only_a_matching_file(self):
        from PIL import Image

        path = os.path.join(_ROOT, "cache", "debug_font_atlas_probe.png")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            Image.frombytes("L", (self.width, self.height), self.data).save(path)
            _w, _h, _c, data, info = debug_font.load_or_build(path)
            self.assertEqual(info["loaded_from"], "file")
            self.assertEqual(data, self.data)
            # Same geometry, wrong pixels: a stale cache must not shift the cells.
            damaged = bytes((value + 1) % 256 for value in self.data[:32]) + self.data[32:]
            Image.frombytes("L", (self.width, self.height), damaged).save(path)
            _w, _h, _c, data, info = debug_font.load_or_build(
                path, save_when_missing=False
            )
            self.assertEqual(info["loaded_from"], "generated")
            self.assertEqual(data, self.data)
        finally:
            if os.path.isfile(path):
                os.remove(path)


class OverlayGeometryTest(unittest.TestCase):
    """Layer geometry and palette, asserted without a device."""

    @classmethod
    def setUpClass(cls):
        cls.table = _fake.node_table()
        cls.draws = _stub_draws()

    def test_palette_covers_the_contract_layers(self):
        self.assertEqual(sorted(LAYER_COLORS), sorted(LAYER_NAMES))
        self.assertEqual(
            LAYER_NAMES,
            [
                "bvh_box",
                "lod_sphere",
                "representation_bounds",
                "mip_label",
                "selection_hull",
                "voxel_grid_hint",
            ],
        )
        seen = set()
        for name in LAYER_NAMES:
            color = LAYER_COLORS[name]
            self.assertEqual(len(color), 4)
            self.assertEqual(color[3], 1.0)
            for value in color:
                self.assertGreaterEqual(value, 0.0)
                self.assertLessEqual(value, 1.0)
            seen.add(tuple(color[:3]))
        self.assertEqual(len(seen), len(LAYER_NAMES), "two layers share one colour")
        for color in seen:
            for back in BACKGROUND_COLORS:
                distance = max(abs(a - b) for a, b in zip(color, back))
                self.assertGreater(
                    distance, 0.08, "%s collides with the background" % (color,)
                )

    def test_selection_hull_uses_the_contract_accent(self):
        self.assertEqual(tuple(LAYER_COLORS["selection_hull"][:3]), channels.ACCENT_RGB)
        self.assertEqual(channels.ACCENT_RGB, (0.0, 229.0 / 255.0, 160.0 / 255.0))

    def test_box_and_tick_and_sphere_vertex_counts(self):
        # The builders return vertices and a line is two vertices, so twelve edges
        # are twenty four rows. Confusing the two units is the usual way an overlay
        # buffer capacity ends up wrong.
        box = _box(-1.0, 1.0)
        for name in LAYER_NAMES:
            out = []
            added = box_lines(out, box, LAYER_COLORS[name])
            self.assertEqual(added, 12 * 2)
            self.assertEqual(len(out), added * VERTEX_FLOATS)
            self.assertEqual(_match_color(out, name), added)
            before = len(out)
            ticks = corner_ticks(out, box, LAYER_COLORS[name])
            self.assertEqual(ticks, 8 * 2)
            self.assertEqual(len(out) - before, ticks * VERTEX_FLOATS)
            self.assertEqual(added + ticks, HULL_VERTS, "one hull is not box plus ticks")
            rows = _rows(out[before:])
            # A tick has to leave the corner it starts from, and both endpoints of a
            # box edge stay on the box.
            ends = np.abs(rows[0::2, 4:7] - rows[1::2, 4:7]).sum(axis=-1)
            self.assertTrue(np.all(ends > 1.0e-3), "zero length tick")
        out = []
        verts = sphere_lines(out, (0.0, 0.0, 0.0, 1.0), LAYER_COLORS["lod_sphere"])
        self.assertEqual(verts, 3 * SPHERE_SEGMENTS * 2)
        self.assertEqual(
            _match_color(out, "lod_sphere"), verts, "sphere colour is not lod_sphere"
        )
        self.assertEqual(sphere_lines([], (0.0, 0.0, 0.0, 0.0), (1, 1, 1, 1)), 0)
        self.assertEqual(sphere_lines([], (0, 0, 0), (1, 1, 1, 1)), 0)

    def test_grid_lines_are_bounded_and_axis_aligned(self):
        out = []
        verts = grid_lines(out, _box(-2.0, 2.0), 0.01, LAYER_COLORS["voxel_grid_hint"])
        # Per line direction: at most max_steps + 1 positions on the near axis, each
        # drawn on both extremes of the far axis, two vertices per segment.
        cap = 3 * (GRID_MAX_STEPS_PER_AXIS + 1) * 2 * 2
        self.assertLessEqual(verts, cap, "the grid stride ignored the step cap")
        self.assertEqual(verts, cap, "a coarse grid should still reach the cap")
        self.assertGreater(verts, 0)
        rows = _rows(out)
        for index in range(0, len(rows), 2):
            first, second = rows[index][4:7], rows[index + 1][4:7]
            changed = int(np.count_nonzero(np.abs(first - second) > 1.0e-5))
            self.assertEqual(changed, 1, "grid segment is not axis aligned")
        self.assertEqual(grid_lines([], _box(-1.0, 1.0), 0.0, (1, 1, 1, 1)), 0)

    def test_the_grid_sits_on_the_voxel_faces_not_the_centers(self):
        """``bounds`` is the AABB of voxel centers, so the lattice starts half a pitch out.

        ``core.resource`` fills the representation bounds from the centers and the renderer expands
        each one by half an edge, so a plane drawn on the reported minimum crosses the middle
        of the outermost cubes rather than bounding them.
        """
        pitch = 0.5
        out = []
        grid_lines(out, _box(-1.0, 1.0), pitch, LAYER_COLORS["voxel_grid_hint"])
        rows = _rows(out)[:, 4:7]
        for axis in range(3):
            planes = sorted(set(float(value) for value in rows[:, axis]))
            self.assertAlmostEqual(min(planes), -1.0 - 0.5 * pitch, places=5,
                                   msg="axis %d first plane" % axis)
            self.assertAlmostEqual(max(planes), 1.0 + 0.5 * pitch, places=5,
                                   msg="axis %d last plane" % axis)
            # Every coordinate is a cube face: half a pitch out from a stored center.  The
            # stepped axis differs per line direction, so the count is not asserted here --
            # what is asserted is that no plane lands on a center plane any more.
            for value in planes:
                self.assertAlmostEqual(
                    (value + 1.0 - 0.5 * pitch) % pitch, 0.0, places=5,
                    msg="axis %d plane %r off the lattice" % (axis, value))
                self.assertNotAlmostEqual(
                    (value + 1.0) % pitch, 0.0, places=5,
                    msg="axis %d plane %r is a center plane" % (axis, value))
        stepped = sorted(set(float(v) for v in rows[:, 0]))
        self.assertEqual(len(stepped), 6, "x should carry six faces: %s" % stepped)

    def test_a_thinned_grid_says_so(self):
        """A cap is only honest while the picture says it is a cap."""
        out = []
        thinned = []
        grid_lines(out, _box(-2.0, 2.0), 0.01, LAYER_COLORS["voxel_grid_hint"],
                   thinned=thinned)
        self.assertEqual(len(thinned), 3, thinned)
        for axis, kept, total in thinned:
            self.assertIn(axis, "xyz")
            self.assertEqual(kept, GRID_MAX_STEPS_PER_AXIS + 1, axis)
            self.assertGreater(total, kept, "%s reported thinning it did not do" % axis)
        out = []
        quiet = []
        grid_lines(out, _box(-1.0, 1.0), 0.5, LAYER_COLORS["voxel_grid_hint"],
                   thinned=quiet)
        self.assertEqual(quiet, [], "a whole lattice was reported as thinned")

    def test_the_worst_thinning_is_the_smallest_kept_share(self):
        """One axis kept 3 of 400 planes, another 9 of 20: the first is the worse loss.

        ``voxel_grid_hint`` names "worst K of T planes" in a status line whose every other
        refusal reports the worst case, so the sentence has to mean the largest loss rather
        than the largest numbers.  Choosing by tuple order coincided with that only while
        each thinned axis kept the same count -- which is what ``grid_lines`` does today --
        and the assertion below pins the rule that holds when it does not.
        """
        entries = [("x", 9, 20), ("x", 3, 400)]
        self.assertEqual(overlay_module._worst_thinning(entries), ("x", 3, 400), entries)
        self.assertEqual(
            max(entries), ("x", 9, 20),
            "the fixture stopped separating the two readings, so this case proves nothing",
        )
        draws = [
            _DrawStub(1, 1, _box(-2.0, 2.0), _identity(), voxel=True, voxel_size=0.01),
            _DrawStub(2, 2, _box(-1.0, 1.0), _identity(), voxel=True, voxel_size=0.05),
        ]
        thinned = []
        for draw in draws:
            grid_lines([], draw.bounds, draw.voxel_size,
                       LAYER_COLORS["voxel_grid_hint"], thinned=thinned)
        self.assertTrue(thinned, thinned)
        _lines, _labels, notes = build_scene(
            _only("voxel_grid_hint"), draws, source=self.table,
            world_aabb=renderer_module.world_aabb,
        )
        grid = [note for note in notes if note.startswith("voxel_grid_hint:")]
        self.assertEqual(len(grid), 1, notes)
        _axis, kept, total = overlay_module._worst_thinning(thinned)
        self.assertIn("worst %d of %d planes" % (kept, total), grid[0], grid)
        self.assertIn("%d axes" % len(thinned), grid[0], grid)

    def test_the_three_directions_step_three_different_axes(self):
        """A box the hint describes as a lattice has to be latticed along every axis.

        Each line direction holds two axes constant: the plane the lattice is stepped along,
        and the box face the segment runs on. Taking the perpendicular pair in stored order
        instead of rotating it made ``x`` the stepped axis of two directions and left ``z``
        with only its two faces, so the hint drew two lattices in one axis and none in the
        other while still looking like a grid from a distance. The grouping here recovers the
        stepped axis from the geometry alone -- the axis of a direction that takes more than
        two values -- so it does not encode which rotation was chosen, only that the three
        directions cover three different axes.
        """
        out = []
        grid_lines(out, _box(-1.0, 1.0), 0.5, LAYER_COLORS["voxel_grid_hint"])
        rows = _rows(out)[:, 4:7]
        groups = {}
        for index in range(0, len(rows), 2):
            first, second = rows[index], rows[index + 1]
            moved = [int(axis) for axis in range(3)
                     if abs(float(first[axis]) - float(second[axis])) > 1.0e-5]
            self.assertEqual(len(moved), 1, "grid segment is not along one axis")
            groups.setdefault(moved[0], []).append(first)
        self.assertEqual(sorted(groups), [0, 1, 2], "a line direction drew nothing")
        stepped = []
        for direction, segments in sorted(groups.items()):
            rest = [axis for axis in range(3) if axis != direction]
            planes = [sorted(set(float(s[axis]) for s in segments)) for axis in rest]
            index = 0 if len(planes[0]) >= len(planes[1]) else 1
            self.assertEqual(len(planes[index]), 6,
                             "xyz"[direction] + ": %r" % ([len(p) for p in planes],))
            self.assertEqual(len(planes[1 - index]), 2,
                             "xyz"[direction] + ": the face axis is not the two box faces")
            stepped.append(rest[index])
            for gap in _gaps(planes[index]):
                self.assertAlmostEqual(gap, 0.5, places=5,
                                       msg="xyz"[direction] + " lattice is not one pitch apart")
        self.assertEqual(sorted(stepped), [0, 1, 2],
                         "directions stepped the same axes: %s" % stepped)

    def test_a_box_that_is_not_whole_pitches_stays_inside_itself(self):
        """The lattice stops at the last whole pitch; it does not reach for the far face.

        ``voxel_grid_hint`` is a claim about where voxels live, and a plane drawn outside the
        box is a voxel that does not exist. Rounding the plane count instead of flooring it
        put a plane up to half a pitch past the box -- a whole pitch in the reported
        measurement -- and clamping that plane back onto the far face, as an older version of
        the function did, keeps the overshoot honest about the box while breaking the even
        spacing that makes it a lattice. Both failures are pinned: no coordinate leaves the
        grown box, and the stepped planes of each direction are one pitch apart.
        """
        pitch = 0.7
        out = []
        ragged = []
        grid_lines(out, _box(-1.0, 1.0), pitch, LAYER_COLORS["voxel_grid_hint"],
                   ragged=ragged)
        rows = _rows(out)[:, 4:7]
        lo = -1.0 - 0.5 * pitch
        hi = 1.0 + 0.5 * pitch
        for axis in range(3):
            for value in rows[:, axis]:
                self.assertLessEqual(float(value), hi + 1.0e-4,
                                     "axis %d plane %r is outside the box" % (axis, value))
                self.assertGreaterEqual(float(value), lo - 1.0e-4,
                                        "axis %d plane %r is outside the box" % (axis, value))
        groups = {}
        for index in range(0, len(rows), 2):
            first, second = rows[index], rows[index + 1]
            moved = [int(axis) for axis in range(3)
                     if abs(float(first[axis]) - float(second[axis])) > 1.0e-5]
            groups.setdefault(moved[0], []).append(first)
        for direction, segments in groups.items():
            rest = [axis for axis in range(3) if axis != direction]
            planes = [sorted(set(float(s[axis]) for s in segments)) for axis in rest]
            lattice = max(planes, key=len)
            self.assertGreater(len(lattice), 2, "no stepped axis to measure")
            for gap in _gaps(lattice):
                self.assertAlmostEqual(gap, pitch, places=5,
                                       msg="xyz"[direction] + " spacing is not the pitch")
        self.assertEqual(len(ragged), 3, ragged)
        for axis, leftover in ragged:
            self.assertIn(axis, "xyz")
            self.assertGreater(leftover, 0.5, "%s: %r" % (axis, leftover))
            self.assertLess(leftover, 1.0, "%s: %r" % (axis, leftover))

    def test_a_whole_box_reports_no_remainder(self):
        """An asset whose centers do tile its box has nothing to disclose.

        Five cells of half a pitch is a box of two and a half, so the last plane of the
        lattice is the far face and the remainder is float32 noise. Reporting it anyway would
        make the note mean nothing on the assets it is meant to be silent about.
        """
        for bounds, pitch in ((_box(-1.0, 1.0), 0.5), (_box(-2.0, 2.0), 1.0),
                              (_box(3.0, 3.4), 0.2)):
            ragged = []
            grid_lines([], bounds, pitch, LAYER_COLORS["voxel_grid_hint"], ragged=ragged)
            self.assertEqual(ragged, [], "%r at %r" % (bounds.tolist(), pitch))

    def test_transform_moves_the_geometry(self):
        box = _box(-1.0, 1.0)
        lift = camera_util.translate([0.0, -3.0, 0.0])
        out = []
        box_lines(out, box, LAYER_COLORS["bvh_box"])
        plain = _rows(out)[:, 4:7].mean(axis=0)
        out = []
        box_lines(out, box, LAYER_COLORS["bvh_box"], transform=lift)
        moved = _rows(out)[:, 4:7].mean(axis=0)
        self.assertAlmostEqual(float(plain[1]), 0.0, places=4)
        self.assertAlmostEqual(float(moved[1]), -3.0, places=3)

    def test_nodes_of_accepts_the_shapes_callers_hand_over(self):
        table = self.table
        self.assertIs(nodes_of(table), table.nodes)
        self.assertIs(nodes_of(table.nodes), table.nodes)
        self.assertIs(nodes_of({"nodes": table.nodes}), table.nodes)
        self.assertIsNone(nodes_of(None))
        self.assertIsNone(nodes_of(np.zeros((4, 3), np.float32)))
        self.assertIsNone(nodes_of({"other": 1}))

    def test_fake_node_table_matches_core_columns(self):
        names = self.table.nodes.dtype.names
        for column in ("bounds_min", "bounds_max", "lod_sphere", "mip_level"):
            self.assertIn(column, names)
        self.assertEqual(self.table.nodes.shape[0], 3)
        mips = overlay_module.node_mip_levels(self.table)
        self.assertEqual([int(v) for v in mips], [0, 1, 2])
        # A row without the column reports None instead of inventing a level.
        self.assertIsNone(overlay_module.node_mip_levels(_fake.node_table(columns=[])))
        self.assertIsNone(overlay_module.node_mip_levels(None))

    def test_hierarchy_layers_read_the_node_table(self):
        out, rows, notes = overlay_module.hierarchy_lines(
            self.table, _scene_layers("bvh_box")
        )
        self.assertEqual(rows, 3)
        self.assertEqual(notes, [])
        self.assertEqual(_match_color(out, "bvh_box"), len(_rows(out)))
        out, rows, notes = overlay_module.hierarchy_lines(
            self.table, _scene_layers("lod_sphere")
        )
        self.assertEqual((rows, notes), (3, []))
        self.assertEqual(_match_color(out, "lod_sphere"), len(_rows(out)))
        # A table that lost a column says so instead of drawing nothing quietly.
        _v, _r, notes = overlay_module.hierarchy_lines(
            _fake.node_table(columns=["lod_sphere", "mip_level"]),
            _scene_layers("bvh_box"),
        )
        self.assertTrue(any("bounds_min" in note for note in notes), notes)
        _v, _r, notes = overlay_module.hierarchy_lines(
            _fake.node_table(columns=["bounds_min", "bounds_max"]),
            _scene_layers("lod_sphere"),
        )
        self.assertTrue(any("lod_sphere" in note for note in notes), notes)
        _v, _r, notes = overlay_module.hierarchy_lines(None, _scene_layers("bvh_box"))
        self.assertTrue(any("set_debug_source" in note for note in notes), notes)
        _v, used, notes = overlay_module.hierarchy_lines(
            self.table, _scene_layers("bvh_box"), limit=2
        )
        self.assertEqual(used, 2)
        self.assertTrue(any("truncated" in note for note in notes), notes)

    def test_an_empty_draw_list_is_named_by_every_draw_layer(self):
        """Contract 10.20's frame resolves nothing, and 10.3 still wants a statement.

        The three draw driven layers used to be silent with an empty draw list, and
        ``selection_hull`` was worse than silent: it announced "no selection, hulling
        every representation" while hulling nothing, so a note that reads as proof the layer
        ran was a false statement in a report.  A mesh only asset is deliberately not
        covered here -- ``voxel_grid_hint`` has no lattice to draw there and says
        nothing, which :meth:`test_build_scene_skips_mesh_representations_for_the_grid_hint`
        pins.
        """
        for name, phrase in (
            ("representation_bounds", "no resolved draw to bound"),
            ("selection_hull", "no resolved draw to hull"),
            ("voxel_grid_hint", "no resolved draw to grid"),
        ):
            lines, _labels, notes = build_scene(
                _only(name), [], source=self.table,
                world_aabb=renderer_module.world_aabb,
            )
            self.assertEqual(lines, [], name)
            self.assertEqual(
                [note for note in notes if note.startswith(name + ":")],
                ["%s: %s" % (name, phrase)],
                "%s wrote %s" % (name, notes),
            )
        _lines, _labels, notes = build_scene(
            _only("selection_hull"), [], source=self.table,
            world_aabb=renderer_module.world_aabb,
        )
        self.assertFalse(
            any("hulling every representation_index" in note for note in notes), notes
        )
        # Draws that exist but resolve to no box keep the separate, accurate report.
        _lines, _labels, notes = build_scene(
            _only("representation_bounds"), self.draws, source=self.table,
            world_aabb=lambda bounds, model: None,
        )
        self.assertTrue(any("no usable box" in note for note in notes), notes)
        self.assertFalse(any("no resolved draw" in note for note in notes), notes)
        # A selection the table can answer needs no note about an empty scene.
        lines, _labels, notes = build_scene(
            _only("selection_hull"), [], source=self.table, selection=[0],
            world_aabb=renderer_module.world_aabb,
        )
        self.assertEqual(_match_color(lines, "selection_hull"), HULL_VERTS)
        self.assertEqual(notes, [])

    def test_build_scene_isolates_each_layer(self):
        for name in LAYER_NAMES:
            lines, labels, notes = build_scene(
                _scene_layers(name),
                self.draws,
                source=self.table,
                channel="base_color",
                mip=1,
                backend="hardware",
                world_aabb=renderer_module.world_aabb,
            )
            # A layer may only complain about itself, and only selection_hull has a
            # reason to talk with an empty selection: it documents the fallback.
            self.assertTrue(
                all(note.split(":")[0].strip() == name for note in notes),
                "%s wrote another layer's note: %s" % (name, notes),
            )
            if name != "selection_hull":
                self.assertEqual(_without_grid_thinning(notes), [],
                                 "%s complained: %s" % (name, notes))
            else:
                self.assertEqual(len(notes), 1, notes)
            if name == "mip_label":
                self.assertEqual(lines, [])
                self.assertGreater(len(labels), 0)
                continue
            self.assertGreater(len(lines), 0, "%s built no vertices" % name)
            self.assertEqual(labels, [], "%s built glyphs" % name)
            self.assertEqual(len(lines) % VERTEX_FLOATS, 0)
            self.assertEqual(
                _match_color(lines, name),
                len(_rows(lines)),
                "%s mixed colours into the line stream" % name,
            )
            rows = _rows(lines)
            # Line vertices are world anchored and carry no pixel offset.
            self.assertTrue(np.all(rows[:, 7] == 1.0))
            self.assertTrue(np.all(rows[:, 0:4] == 0.0))

    def test_build_scene_without_layers_is_empty(self):
        lines, labels, notes = build_scene(
            {name: False for name in LAYER_NAMES},
            self.draws,
            source=self.table,
            world_aabb=renderer_module.world_aabb,
        )
        self.assertEqual((lines, labels), ([], []))
        self.assertEqual(notes, [])

    def test_build_scene_skips_mesh_representations_for_the_grid_hint(self):
        lines, _labels, notes = build_scene(
            _scene_layers("voxel_grid_hint"),
            _stub_draws(with_voxel=False),
            world_aabb=renderer_module.world_aabb,
        )
        self.assertEqual((lines, notes), ([], []))

    def test_build_scene_reports_unusable_boxes(self):
        no_box = [_DrawStub(5, 5, None, _identity(), voxel=True, voxel_size=0.5)]
        no_pitch = [_DrawStub(5, 5, _box(-1.0, 1.0), _identity(), voxel=True,
                              voxel_size=0.0)]
        for name in ("representation_bounds", "selection_hull", "voxel_grid_hint"):
            _lines, _labels, notes = build_scene(
                _only(name), no_box, world_aabb=renderer_module.world_aabb
            )
            self.assertTrue(
                any("no usable box" in note for note in notes), (name, notes)
            )
        _lines, _labels, notes = build_scene(
            _only("voxel_grid_hint"), no_pitch,
            world_aabb=renderer_module.world_aabb,
        )
        self.assertTrue(any("no voxel pitch" in note for note in notes), notes)
        # A missing box is reported once per distinct representation, so the count is usable.
        _l, _b, notes = build_scene(
            _only("representation_bounds"),
            no_box + [_DrawStub(5, 6, None, _identity(), voxel=True, voxel_size=0.5)],
            world_aabb=renderer_module.world_aabb,
        )
        self.assertTrue(
            any(note.startswith("representation_bounds: 2 draws") for note in notes), notes
        )

    def test_build_scene_deduplicates_one_box_two_draws(self):
        box = _box(-1.0, 1.0)
        single = [_DrawStub(7, 7, box, _identity(), voxel=True, voxel_size=0.5)]
        twice = [single[0], _DrawStub(7, 7, box, _identity(), voxel=True,
                                      voxel_size=0.5)]
        for name in ("representation_bounds", "selection_hull", "mip_label"):
            first, first_labels, _n = build_scene(
                _only(name), single, source=self.table,
                world_aabb=renderer_module.world_aabb,
            )
            second, second_labels, _n = build_scene(
                _only(name), twice, source=self.table,
                world_aabb=renderer_module.world_aabb,
            )
            self.assertEqual(len(first), len(second), name)
            self.assertEqual(len(first_labels), len(second_labels), name)

    def test_selection_narrows_the_hull_and_tints_the_label(self):
        both = {"bvh_box": False, "lod_sphere": False, "representation_bounds": False,
                "mip_label": True, "selection_hull": True, "voxel_grid_hint": False}
        accent = np.asarray(channels.ACCENT_RGB, np.float32)
        lines, labels, notes = build_scene(
            both, self.draws, source=self.table,
            world_aabb=renderer_module.world_aabb,
        )
        self.assertTrue(any("no selection" in note for note in notes), notes)
        # Without a selection every resolved representation is hulled: nodes 1 and 2.
        self.assertEqual(_match_color(lines, "selection_hull"), 2 * HULL_VERTS)
        self.assertEqual(
            int(np.count_nonzero(np.all(np.abs(_colors(labels)[:, :3] - accent) < 1.0e-3, axis=-1))),
            0,
            "accent labels without a selection",
        )
        sel_lines, sel_labels, _notes = build_scene(
            both, self.draws, source=self.table,
            world_aabb=renderer_module.world_aabb, selection=[2],
        )
        # Node 2 owns one representation, and its own node box is added because a pick has
        # to show what it refers to even when the representation box differs from it.
        self.assertEqual(_match_color(sel_lines, "selection_hull"), 2 * HULL_VERTS)
        rows = _colors(sel_labels)
        hits = int(np.count_nonzero(np.all(np.abs(rows[:, :3] - accent) < 1.0e-3, axis=-1)))
        self.assertGreater(hits, 0, "the selected node label is not accent coloured")
        self.assertGreater(
            int(np.count_nonzero(rows[:, 0] > 0.9)), 0, "the other labels lost their white"
        )
        # Labels are never dropped by a selection, only recoloured: the text is the
        # context that makes the accent readable.
        self.assertEqual(len(sel_labels), len(labels))
        # A node with no resolved representation still gets exactly its table box.
        only_zero, _l, notes = build_scene(
            both, self.draws, source=self.table,
            world_aabb=renderer_module.world_aabb, selection=[0],
        )
        self.assertEqual(notes, [], notes)
        self.assertEqual(_match_color(only_zero, "selection_hull"), HULL_VERTS)
        # Selecting everything hulls every representation plus every node box.
        wide, _l, _n = build_scene(
            both, self.draws, source=self.table,
            world_aabb=renderer_module.world_aabb, selection=[1, 2],
        )
        self.assertEqual(_match_color(wide, "selection_hull"), 4 * HULL_VERTS)
        # A selection that matches nothing has to say so, not draw an empty layer.
        _l, _b, notes = build_scene(
            _only("selection_hull"), self.draws, source=self.table,
            world_aabb=renderer_module.world_aabb, selection=[404],
        )
        self.assertTrue(any("404" in note for note in notes), notes)
        # A node that exists only in the table still gets a hull.
        lines, _labels, notes = build_scene(
            _only("selection_hull"), [], source=self.table,
            world_aabb=renderer_module.world_aabb, selection=[0],
        )
        self.assertEqual(notes, [])
        self.assertEqual(_match_color(lines, "selection_hull"), HULL_VERTS)

    def test_label_vertices_follow_the_font_abi(self):
        _lines, labels, _notes = build_scene(
            _scene_layers("mip_label"),
            self.draws,
            source=self.table,
            channel="base_color",
            mip=2,
            backend="compute",
            atlas_size=ATLAS,
            cell=CELL,
            world_aabb=renderer_module.world_aabb,
        )
        self.assertEqual(len(labels) % (VERTEX_FLOATS * VERTS_PER_GLYPH), 0)
        rows = _rows(labels)
        self.assertTrue(np.all(rows[:, 2] <= 1.0) and np.all(rows[:, 2] >= 0.0))
        self.assertTrue(np.all(rows[:, 3] <= 1.0) and np.all(rows[:, 3] >= 0.0))
        # uv x runs from the glyph slot to the slot plus one cell, uv y covers the
        # full cell height, because the atlas is one row tall.
        self.assertTrue(np.all(rows[:, 12] >= 0.0) and np.all(rows[:, 14] <= 1.0))
        self.assertTrue(np.all(rows[:, 14] > rows[:, 12]))
        np.testing.assert_allclose(
            rows[:, 14] - rows[:, 12], CELL[0] / ATLAS[0], rtol=0, atol=1.0e-5,
            err_msg="a glyph samples more or less than one atlas cell",
        )
        self.assertEqual(float(rows[:, 13].max()), 0.0)
        self.assertAlmostEqual(float(rows[:, 15].max()), CELL[1] / ATLAS[1], places=5)
        # Slots are cell aligned, so the atlas never interpolates two glyphs.
        step = CELL[0] / ATLAS[0]
        origins = np.round(rows[:, 12] / step).astype(np.int64)
        np.testing.assert_allclose(rows[:, 12], origins * step, rtol=0, atol=1.0e-5)
        self.assertLessEqual(int(origins.max()), debug_font.GLYPH_COUNT - 1)
        self.assertGreater(int(origins.max()), 0, "every glyph sat in slot zero")
        # The corner status block is screen anchored, the representation labels are world.
        self.assertGreater(int(np.count_nonzero(rows[:, 7] < 0.5)), 0)
        self.assertGreater(int(np.count_nonzero(rows[:, 7] > 0.5)), 0)

    def test_status_text_is_short_ascii(self):
        text = status_text(
            "base_color", 3, "compute",
            {"bvh_box": True, "mip_label": True},
            extra=["x" * 400],
        )
        self.assertTrue(text.isascii())
        self.assertLessEqual(len(text), 255)
        self.assertIn("ch base_color mip 3 vox compute", text.splitlines()[0])
        self.assertIn("debug bvh_box,mip_label", text.splitlines()[1])
        none = status_text("vertex_normal", 0, "hardware", {name: False for name in LAYER_NAMES})
        self.assertIn("debug none", none)

    def test_shader_and_abi_constants(self):
        self.assertEqual(VERTEX_FLOATS, 16)
        self.assertEqual(overlay_module.VERTEX_BYTES, 64)
        self.assertEqual(overlay_module.UNIFORM_FLOATS, 8)
        self.assertEqual(VERTS_PER_GLYPH, 6)
        source = renderer_module.read_shader("debug")
        self.assertTrue(source.isascii())
        for entry in ("vs_lines", "vs_labels", "fs_lines", "fs_labels"):
            self.assertEqual(source.count("fn %s(" % entry), 1, entry)


class OverlayBufferRetirementTest(unittest.TestCase):
    """Growing the overlay's vertex buffer retires the old one, it does not destroy it.

    ``set_content`` runs from ``_refresh_overlay`` inside the frame that needs the new
    geometry, while the submit of the frame before it can still name the buffer being
    replaced. wgpu-native takes a destroyed buffer in a submitted command as a Rust panic
    inside ``wgpuQueueSubmit`` -- no exit code, no Python exception, no handler (the rule
    ``GeometryCache.release``, ``DrawParamsCapacityTest`` and the bucket rotation in
    ``voxel_compute`` all record). Overlay growth used to be the one place in this layer
    that ignored it, and it is the place most likely to hit it: a layer toggle or a new
    selection marks the overlay dirty, and the capacity floor is crossed as soon as the
    scene outgrows 8192 bytes.

    No device: the retirement rule is about which call happens, not about pixels, and a
    buffer that writes down whether it was destroyed answers it exactly.
    """

    CAPACITY_FLOOR = 8192

    class _Buffer(object):
        def __init__(self, size):
            self.size = int(size)
            self.destroyed = False

        def destroy(self):
            self.destroyed = True

    class _Device(object):
        def __init__(self):
            self.buffers = []

        def create_buffer(self, label, size, usage):
            buffer = OverlayBufferRetirementTest._Buffer(size)
            self.buffers.append(buffer)
            return buffer

    class _Queue(object):
        def write_buffer(self, buffer, offset, data):
            pass

    def _overlay(self):
        device = self._Device()
        overlay = overlay_module.DebugOverlay(
            device, self._Queue(), "rgba8unorm", "depth24plus-stencil8", None)
        return device, overlay

    @staticmethod
    def _verts(count):
        return [0.0] * (VERTEX_FLOATS * count)

    def test_growth_retires_the_previous_buffer(self):
        device, overlay = self._overlay()
        # First fill: one buffer, at the floor rather than at the payload size.
        overlay.set_content(self._verts(4), ())
        self.assertEqual(len(device.buffers), 1, device.buffers)
        self.assertEqual(device.buffers[0].size, self.CAPACITY_FLOOR)
        # A payload past the floor takes the growth path.
        overlay.set_content(self._verts(4 * self.CAPACITY_FLOOR // (VERTEX_FLOATS * 4) + 8), ())
        self.assertEqual(len(device.buffers), 2, "the buffer did not grow")
        self.assertGreater(device.buffers[1].size, self.CAPACITY_FLOOR)
        self.assertEqual([buffer.destroyed for buffer in device.buffers], [False, False],
                         "overlay growth destroyed a buffer a submitted frame may still name")
        # And a frame that fits needs no third buffer.
        overlay.set_content(self._verts(4), ())
        self.assertEqual(len(device.buffers), 2, "a shrinking frame reallocated the buffer")

    def test_repeated_growth_never_destroys_in_place(self):
        """The ``needed > capacity`` edge is a per frame event while a scene keeps widening."""
        device, overlay = self._overlay()
        for step in range(1, 6):
            overlay.set_content(self._verts(4 * self.CAPACITY_FLOOR // (VERTEX_FLOATS * 4) * step), ())
        self.assertEqual(len(device.buffers), 5, device.buffers)
        self.assertEqual(sum(1 for buffer in device.buffers if buffer.destroyed), 0,
                         "one retire became one destroy")

    def test_an_explicit_dispose_still_destroys(self):
        """Only the caller's teardown may destroy, and it still does.

        Dropping the growth path's destroy must not turn into "nothing is ever released":
        ``dispose`` runs at a moment the caller controls, which is the same line the
        renderer's own ``dispose`` and ``GeometryCache.release`` are drawn on.
        """
        device, overlay = self._overlay()
        overlay.set_content(self._verts(4), ())
        self.assertEqual(len(device.buffers), 1)
        self.assertFalse(device.buffers[0].destroyed)
        overlay.dispose()
        self.assertTrue(device.buffers[0].destroyed, "dispose stopped releasing")
        self.assertIsNone(overlay._buffer)
        overlay.dispose()
        self.assertEqual(sum(1 for buffer in device.buffers if buffer.destroyed), 1,
                         "the second dispose reached for a buffer that was already gone")


@_gpu
class DebugOverlayPixelTest(unittest.TestCase):
    """One pixel assertion per layer, plus the on/off and rebuild semantics."""

    @classmethod
    def setUpClass(cls):
        cls.renderer = _STATE["renderer"]

    def setUp(self):
        self.plain = self._shoot([])

    def _shoot(self, layers, selection=None, source="keep", background=False):
        renderer = self.renderer
        renderer.set_background_enabled(background)
        renderer.set_debug_source(_STATE["node_table"] if source == "keep" else None)
        renderer.set_debug_selection(selection or [])
        renderer.set_debug_layers(layers)
        renderer.render()
        return renderer.read_pixels()

    def tearDown(self):
        renderer = self.renderer
        renderer.set_debug_layers([])
        renderer.set_debug_selection([])
        renderer.set_debug_source(_STATE["node_table"])
        renderer.set_channel(channels.DEFAULT_CHANNEL)
        renderer.set_voxel_backend("hardware")
        renderer.set_background_enabled(False)
        renderer.resize(WIDTH, HEIGHT)
        renderer.set_camera(*_STATE["camera"])

    def test_plain_frame_carries_no_layer_colour(self):
        for name in LAYER_NAMES:
            self.assertEqual(
                _layer_pixels(self.plain, self.plain, name), 0, name
            )
        self.assertEqual(int(np.count_nonzero(_overlay_mask(self.plain, self.plain))), 0)

    def test_every_layer_paints_only_its_own_colour(self):
        evidence = {}
        for name in LAYER_NAMES:
            pixels = self._shoot([name])
            mine = _layer_pixels(pixels, self.plain, name)
            self.assertGreater(mine, 0, "%s painted nothing" % name)
            for other in LAYER_NAMES:
                if other == name:
                    continue
                self.assertEqual(
                    _layer_pixels(pixels, self.plain, other),
                    0,
                    "%s leaked the %s colour" % (name, other),
                )
            exact = _layer_pixels(pixels, self.plain, name, LSB_TOLERANCE)
            self.assertGreater(exact, 0, "%s never hit its exact colour" % name)
            evidence[name] = (mine, exact)
        for name in LAYER_NAMES:
            print(
                "layer %-15s family %5d px, exact %5d px"
                % (name, evidence[name][0], evidence[name][1])
            )
        _STATE["evidence"] = evidence

    def test_all_layers_on_together(self):
        pixels = self._shoot(LAYER_NAMES)
        mask = _overlay_mask(pixels, self.plain)
        self.assertGreater(int(np.count_nonzero(mask)), 0)
        for name in LAYER_NAMES:
            self.assertGreater(
                _layer_pixels(pixels, self.plain, name), 0, "%s vanished" % name
            )
        total = sum(_layer_pixels(pixels, self.plain, name) for name in LAYER_NAMES)
        self.assertGreaterEqual(int(np.count_nonzero(mask)), total)
        os.makedirs(_STATE["shots"], exist_ok=True)
        for label, frame in (
            ("debug_all_layers.png", pixels),
            ("debug_none.png", self.plain),
        ):
            path = os.path.join(_STATE["shots"], label)
            _write_png(path, frame)
            self.assertTrue(os.path.isfile(path))
            print("wrote %s %dx%d %d bytes" % (path, WIDTH, HEIGHT, os.path.getsize(path)))

    def test_layers_off_restore_the_plain_frame(self):
        painted = self._shoot(LAYER_NAMES)
        self.assertGreater(int(np.count_nonzero(_overlay_mask(painted, self.plain))), 0)
        again = self._shoot([])
        self.assertTrue(
            np.array_equal(self.plain, again), "switching off did not restore the frame"
        )
        renderer = self.renderer
        self.assertEqual(
            renderer.debug_layers(), {name: False for name in LAYER_NAMES}
        )
        self.assertEqual(renderer.stats()["debug_layers"], renderer.debug_layers())
        self.assertFalse(renderer.stats()["overlay"]["enabled"])

    def test_set_debug_layers_forms(self):
        renderer = self.renderer
        renderer.set_debug_layers(["bvh_box", "mip_label"])
        self.assertEqual(
            renderer.debug_layers(),
            {name: name in ("bvh_box", "mip_label") for name in LAYER_NAMES},
        )
        # A mapping patches only the names it lists, which is checkbox behaviour.
        renderer.set_debug_layers({"lod_sphere": True})
        flags = renderer.debug_layers()
        self.assertTrue(flags["lod_sphere"])
        self.assertTrue(flags["bvh_box"])
        renderer.set_debug_layers({"bvh_box": False})
        self.assertFalse(renderer.debug_layers()["bvh_box"])
        self.assertTrue(renderer.debug_layers()["lod_sphere"])
        # An iterable replaces the whole set, which is CLI behaviour.
        renderer.set_debug_layers(["selection_hull"])
        self.assertEqual(
            [n for n in LAYER_NAMES if renderer.debug_layers()[n]], ["selection_hull"]
        )
        renderer.set_debug_layers(None)
        self.assertFalse(any(renderer.debug_layers().values()))
        # Unknown names cannot create a key and are dropped, case folded first. The
        # complete-set reading still applies, so only the known name stays on.
        renderer.set_debug_layers(["nope", "MIP_LABEL"])
        flags = renderer.debug_layers()
        self.assertTrue(flags["mip_label"])
        self.assertFalse(flags["bvh_box"])
        self.assertEqual([n for n in LAYER_NAMES if flags[n]], ["mip_label"])
        # An unrecognised name alone is an empty set, never a silent keep-everything.
        renderer.set_debug_layers(["nope"])
        self.assertFalse(any(renderer.debug_layers().values()))
        self.assertEqual(sorted(flags), sorted(channels.debug_layers()))
        self.assertEqual(sorted(flags), sorted(overlay_module.LAYER_COLORS))

    def test_overlay_rebuilds_only_on_state_change(self):
        renderer = self.renderer
        renderer.set_debug_layers(["mip_label", "representation_bounds"])
        renderer.render()
        rebuilt = renderer.stats()["overlay"]["rebuilt"]
        self.assertGreaterEqual(rebuilt, 1)
        for _ in range(4):
            renderer.render()
        self.assertEqual(
            renderer.stats()["overlay"]["rebuilt"], rebuilt, "per frame rebuild"
        )
        # A camera move changes nothing either: the overlay projects on the GPU, so
        # only the uniform is rewritten. look_at gives the view, keep the projection
        # and put the eye where the new view says it is.
        _old_view, proj, _eye = _STATE["camera"]
        eye = [6.0, 4.0, 8.0]
        renderer.set_camera(camera_util.look_at(eye, [0.0, 0.0, 0.0]), proj, eye)
        renderer.render()
        self.assertEqual(renderer.stats()["overlay"]["rebuilt"], rebuilt)
        renderer.set_channel("vertex_color")
        renderer.render()
        rebuilt += 1
        self.assertEqual(renderer.stats()["overlay"]["rebuilt"], rebuilt)
        renderer.set_debug_selection([1])
        renderer.render()
        rebuilt += 1
        self.assertEqual(renderer.stats()["overlay"]["rebuilt"], rebuilt)
        renderer.set_debug_source(_fake.node_table(half=2.0))
        renderer.render()
        rebuilt += 1
        self.assertEqual(
            renderer.stats()["overlay"]["rebuilt"],
            rebuilt,
            "the overlay rebuilds more often than the state changes",
        )

    def test_mip_label_marks_the_selection_in_the_accent(self):
        renderer = self.renderer
        unselected = self._shoot(["mip_label"], selection=[])
        self.assertEqual(_layer_pixels(unselected, self.plain, "selection_hull"), 0)
        self.assertGreater(_layer_pixels(unselected, self.plain, "mip_label"), 0)
        selected = self._shoot(["mip_label"], selection=[2])
        hits = _layer_pixels(selected, self.plain, "selection_hull")
        self.assertGreater(hits, 0, "no accent coloured selected label")
        self.assertGreater(
            _layer_pixels(selected, self.plain, "mip_label", LSB_TOLERANCE), 0,
            "the unselected labels lost their white",
        )

    def test_missing_node_table_is_reported_not_silent(self):
        renderer = self.renderer
        pixels = self._shoot(["bvh_box", "representation_bounds"], source="none")
        self.assertEqual(_layer_pixels(pixels, self.plain, "bvh_box"), 0)
        self.assertGreater(_layer_pixels(pixels, self.plain, "representation_bounds"), 0)
        notes = renderer.stats()["overlay"]["notes"]
        self.assertTrue(any("set_debug_source" in note for note in notes), notes)
        pixels = self._shoot(["bvh_box"], source="keep")
        self.assertGreater(_layer_pixels(pixels, self.plain, "bvh_box"), 0)
        self.assertEqual(renderer.stats()["overlay"]["errors"], [])

    def test_an_unbuildable_font_atlas_is_reported_not_silent(self):
        """Pillow is the one optional dependency the overlay needs (contract 9.2).

        Contract 10.3 makes a silent layer a failure, so a machine without Pillow has to
        read the reason in the renderer notes rather than watch a toggle that claims to
        be on and draws nothing.  This repository computes no convex hull and never
        imports scipy, so the font atlas is the real optional dependency path the rule
        applies to, and it is asserted here as such.
        """
        from atreeviewer.render import debug_font
        renderer = self.renderer
        original = debug_font.load_or_build

        def refuse(path=None, pixel_height=13, save_when_missing=True):
            raise ImportError("No module named 'PIL'")

        try:
            debug_font.load_or_build = refuse
            renderer._dispose_overlay()  # a fresh overlay has to build the atlas again
            pixels = self._shoot(["mip_label"])
            notes = renderer.stats()["runtime_notes"]
            self.assertTrue(
                any("debug overlay unavailable" in note and "PIL" in note
                    for note in notes),
                notes,
            )
            self.assertEqual(
                _layer_pixels(pixels, self.plain, "mip_label"), 0,
                "the layer painted with its dependency missing",
            )
        finally:
            debug_font.load_or_build = original
        renderer._dispose_overlay()
        restored = self._shoot(["mip_label"])
        self.assertGreater(
            _layer_pixels(restored, self.plain, "mip_label"), 0,
            "the overlay never came back once the dependency was present again",
        )

    def test_the_overlay_lane_empties_when_the_last_layer_goes_off(self):
        """The overlay is a write and a clear, not a scrollback (contract 10.72).

        ``_refresh_overlay`` was the only ``set_notes`` caller and sat inside the branch
        that runs when at least one debug layer is lit, so turning everything off left the
        sentences of the last lit frame in ``fidelity_notes()["overlay"]`` forever.  The
        status line then kept reporting a diagnostic panel for a picture that no longer had
        one, and the log counted notes nobody had re-stated.
        """
        renderer = self.renderer
        self._shoot(["bvh_box", "representation_bounds"], source="none")
        lit = renderer.fidelity_notes()["overlay"]
        self.assertTrue(
            any("set_debug_source" in line for line in lit),
            "the lit frame did not state its refusal, so this case proves nothing: %s" % (lit,),
        )
        self.assertGreater(renderer.stats()["overlay"]["lines"], 0, renderer.stats())
        renderer.set_debug_layers([])
        renderer.render()
        cleared = renderer.fidelity_notes()["overlay"]
        self.assertEqual(cleared, [], "a dark overlay lane kept the lit frame's sentences")
        self.assertEqual(
            renderer.stats()["overlay"]["lines"], 0,
            "the overlay still reported the lines of a scene it no longer drew",
        )
        self.assertIsNotNone(
            renderer._overlay,
            "an empty lane must be the reporter answering for itself, not a missing one",
        )
        # And it is one clear on the edge, not a rebuild every tick: the counter for
        # overlay rebuilds may not climb on frames with nothing to draw on top.
        before = renderer.stats()["overlay"]["rebuilt"]
        renderer.render()
        renderer.render()
        self.assertEqual(renderer.fidelity_notes()["overlay"], [], renderer.fidelity_notes())
        self.assertEqual(
            renderer.stats()["overlay"]["rebuilt"], before,
            "an empty overlay was rebuilt on every frame",
        )

    def test_voxel_backend_does_not_move_the_overlay(self):
        renderer = self.renderer
        renderer.set_debug_layers(LAYER_NAMES)
        renderer.set_voxel_backend("hardware")
        renderer.render()
        hardware = renderer.read_pixels()
        renderer.set_voxel_backend("compute")
        renderer.render()
        compute = renderer.read_pixels()
        first = _overlay_mask(hardware, self.plain)
        second = _overlay_mask(compute, self.plain)
        ratio = _iou(first, second)
        print(
            "overlay backend independence: hardware %d px, compute %d px, iou %.4f"
            % (int(np.count_nonzero(first)), int(np.count_nonzero(second)), ratio)
        )
        self.assertGreater(ratio, 0.95, "the overlay moved with the voxel backend")
        for name in LAYER_NAMES:
            self.assertGreater(_layer_pixels(compute, self.plain, name), 0, name)

    def test_overlay_does_not_disturb_the_geometry(self):
        renderer = self.renderer
        pixels = self._shoot(["bvh_box"])
        geometry = self.plain[..., 3] > 0
        self.assertGreater(int(np.count_nonzero(geometry)), 0)
        touched = _overlay_mask(pixels, self.plain)
        untouched = geometry & ~touched
        self.assertGreater(int(np.count_nonzero(untouched)), 0)
        # Every geometry pixel the overlay did not cover has to be bit identical: the
        # overlay neither writes depth nor blends over anything it does not hit.
        self.assertTrue(
            np.array_equal(self.plain[untouched], pixels[untouched]),
            "the overlay changed geometry it never touched",
        )

    def test_stats_report_the_overlay_and_the_font(self):
        renderer = self.renderer
        renderer.set_debug_layers(["mip_label"])
        renderer.render()
        stats = renderer.stats()["overlay"]
        for key in ("layers", "enabled", "lines", "glyphs", "bytes", "rebuilt",
                    "draws", "atlas", "notes", "errors"):
            self.assertIn(key, stats)
        self.assertTrue(stats["enabled"])
        self.assertGreater(stats["glyphs"], 0)
        self.assertEqual(stats["lines"], 0)
        self.assertGreater(stats["bytes"], 0)
        self.assertGreaterEqual(stats["draws"], 1)
        atlas = stats["atlas"]
        self.assertEqual(atlas["glyph_count"], 95)
        self.assertLessEqual(atlas["cell_height"], MAX_GLYPH_CELL_HEIGHT)
        self.assertIn(atlas["loaded_from"], ("file", "generated"))
        self.assertEqual(stats["errors"], [])
        self.assertEqual(stats["layers"], renderer.debug_layers())
        self.assertEqual(stats["notes"], [])
        # A UI that polls stats on the very first frame must read the same fields,
        # so the idle shape is pinned against the live one instead of a copy.
        off = {name: False for name in LAYER_NAMES}
        idle = overlay_module.idle_stats(off)
        self.assertEqual(sorted(idle), sorted(stats))
        self.assertFalse(idle["enabled"])
        self.assertEqual((idle["lines"], idle["glyphs"], idle["rebuilt"]), (0, 0, 0))
        self.assertEqual(idle["layers"], off)
        on = {name: True for name in LAYER_NAMES}
        self.assertTrue(overlay_module.idle_stats(on)["enabled"])
        self.assertEqual(overlay_module.idle_stats(on)["layers"], on)

    def test_resize_keeps_the_overlay_and_the_cells(self):
        renderer = self.renderer
        pixels = self._shoot(["selection_hull", "mip_label"])
        self.assertGreater(_layer_pixels(pixels, self.plain, "selection_hull"), 0)
        self.assertGreater(_layer_pixels(pixels, self.plain, "mip_label"), 0)
        renderer.resize(208, 144)
        renderer.render()
        small = renderer.read_pixels()
        self.assertEqual(small.shape[:2], (144, 208))
        plain_small = self._shoot([])
        self.assertGreater(_layer_pixels(small, plain_small, "selection_hull"), 0)
        self.assertGreater(_layer_pixels(small, plain_small, "mip_label"), 0)
        renderer.resize(WIDTH, HEIGHT)
        self.assertEqual(renderer.stats()["overlay"]["errors"], [])

    def test_overlay_survives_a_target_format_switch(self):
        renderer = self.renderer
        self._shoot(["bvh_box"])
        self.assertIsNotNone(renderer._overlay)
        renderer.set_target_format("bgra8unorm")
        try:
            # The pipelines captured the old format, so the overlay is dropped and
            # rebuilt instead of drawing into a target it was not compiled for.
            self.assertIsNone(renderer._overlay)
            # The overlay key stays readable while no pipelines exist at all.
            stats = renderer.stats()
            self.assertIn("overlay", stats)
            self.assertEqual(stats["overlay"]["rebuilt"], 0)
            self.assertTrue(stats["overlay"]["enabled"])
            pixels = self._shoot(["bvh_box"])
            self.assertIsNotNone(renderer._overlay)
            self.assertEqual(renderer.stats()["overlay"]["errors"], [])
            self.assertGreater(renderer.stats()["overlay"]["draws"], 0)
            self.assertGreater(int(np.count_nonzero(pixels[..., 3])), 0)
        finally:
            renderer.set_target_format("rgba8unorm")
        pixels = self._shoot(["bvh_box"])
        self.assertGreater(_layer_pixels(pixels, self.plain, "bvh_box"), 0)

    def test_frame_cost_stays_small(self):
        renderer = self.renderer

        def timed(frames):
            started = time.perf_counter()
            for _ in range(frames):
                renderer.render()
            return (time.perf_counter() - started) * 1000.0 / frames

        def best(layers, frames=12):
            scores = []
            for _ in range(2):
                self._shoot(layers)
                scores.append(timed(frames))
            return min(scores)

        plain_ms = best([])
        overlay_ms = best(LAYER_NAMES)
        # Worst case the overlay can add: content rebuilt every single frame, which is
        # exactly what the dirty flag is there to prevent.
        self._shoot(LAYER_NAMES)
        rebuild_ms = []
        for _ in range(12):
            renderer.set_debug_selection([1, 2])
            started = time.perf_counter()
            renderer.render()
            rebuild_ms.append((time.perf_counter() - started) * 1000.0)
        worst_rebuild = min(rebuild_ms)
        # A frame the UI can actually wait for, readback included.
        def timed_shot():
            started = time.perf_counter()
            renderer.render()
            renderer.read_pixels()
            return (time.perf_counter() - started) * 1000.0

        self._shoot([])
        plain_shot = min(timed_shot() for _ in range(3))
        self._shoot(LAYER_NAMES)
        overlay_shot = min(timed_shot() for _ in range(3))
        print(
            "overlay frame cost (320x200, 12 frames, encode and submit): plain "
            "%.2f ms, all layers %.2f ms, delta %.2f ms"
            % (plain_ms, overlay_ms, overlay_ms - plain_ms)
        )
        print(
            "overlay worst case: rebuild every frame %.2f ms, one frame with a "
            "pixel readback plain %.2f ms, all layers %.2f ms"
            % (worst_rebuild, plain_shot, overlay_shot)
        )
        self.assertLess(overlay_ms, 20.0, "an overlay frame is not interactive")
        self.assertLess(overlay_ms - plain_ms, 4.0, "the overlay costs too much")
        self.assertLess(worst_rebuild - plain_ms, 12.0, "a rebuild is too expensive")
        self.assertLess(overlay_shot, 250.0, "a debug frame cannot be read back")


#: Reference asset for the real data overlay evidence. Asset D is the smallest shipped tree,
#: so it is the one this module can load and shoot inside the tier budget. Every node has a
#: default representation, and drawing all of them costs seconds and a buffer the overlay
#: evidence does not need, so only every ``REAL_NODE_STEP`` th one is uploaded -- enough of
#: them that the sample still covers a mesh leaf, a voxel level and node 0's coarse proxy row.
REAL_ASSET = "D"
REAL_NODE_STEP = 6
#: Layers contract section 10 asks to see painted on a real tree.
REAL_REQUIRED_LAYERS = ("bvh_box", "lod_sphere", "representation_bounds", "mip_label")


def _real_state():
    """Load the reference asset into its own renderer, once per module run.

    Raises ``unittest.SkipTest`` when the asset is not on this machine, so the
    synthetic evidence above still runs from a checkout without the trees.
    """
    if _STATE.get("real") is not None:
        return _STATE["real"]
    from tests import harness

    if not harness.has_asset(REAL_ASSET):
        raise unittest.SkipTest(
            "asset %s is not under %s"
            % (REAL_ASSET, harness.assets_dir().replace("\\", "/"))
        )
    from atreeviewer.core.materials import MaterialTable
    from atreeviewer.core.resource import AtreeResource

    started = time.perf_counter()
    resource = AtreeResource.load(harness.asset_file(REAL_ASSET))
    load_ms = (time.perf_counter() - started) * 1000.0
    renderer = ViewerRenderer(_STATE["device"], "rgba8unorm", WIDTH, HEIGHT)
    started = time.perf_counter()
    renderer.set_materials(MaterialTable.from_resource(resource))
    cache = renderer.geometry_cache
    ident = np.eye(4, dtype=np.float32)
    items = []
    nodes = []
    for node in range(resource.node_count()):
        if node % REAL_NODE_STEP:
            continue
        rep = resource.default_representation(node)
        if rep is None:
            continue
        geo = resource.geometry(rep.representation_index)
        # docs/FORMAT.md: a local space mesh needs the instance matrix, an assembly
        # space voxel proxy must not get it a second time.
        matrix = resource.node_transform(node) if geo.space == "local" else ident
        items.append(
            RenderItem(geo=cache.upload(geo, matrix), node=node, representation_index=int(rep.representation_index))
        )
        nodes.append((node, int(rep.representation_index), str(rep.kind)))
    renderer.set_items(items)
    upload_ms = (time.perf_counter() - started) * 1000.0
    bounds = np.array([resource.bounds_min, resource.bounds_max], np.float32)
    camera = camera_util.fit_view(bounds, WIDTH / HEIGHT)[:3]
    renderer.set_camera(*camera)
    renderer.set_background_enabled(False)
    renderer.set_debug_source(resource)
    selection = [nodes[0][0], nodes[len(nodes) // 2][0]]
    renderer.set_debug_selection(selection)
    _STATE["real"] = {
        "renderer": renderer,
        "resource": resource,
        "nodes": nodes,
        "selection": selection,
        "bounds": bounds,
        "camera": camera,
        "load_ms": load_ms,
        "upload_ms": upload_ms,
    }
    return _STATE["real"]


class RealAssetOverlayTest(unittest.TestCase):
    """Overlay evidence on a shipped tree, not a synthetic fixture.

    Three things can only be shown against real data: the node rows of
    ``AtreeResource`` reach the hierarchy layers in the assembly space dev1 writes
    (a fake table that happens to be centred on the origin cannot catch a doubled
    instance matrix), the draw records of a decoded asset give ``voxel_grid_hint`` a
    pitch, so it does not fall back to its "no voxel pitch" note, and the labels of
    ``mip_label`` sit on representations the renderer actually resolved.
    """

    def setUp(self):
        if _STATE.get("skip"):
            self.skipTest("no wgpu device: %s" % _STATE["skip"])
        self.state = _real_state()
        self.renderer = self.state["renderer"]
        self.resource = self.state["resource"]

    def _shoot(self, layers):
        self.renderer.set_debug_layers(layers)
        self.renderer.render()
        return self.renderer.read_pixels()

    def test_every_layer_paints_on_the_real_tree(self):
        plain = self._shoot([])
        self.assertGreater(
            int(np.count_nonzero(plain[..., 3] > 0)), 0, "the asset drew nothing"
        )
        counts = {}
        for name in LAYER_NAMES:
            pixels = self._shoot([name])
            counts[name] = _layer_pixels(pixels, plain, name)
            self.assertGreater(
                counts[name], 0, "%s painted no pixel on the real asset" % name
            )
            notes = self.renderer.stats()["overlay"]["notes"]
            self.assertEqual(_without_grid_thinning(notes), [],
                             "%s notes %s" % (name, notes))
        for name in REAL_REQUIRED_LAYERS:
            self.assertGreater(counts[name], 0, name)
        every = self._shoot(LAYER_NAMES)
        overlay = self.renderer.stats()["overlay"]
        self.assertEqual(_without_grid_thinning(overlay["notes"]), [],
                         overlay["notes"])
        self.assertGreater(overlay["glyphs"], 0, "no mip_label text on a real tree")
        self.assertGreater(overlay["line_vertices"], 0)
        self.assertGreaterEqual(overlay["rebuilt"], len(LAYER_NAMES) + 1)
        evidence = " ".join(
            "%s=%d" % (name, counts[name]) for name in LAYER_NAMES
        )
        print(
            "real asset %s: %d nodes, %d uploaded, %d draws, %d vertices, "
            "load %.1f ms, upload %.1f ms"
            % (
                os.path.basename(self.resource.path or REAL_ASSET),
                self.resource.node_count(),
                len(self.state["nodes"]),
                self.renderer.stats()["draws"],
                self.renderer.stats()["vertices"],
                self.state["load_ms"],
                self.state["upload_ms"],
            )
        )
        print("real asset layer pixels: %s, all layers %d px" % (
            evidence, int(np.count_nonzero(np.any(every != plain, axis=-1)))))
        directory = _STATE["shots"]
        _write_png(os.path.join(directory, "real_asset_plain.png"), plain)
        _write_png(os.path.join(directory, "real_asset_all_layers.png"), every)

    def test_hierarchy_rows_are_drawn_in_assembly_space(self):
        """The instance matrix must not be applied a second time to node rows.

        docs/FORMAT.md fixes ``bounds_min``/``bounds_max``/``lod_sphere`` as assembly
        space. Asset D has 146 leaf nodes whose ``node_transform`` is a real local to
        assembly matrix, so a layer that multiplied the rows by it would push their
        boxes outside the resource bounds, which is exactly what this asserts against.
        """
        layers = {name: name == "bvh_box" for name in LAYER_NAMES}
        out, rows, notes = overlay_module.hierarchy_lines(
            self.resource, layers, LAYER_COLORS
        )
        self.assertEqual(notes, [], notes)
        self.assertEqual(rows, self.resource.node_count())
        verts = _rows(out)
        self.assertEqual(verts.shape[0], rows * 24, "one wire box per node row")
        anchor = verts[:, 4:7]
        lo = np.asarray(self.resource.bounds_min, np.float32)
        hi = np.asarray(self.resource.bounds_max, np.float32)
        self.assertTrue(
            bool(np.all(anchor >= lo - 1e-3)) and bool(np.all(anchor <= hi + 1e-3)),
            "bvh_box left the assembly space bounds: min %s max %s, asset %s..%s"
            % (np.round(anchor.min(axis=0), 4), np.round(anchor.max(axis=0), 4),
               np.round(lo, 4), np.round(hi, 4)),
        )
        # The union of the subtree boxes is the asset bounds, so the layer covers the
        # tree without being pushed outward by an instance matrix.
        np.testing.assert_allclose(anchor.min(axis=0), lo, atol=1e-3)
        np.testing.assert_allclose(anchor.max(axis=0), hi, atol=1e-3)
        # Same rule for the sphere rings, and for the node branch of the hull.
        spheres, used, notes = overlay_module.hierarchy_lines(
            self.resource, {name: name == "lod_sphere" for name in LAYER_NAMES},
            LAYER_COLORS,
        )
        self.assertEqual((used, notes), (rows, []))
        centre = np.asarray(self.resource.nodes["lod_sphere"], np.float32)[:, :3]
        self.assertTrue(
            bool(np.all(centre >= lo)) and bool(np.all(centre <= hi)),
            "lod_sphere centres are not assembly space",
        )
        hull = self._shoot(["selection_hull"])
        self.assertGreater(_layer_pixels(hull, self._shoot([]), "selection_hull"), 0)
        # And the shape level guarantee, with a fake resource that does expose
        # per row transforms: the drawn rows must not move.
        moved = overlay_module.hierarchy_lines(
            _fake.node_table(with_transforms=True),
            layers, LAYER_COLORS,
        )
        plain_rows = overlay_module.hierarchy_lines(
            _fake.node_table(), layers, LAYER_COLORS
        )
        self.assertEqual(moved[0], plain_rows[0], "node rows were transformed twice")

    def test_voxel_grid_hint_finds_a_pitch_in_real_geometry(self):
        """The phase 2 gap: a decoded Geometry carries voxel_size, so the hint draws."""
        draws = [draw for draw in self.renderer._draws if bool(draw.voxel)]
        self.assertGreater(len(draws), 0, "asset D has no voxel representation uploaded")
        pitches = sorted({round(float(draw.voxel_size), 6) for draw in draws})
        self.assertTrue(all(pitch > 0.0 for pitch in pitches), pitches)
        self.assertLess(pitches[0], 1.0, "a tree is not a metre of voxels")
        print(
            "real asset voxel_grid_hint: %d voxel draws, pitch %.4f .. %.4f, %d kinds"
            % (len(draws), pitches[0], pitches[-1], len(pitches))
        )
        pixels = self._shoot(["voxel_grid_hint"])
        stats = self.renderer.stats()["overlay"]
        self.assertEqual(
            [note for note in stats["notes"] if "voxel pitch" in note], [], stats["notes"]
        )
        self.assertGreater(stats["line_vertices"], 0, "the hint built no vertices")
        self.assertGreater(_layer_pixels(pixels, self._shoot([]), "voxel_grid_hint"), 0)

    def test_node_table_columns_match_the_core_dtype(self):
        """The mirror in ``_fake`` has to keep up with dev1's node record.

        The hierarchy layers read by column name, so a renamed column would degrade
        into a note rather than a crash. Comparing the layouts here turns that into a
        failure at the moment the two sides drift apart.
        """
        from atreeviewer.core.container import NODE_DTYPE

        names = list(NODE_DTYPE.names or ())
        self.assertEqual(
            names, [entry[0] for entry in _fake.NODE_COLUMNS],
            "core.NODE_DTYPE and _fake.NODE_COLUMNS disagree",
        )
        for column in ("bounds_min", "bounds_max", "lod_sphere", "mip_level"):
            self.assertIn(column, names)
        mirror = np.dtype(_fake.NODE_COLUMNS)
        self.assertEqual(mirror.itemsize, NODE_DTYPE.itemsize)
        self.assertEqual(
            [NODE_DTYPE.fields[name][1] for name in names],
            [mirror.fields[name][1] for name in names],
            "the field offsets moved",
        )
        self.assertEqual(
            [NODE_DTYPE.fields[name][0].shape for name in names],
            [mirror.fields[name][0].shape for name in names],
            "a fixed width column changed shape",
        )
        table = self.resource.nodes
        self.assertEqual(table.dtype.itemsize, NODE_DTYPE.itemsize)
        self.assertEqual(list(table.dtype.names or ()), names)
        # The overlay reads the real table, not a copy, and finds every column.
        self.assertIs(overlay_module.nodes_of(self.resource), table)
        mips = overlay_module.node_mip_levels(self.resource)
        self.assertEqual(int(mips.shape[0]), self.resource.node_count())
        levels = sorted(set(int(v) for v in mips))
        self.assertGreaterEqual(len(levels), 2, "one mip level cannot show a label")

    def test_representation_rows_match_the_core_dtype(self):
        """The representation mirror in ``_fake`` is pinned to dev1's 56 byte row.

        ``channels.representation_is_voxel`` answers from the ``type`` column of a
        representation table, so a column that only one side renamed changes what a fixture
        says a row *is* without any call failing -- the same silent degradation the node pin
        above exists for. Every width here is read off ``container``, not remembered here.
        """
        from atreeviewer.core.container import (
            ARRAY_ELEMENT_SIZES,
            ARRAY_NAMES,
            REPRESENTATION_DTYPE,
        )

        names = list(REPRESENTATION_DTYPE.names or ())
        self.assertEqual(
            names, [entry[0] for entry in _fake.REPRESENTATION_COLUMNS],
            "core.REPRESENTATION_DTYPE and _fake.REPRESENTATION_COLUMNS disagree",
        )
        # docs/NAMING.md W8: the size assertion carries the builder's width, so the three
        # numbers have to agree rather than each be typed in by hand.
        self.assertEqual(
            ARRAY_ELEMENT_SIZES[ARRAY_NAMES.index("representations")],
            REPRESENTATION_DTYPE.itemsize,
            "the element size table and the record dtype disagree",
        )
        self.assertEqual(REPRESENTATION_DTYPE.itemsize, 56,
                         "the representation row moved off the builder's 56 bytes")
        mirror = np.dtype(_fake.REPRESENTATION_COLUMNS)
        self.assertEqual(mirror.itemsize, REPRESENTATION_DTYPE.itemsize)
        self.assertEqual(
            [REPRESENTATION_DTYPE.fields[name][1] for name in names],
            [mirror.fields[name][1] for name in names],
            "the field offsets moved",
        )
        self.assertEqual(
            [REPRESENTATION_DTYPE.fields[name][0].shape for name in names],
            [mirror.fields[name][0].shape for name in names],
            "a fixed width column changed shape",
        )
        # The format 5 half: one attribute pair for both kinds and no flag word. A row
        # that still split the mesh and voxel streams would carry four attribute columns.
        self.assertEqual(
            [name for name in names if "attribute" in name],
            ["attribute_offset", "attribute_stride"],
            "the representation row carries more than the one shared attribute pair",
        )
        self.assertNotIn("flags", names, "the row grew a flag word back")
        for column in ("type", "lod_error", "decode_info_index", "num_verts", "num_voxels",
                       "num_bricks"):
            self.assertIn(column, names, "the row lost a column the layers read")
        table = _fake.representation_table()
        self.assertEqual(list(table.dtype.names or ()), names)
        self.assertEqual(table.dtype.itemsize, REPRESENTATION_DTYPE.itemsize)
        # A fixture row answers the kind question the way a file does: one ``type`` column.
        self.assertEqual(
            [int(row["type"]) for row in table],
            [_fake.REPRESENTATION_TYPE_MESH, _fake.REPRESENTATION_TYPE_VOXEL],
        )

    def test_both_kinds_read_one_attribute_stream_at_one_width(self):
        """Format 5 has ONE attribute stream, so every row declares the same record width.

        The width comes from the header flags -- normal, the optional tangent, the
        unconditional colour slot, then ``num_tex_coords`` UV pairs -- and a representation
        row repeats it in ``attribute_stride``. Checked on a shipped tree: the table's
        distinct widths collapse to the header's number for mesh rows and voxel rows alike,
        and the rows tile the stream byte for byte. A file that still kept two streams
        would answer with two widths here and a table that did not tile.
        """
        header = self.resource.header
        want = 4 + (4 if header.has_tangents else 0) + 4 + 4 * header.num_tex_coords
        self.assertEqual(want, header.attribute_stride,
                         "the stride the header derives is not the field tuple above")
        rows = self.resource.representation_rows
        self.assertEqual(sorted(set(int(row["attribute_stride"]) for row in rows)), [want],
                         "the representation table declares more than one record width")
        from atreeviewer.core.container import (
            REPRESENTATION_TYPE_MESH,
            REPRESENTATION_TYPE_VOXEL,
        )

        mesh_rows = rows[rows["type"] == REPRESENTATION_TYPE_MESH]
        voxel_rows = rows[rows["type"] == REPRESENTATION_TYPE_VOXEL]
        self.assertTrue(len(mesh_rows) and len(voxel_rows),
                        "asset %s has one kind only, so the shared stream is unproven"
                        % REAL_ASSET)
        for label, subset in (("mesh", mesh_rows), ("voxel", voxel_rows)):
            self.assertEqual(
                sorted(set(int(row["attribute_stride"]) for row in subset)), [want],
                "the %s rows do not use the one shared width" % label,
            )
        offsets = [int(row["attribute_offset"]) for row in rows]
        self.assertFalse([at for at in offsets if at % want],
                         "an attribute offset lands mid record")
        spans = sorted(
            (int(row["attribute_offset"]),
             int(row["attribute_offset"])
             + (int(row["num_verts"]) + int(row["num_voxels"])) * want)
            for row in rows
        )
        cursor = 0
        for low, high in spans:
            self.assertEqual(low, cursor,
                             "the attribute ranges do not tile the stream: row starts at %d, "
                             "the previous one ended at %d" % (low, cursor))
            cursor = high
        self.assertEqual(cursor, self.resource.attributes.nbytes,
                         "the rows account for %d of the %d bytes the shared stream holds"
                         % (cursor, self.resource.attributes.nbytes))

    def test_the_shared_record_names_a_colour_field_whatever_the_flags_say(self):
        """The colour slot is part of the record, so ``has_vertex_colors`` cannot remove it.

        ``container.attribute_dtype`` builds one layout for both representation kinds, and the
        header flag only says whether those four bytes are the asset's own colour or the white
        the builder writes for an input that had none. The mesh/voxel record width the shipped
        assets store is 12 bytes here: normal, colour, one UV pair.
        """
        from atreeviewer.core.container import attribute_dtype

        header = self.resource.header
        width = header.attribute_stride
        names = ["normal"] + (["tangent"] if header.has_tangents else []) + ["color"]
        names += ["uv%d" % index for index in range(header.num_tex_coords)]
        record = attribute_dtype(
            width, bool(header.has_tangents), True, header.num_tex_coords, header.uv_bits
        )
        self.assertEqual(list(record.names), names)
        self.assertEqual(record.itemsize, width)
        cursor = 0
        for name in names:
            self.assertEqual(record.fields[name][1], cursor,
                             "%s is not where the field tuple above puts it" % name)
            cursor += 4
        self.assertEqual(cursor, width,
                         "the field tuple is %d bytes wide, the header says %d" % (cursor, width))
        # A flag that turns the asset's own colours off leaves the field in place: only the
        # decoded geometry's channel changes, never the record.
        off = attribute_dtype(
            width, bool(header.has_tangents), False, header.num_tex_coords, header.uv_bits
        )
        self.assertEqual(list(off.names), list(record.names))
        self.assertEqual(off.itemsize, record.itemsize)


    def test_mesh_and_voxel_rows_decode_the_same_channels(self):
        """One record layout, so both kinds decode to the same channel list.

        ``num_tex_coords`` belongs to the file rather than to a representation kind, so a
        mesh row of a shipped tree carries exactly the UV sets its voxel rows do, and the
        colour field is in both records because it is one record. ``has_vertex_colors``
        only decides whether a mesh's white fill is reported as a channel at all.
        """
        from atreeviewer.core.container import (
            REPRESENTATION_TYPE_MESH,
            REPRESENTATION_TYPE_VOXEL,
        )

        rows = self.resource.representation_rows
        mesh_index = int(np.flatnonzero(rows["type"] == REPRESENTATION_TYPE_MESH)[0])
        voxel_index = int(np.flatnonzero(rows["type"] == REPRESENTATION_TYPE_VOXEL)[0])
        mesh = self.resource.geometry(mesh_index)
        voxel = self.resource.geometry(voxel_index)
        sets = self.resource.num_tex_coords
        self.assertGreaterEqual(sets, 1, "asset %s stores no UV set, so the shared record "
                                         "cannot be shown here" % REAL_ASSET)
        self.assertEqual(len(mesh.uv_sets), sets)
        self.assertEqual(len(voxel.uv_sets), sets)
        for label, geometry, count in (("mesh", mesh, mesh.vertex_count),
                                       ("voxel", voxel, voxel.vertex_count)):
            self.assertGreater(count, 0, "the %s row is empty" % label)
            self.assertEqual(geometry.normals.shape, (count, 3),
                             "%s normals do not line up with its vertices" % label)
            for index, uv in enumerate(geometry.uv_sets):
                self.assertEqual(uv.shape, (count, 2),
                                 "%s uv%d is not one pair per element" % (label, index))
            finite = np.asarray(uv)
            self.assertTrue(bool(np.all(np.isfinite(finite))),
                            "%s decoded a UV outside the dequantized range" % label)
        # The colour slot is in both records; the flag decides whose bytes are real.
        self.assertEqual(int(np.asarray(voxel.colors).shape[1]), 4,
                         "a voxel record lost the colour channel it stores its data in")
        self.assertEqual(voxel.tangents is None, mesh.tangents is None,
                         "the tangent flag is applied per representation kind")
        if not self.resource.has_vertex_colors:
            self.assertIsNone(
                mesh.colors,
                "a mesh row of an asset that declares no vertex colours reported the "
                "builder's white fill as its own colour channel",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)

