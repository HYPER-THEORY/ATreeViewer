"""Channel and pipeline tests for atreeviewer.render (owner: dev2).

Runnable three ways, no pytest:

    python tests/test_render_channels.py            # all cases, timings printed
    python tests/test_render_channels.py -v
    python -m unittest tests.test_render_channels    # from the worktree root

Every case here uses the fake geometries in ``atreeviewer/render/_fake.py``, which
stand in for what ``atreeviewer.core.decode`` produces from one representation row,
so the render ABI is pinned without a ``.atree`` file on disk. What that means for
format 5: a mesh representation and a voxel representation share one attribute
record and one ``attribute_stride``, and the record always names a colour field, so
a geometry either carries the asset's own colours or it carries the builder's filler
-- presence of the column is never the answer, only ``bHasVertexColors`` is. Cases
here that exercise the filler side say so in the fixture, not in the layout. A real
GPU device is required; when wgpu cannot create one the whole module skips with a
reason instead of failing, so a machine without a working backend still gets a
clean self-test line.

The pixel expectations are derived from the formulas documented in
``atreeviewer/render/shaders/common.wgsl`` and ``background.wgsl``. Where a
channel can only be checked by geometry (the uvN checkerboard period) the test
recomputes the analytic result rather than comparing against a stored image, so
there are no golden files and no tolerance drift.

The whole ``shaders/`` directory is pinned by name here, so a new ``.wgsl`` file
has to be added to that list on purpose; ``debug.wgsl`` joined it with the overlay.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import math
import os
import re
import statistics
import sys
import textwrap
import time
import unittest

import numpy as np
import wgpu

# Make the package importable when run as a script from the worktree root or
# from the tests directory.
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.render import _fake, camera_util, channels, offscreen  # noqa: E402
from atreeviewer.render import device as device_util  # noqa: E402
from atreeviewer.render.geometry import (  # noqa: E402
    ALPHA_CLIP_UNSET,
    DRAW_PARAMS_SIZE,
    FLAG_BASE_COLOR_MAP,
    FLAG_NORMAL_MAP,
    FLAG_TWO_SIDED,
    GeometryCache,
    GpuGeometry,
    MATERIAL_ALPHA_CLIP_INDEX,
    MATERIAL_DEFAULTS,
    MATERIAL_FLAGS_INDEX,
    MATERIAL_FLOATS,
    MATERIAL_MODEL_INDEX,
    MATERIAL_SIZE,
    MATERIAL_SLOTS,
    MODEL_CODES,
    MODEL_LEAVES,
    MODEL_STANDARD,
    MODEL_TRUNK,
    RenderItem,
    SharedBuffers,
    build_vertex_block,
    pack_material,
    vertex_attributes,
    VERTEX_STRIDE,
)
from atreeviewer.render.materials_gpu import (  # noqa: E402
    DEFAULT_ALPHA_CLIP,
    DEFAULT_MAX_SIZE,
    MaterialLibrary,
    _MAX_MATERIALS_PER_TABLE,
)
from atreeviewer.render import renderer as renderer_module  # noqa: E402
from atreeviewer.render.renderer import ShaderCompileError, ViewerRenderer  # noqa: E402
from atreeviewer.render.voxel import (  # noqa: E402
    INDICES_PER_VOXEL,
    TRIS_PER_VOXEL,
    VERTS_PER_VOXEL,
    voxel_boxes,
)

#: Gradient endpoints required by contract section 4, as display space bytes.
SKY_TOP = np.array([189, 195, 199], np.int16)
GROUND_BOTTOM = np.array([44, 62, 80], np.int16)
#: Bytes allowed by the "within 2 LSB" acceptance rule.
LSB_TOLERANCE = 2

#: Longest edge used for the shared offscreen target. 480 keeps a row exactly
#: two 256 byte aligned readback rows wide, and 300 is not a multiple of 64, so
#: the padding path in offscreen.py is exercised by every frame.
WIDTH = 480
HEIGHT = 300

#: Contract 10.98: geometry writes alpha 1.0 into a multisampled target cleared to
#: ``(0, 0, 0, 0)``, so the resolve of ``n`` samples leaves the alpha lane of the presented frame
#: holding that pixel's own coverage -- ``round(255 * k / n)``, which at 4 samples measures as 64,
#: 127, 191 or 255. A pixel at or above this bar is one every sample of which hit geometry, which is
#: the only kind of pixel whose colour is the geometry colour rather than a weighting of it. Cases
#: that compare pixels to a stored value read this mask; the same files used to be able to ask
#: ``alpha > 0``, which said the same thing at one sample per pixel.
FULL_COVERAGE_ALPHA = 250


def painted(pixels):
    """Mask of the pixels *every* sample of which hit geometry, per contract 10.98."""
    return pixels[..., 3] >= FULL_COVERAGE_ALPHA


def ring_pixels(pixels):
    """Mask of the partially covered pixels: the anti aliased edge the 4x pass buys."""
    return (pixels[..., 3] > 0) & (pixels[..., 3] < FULL_COVERAGE_ALPHA)


def coverage_grid(samples):
    """Alpha values a frame resolved from ``samples`` coverage weights can carry, +-1 LSB.

    The step is the resolver's business -- this device lands 127 where ``255 * 2 / 4`` says 127.5 --
    and the gate is about there being one value per coverage weight rather than an arbitrary alpha.
    """
    out = set()
    for weight in range(samples + 1):
        base = int(round(255.0 * weight / float(samples)))
        out.update(value for value in (base - 1, base, base + 1) if 0 <= value <= 255)
    return out


def assert_coverage_ladder(case, pixels, label, samples=None):
    """Say the alpha lane of ``pixels`` is sample coverage and nothing else.

    Readback helpers in this file take "covered" to mean "opaque"; contract 10.98 makes that a two
    valued question at the outline, so the ladder is what the rest of the case leans on. A frame
    with an alpha of, say, 200 either came from a blend mode the pass does not use or from the leaf
    alpha cutout, and neither belongs in a geometry coverage gate.
    """
    samples = int(_STATE["renderer"].sample_count) if samples is None else int(samples)
    seen = {int(value) for value in np.unique(pixels[..., 3])}
    case.assertEqual(
        sorted(seen - coverage_grid(samples)), [],
        "%s: the alpha lane holds %s, which is not a coverage weight of a %d sample resolve (%s)"
        % (label, sorted(seen - coverage_grid(samples)), samples,
           sorted(coverage_grid(samples))),
    )
    return samples


_STATE = {}


def _device_or_skip():
    """Return ``(device, reason)``; reason is None on success."""
    try:
        from atreeviewer.render import device as device_module

        _adapter, dev, _queue = device_module.get_device()
        return dev, None
    except Exception as exc:  # pragma: no cover - environment dependent
        return None, renderer_module.one_line(renderer_module.sanitize(str(exc)))


def setUpModule():
    device, reason = _device_or_skip()
    if device is None:
        _STATE["skip"] = "no wgpu device: %s" % reason
        return
    renderer = ViewerRenderer(device, "rgba8unorm", WIDTH, HEIGHT)
    _STATE["device"] = device
    _STATE["renderer"] = renderer
    _STATE["skip"] = None

    ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
    # aspect matched plane so it fills the frame when viewed down -Z
    aspect = float(WIDTH) / float(HEIGHT)
    half_y = 1.0
    plane = _fake.uv_plane_geometry(representation_index=10, half_x=half_y * aspect, half_y=half_y)
    cube = _fake.cube_geometry(representation_index=11, half=0.7)
    voxels = _fake.brick_voxel_geometry(representation_index=12, lod_error=0.12)
    _STATE["plane"] = plane
    _STATE["cube"] = cube
    _STATE["voxels"] = voxels
    # One shared plain table so every case starts from the same material state,
    # and a distinct tinted table for the scene shots. Building them here rather
    # than per call keeps the bind group count stable.
    _STATE["default_materials"] = _fake.material_table(count=1)
    _STATE["scene_materials"] = _fake.material_table(
        count=2, color=(0.85, 0.55, 0.35, 1.0)
    )
    _STATE["materials"] = _STATE["default_materials"]
    #: A row whose material channels read different numbers, for the cases that need a
    #: channel switch to be visible. The standard defaults are deliberately not distinct:
    #: ``roughness`` and ``specular_factor`` both sit at 0.5 and ``metallic`` at 0.0, which
    #: is the same byte value the standard model has no subsurface term for, so the stock
    #: table paints those pairs identically by design rather than by a shared code path.
    _STATE["distinct_materials"] = [
        {
            "name": "mat_distinct",
            "base_color": (0.3, 0.6, 0.9, 1.0),
            "model": "standard",
            "params": {"metallic": 0.4, "roughness": 0.15, "specular_factor": 0.7},
        }
    ]
    _STATE["plane_item"] = RenderItem(
        geo=renderer.geometry_cache.upload(plane, ident), node=10, representation_index=10
    )
    _STATE["cube_item"] = RenderItem(
        geo=renderer.geometry_cache.upload(cube, ident), node=11, representation_index=11
    )
    _STATE["voxel_item"] = RenderItem(
        geo=renderer.geometry_cache.upload(voxels, ident), node=12, representation_index=12
    )
    _STATE["plane_camera"] = _plane_camera(half_y, aspect)
    _STATE["cube_camera"] = camera_util.fit_view(cube.bounds, aspect)[:3]
    _STATE["voxel_camera"] = camera_util.fit_view(voxels.bounds, aspect)[:3]
    _STATE["scene_camera"] = camera_util.fit_view(
        _fake.scene_bounds((cube, voxels)), aspect
    )[:3]


def tearDownModule():
    renderer = _STATE.get("renderer")
    if renderer is not None:
        renderer.dispose()
    _STATE.clear()


def _plane_camera(half_y, aspect, fov_y_deg=50.0):
    """View that makes an XY plane exactly fill the viewport.

    ``half_y`` is the plane half height in world units. The distance follows
    from the vertical field of view, so the plane edges land on the viewport
    edges; sampling is then done a few pixels inside to stay off the seam.
    """
    distance = float(half_y) / math.tan(math.radians(fov_y_deg) * 0.5)
    eye = np.array([0.0, 0.0, distance], np.float32)
    view = camera_util.look_at(eye, [0.0, 0.0, 0.0])
    proj = camera_util.perspective(fov_y_deg, aspect, distance * 0.01, distance * 8.0)
    return view, proj, eye


def render_plane(channel, background=True, items=None, camera=None, alpha_clip=None,
                 materials=None):
    """Draw with the shared renderer and return ``(H, W, 4)`` uint8.

    Every piece of renderer state this test family depends on is written here,
    including the frame alpha clip. Cases run in name order inside one shared
    renderer, so a case that left a threshold behind would silently change the
    fragment discard rate of the next one.
    """
    renderer = _STATE["renderer"]
    renderer.set_background_enabled(background)
    renderer.set_channel(channel)
    renderer.set_camera(*(camera if camera is not None else _STATE["plane_camera"]))
    renderer.set_materials(
        materials if materials is not None else _STATE["materials"]
    )
    renderer.set_alpha_clip(
        DEFAULT_ALPHA_CLIP if alpha_clip is None else float(alpha_clip)
    )
    renderer.set_items(list(items if items is not None else [_STATE["plane_item"]]))
    return offscreen.render_to_array(renderer)


class _OneSampleDevice(object):
    """Device proxy that forces the whole renderer down its one-sample code path.

    ``create_texture`` rewrites a request for more than one sample to one, and
    ``create_render_pipeline`` rewrites ``multisample.count`` the same way. The
    renderer's ``_build_msaa_pair`` guard then sees a device that silently downgrades
    its 4x request and routes through ``_enter_msaa_fallback`` exactly as an adapter
    without MSAA would: every later pass draws single sampled with ``resolve_target``
    None. That is the 1x reference frame of contract 10.98 -- the picture the same
    shader and camera produce before the multisample pass existed.

    ``tests/test_render_msaa.py`` carries a recording twin of this proxy, but that
    file is another suite and is being edited; this one keeps only the degrade half so
    the channels gates stand on their own tools.
    """

    def __init__(self, target):
        object.__setattr__(self, "_target", target)

    def __getattr__(self, name):
        if name in ("create_texture", "create_render_pipeline"):
            return getattr(self, "_" + name)
        return getattr(object.__getattribute__(self, "_target"), name)

    def _create_texture(self, *args, **kwargs):
        if int(kwargs.get("sample_count") or 1) > 1:
            kwargs["sample_count"] = 1
        return object.__getattribute__(self, "_target").create_texture(*args, **kwargs)

    def _create_render_pipeline(self, *args, **kwargs):
        multisample = dict(kwargs.get("multisample") or {})
        if int(multisample.get("count") or 1) > 1:
            multisample["count"] = 1
            kwargs["multisample"] = multisample
        return object.__getattribute__(self, "_target").create_render_pipeline(
            *args, **kwargs
        )


def _frame_delta(reference, frame):
    """``(pixels differing, worst lane difference)`` between two uint8 frames, in LSB."""
    delta = np.abs(np.asarray(frame, np.int16) - np.asarray(reference, np.int16))
    return int(np.count_nonzero(delta.any(axis=-1))), int(delta.max())


def _material_row(**overrides):
    # type: (...) -> list
    """A one row table: ``distinct_materials`` with ``overrides`` applied.

    Cases that need a specific ``alpha_clip`` or ``model`` build from here instead of
    ``_fake.material_table``, because that helper has no parameter vocabulary and the
    material channels only separate when the row declares different numbers.
    """
    row = dict(_STATE["distinct_materials"][0])
    row.update(overrides)
    return [row]


def _runnable(case):
    """Skip decorator body: true when a device exists."""
    return _STATE.get("skip") is None


def _call_names(func):
    """Every callable name ``func``'s own body reaches, read off its syntax tree.

    The retirement cases ask what a method can touch without running it. An ``ast`` walk
    sees calls only, so a method whose *prose* documents ``destroy()`` -- which several of
    them do, precisely to forbid it -- cannot fool the check, and a method that really calls
    it cannot hide behind a comment either.
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    names = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        target = node.func
        if isinstance(target, ast.Attribute):
            names.append(target.attr)
        elif isinstance(target, ast.Name):
            names.append(target.id)
    return names


def _retire_key(cache, key):
    """Drop whatever entry already owns ``key``, so a collision test starts clean.

    ``id(geo)`` is recycled by CPython, so a freshly built geometry can be handed an
    address an earlier case, or an earlier module in the same process, still has
    parked in the cache under the same transform. That leftover is not the collision
    this file installs on purpose: the injection overwrites it, and the matching
    ``release`` afterwards then removes one entry more than the case measured, which
    makes the entry count depend on what ran before it. Retiring it uses the same
    bookkeeping ``upload`` applies to a stale hit, so the counters keep telling the
    truth.
    """
    entry = cache._entries.pop(key, None)
    if entry is None:
        return False
    # The cache's own handback rather than a hand-rolled subtraction: the entry may share
    # its buffer set with a resident neighbour, and only the set knows what leaving costs.
    cache._detach(entry)
    cache._stats["stale"] += 1
    # Explicit teardown, as before: the fixture is being thrown away, and nothing outside
    # this helper holds the entry. It reaches the device only when this was the last holder.
    entry.release()
    return True


#: The empty window requirement 1 starts with, and the size CONTRACT 10.20 names.
STARTUP_WIDTH = 1280
STARTUP_HEIGHT = 800

#: The second viewport the phase 7 measurement asks the background cost for. Smaller,
#: so the frames this file times stay cheap; the cost is in render pass calls, which
#: do not scale with the extent.
MEASURE_WIDTH = 800
MEASURE_HEIGHT = 500

#: Contract 10.98, the dither gate: how many pixels of a pure background frame the
#: 4x resolve may move against the one-sample frame. Both numbers below are measured
#: on this machine (RTX 4070 SUPER, Vulkan, wgpu-py 0.33.0) and quoted against the
#: audit of e8533fe, which sampled 24,000 pixels of a 1280x800 pass. With the noise
#: anchored to the pixel centre the production renderer differs from its 1x reference
#: by 0 of 144,000 pixels, and the harness that forces per-sample evaluation (WebGPU
#: 23.2.10 lets the driver collapse it, which is why the gate has to force) differs by
#: 0 of 1,024,000 at 1280x800; the audit's per-sample remainders, every one of them a
#: single LSB from the curvature of the elevation map inside a pixel, were 15 of 24,000
#: on a linear attachment and 48 of 24,000 on an sRGB one. Without the anchoring the
#: forced pass moved 19,088 of those 24,000 (measured again here: 825,955 of
#: 1,024,000) -- the resolve averaging four unrelated sample offsets back toward zero,
#: which is 10.40's banding on four pixels in five. Two per mille of the target sits
#: above every legal value measured and about four hundred fold below the failure it
#: must catch. Note this bounds the *count*, not the size: even the unanchored frame
#: stays within 1 LSB per pixel, so ``LSB_TOLERANCE = 2`` cannot see the regression.
DITHER_RESOLVE_MOVED_LIMIT = (WIDTH * HEIGHT) // 500


def _expected_gradient_rows(height: int, view=None, proj=None) -> np.ndarray:
    """The bytes contract 4.3 requires on every row of a ``height`` tall frame.

    Delegates to the shared model ``atreeviewer.render.background``, which mirrors
    ``background.wgsl``. The centre of row ``r`` reads the byte whose ``t`` is that row's
    ray elevation above world up, ``clamp(0.5 + 0.5 * dot(normalize(ray), up), 0, 1)``; no
    camera means the identity pose, a 90 degree frustum, whose centre column runs
    [168, 175, 182] at the top row to [65, 82, 97] at the bottom. Measured against real
    frames the worst distance is 1 LSB for every row at both 480x300 and 1280x800, which
    is where ``LSB_TOLERANCE = 2`` comes from: rounding accounts for 0.5 of it and the
    pixel centre sitting half a row off the sample point for the rest, so the assertion
    keeps a two fold margin. At the identity pose the endpoints are 103 bytes apart in
    red, so a black frame, a cleared frame or an inverted gradient cannot satisfy it at
    any tolerance that still accepts the real image.
    """
    from atreeviewer.render import background as _bgmodel

    return _bgmodel.expected_rows(int(height), view, proj)


def _expected_gradient_frame(pixels, view=None, proj=None) -> np.ndarray:
    """The ``(H, W, 3)`` byte map of the contract gradient for a whole frame.

    An elevation ramp varies across the width as well as down it -- a corner ray is
    longer in the horizontal plane than the centre ray at the same row, so it sits
    lower in the sky -- which is why a case that grades off the centre column needs
    the full map instead of one column broadcast across the frame. The map carries the
    shader's dither too (contract 10.40), so a case that asks whether the picture is the
    model byte for byte gets the picture, not a ramp one step away from it.
    """
    from atreeviewer.render import background as _bgmodel

    height, width = int(pixels.shape[0]), int(pixels.shape[1])
    return np.round(_bgmodel.expected_bytes(height, width, view, proj))


def _gradient_worst_error(pixels: np.ndarray, view=None, proj=None) -> int:
    """Worst byte distance from the required gradient, sampled down the centre column."""
    expected = _expected_gradient_rows(int(pixels.shape[0]), view, proj)
    column = pixels[:, pixels.shape[1] // 2, :3].astype(np.float64)
    return int(np.max(np.abs(column - expected)))


def assert_gradient_frame(case, pixels, label, view=None, proj=None):
    """Assert ``pixels`` is the contract 4.3 gradient, and return the worst row error.

    Shared by every case that has to prove a frame is the background: the empty startup
    render, the frame after the last item disappears, and a frame drawn into a view the
    canvas handed over. The expected ramp is the camera's elevation field for ``view`` /
    ``proj``, graded down the centre column (a level view is the identity pose, whose top
    row is [168, 175, 182] rather than the sky constant). Tolerance and its derivation
    live in :func:`_expected_gradient_rows`.
    """
    expected = _expected_gradient_rows(int(pixels.shape[0]), view, proj)
    worst = _gradient_worst_error(pixels, view, proj)
    top = pixels[0, pixels.shape[1] // 2, :3].astype(np.int16)
    bottom = pixels[-1, pixels.shape[1] // 2, :3].astype(np.int16)
    case.assertLessEqual(
        worst, LSB_TOLERANCE,
        "%s: worst row %d LSB from the contract gradient at %s, top %s bottom %s"
        % (label, worst, pixels.shape, top.tolist(), bottom.tolist()),
    )
    case.assertLessEqual(
        int(np.max(np.abs(top - expected[0]))), LSB_TOLERANCE,
        "%s: top row %s is not the model's %s" % (label, top.tolist(), [int(v) for v in expected[0]]),
    )
    case.assertLessEqual(
        int(np.max(np.abs(bottom - expected[-1]))), LSB_TOLERANCE,
        "%s: bottom row %s is not the model's %s"
        % (label, bottom.tolist(), [int(v) for v in expected[-1]]),
    )
    opaque = int(np.count_nonzero(pixels[..., 3] == 255))
    case.assertEqual(
        opaque, pixels.shape[0] * pixels.shape[1],
        "%s: %d of %d pixels are not opaque, so the background pass missed them"
        % (label, pixels.shape[0] * pixels.shape[1] - opaque,
           pixels.shape[0] * pixels.shape[1]),
    )
    return worst


def _banding_stats(pixels: np.ndarray) -> dict:
    """How posterised a frame looks: solid rows, modal row, longest flat run.

    A band is a block of the picture that holds one byte where the ramp wanted a fraction.
    ``solid_rows`` counts rows whose every pixel is one colour, ``worst_modal_share`` is the
    largest share of any row given by a single colour, and ``max_run`` is the longest stretch
    one byte survives going down a column. All three are high on an undithered ramp and low
    on a dithered one; they are stated per frame rather than as absolute brightness, so the
    window size and the camera do not change the verdict.
    """
    height, width = int(pixels.shape[0]), int(pixels.shape[1])
    rgb = np.rint(np.asarray(pixels[..., :3], dtype=np.float64)).astype(np.int32)
    packed = (rgb[:, :, 0] << 16) | (rgb[:, :, 1] << 8) | rgb[:, :, 2]
    solid_rows = 0
    worst_modal_share = 0.0
    for row in packed:
        # ``unique`` rather than ``bincount``: a row is a thousand values, and a 24 bit
        # colour space is not worth an eight megabyte histogram per row.
        counts = np.unique(row, return_counts=True)[1]
        share = float(counts.max()) / float(row.size)
        worst_modal_share = max(worst_modal_share, share)
        if share >= 0.999:
            solid_rows += 1
    max_run = 0
    for column in (width // 2, width // 4, min(6, width - 1)):
        for channel in range(3):
            steps = np.nonzero(np.diff(rgb[:, column, channel]))[0] + 1
            edges = np.concatenate(([0], steps, [height]))
            max_run = max(max_run, int(np.diff(edges).max()))
    return {
        "solid_rows": solid_rows,
        "worst_modal_share": worst_modal_share,
        "max_run": max_run,
        "distinct_colors": int(np.unique(packed).size),
    }


class RenderChannelTest(unittest.TestCase):
    """Contract section 4 acceptance cases."""

    def setUp(self):
        if not _runnable(None):
            self.skipTest(_STATE.get("skip", "no device"))

    # -- background -------------------------------------------------------

    def test_background_gradient_endpoints(self):
        """The ramp belongs to the camera; the two colours it mixes are contract bytes.

        An elevation gradient cannot put a frame edge at the zenith, so the top row of a
        level view reads the sky constant *partly*: at the plane camera, whose top row is
        25 degrees under the zenith, the red channel is 147 rather than 189. What the
        literals have to survive is the mix itself, and a ray that does reach the endpoints
        proves it: looking straight up, the centre pixel is #bdc3c7; straight down, #2c3e50.
        """
        view, proj, _eye = _STATE["plane_camera"]
        pixels = render_plane("vertex_normal", background=True, items=[])
        expected = _expected_gradient_rows(HEIGHT, view, proj)
        top = pixels[0, WIDTH // 2, :3].astype(np.int16)
        bottom = pixels[-1, WIDTH // 2, :3].astype(np.int16)
        self.assertLessEqual(
            int(np.max(np.abs(top - expected[0]))), LSB_TOLERANCE,
            "top row %s differs from the model's %s" % (top.tolist(), [int(v) for v in expected[0]]),
        )
        self.assertLessEqual(
            int(np.max(np.abs(bottom - expected[-1]))), LSB_TOLERANCE,
            "bottom row %s differs from the model's %s"
            % (bottom.tolist(), [int(v) for v in expected[-1]]),
        )
        self.assertLess(int(top[0]), int(SKY_TOP[0]), "a level view shows the sky constant, so the ramp is not an elevation")
        self.assertGreater(int(bottom[0]), int(GROUND_BOTTOM[0]), "a level view shows the ground constant, so the ramp is not an elevation")
        # The ramp is a cone, not a screen band: a corner ray travels further in the
        # horizontal plane, so the top row dips toward the horizon at the frame edges.
        edges = [int(pixels[0, column, 0]) for column in (0, WIDTH // 4, WIDTH // 2, 3 * WIDTH // 4, WIDTH - 1)]
        self.assertTrue(
            edges[0] <= edges[1] <= edges[2] and edges[2] >= edges[3] >= edges[4] and edges[2] > edges[0],
            "top row does not peak at the centre column and dip to both edges: %s" % edges,
        )
        # Monotonic down the image, which a two band clear/fill would break.
        column = pixels[:, WIDTH // 2, 0].astype(np.int16)
        deltas = np.diff(column)
        self.assertLessEqual(int(deltas.max()), 1, "red channel is not monotonic")
        self.assertLess(int(deltas.sum()), -60, "red channel barely changes top to bottom: %d" % int(deltas.sum()))
        middle = pixels[HEIGHT // 2, WIDTH // 2, :3].astype(np.int16)
        self.assertTrue(
            np.all(middle > GROUND_BOTTOM) and np.all(middle < SKY_TOP),
            "mid row %s is not between the endpoints" % middle.tolist(),
        )
        aspect = float(WIDTH) / float(HEIGHT)
        for target, want, label in (
            ([0.0, 1.0, 0.0], SKY_TOP, "zenith"),
            ([0.0, -1.0, 0.0], GROUND_BOTTOM, "nadir"),
        ):
            eye = np.array([0.0, 0.0, 0.0], np.float32)
            zenith_view = camera_util.look_at(eye, target)
            zenith_proj = camera_util.perspective(50.0, aspect, 0.01, 8.0)
            frame = render_plane(
                "vertex_normal", background=True, items=[], camera=(zenith_view, zenith_proj, eye)
            )
            centre = frame[HEIGHT // 2, WIDTH // 2, :3].astype(np.int16)
            self.assertLessEqual(
                int(np.max(np.abs(centre - want))), LSB_TOLERANCE,
                "looking at the %s, the centre pixel %s is not the contract colour %s"
                % (label, centre.tolist(), [int(v) for v in want]),
            )

    # -- geometry visibility ---------------------------------------------

    def test_camera_fit_geometry_covers_centre(self):
        """A fitted cube must own the centre pixels, not the background."""
        renderer = _STATE["renderer"]
        view_only = render_plane("vertex_normal", background=True, items=[])
        with_background = self._render_scene(
            [_STATE["cube_item"], _STATE["voxel_item"]], _STATE["scene_camera"]
        )
        centre = HEIGHT // 2
        self.assertNotEqual(
            with_background[centre, WIDTH // 2].tolist(),
            view_only[centre, WIDTH // 2].tolist(),
            "the fitted scene did not change the centre pixel",
        )
        changed = np.count_nonzero(np.any(with_background != view_only, axis=2))
        total = WIDTH * HEIGHT
        self.assertGreater(
            changed, total * 0.05,
            "only %d of %d pixels changed, object is probably tiny or off screen"
            % (changed, total),
        )

    def test_node_transform_moves_the_object_on_screen(self):
        """The transform convention must be world = M @ local.

        ``geometry.pack_vertices`` and ``mesh.wgsl`` both document that the
        translation lives in the last column. If a caller writes it into the
        last row instead, the value ends up in the homogeneous w and the object
        is stretched toward the far edge of the frame instead of moved, so this
        checks the direction and that the silhouette size survives.
        """
        renderer = _STATE["renderer"]
        geo = _STATE["cube"]
        camera = camera_util.fit_view(
            np.array([[-2.6, -0.8, -0.8], [2.6, 0.8, 0.8]], np.float32),
            WIDTH / HEIGHT,
        )[:3]
        left = RenderItem(
            geo=renderer.geometry_cache.upload(geo, np.eye(4, dtype=np.float32)),
            node=31, representation_index=geo.representation_index,
        )
        moved = RenderItem(
            geo=renderer.geometry_cache.upload(
                geo, camera_util.translate([1.6, 0.0, 0.0])),
            node=31, representation_index=geo.representation_index,
        )
        frames = {}
        for label, item in (("left", left), ("moved", moved)):
            frames[label] = self._render_scene(
                [item], camera, channel="vertex_normal", background=False,
                materials=_STATE["default_materials"],
            )
        centres = {}
        widths = {}
        for label in frames:
            mask = frames[label][..., 3] > 0
            columns = np.nonzero(mask.any(axis=0))[0]
            rows = np.nonzero(mask.any(axis=1))[0]
            centres[label] = float(columns.mean())
            widths[label] = (int(columns.max() - columns.min()),
                             int(rows.max() - rows.min()))
            self.assertGreater(int(mask.sum()), 3000, label + " drew nothing")
        self.assertGreater(
            centres["moved"], centres["left"] + 40,
            "a +1.6 X translation moved the silhouette from column %.1f to %.1f"
            % (centres["left"], centres["moved"]),
        )
        # A wrong convention puts the translation into w, which scales the
        # silhouette instead of shifting it. Perspective alone only changes the
        # size a little here because both objects sit near the look at point.
        for axis in (0, 1):
            self.assertLess(
                abs(widths["moved"][axis] - widths["left"][axis]),
                widths["left"][axis] * 0.35,
                "the silhouette changed size from %s to %s" % (widths["left"], widths["moved"]),
            )

    def _render_scene(self, items, camera, channel="vertex_normal", background=True,
                      materials=None):
        """Draw a scene the way the viewport would, with fully specified state."""
        renderer = _STATE["renderer"]
        renderer.set_background_enabled(background)
        renderer.set_channel(channel)
        renderer.set_camera(*camera)
        renderer.set_materials(
            materials if materials is not None else _STATE["scene_materials"]
        )
        renderer.set_alpha_clip(DEFAULT_ALPHA_CLIP)
        renderer.set_items(list(items))
        return offscreen.render_to_array(renderer)

    # -- channels ---------------------------------------------------------

    def test_every_channel_paints_the_geometry(self):
        """No channel may leave the covered area transparent or unpainted."""
        for name in channels.ALL_CHANNELS:
            pixels = render_plane(name, background=False)
            covered = pixels[..., 3] > 0
            self.assertGreater(
                int(covered.sum()), WIDTH * HEIGHT * 0.95,
                "channel %s painted only %d pixels" % (name, int(covered.sum())),
            )
            centre = pixels[HEIGHT // 2, WIDTH // 2]
            self.assertNotEqual(
                centre.tolist(), [0, 0, 0, 0],
                "channel %s drew nothing at the centre" % name,
            )

    def test_channels_are_pairwise_distinct_except_the_documented_pairs(self):
        """Channel switching must actually change the image.

        ``world_normal`` with no normal map is required by contract section 4 to
        degrade to the vertex normal, so that one pair is expected to be identical.
        Every other pair must differ, otherwise two channels share a code path and
        the switch is a no-op. The row is ``distinct_materials`` because the standard
        defaults put two channels on the same byte value honestly.
        """
        frames = {}
        for name in channels.ALL_CHANNELS:
            frames[name] = render_plane(
                name, background=False, materials=_STATE["distinct_materials"]
            )
        collisions = set()
        names = channels.ALL_CHANNELS
        for index, left in enumerate(names):
            for right in names[index + 1:]:
                if np.array_equal(frames[left], frames[right]):
                    collisions.add(frozenset((left, right)))
        expected = {frozenset((channels.VERTEX_NORMAL, channels.WORLD_NORMAL))}
        # Decision 11 gives every uv set the same formula and no per set hue, so
        # sets that carry identical data must render identically. The plane
        # fixture repeats one uv map across all four sets.
        for index, left in enumerate(channels.UV_CHANNELS):
            for right in channels.UV_CHANNELS[index + 1:]:
                expected.add(frozenset((left, right)))
        extra = sorted(sorted(pair) for pair in collisions - expected)
        missing = sorted(sorted(pair) for pair in expected - collisions)
        self.assertEqual(
            collisions, expected,
            "unexpected identical channel pairs %s, expected pair not equal: %s"
            % (extra, missing),
        )
        # On geometry whose four sets hold different numbers the sets must
        # separate. That is what proves the shader picks the attribute for the
        # channel instead of always reading uv0. The shared cube carries one set
        # only, so build a four set cube for this assertion.
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        multi = _fake.cube_geometry(representation_index=16, half=0.7, with_uv=4)
        self.assertEqual(len(multi.uv_sets), 4)
        item = RenderItem(
            geo=_STATE["renderer"].geometry_cache.upload(multi, ident),
            node=16, representation_index=16,
        )
        camera = camera_util.fit_view(multi.bounds, float(WIDTH) / float(HEIGHT))[:3]
        cube = {}
        for name in channels.UV_CHANNELS:
            cube[name] = render_plane(
                name, background=False, items=[item], camera=camera,
            )
            self.assertGreater(
                int(np.count_nonzero(cube[name][..., 3] > 0)), 4000,
                "%s drew nothing on the four set cube" % name,
            )
        pairs = [(channels.UV0, channels.UV1), (channels.UV1, channels.UV2),
                 (channels.UV2, channels.UV3)]
        for left, right in pairs:
            self.assertFalse(
                np.array_equal(cube[left], cube[right]),
                "%s and %s were the same image on geometry whose uv sets differ"
                % (left, right),
            )

    def test_vertex_normal_channel_matches_geometry(self):
        """normal * 0.5 + 0.5 in display bytes; the plane normal is +Z."""
        pixels = render_plane("vertex_normal", background=False)
        centre = pixels[HEIGHT // 2, WIDTH // 2, :3]
        # (0, 0, 1) -> (0.5, 0.5, 1.0) -> (128, 128, 255), and 0.5*255 rounds to
        # 128 with numpy's round-half-away-from-zero on the byte conversion.
        self.assertEqual(int(centre[2]), 255)
        for index in (0, 1):
            self.assertLessEqual(abs(int(centre[index]) - 128), 1)

    def test_vertex_tangent_channel_matches_geometry(self):
        """The plane tangent is +X, so red is high and green/blue are mid."""
        pixels = render_plane("vertex_tangent", background=False)
        centre = pixels[HEIGHT // 2, WIDTH // 2, :3]
        self.assertEqual(int(centre[0]), 255, "tangent x should map to 1.0")
        for index in (1, 2):
            self.assertLessEqual(abs(int(centre[index]) - 128), 1)
        # The shipped assets have no tangents, so a tangentless draw has to say so
        # rather than paint the vertex stage's zero pad. The principle test below,
        # "an unanswered stream is painted as missing", holds the reason the answer
        # is the flag colour.
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        bare = _fake.cube_geometry(representation_index=21, half=0.7, with_tangents=False)
        self.assertIsNone(bare.tangents)
        item = RenderItem(
            geo=_STATE["renderer"].geometry_cache.upload(bare, ident),
            node=21, representation_index=21,
        )
        fallback = render_plane(
            "vertex_tangent", background=False, items=[item],
            camera=camera_util.fit_view(bare.bounds, WIDTH / HEIGHT)[:3],
        )
        flat = fallback[HEIGHT // 2, WIDTH // 2, :3].tolist()
        magenta = channels.MISSING_STREAM_RGB
        self.assertEqual(
            flat, list(magenta),
            "a draw with no tangent stream painted %s instead of the missing flag" % flat,
        )
        self.assertNotEqual(flat, centre.tolist(), "the has_tangent flag was ignored")

    def test_vertex_color_channel_carries_geometry_colors(self):
        """A color ramp in the geometry must show up; a constant must not vary."""
        flat = render_plane("vertex_color", background=False)
        flat_centre = flat[HEIGHT // 2, WIDTH // 2, :3]
        self.assertEqual(flat_centre.tolist(), [255, 255, 255])

        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        ramp = _fake.uv_plane_geometry(representation_index=13, color_ramp=True,
                                       half_x=WIDTH / HEIGHT, half_y=1.0)
        item = RenderItem(
            geo=_STATE["renderer"].geometry_cache.upload(ramp, ident), node=13, representation_index=13
        )
        graded = render_plane("vertex_color", background=False, items=[item])
        left = graded[HEIGHT // 2, 8, :3].astype(np.int16)
        right = graded[HEIGHT // 2, WIDTH - 9, :3].astype(np.int16)
        self.assertLess(int(left[0]), 40, "left edge red should be near 0: %s" % left)
        self.assertGreater(int(right[0]), 215, "right edge red should be near 255: %s" % right)
        for index in (0, 1):
            self.assertLessEqual(abs(int(graded[HEIGHT // 2, WIDTH // 2, index]) - 128), 3)
        # blue is constant 0.5 across the ramp
        self.assertLessEqual(abs(int(right[2]) - 128), 2)

    def test_uv_channels_follow_the_documented_formula(self):
        """Decision 11: rgb = (u, v, 0) times a checkerboard of uv * N."""
        scale = channels.UV_TILE_N
        dark = channels.UV_DARK
        self.assertEqual(scale, 8.0, "the shared constant moved without a decision")
        row = HEIGHT // 2
        column = WIDTH // 2
        for name in (channels.UV0, channels.UV3):
            pixels = render_plane(name, background=False)
            covered = pixels[..., 3] > 0
            self.assertGreater(
                int(np.count_nonzero(covered)), WIDTH * HEIGHT // 2,
                "%s painted almost nothing" % name,
            )
            self.assertEqual(
                int(np.count_nonzero(pixels[..., 2][covered] > 1)), 0,
                "%s must keep blue at zero" % name,
            )
            # The plane fills the frame and carries uv 0..1 corner to corner, so
            # texel (x, y) holds u = (x + 0.5) / W and v = 1 - (y + 0.5) / H.
            xs = np.arange(4, WIDTH - 4)
            u = (xs + 0.5) / float(WIDTH)
            v_row = 1.0 - (row + 0.5) / float(HEIGHT)
            parity = (
                np.floor(u * scale).astype(np.int64)
                + int(math.floor(v_row * scale))
            ) % 2
            checker = np.where(parity == 0, 1.0, dark)
            self.assertEqual(sorted(set(parity.tolist())), [0, 1],
                             "%s did not alternate cells" % name)
            want_r = 255.0 * u * checker
            got_r = pixels[row, xs, 0].astype(np.float64)
            self.assertLessEqual(
                int(np.max(np.abs(got_r - want_r))), 2,
                "%s red lane: max error %d px against (u, v, 0) * checker"
                % (name, int(np.max(np.abs(got_r - want_r)))),
            )
            ys = np.arange(4, HEIGHT - 4)
            v_col = 1.0 - (ys + 0.5) / float(HEIGHT)
            parity_col = (
                int(math.floor((column + 0.5) / float(WIDTH) * scale))
                + np.floor(v_col * scale).astype(np.int64)
            ) % 2
            want_g = 255.0 * v_col * np.where(parity_col == 0, 1.0, dark)
            got_g = pixels[ys, column, 1].astype(np.float64)
            self.assertLessEqual(
                int(np.max(np.abs(got_g - want_g))), 2,
                "%s green lane: max error %d px" % (name, int(np.max(np.abs(got_g - want_g)))),
            )
        # One formula for all four sets: the plane repeats a single uv map, so
        # every set has to produce the identical image.
        frames = {}
        for name in channels.UV_CHANNELS:
            frames[name] = render_plane(name, background=False)
        for name in channels.UV_CHANNELS[1:]:
            self.assertTrue(
                np.array_equal(frames[channels.UV0], frames[name]),
                "%s differs from uv0 on identical uv data" % name,
            )

    def test_a_uv_lane_beyond_the_ramp_says_so_in_blue(self):
        """The blue lane is a clipping flag, and it only exists for uv outside 0..1.

        ``uv_view`` paints ``rgb = (u, v, clipped) * checker`` into an eight bit
        target, so ``u = 1.0`` and ``u = 1.7`` arrive as the same red. Without the
        third lane a tiling or wrap fault past the unit square is indistinguishable
        from a texel that sits exactly on its edge. The flag has to appear where the
        coordinate leaves the square and stay absent where it does not, which is what
        this case measures per texel; the stock plane of every other uv case has
        ``clipped == 0`` throughout, so only this fixture can show it firing.
        """
        scale = channels.UV_TILE_N
        dark = channels.UV_DARK
        aspect = float(WIDTH) / float(HEIGHT)
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        tiled = _fake.uv_plane_geometry(
            representation_index=23, half_x=1.0 * aspect, half_y=1.0, uv_scale=2.0
        )
        item = RenderItem(
            geo=_STATE["renderer"].geometry_cache.upload(tiled, ident),
            node=23, representation_index=23,
        )
        pixels = render_plane(channels.UV0, background=False, items=[item])
        covered = pixels[..., 3] > 0
        self.assertGreater(
            int(np.count_nonzero(covered)), WIDTH * HEIGHT // 2, "uv0 painted almost nothing"
        )
        xs = np.arange(2, WIDTH - 2)
        ys = np.arange(2, HEIGHT - 2)
        u = 2.0 * (xs + 0.5) / float(WIDTH)
        v = 2.0 * (1.0 - (ys + 0.5) / float(HEIGHT))
        # One horizontal sweep is one row of the checkerboard, so the vertical
        # position enters the parity as a constant.
        row = HEIGHT // 2
        got_r = pixels[row, xs, 0].astype(np.float64)
        got_b = pixels[row, xs, 2].astype(np.float64)
        row_parity = (
            np.floor(u * scale).astype(np.int64)
            + int(math.floor(v[row] * scale))
        ) % 2
        checker = np.where(row_parity == 0, 1.0, dark)
        clipped = (u > 1.0) | (v[row] > 1.0) | (u < 0.0) | (v[row] < 0.0)
        self.assertEqual(sorted(set(clipped.tolist())), [False, True],
                         "the fixture never leaves the unit square")
        want_r = np.minimum(255.0, 255.0 * u * checker)
        want_b = np.where(clipped, 255.0 * checker, 0.0)
        for label, got, want in (("red", got_r, want_r), ("blue", got_b, want_b)):
            self.assertLessEqual(
                int(np.max(np.abs(got - want))), 2,
                "uv0 %s lane: max error %d px against the clipping formula"
                % (label, int(np.max(np.abs(got - want)))),
            )
        # The point of the lane: two texels the red ramp cannot tell apart.
        edge = (np.abs(u - 1.0) < 4.0 / WIDTH) & (row_parity == 0)
        over = (np.abs(u - 1.7) < 4.0 / WIDTH) & (row_parity == 0)
        self.assertTrue(int(edge.sum()) and int(over.sum()), "no bright texels to compare")
        self.assertGreater(int(got_r[edge].min()), 250, got_r[edge].tolist())
        self.assertGreater(int(got_r[over].min()), 250, got_r[over].tolist())
        self.assertEqual(
            int(np.count_nonzero(got_b[edge] > 1)), 0, "u = 1.0 was flagged as clipped"
        )
        self.assertEqual(
            int(np.count_nonzero(got_b[over] < 250)), 0, "u = 1.7 was not flagged"
        )

    def test_an_unanswered_stream_is_painted_as_missing_not_as_a_guess(self):
        """A diagnostic channel may not invent the value it was asked to report.

        The lighting path needs a finite vector to survive, so ``shade_fragment``
        substitutes +Z for a zero length normal; that substitution is a stand-in, not
        a measurement, and the normal channels used to publish it as though the asset
        had answered. ``MISSING_STREAM`` is painted instead, in the four places an
        absent input is otherwise indistinguishable from a real one: a degenerate
        vertex normal, the world normal derived from it, a draw whose colour column is
        filler rather than data, and a draw with no tangent frame. Each is checked
        against the same fixture with the input real, so the magenta cannot be what the
        channel always paints.
        """
        magenta = np.asarray(channels.MISSING_STREAM_RGB, np.int16)
        aspect = float(WIDTH) / float(HEIGHT)
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        keep = []

        def item(geo, representation_index):
            return RenderItem(
                geo=_STATE["renderer"].geometry_cache.upload(geo, ident),
                node=representation_index, representation_index=representation_index,
            )

        broken = _fake.uv_plane_geometry(representation_index=24, half_x=aspect, half_y=1.0)
        broken.normals[:] = 0.0
        keep.append(broken)
        for name in ("vertex_normal", "world_normal"):
            pixels = render_plane(name, background=False, items=[item(broken, 24)])
            centre = pixels[HEIGHT // 2, WIDTH // 2, :3].astype(np.int16)
            self.assertTrue(
                bool(np.all(np.abs(centre - magenta) <= 1)),
                "%s published %s for a normal with no length, which is the +Z the "
                "lighting substitutes rather than the missing stream"
                % (name, centre.tolist()),
            )
        lit = _fake.uv_plane_geometry(representation_index=25, half_x=aspect, half_y=1.0)
        keep.append(lit)
        for name in ("vertex_normal", "world_normal"):
            pixels = render_plane(name, background=False, items=[item(lit, 25)])
            centre = pixels[HEIGHT // 2, WIDTH // 2, :3].astype(np.int16)
            self.assertFalse(
                bool(np.all(np.abs(centre - magenta) <= 1)),
                "%s paints %s for a real normal too, so the flag says nothing"
                % (name, centre.tolist()),
            )

        bare = _fake.cube_geometry(representation_index=26, half=0.7, with_colors=False)
        self.assertIsNone(bare.colors)
        keep.append(bare)
        bare_camera = camera_util.fit_view(bare.bounds, aspect)[:3]
        pixels = render_plane(
            "vertex_color", background=False, items=[item(bare, 26)], camera=bare_camera
        )
        centre = pixels[HEIGHT // 2, WIDTH // 2, :3].astype(np.int16)
        self.assertTrue(
            bool(np.all(np.abs(centre - magenta) <= 1)),
            "vertex_color painted %s for a draw whose colour field is filler rather than "
            "data; black would read the same as an asset that really stored (0,0,0)"
            % (centre.tolist(),),
        )
        coloured = _fake.cube_geometry(representation_index=27, half=0.7)
        keep.append(coloured)
        pixels = render_plane(
            "vertex_color", background=False, items=[item(coloured, 27)],
            camera=camera_util.fit_view(coloured.bounds, aspect)[:3],
        )
        self.assertFalse(
            bool(np.all(np.abs(pixels[HEIGHT // 2, WIDTH // 2, :3].astype(np.int16)
                               - magenta) <= 1)),
            "vertex_color paints the placeholder for coloured geometry too",
        )

        unframed = _fake.cube_geometry(representation_index=28, half=0.7, with_tangents=False)
        self.assertIsNone(unframed.tangents)
        keep.append(unframed)
        pixels = render_plane(
            "vertex_tangent", background=False, items=[item(unframed, 28)],
            camera=camera_util.fit_view(unframed.bounds, aspect)[:3],
        )
        centre = pixels[HEIGHT // 2, WIDTH // 2, :3].astype(np.int16)
        self.assertTrue(
            bool(np.all(np.abs(centre - magenta) <= 1)),
            "vertex_tangent painted %s for a draw with no tangent stream; that grey is "
            "the zero vector the vertex stage pads with, which an asset that really "
            "stored zero tangents also paints" % (centre.tolist(),),
        )
        framed = _fake.cube_geometry(representation_index=29, half=0.7)
        keep.append(framed)
        pixels = render_plane(
            "vertex_tangent", background=False, items=[item(framed, 29)],
            camera=camera_util.fit_view(framed.bounds, aspect)[:3],
        )
        self.assertFalse(
            bool(np.all(np.abs(pixels[HEIGHT // 2, WIDTH // 2, :3].astype(np.int16)
                               - magenta) <= 1)),
            "vertex_tangent paints the placeholder for an asset that has tangents too",
        )

    def test_base_color_channel_uses_the_material_constant(self):
        """Without a base color map the channel is the material color."""
        color = (0.85, 0.55, 0.35, 1.0)
        materials = _fake.material_table(count=1, color=color)
        pixels = render_plane("base_color", background=False, materials=materials)
        centre = pixels[HEIGHT // 2, WIDTH // 2, :3].astype(np.int16)
        want = np.round(np.array(color[:3]) * 255.0).astype(np.int16)
        self.assertLessEqual(
            int(np.max(np.abs(centre - want))), 1,
            "base_color %s, expected %s" % (centre.tolist(), want.tolist()),
        )
        other = render_plane(
            "base_color", background=False,
            materials=_fake.material_table(count=1, color=(0.1, 0.9, 0.2, 1.0)),
        )
        self.assertFalse(np.array_equal(centre, other[HEIGHT // 2, WIDTH // 2, :3]))

    def test_world_normal_falls_back_without_a_map(self):
        """No normal map must degrade to the vertex normal, never to black."""
        detailed = render_plane("world_normal", background=False)
        plain = render_plane("vertex_normal", background=False)
        self.assertTrue(
            np.array_equal(detailed, plain),
            "world_normal without a map should equal the stored vertex normal",
        )
        centre = detailed[HEIGHT // 2, WIDTH // 2, :3]
        self.assertGreater(int(centre.sum()), 300, "degraded channel drew black")

    def test_world_normal_uses_a_real_normal_map(self):
        """A generated normal map must perturb the shading normal."""
        path = _write_normal_map(_STATE.get("tmpdir"))
        materials = _fake.material_table(count=1, normal_map_path=path)
        plain = render_plane("world_normal", background=False,
                             materials=_STATE["default_materials"])
        perturbed = render_plane("world_normal", background=False, materials=materials)
        self.assertFalse(
            np.array_equal(plain, perturbed),
            "binding a normal map changed nothing in world_normal",
        )
        changed = int(np.count_nonzero(np.any(plain != perturbed, axis=2)))
        self.assertGreater(
            changed, WIDTH * HEIGHT * 0.05,
            "only %d pixels changed, the map is not being sampled" % changed,
        )
        entry = _STATE["renderer"].material_library.entry(0)
        self.assertIsNotNone(entry, "the material table produced no entry 0")
        self.assertTrue(
            entry.has_normal_map,
            "the frame changed but the normal map flag is off: %s" % entry.notes,
        )
        self.assertFalse(
            entry.has_base_color_map,
            "a normal map must not be reported as a base color map",
        )
        self.assertGreaterEqual(
            int(np.unique(perturbed[..., :3].reshape(-1, 3), axis=0).shape[0]), 2,
            "the perturbed frame is a single flat color",
        )
        interior = perturbed[HEIGHT // 2, WIDTH // 4:WIDTH - WIDTH // 4]
        self.assertEqual(int(interior[..., 3].min()), 255, "the map clipped geometry")
        self.assertEqual(int(plain[HEIGHT // 2, WIDTH // 2, 0]), int(plain[..., 0].max()))

    # -- alpha clipping ---------------------------------------------------

    def test_alpha_clip_thresholds_are_monotonic(self):
        """Raising the threshold must discard strictly more pixels.

        Measured on ``base_color``, one of the six material channels contract 9.2
        lets clip. ``vertex_normal`` is deliberately not used here: a vertex
        channel ignores the threshold entirely, which is the case after this one.
        """
        ramp = _alpha_ramp_geometry()
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        item = RenderItem(
            geo=_STATE["renderer"].geometry_cache.upload(ramp, ident),
            node=14, representation_index=14,
        )
        counts = []
        for clip in (0.1, 0.333, 0.9):
            pixels = render_plane(
                "base_color", background=False, items=[item],
                materials=_fake.material_table(count=1, alpha_clip=clip),
            )
            counts.append(_blank_pixels(pixels))
        self.assertGreater(counts[0], 0, "no threshold discarded anything: %s" % counts)
        self.assertLess(counts[0], counts[1], "0.1 vs 0.333: %s" % counts)
        self.assertLess(counts[1], counts[2], "0.333 vs 0.9: %s" % counts)
        # Two different questions, and phase 6 split them apart. A row that declares
        # no threshold inherits the frame value; a row that declares 0.0 asked for
        # "discard nothing" and must keep every pixel even against a frame threshold
        # of 0.9. The old shader read ``0.0`` as "unset", so both landed on the frame
        # value and a deliberate user 0 was silently turned into 0.9.
        inherit = render_plane(
            "base_color", background=False, items=[item],
            materials=_fake.material_table(count=1, alpha_clip=None),
            alpha_clip=0.9,
        )
        self.assertEqual(
            _blank_pixels(inherit), counts[2],
            "a material row that declares nothing must inherit the frame threshold",
        )
        for clip in (0.9, DEFAULT_ALPHA_CLIP):
            explicit_zero = render_plane(
                "base_color", background=False, items=[item],
                materials=_fake.material_table(count=1, alpha_clip=0.0),
                alpha_clip=clip,
            )
            self.assertEqual(
                _blank_pixels(explicit_zero), 0,
                "material alpha_clip 0.0 discarded pixels at frame threshold %s: %s"
                % (clip, _blank_pixels(explicit_zero)),
            )
        self.assertNotEqual(
            _blank_pixels(explicit_zero), _blank_pixels(inherit),
            "an explicit 0.0 and a silent row must not read the same",
        )
        self.assertLess(
            _blank_pixels(explicit_zero), counts[1],
            "a declared 0.0 must keep more pixels than the 0.333 threshold: blank "
            "%d at 0.0 versus %d at 0.333" % (0, counts[1]),
        )

    def test_alpha_clip_unset_is_a_negative_sentinel(self):
        """The packed record, not the pixels, is where unset has to be visible.

        ``0.0`` is inside the legal user range (``core.materials.ALPHA_CLIP_MIN``),
        so "the material says nothing" needs its own value. Both ends of the ABI are
        pinned here: the packer writes the sentinel, and the shader source that reads
        it is checked to compare against zero rather than against ``> 0.0``.
        """
        from atreeviewer.render.geometry import ALPHA_CLIP_UNSET, pack_material

        self.assertEqual(ALPHA_CLIP_UNSET, -1.0)
        self.assertLess(ALPHA_CLIP_UNSET, 0.0)
        self.assertTrue(
            np.all(np.isfinite(np.asarray([ALPHA_CLIP_UNSET], np.float32)))
        )
        silent = pack_material((1.0, 1.0, 1.0, 1.0), None, 0, 0, 0)
        self.assertEqual(float(silent[4]), ALPHA_CLIP_UNSET)
        zero = pack_material((1.0, 1.0, 1.0, 1.0), 0.0, 0, 0, 0)
        self.assertEqual(float(zero[4]), 0.0)
        self.assertNotEqual(float(silent[4]), float(zero[4]))
        # The library keeps the two cases apart end to end, including the synthetic
        # no table row, and re-packing for a two sided change must not lose it.
        library = MaterialLibrary(_STATE["device"])
        try:
            # Before any table: the synthetic row is the "nothing declared" case, so
            # it has to inherit the frame threshold instead of carrying a constant.
            before = library.fallback_entry()
            self.assertEqual(before.index, -1, "a table row was already installed")
            self.assertEqual(float(before.packed[4]), ALPHA_CLIP_UNSET,
                             "the no table row must inherit the frame threshold")
            entries = library.sync(
                _fake.material_table(count=2, alpha_clip=None,
                                     color=(1.0, 1.0, 1.0, 1.0))
            )
            self.assertEqual([entry.alpha_clip for entry in entries],
                             [ALPHA_CLIP_UNSET, ALPHA_CLIP_UNSET])
            entries = library.sync(_fake.material_table(count=1, alpha_clip=0.0))
            self.assertEqual(float(entries[0].packed[4]), 0.0)
            # Flipping the global two sided fallback re-packs the record: the explicit
            # 0.0 has to survive that round trip.
            self.assertTrue(library.set_two_sided_default(True))
            self.assertEqual(float(entries[0].packed[4]), 0.0,
                             "re-packing lost the declared threshold")
            # With a table installed the fallback answers with material 0, which kept
            # the declared 0.0 rather than the sentinel.
            self.assertEqual(float(library.fallback_entry().packed[4]), 0.0)
        finally:
            library.dispose()
        source = renderer_module.read_source_file("common")
        # The accessor, not the raw struct lane: the record is MATERIAL_SIZE bytes and
        # the threshold sits inside a packed vec4, so only the accessor names it.
        self.assertEqual(MATERIAL_SIZE, MATERIAL_FLOATS * 4)
        self.assertGreater(MATERIAL_ALPHA_CLIP_INDEX * 4, 0)
        self.assertLess(MATERIAL_ALPHA_CLIP_INDEX * 4, MATERIAL_SIZE)
        self.assertIn("mat_alpha_clip(mat) >= 0.0", source)
        self.assertNotIn("mat_alpha_clip(mat) > 0.0", source)
        # The default stays what core calls the default, wherever it is applied.
        from atreeviewer.core.materials import ALPHA_CLIP_MIN, DEFAULT_ALPHA_CLIP as CORE_DEFAULT
        from atreeviewer.core.materials import ALPHA_CLIP_MAX

        self.assertEqual(DEFAULT_ALPHA_CLIP, CORE_DEFAULT)
        self.assertTrue(ALPHA_CLIP_MIN <= DEFAULT_ALPHA_CLIP <= ALPHA_CLIP_MAX)
        self.assertLess(ALPHA_CLIP_UNSET, ALPHA_CLIP_MIN)

    def test_alpha_clip_only_applies_to_the_material_channels(self):
        """Contract 9.2: the discard lives in the material evaluation.

        The six material channels lose the fragments whose own alpha falls under the
        threshold. The eight vertex channels are diagnostics and must paint every
        covered pixel: an asset with a fully transparent diffuse texture still has to
        show its silhouette when the user is checking normals or uv sets.
        """
        ramp = _alpha_ramp_geometry(representation_index=15)
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        item = RenderItem(
            geo=_STATE["renderer"].geometry_cache.upload(ramp, ident),
            node=15, representation_index=15,
        )
        # The row stays silent so the frame threshold is the one doing the clipping:
        # phase 6 made ``0.0`` a legal declared value, and a declared 0.0 would ask
        # for no clipping at all rather than inherit anything.
        materials = _material_row(alpha_clip=None)
        cleared = {}
        for name in channels.ALL_CHANNELS:
            pixels = render_plane(
                name, background=False, items=[item], materials=materials,
                alpha_clip=0.9,
            )
            cleared[name] = _blank_pixels(pixels)
        for name in channels.MATERIAL_CHANNELS:
            self.assertGreater(
                cleared[name], 100,
                "%s must clip: %s" % (name, cleared),
            )
        for name in channels.VERTEX_CHANNELS:
            self.assertEqual(
                cleared[name], 0,
                "%s must ignore alpha clipping: %s" % (name, cleared),
            )
        # The other half of the same rule: a material that declares 0.0 asks for no
        # discard, and then not even the channels that sample a map may lose a pixel.
        # This is the case the old shader could not express at all.
        zero = _material_row(alpha_clip=0.0)
        for name in ("base_color", "world_normal", "roughness", "metallic", "specular"):
            pixels = render_plane(
                name, background=False, items=[item], materials=zero,
                alpha_clip=0.9,
            )
            self.assertEqual(
                _blank_pixels(pixels), 0,
                "%s clipped against a declared alpha_clip 0.0" % name,
            )
        # ``subsurface_color`` is left out of that half on purpose: the standard model
        # has no subsurface term, so it paints black and the bottom of the alpha ramp
        # genuinely reads as all zero bytes there. That is a fade, not a discard, and
        # ``_blank_pixels`` cannot tell them apart.

    def test_vertex_channels_ignore_the_map_altogether(self):
        """Evidence for 9.2: a diagnostic channel is identical with and without a map.

        A base color map that is the exact inverse of the material color is attached,
        then removed. ``base_color`` has to change because it multiplies the map and
        ``vertex_normal`` must be bit identical because it never reads one.
        """
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        plain = _fake.uv_plane_geometry(representation_index=16)
        item = RenderItem(
            geo=_STATE["renderer"].geometry_cache.upload(plain, ident),
            node=16, representation_index=16,
        )
        path = _write_base_color_map(_STATE.get("tmpdir"))
        mapped = _fake.material_table(count=1, base_color_map_path=path,
                                      color=(1.0, 1.0, 1.0, 1.0))
        unmapped = _fake.material_table(count=1, color=(1.0, 1.0, 1.0, 1.0))
        if not mapped.materials[0].base_color_map_path:
            self.skipTest("no material map fixture available")
        frames = {}
        for label, table in (("mapped", mapped), ("plain", unmapped)):
            for name in ("vertex_normal", "base_color"):
                frames[(label, name)] = render_plane(
                    name, background=False, items=[item], materials=table,
                )
        self.assertFalse(
            np.array_equal(frames[("mapped", "base_color")],
                           frames[("plain", "base_color")]),
            "base_color ignored the map it is supposed to sample",
        )
        self.assertTrue(
            np.array_equal(frames[("mapped", "vertex_normal")],
                           frames[("plain", "vertex_normal")]),
            "vertex_normal changed when a material map appeared, so it reads the map",
        )
        # And the frame is not empty, which is what makes the equality above a
        # statement about shading rather than about drawing nothing.
        self.assertGreater(
            int(np.count_nonzero(frames[("plain", "vertex_normal")][..., 3] > 0)), 2000,
        )

    def test_the_missing_stream_colour_cannot_be_reached_by_an_answer(self):
        """The placeholder is only a flag if the encodings it opposes cannot print it.

        Three claims sit in the ``MISSING_STREAM`` comment: one name and one value on
        each side of the ABI, no unit direction encoded as ``n * 0.5 + 0.5`` landing
        within one LSB of it, and the semantic vertex colour mode kept out of it by its
        own dimming. The first two make the colour readable in ``vertex_normal`` and
        ``world_normal``; the third is what stops ``vertex_color`` from confusing an
        absent stream with a present one. All three are swept here rather than trusted,
        because a palette coincidence would otherwise be indistinguishable from a
        report and no pixel test could tell them apart.
        """
        source = renderer_module.read_source_file("common")
        match = re.search(
            r"^const\s+MISSING_STREAM:\s*vec3<f32>\s*=\s*vec3<f32>\(([^)]*)\);",
            source, re.MULTILINE,
        )
        self.assertIsNotNone(match, "common.wgsl declares no MISSING_STREAM")
        lanes = tuple(int(round(float(v) * 255.0)) for v in match.group(1).split(","))
        self.assertEqual(
            lanes, tuple(channels.MISSING_STREAM_RGB),
            "the placeholder differs between Python %s and WGSL %s"
            % (list(channels.MISSING_STREAM_RGB), list(lanes)),
        )
        target = np.asarray(channels.MISSING_STREAM_RGB, np.float64)
        steps = np.linspace(-1.0, 1.0, 61)
        grid = np.stack(np.meshgrid(steps, steps, steps, indexing="ij"), -1).reshape(-1, 3)
        grid = grid[np.linalg.norm(grid, axis=1) > 1e-6]
        grid = grid / np.linalg.norm(grid, axis=1, keepdims=True)
        encoded = np.round((grid * 0.5 + 0.5) * 255.0)
        # Analytically the nearest unit direction is (1, -1, 1) / sqrt(3), 54 levels
        # away in every lane; a grid that coarse would need this to be much lower.
        self.assertGreaterEqual(
            int(np.min(np.max(np.abs(encoded - target), axis=1))), 50,
            "a real normal encodes within a few levels of the missing-stream colour",
        )
        # The semantic mode paints ``rgb * scale + (0, 0, a)``, so the blue lane can be
        # set to whatever the target wants and only the dimmed red and green are left to
        # argue. That makes the assertion below a best case, not a sample.
        scale = np.asarray(channels.VERTEX_COLOR_SEMANTIC_SCALE, np.float64)
        ramp = np.linspace(0.0, 1.0, 17)
        rgb = np.stack(np.meshgrid(ramp, ramp, ramp, indexing="ij"), -1).reshape(-1, 3)
        best = np.round(
            np.stack([rgb[:, 0] * scale[0], rgb[:, 1] * scale[1], np.ones(rgb.shape[0])], 1)
            * 255.0
        )
        self.assertGreaterEqual(
            int(np.min(np.max(np.abs(best - target), axis=1))), 100,
            "a coloured draw could print the placeholder in semantic mode",
        )

    def test_shared_uv_constants_match_the_shader_source(self):
        """Contract 9.2: one name and one value in Python and in WGSL."""
        source = renderer_module.read_source_file("common")
        for name, want in ((channels.UV_TILE_N, "UV_TILE_N"), (channels.UV_DARK, "UV_DARK")):
            match = re.search(
                r"^const\s+%s:\s*f32\s*=\s*([0-9.]+)u?\s*;" % re.escape(want),
                source, re.MULTILINE,
            )
            self.assertIsNotNone(match, "%s is missing from common.wgsl" % want)
            self.assertAlmostEqual(
                float(match.group(1)), float(name), places=6,
                msg="%s differs between Python (%s) and WGSL (%s)"
                    % (want, name, match.group(1)),
            )
        self.assertEqual(channels.UV_TILE_N, 8.0, "9.2 freezes UV_TILE_N = 8")
        self.assertEqual(channels.UV_DARK, 0.35, "9.2 freezes UV_DARK = 0.35")
        # The semantic vertex color encoding is the other shared literal.
        self.assertIn(
            "vec3<f32>(0.6, 0.6, 0.15)", source,
            "the semantic encoding from 9.2 must stay in the shader",
        )
        self.assertEqual(channels.VERTEX_COLOR_SEMANTIC_SCALE, (0.6, 0.6, 0.15))

    def test_the_dither_constants_match_the_shader_source(self):
        """Contract 10.40: one noise recipe in Python and in WGSL, and no clock in it.

        Every background gate grades against ``atreeviewer.render.background``, so a
        constant that drifted out of ``background.wgsl`` would make the tests agree with
        a picture nobody draws. The second half is the determinism claim: the offset is a
        function of the pixel alone, so a frame signature still means the same frame.
        """
        from atreeviewer.render import background as _bgmodel

        source = renderer_module.read_source_file("background")
        for want, name in (
            (_bgmodel.IGN_A, "IGN_A"),
            (_bgmodel.IGN_B, "IGN_B"),
            (_bgmodel.IGN_SCALE, "IGN_SCALE"),
            (_bgmodel.DITHER_STEP, "DITHER_STEP"),
        ):
            match = re.search(
                r"^const\s+%s:\s*f32\s*=\s*([0-9.]+)\s*;" % name, source, re.MULTILINE
            )
            self.assertIsNotNone(match, "%s is missing from background.wgsl" % name)
            self.assertAlmostEqual(
                float(match.group(1)), float(want), places=6,
                msg="%s differs between Python (%s) and WGSL (%s)"
                    % (name, want, match.group(1)),
            )
        self.assertEqual(
            _bgmodel.DITHER_STEP, 1.0,
            "the amplitude is one 8 bit step; more is visible speckle, less is no dither",
        )
        self.assertEqual(
            re.findall(r"ign_noise\(\s*([A-Za-z0-9_.]+)\s*\)", source),
            ["in.position.xy"],
            "the shader must feed the noise pixel coordinates and nothing else",
        )

    def test_the_sky_dither_is_anchored_to_its_pixel_centre(self):
        """Contract 10.98, the structural gate: the noise floors its position first.

        The 4x pass moves the fragment stage to one evaluation per sample, where
        ``@builtin(position)`` is one of the four sample offsets rather than the pixel
        centre. IGN decorrelates well inside a pixel, so hashing the raw location hands
        a pixel's samples four unrelated offsets and the resolve averages them back
        toward zero: the dither is gone and 10.40's banding returns -- measured without
        the anchoring at 19,088 of 24,000 pixels in the audit of e8533fe and 825,955 of
        1,024,000 here, four pixels in five. The companion case below can only see
        that when the driver really shades per sample, and WebGPU 23.2.10 lets it
        collapse the stage instead, so the shape of the anchor is pinned here from the
        source: ``ign_noise`` must floor its argument to the pixel origin, step back to
        the ``(0.5, 0.5)`` centre the CPU twin ``background.dither_offsets`` hashes, and
        be called with the per fragment position. Dropping any part of that returns the
        bands 10.40 retired, and this case names the shape so the removal is a decision
        rather than a slip.
        """
        source = renderer_module.read_source_file("background")
        fn = re.search(
            r"fn ign_noise\(pixel: vec2<f32>\) -> f32 \{(.*?)\n\}", source, re.DOTALL
        )
        self.assertIsNotNone(
            fn,
            "background.wgsl no longer defines ign_noise(pixel: vec2<f32>) -> f32, so "
            "nothing here can say whether the 4x resolve keeps the dither or averages "
            "it away and brings 10.40's banding back",
        )
        body = fn.group(1)
        self.assertRegex(
            body,
            r"floor\(\s*pixel\s*\)\s*\+\s*vec2<\s*f32\s*>\s*\(\s*0\.5\s*,\s*0\.5\s*\)",
            "ign_noise no longer re-anchors its position with floor(pixel) + "
            "vec2<f32>(0.5, 0.5): hashing a per sample location gives one pixel's four "
            "samples four unrelated offsets, the 4x resolve averages the dither away, "
            "and the banding 10.40 retired comes back (measured: 825,955 of 1,024,000 "
            "pixels move against the 1x frame)",
        )
        self.assertRegex(
            body, r"dot\(\s*centre",
            "ign_noise no longer hashes the re-anchored centre, so the floor above is "
            "decoration and a 4x resolve still averages the per sample offsets away",
        )
        self.assertEqual(
            re.findall(r"ign_noise\(\s*([A-Za-z0-9_.]+)\s*\)", source),
            ["in.position.xy"],
            "the dither call site no longer hands ign_noise the per fragment position: "
            "the floor inside it is what survives a 4x resolve, and feeding some other "
            "value reopens the averaging that returns 10.40's banding",
        )

    def test_the_pure_background_frame_survives_the_4x_resolve(self):
        """Contract 10.98, the behavioural gate: the resolved background is the 1x one.

        Two comparisons of one claim -- a frame that is only the sky ramp comes out of
        the 4x pass with its dither intact -- because WebGPU 23.2.10 lets the driver
        evaluate a fragment stage that touches no sample input once per pixel *or* once
        per sample, and only the second mode is where losing the anchor shows.

        The production comparison runs the renderer as the app does and takes the 1x
        reference from the same renderer on :class:`_OneSampleDevice`. Measured on this
        machine: 0 of 144,000 pixels differ, every byte identical, because the driver
        collapses the stage -- the anchor costs nothing where it changes nothing.

        The forced comparison is the one that can see the hazard on this GPU: it draws
        ``background.wgsl`` from disk, with a ``@builtin(sample_index)`` multiplied by
        zero into the fragment's output so the value cannot move but the stage can no
        longer be broadcast, into a ``sample_count=4`` attachment with a
        ``resolve_target`` and against the same variant at one sample. With the anchor
        this measured 0 of 1,024,000 (480x300: 0 of 144,000); with the ``floor`` lifted
        out of ``ign_noise`` the audit measured 19,088 of 24,000 on a linear attachment
        and 19,181 on an sRGB one, and this harness repeats it as 825,955 of 1,024,000.
        Where per-sample shading is legal with the anchor in place, the elevation ramp
        still curves inside a pixel: 15 of 24,000 on a linear target and 48 of 24,000
        on an sRGB one, every deviation a single LSB. So the predicate is the count and
        not ``LSB_TOLERANCE`` -- a lost dither is one LSB on four pixels in five, which
        is exactly what the two-per-mille budget and the one LSB ceiling together
        refuse.
        """
        if int(_STATE["renderer"].sample_count) < 2:
            self.skipTest(
                "the device renders at 1x (%s), so there is no resolve in the frame "
                "for the dither to survive"
                % (_STATE["renderer"].stats().get("msaa_fallback", "no reason noted"),)
            )

        four_x = render_plane("vertex_normal", background=True, items=[])
        assert_gradient_frame(self, four_x, "the 4x background frame",
                              *_STATE["plane_camera"][:2])
        reference = ViewerRenderer(
            _OneSampleDevice(_STATE["device"]), "rgba8unorm", WIDTH, HEIGHT
        )
        self.addCleanup(reference.dispose)
        # The same state render_plane writes on the shared renderer, on the 1x one.
        reference.set_background_enabled(True)
        reference.set_channel("vertex_normal")
        reference.set_camera(*_STATE["plane_camera"])
        reference.set_items([])
        one_x = offscreen.render_to_array(reference)
        assert_gradient_frame(self, one_x, "the 1x reference frame",
                              *_STATE["plane_camera"][:2])
        self.assertEqual(
            int(reference.sample_count), 1,
            "the degraded renderer did not fall back to one sample, so the reference "
            "frame is not a 1x picture and the comparison below would prove nothing",
        )
        moved, worst = _frame_delta(one_x, four_x)
        self.assertLessEqual(
            worst, 1,
            "the production 4x frame sits %d LSB from the 1x frame over %d pixels; the "
            "anchored dither leaves at most the 1 LSB of ramp curvature inside a pixel, "
            "and the 2 LSB_TOLERANCE measures are a distance to the model, not leave "
            "for a resolve to eat the noise with" % (worst, moved),
        )
        self.assertLessEqual(
            moved, DITHER_RESOLVE_MOVED_LIMIT,
            "the production 4x frame moved %d of %d pixels against the 1x reference "
            "(budget %d): the dither did not survive the resolve intact"
            % (moved, WIDTH * HEIGHT, DITHER_RESOLVE_MOVED_LIMIT),
        )

        forced_four, forced_one = self._forced_per_sample_frames()
        assert_gradient_frame(self, forced_one, "the forced per-sample 1x frame",
                              *_STATE["plane_camera"][:2])
        moved, worst = _frame_delta(forced_one, forced_four)
        self.assertLessEqual(
            worst, 1,
            "the per-sample-forced 4x frame sits %d LSB from its 1x pass over %d "
            "pixels; one LSB is the height map curving inside a pixel, two is a "
            "different dither value per sample reaching the stored byte, which the "
            "anchoring exists to prevent" % (worst, moved),
        )
        self.assertLessEqual(
            moved, DITHER_RESOLVE_MOVED_LIMIT,
            "with the fragment stage forced to shade per sample the resolve moved %d of "
            "%d background pixels against the 1x pass (budget %d; the audit measured 15 "
            "of 24,000 legal and 19,088 of 24,000 when the anchor was missing). The "
            "four samples hashed four offsets and the resolve averaged them back "
            "toward zero: 10.40's banding is back" % (moved, WIDTH * HEIGHT,
                                                      DITHER_RESOLVE_MOVED_LIMIT),
        )

    def _forced_per_sample_frames(self):
        """Draw the on-disk background at 4x-with-resolve and at 1x, shading per sample.

        A driver may broadcast the fragment stage to one evaluation per pixel (WebGPU
        23.2.10), and this machine's does, so comparing production frames cannot prove
        the dither survives a resolve everywhere. ``@builtin(sample_index)`` is the
        WGSL lever that forbids the broadcast; multiplying it by zero into the output
        keeps every stored byte untouched while forcing the evaluation, the same
        forcing the audit of e8533fe measured with. Returns ``(four_x, one_x)`` arrays
        of shape ``(HEIGHT, WIDTH, 4)``, drawn straight from
        ``renderer.read_shader("background")`` so a change to the shader moves these
        frames too.
        """
        combined, hits = re.subn(
            r"@fragment\s*\nfn fs_main\(in: BgVaryings\)",
            "struct BgVaryingsForced {\n"
            "    @builtin(position) position: vec4<f32>,\n"
            "    @builtin(sample_index) sample: u32,\n"
            "    @location(0) ndc: vec2<f32>,\n"
            "};\n\n@fragment\nfn fs_main(in: BgVaryingsForced)",
            renderer_module.read_shader("background"),
            count=1,
        )
        self.assertEqual(
            hits, 1,
            "the background fragment entry no longer has the shape the forcing harness "
            "rewrites, so per-sample evaluation cannot be demanded and this gate "
            "cannot see a resolve eating the dither",
        )
        combined, hits = re.subn(
            r"return finalize\(vec4<f32>\(rgb \+ vec3<f32>\(dither\), 1\.0\), "
            r"Frame\.srgb_target\);",
            "return finalize(vec4<f32>(rgb + vec3<f32>(dither) "
            "+ vec3<f32>(f32(in.sample) * 0.0), 1.0), Frame.srgb_target);",
            combined,
            count=1,
        )
        self.assertEqual(
            hits, 1,
            "the background pass no longer stores through the finalize call the sink "
            "hangs on, so the sample_index builtin would be dead code and the driver "
            "may broadcast the stage again",
        )
        view, proj, eye = _STATE["plane_camera"]
        block = renderer_module.pack_frame_uniform(
            view, proj, eye, 0, False, DEFAULT_ALPHA_CLIP
        )
        device = _STATE["device"]
        frames = []
        for samples in (4, 1):
            frames.append(self._draw_background_pass(device, combined, samples, block))
        return frames[0], frames[1]

    def _draw_background_pass(self, device, source, samples, block):
        """One fullscreen background drawn through a hand-built pass at ``samples``.

        The renderer owns its pipeline states and cannot be asked for per-sample
        shading, so the forced comparison needs its own pass: a ``samples``-sampled
        colour attachment resolved into a single-sample one, which is the shape
        contract 10.98 put the sky behind. The vertex stage of ``BgVaryings`` may not
        name the sample index, hence the rewritten input struct above, and the
        readback follows the same padded-stride copy ``offscreen`` uses.
        """
        label = "atree-channels-dither-forced-%dx" % samples
        color = device.create_texture(
            label=label + "-color",
            size=(WIDTH, HEIGHT, 1),
            sample_count=samples,
            dimension="2d",
            mip_level_count=1,
            format="rgba8unorm",
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT)
            | int(wgpu.TextureUsage.COPY_SRC),
        )
        resolve = None
        try:
            if samples > 1:
                resolve = device.create_texture(
                    label=label + "-resolve",
                    size=(WIDTH, HEIGHT, 1),
                    sample_count=1,
                    dimension="2d",
                    mip_level_count=1,
                    format="rgba8unorm",
                    usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT)
                    | int(wgpu.TextureUsage.COPY_SRC),
                )
            module = device.create_shader_module(label=label, code=source)
            layout = device.create_bind_group_layout(
                label=label + "-layout",
                entries=[{
                    "binding": 0,
                    "visibility": int(wgpu.ShaderStage.FRAGMENT),
                    "buffer": {
                        "type": "uniform",
                        "min_binding_size": renderer_module.FRAME_UNIFORM_SIZE,
                    },
                }],
            )
            pipeline = device.create_render_pipeline(
                label=label,
                layout=device.create_pipeline_layout(bind_group_layouts=[layout]),
                vertex={"module": module, "entry_point": "vs_main"},
                fragment={
                    "module": module,
                    "entry_point": "fs_main",
                    "targets": [{"format": "rgba8unorm"}],
                },
                primitive={"topology": wgpu.PrimitiveTopology.triangle_list},
                multisample={"count": samples},
            )
            buffer = device.create_buffer(
                label=label + "-frame",
                size=renderer_module.FRAME_UNIFORM_SIZE,
                usage=int(wgpu.BufferUsage.UNIFORM) | int(wgpu.BufferUsage.COPY_DST),
            )
            device.queue.write_buffer(buffer, 0, bytes(block))
            group = device.create_bind_group(
                label=label + "-group",
                layout=layout,
                entries=[{"binding": 0, "resource": {"buffer": buffer}}],
            )
            encoder = device.create_command_encoder(label=label)
            attachment = {
                "view": color.create_view(label=label + "-view"),
                "load_op": wgpu.LoadOp.clear,
                "store_op": wgpu.StoreOp.store,
                "clear_value": (0.0, 0.0, 0.0, 1.0),
            }
            if resolve is not None:
                attachment["resolve_target"] = resolve.create_view(
                    label=label + "-resolve-view")
            draw = encoder.begin_render_pass(color_attachments=[attachment])
            try:
                draw.set_pipeline(pipeline)
                draw.set_bind_group(0, group)
                draw.draw(3, 1)
            finally:
                draw.end()
            stride = offscreen.padded_stride(WIDTH)
            readback = device.create_buffer(
                label=label + "-readback",
                size=stride * HEIGHT,
                usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
            )
            target = resolve if resolve is not None else color
            encoder.copy_texture_to_buffer(
                {"texture": target, "mip_level": 0, "origin": (0, 0, 0)},
                {"buffer": readback, "offset": 0, "bytes_per_row": stride,
                 "rows_per_image": HEIGHT},
                (WIDTH, HEIGHT, 1),
            )
            device.queue.submit([encoder.finish()])
            try:
                readback.map_sync(wgpu.MapMode.READ)
                raw = np.frombuffer(
                    readback.read_mapped()[: stride * HEIGHT], np.uint8
                )
            finally:
                try:
                    readback.unmap()
                except Exception:
                    pass
            pixels = raw.reshape(HEIGHT, stride // 4, 4)[:, :WIDTH, :].copy()
            readback.destroy()
            return pixels
        except Exception as exc:
            text = str(exc)
            if "sample_index" in text or "SampleIndex" in text:
                self.skipTest(
                    "this wgpu build refuses @builtin(sample_index) in a fragment "
                    "stage, so per-sample evaluation cannot be forced here: %s"
                    % text.splitlines()[0][:160]
                )
            raise
        finally:
            for texture in (resolve, color):
                if texture is not None:
                    try:
                        texture._release()
                    except Exception:
                        pass

    def test_backend_and_overlay_capability_tables(self):
        """The UI builds its toggles from these, so they must be honest lists."""
        backends = channels.voxel_backends()
        self.assertIsInstance(backends, list)
        self.assertIn("hardware", backends)
        self.assertEqual(backends[0], "hardware", "hardware must stay the advertised default")
        for name in backends:
            self.assertTrue(name.isascii() and name, "backend name is not usable")
        for name in backends:
            if name == "hardware":
                continue
            self.assertTrue(
                os.path.isfile(
                    os.path.join(_ROOT, "atreeviewer", "render", "voxel_compute.py")
                ),
                "backend %s was advertised without a module behind it" % name,
            )
        self.assertTrue(
            renderer_module.ViewerRenderer.set_voxel_backend
            is not None,
            "the renderer must expose the backend switch",
        )
        layers = channels.debug_layers()
        self.assertEqual(
            layers,
            ["bvh_box", "lod_sphere", "representation_bounds", "mip_label",
             "selection_hull", "voxel_grid_hint"],
            "the overlay layer names are public API",
        )
        self.assertEqual(layers, channels.debug_layers(), "the order must be stable")
        for name in layers:
            self.assertTrue(channels.is_debug_layer(name))
        self.assertFalse(channels.is_debug_layer("no_such_layer"))

    def test_vertex_color_modes_switch_the_encoding(self):
        """``set_vertex_color_mode`` toggles raw and semantic without a reload."""
        renderer = _STATE["renderer"]
        self.assertEqual(renderer.vertex_color_mode(), "raw", "default is raw")
        self.assertEqual(channels.color_modes(), ["raw", "semantic"])
        with self.assertRaises(ValueError):
            renderer.set_vertex_color_mode("luminance")
        self.assertEqual(renderer.vertex_color_mode(), "raw")
        kwargs = dict(
            background=False,
            items=[_STATE["cube_item"]],
            camera=_STATE["cube_camera"],
        )
        try:
            raw = render_plane("vertex_color", **kwargs)
            self.assertEqual(renderer.stats()["vertex_color_mode"], "raw")
            renderer.set_vertex_color_mode("semantic")
            self.assertEqual(renderer.vertex_color_mode(), "semantic")
            semantic = render_plane("vertex_color", **kwargs)
            self.assertEqual(renderer.stats()["vertex_color_mode"], "semantic")
        finally:
            renderer.set_vertex_color_mode("raw")
        restored = render_plane("vertex_color", **kwargs)
        self.assertEqual(raw.shape, semantic.shape)
        self.assertEqual(semantic.shape, (HEIGHT, WIDTH, 4))
        covered = raw[..., 3] > 0
        self.assertGreater(int(np.count_nonzero(covered)), 2000, "the cube did not draw")
        # Contract 10.98: the alpha lane of a resolved frame is sample coverage, so a pixel of the
        # ring along the cube's silhouette reads 64, 127 or 191 rather than 255 -- measured 506 such
        # pixels on this fixture, and they are the anti aliasing this pass exists to produce, not the
        # stored vertex alpha reaching the target. What the case is about is the second thing: a
        # pixel every sample of which hit the cube is opaque in both modes, and switching the encoding
        # does not move coverage at all. That is a stricter pair than "no covered pixel is below 255",
        # which is what it used to say, and it is the same claim on the pixels that have a claim.
        assert_coverage_ladder(self, raw, "raw vertex_color")
        assert_coverage_ladder(self, semantic, "semantic vertex_color")
        solid = painted(raw)
        self.assertEqual(int(np.count_nonzero(raw[..., 3][solid] != 255)), 0,
                         "a fully covered pixel of the raw frame is not opaque")
        self.assertEqual(int(np.count_nonzero(semantic[..., 3][painted(semantic)] != 255)), 0,
                         "a fully covered pixel of the semantic frame is not opaque")
        self.assertTrue(
            np.array_equal(raw[..., 3], semantic[..., 3]),
            "the two encodings disagree about coverage: %d pixels carry a different alpha"
            % int(np.count_nonzero(np.any(raw[..., 3:4] != semantic[..., 3:4], axis=2))),
        )
        self.assertGreater(int(np.count_nonzero(ring_pixels(raw))), 0,
                           "the cube painted no partially covered pixel, so the 4x geometry pass "
                           "resolved nothing to compare the two encodings over")
        changed = int(np.count_nonzero(np.any(raw != semantic, axis=2) & covered))
        self.assertGreater(changed, 200, "the semantic mode changed nothing")
        self.assertEqual(
            int(np.count_nonzero((raw[..., 3] > 0) != (semantic[..., 3] > 0))), 0,
            "the modes disagreed about which pixels the geometry covers",
        )
        self.assertTrue(
            np.array_equal(restored, raw), "raw did not restore the exact frame",
        )

    # -- voxel expansion --------------------------------------------------

    def test_voxel_box_expansion(self):
        """Counts and centres must follow the contract brick formula."""
        bricks = [((0, 0, 0), [(0, 0, 0), (1, 0, 0)]), ((0, 2, 0), [(0, 0, 0)])]
        geo = _fake.brick_voxel_geometry(representation_index=99, lod_error=0.25, bricks=bricks)
        positions, indices = voxel_boxes(geo)
        voxel_count = sum(len(offsets) for _origin, offsets in bricks)
        self.assertEqual(positions.shape, (voxel_count * VERTS_PER_VOXEL, 3))
        self.assertEqual(indices.shape, (voxel_count * INDICES_PER_VOXEL,))
        self.assertEqual(indices.dtype, np.uint32)
        self.assertLess(int(indices.max()), positions.shape[0])
        self.assertEqual(indices.size // 3, voxel_count * TRIS_PER_VOXEL)

        centres = []
        for origin, offsets in bricks:
            for (x, y, z) in offsets:
                centres.append(
                    (np.array(origin, np.float32) + np.array([x, y, z], np.float32) + 0.5)
                    * np.float32(0.25)
                )
        for index, centre in enumerate(centres):
            block = positions[index * VERTS_PER_VOXEL:(index + 1) * VERTS_PER_VOXEL]
            got = block.mean(axis=0)
            self.assertLess(
                float(np.max(np.abs(got - centre))), 1.0e-5,
                "voxel %d centre %s, expected %s" % (index, got.tolist(), centre.tolist()),
            )
            # Box edge length equals lod_error in every axis.
            extent = block.max(axis=0) - block.min(axis=0)
            self.assertLess(float(np.max(np.abs(extent - 0.25))), 1.0e-5)

    def test_voxel_representation_renders_and_matches_mesh(self):
        """A voxel representation must draw with the same channel semantics.

        The background is switched off so ``alpha > 0`` really means "this texel
        was written by the geometry". With the gradient enabled every empty
        pixel carries alpha 1 and the mask would select the background instead.
        """
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        # A solid 2x2x2 block reads better than DEFAULT_BRICKS here: the shared
        # fake representation is deliberately sparse, so a coverage fraction would have
        # to be tuned to the spread of the brick origins instead of the pipeline.
        offsets = [
            (x, y, z) for x in (0, 1) for y in (0, 1) for z in (0, 1)
        ]
        dense = _fake.brick_voxel_geometry(
            representation_index=22, lod_error=0.12, bricks=[((0, 0, 0), offsets)]
        )
        # A byte of 0 states a needle: the distribution has no width, so the visible
        # mean of its half is the stored axis and the whole representation has to come back
        # as one colour. That is what makes the count below a test of the attributes
        # surviving box expansion rather than of the camera.
        dense.colors[:, 3] = np.float32(0.0)
        self.assertEqual(dense.positions.shape[0], 8)
        item = RenderItem(
            geo=_STATE["renderer"].geometry_cache.upload(dense, ident),
            node=22, representation_index=22,
        )
        scene = [item]
        camera = camera_util.fit_view(dense.bounds, WIDTH / HEIGHT)[:3]
        pixels = self._render_scene(scene, camera, channel="vertex_normal",
                                    background=False)
        touched = pixels[..., 3] > 0
        self.assertGreater(
            int(touched.sum()), WIDTH * HEIGHT * 0.25,
            "the fitted voxel representation covered only %d pixels" % int(touched.sum()),
        )
        self.assertLess(
            int(touched.sum()), WIDTH * HEIGHT,
            "the voxels covered the whole frame, the camera is not fitted",
        )
        normals = self._render_scene(scene, camera,
                                     channel="vertex_normal", background=False)
        assert_coverage_ladder(self, normals, "needle voxel block")
        # The fake voxel attribute is a flat +Z normal and the byte above says the
        # distribution is a needle, so every drawn texel is the same color, which also
        # proves the attributes survived expansion. Contract 10.98 says which texels that
        # sentence covers: a pixel every sample of which hit the block holds the attribute,
        # and a ring pixel holds the same colour times its coverage -- measured 459 ring
        # pixels reading [32, 32, 64], [64, 64, 127] and [95, 95, 191] under a solid frame
        # of [127, 127, 255], which is one quarter, one half and three quarters of it. So
        # the needle is asserted over the solid mask and the ring is asserted to be scalings
        # of that same needle, which says more than the old single value set did.
        solid = painted(normals)
        values = np.unique(normals[solid][:, :3], axis=0)
        self.assertEqual(
            int(values.shape[0]), 1, "voxel normals vary: %s" % values[:4].tolist()
        )
        self.assertTrue(all(abs(int(v) - 128) <= 1 for v in values[0][:2]))
        self.assertEqual(int(values[0][2]), 255)
        ring = ring_pixels(normals)
        ring_rows = np.unique(normals[ring][:, :3], axis=0)
        pure = values[0].astype(np.float64)
        samples = int(_STATE["renderer"].sample_count)
        off = [min(
            float(np.max(np.abs(row - pure * float(weight) / float(samples))))
            for weight in range(1, samples)
        ) for row in ring_rows]
        self.assertLessEqual(
            max(off, default=0.0), 1.0,
            "a partially covered pixel of a needle representation is not the needle scaled by its "
            "coverage: worst %s LSB against %s over %d ring pixels"
            % (round(max(off, default=0.0), 2), pure.tolist(), len(off)),
        )
        if samples > 1:
            self.assertGreater(
                int(ring.sum()), 0,
                "the block painted no partially covered pixel, so the resolve produced the outline "
                "one sample per pixel would have",
            )
        # The same representation with the fixture's byte of 0.25 says the lobe has width, and
        # from contract 10.58 the channels read that: the painted direction is the mean of
        # the visible half, which leans off the axis toward the eye. A solid block is a
        # wide cone of eye directions, so the lean is measured as how much of the answer is
        # still the axis rather than as a colour bound: median share 0.948 against 1.000 for
        # a needle, and the spread of the picture is what the attribute survived into.
        wide = _fake.brick_voxel_geometry(
            representation_index=23, lod_error=0.12, bricks=[((0, 0, 0), offsets)]
        )
        wide_frame = self._render_scene(
            [RenderItem(geo=_STATE["renderer"].geometry_cache.upload(
                wide, ident), node=23, representation_index=23)],
            camera, channel="vertex_normal", background=False)
        # Same reason as above for the needle: the share of the axis is a property of the direction
        # the geometry stores, and a ring pixel reports the mean of one sample set scaled by its
        # coverage, which drags ``share.min()`` toward zero without any voxel turning that way.
        wide_mask = painted(wide_frame)
        wide_values = np.unique(wide_frame[wide_mask][:, :3], axis=0)
        self.assertGreater(
            int(wide_values.shape[0]), 1,
            "a byte of 0.25 was ignored, so the channel still paints the stored axis "
            "wherever the distribution has width",
        )
        lean = (wide_frame[wide_mask][:, :3].astype(np.float64) / 255.0 - 0.5) * 2.0
        share = lean[:, 2] / np.linalg.norm(lean, axis=1)
        self.assertGreater(
            float(np.median(share)), 0.9,
            "a byte of 0.25 abandoned the axis it is stored on: median share %.3f"
            % float(np.median(share)),
        )
        self.assertGreater(
            float(share.min()), 0.0,
            "the lean of a 0.25 byte crossed past the plane through the axis: min %.3f"
            % float(share.min()),
        )
        # The shared sparse representation from setUpModule must draw too, because the
        # scene shots depend on it.
        sparse = self._render_scene([_STATE["voxel_item"]], _STATE["voxel_camera"],
                                    channel="vertex_normal", background=False)
        self.assertGreater(
            int(np.count_nonzero(sparse[..., 3] > 0)), 1000,
            "the sparse DEFAULT_BRICKS representation did not draw",
        )
        # The same representation drawn in another channel must own the same pixels,
        # otherwise box expansion is only partially wired into the pipeline.
        for channel in ("base_color", "vertex_color", "uv0"):
            other = self._render_scene(scene, camera, channel=channel,
                                       background=False)
            self.assertEqual(
                int(np.count_nonzero(other[..., 3] > 0)), int(touched.sum()),
                "channel %s changed the covered pixel count of the voxel representation"
                % channel,
            )
            self.assertEqual(
                int(np.count_nonzero(painted(other))), int(solid.sum()),
                "channel %s changed how many pixels of the voxel representation every sample "
                "covers, which is depth and outline and not the attribute on show" % channel,
            )

    # -- timing, sizing, lifetime ----------------------------------------

    def test_last_frame_ms_positive_and_grows_with_work(self):
        renderer = _STATE["renderer"]
        small = [_STATE["cube_item"]]
        large = [_STATE["cube_item"], _STATE["voxel_item"]] * 24
        self.assertGreater(_time_frames(renderer, small, 5), 0.0)
        # A single representation of the same size as the small scene: same draw count,
        # so the first number is a real duration and not a stub.
        small_ms = _median_frame_ms(renderer, small)
        large_ms = _median_frame_ms(renderer, large)
        self.assertGreater(
            large_ms, small_ms,
            "%d draws did not cost more than 1: %.3f vs %.3f ms"
            % (len(large), large_ms, small_ms),
        )
        self.assertGreater(renderer.last_frame_ms(), 0.0)
        self.assertGreaterEqual(renderer.last_submit_ms(), 0.0)
        self.assertGreater(renderer.frame_count, 0)

    def test_resize_still_renders(self):
        renderer = _STATE["renderer"]
        renderer.set_channel("vertex_normal")
        renderer.set_items([_STATE["cube_item"]])
        renderer.set_camera(*_STATE["cube_camera"])
        before = offscreen.render_to_array(renderer)
        self.assertEqual(before.shape, (HEIGHT, WIDTH, 4))
        # Widths that are not multiples of 64 force readback row padding.
        for width, height in ((97, 61), (64, 64), (320, 240)):
            renderer.resize(width, height)
            pixels = offscreen.render_to_array(renderer)
            self.assertEqual(pixels.shape, (height, width, 4))
            self.assertGreater(
                int(np.count_nonzero(np.any(pixels != pixels[0, 0], axis=2))), 0,
                "frame at %dx%d is a single flat color" % (width, height),
            )
            self.assertGreater(renderer.last_frame_ms(), 0.0)
        renderer.resize(WIDTH, HEIGHT)
        after = offscreen.render_to_array(renderer)
        self.assertEqual(before.tobytes(), after.tobytes(),
                         "resizing back did not restore the frame")

    def test_idle_frame_is_not_cleared(self):
        """Reading twice without re-rendering must return the same image."""
        renderer = _STATE["renderer"]
        renderer.set_items([_STATE["cube_item"]])
        renderer.set_camera(*_STATE["cube_camera"])
        renderer.set_channel("vertex_normal")
        first = offscreen.render_to_array(renderer)
        second = offscreen.render_to_array(renderer, present=False)
        self.assertEqual(first.tobytes(), second.tobytes())

    def test_dispose_releases_and_rejects_later_frames(self):
        device = _STATE["renderer"]._device
        orphan = ViewerRenderer(device, "rgba8unorm", 64, 64)
        orphan.set_items([_STATE["cube_item"]])
        orphan.render()
        orphan.dispose()
        orphan.dispose()  # idempotent
        with self.assertRaises(RuntimeError):
            orphan.render()
        # The shared renderer must survive the orphan's teardown.
        self.assertGreater(offscreen.render_to_array(_STATE["renderer"]).size, 0)

    def test_unknown_channel_is_rejected(self):
        with self.assertRaises(KeyError):
            channels.channel_code("nope")
        with self.assertRaises(KeyError):
            _STATE["renderer"].set_channel("nope")

    def test_geometry_cache_reuses_uploads(self):
        """Same geometry and transform must reuse the buffers, new transform may not."""
        renderer = _STATE["renderer"]
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        stats = renderer.geometry_cache.stats()
        uploads, entries, hits = stats["uploads"], stats["entries"], stats["hits"]
        self.assertGreater(entries, 0, "setUpModule uploaded nothing")
        again = renderer.geometry_cache.upload(_STATE["cube"], ident)
        after = renderer.geometry_cache.stats()
        self.assertIs(again, _STATE["cube_item"].geo)
        self.assertEqual(after["uploads"], uploads, "a cache hit counted as an upload")
        self.assertEqual(after["entries"], entries)
        self.assertEqual(after["hits"], hits + 1)
        moved = np.diag([2.0, 2.0, 2.0, 1.0]).astype(np.float32)
        other = renderer.geometry_cache.upload(_STATE["cube"], moved)
        self.assertIsNot(other, again)
        after = renderer.geometry_cache.stats()
        self.assertEqual(after["uploads"], uploads + 1)
        self.assertEqual(after["entries"], entries + 1)
        # The moved placement is a second draw over bytes the device already holds, because
        # the transform is a per draw uniform rather than baked geometry. So it writes
        # nothing and allocates nothing: that is the entire performance claim, and the entry
        # count above is what stays independent of it.
        self.assertIs(other.vertex_buffer, again.vertex_buffer)
        self.assertIs(other.index_buffer, again.index_buffer)
        self.assertEqual(other.byte_size, again.byte_size)
        self.assertEqual(
            after["vertex_bytes"], stats["vertex_bytes"],
            "a placement that reused a buffer set uploaded it again",
        )
        self.assertEqual(after["sets"], stats["sets"], "a placement made a second buffer set")
        self.assertEqual(after["shares"], stats["shares"] + 1,
                         "a placement that joined a set was not counted as a share")
        # release(geo) without a transform drops every entry for that geometry,
        # so both cube entries go and the live entry count falls below the start.
        renderer.geometry_cache.release(_STATE["cube"])
        final = renderer.geometry_cache.stats()
        self.assertEqual(final["entries"], entries - 1)
        self.assertEqual(final["uploads"], uploads + 1, "release must not re-upload")
        fresh = renderer.geometry_cache.upload(_STATE["cube"], ident)
        self.assertIsNot(fresh, again, "the released entry was not really dropped")
        # The release above destroyed the buffers the shared item points at, so
        # hand the live entry back. Without this every later case (name order)
        # that draws _STATE["cube_item"] renders an empty frame.
        _STATE["cube_item"].geo = fresh
        drawn = render_plane(
            "vertex_color", background=False, items=[_STATE["cube_item"]],
            camera=_STATE["cube_camera"],
        )
        self.assertGreater(
            int(np.count_nonzero(drawn[..., 3] > 0)), 2000,
            "the restored cube item does not draw after re-upload",
        )

        # The packed-stride claim belongs to an upload that really allocates, so it runs
        # last and on a representation this cache has never seen. Two reasons: the entry
        # and upload arithmetic above then describes the cube alone, and a failure here
        # cannot leave _STATE["cube_item"] naming buffers this case had already destroyed.
        fresh_geo = _fake.cube_geometry(representation_index=39, half=0.35)
        mark = renderer.geometry_cache.stats()
        renderer.geometry_cache.upload(fresh_geo, ident)
        grown = renderer.geometry_cache.stats()
        expect_bytes = int(fresh_geo.positions.shape[0]) * VERTEX_STRIDE
        self.assertEqual(
            grown["vertex_bytes"] - mark["vertex_bytes"], expect_bytes,
            "vertex_bytes must account for the packed stride, not the raw xyz",
        )
        self.assertEqual(grown["sets"] - mark["sets"], 1,
                         "a representation nobody had drawn made no buffer set")
        renderer.geometry_cache.release(fresh_geo)

    def test_geometry_cache_detects_a_recycled_id(self):
        """A reused address must not inherit another geometry's buffers.

        The cache key contains ``id(geo)``, and CPython hands the same address
        to the next object as soon as the old one is collected, so an entry has
        to prove it still belongs to the object being uploaded. Waiting for the
        allocator to repeat an address is not reproducible, so the test
        installs the collision itself: the buffers of a dead geometry are put
        under the live geometry's key, and ``upload`` must refuse them.
        """
        cache = _STATE["renderer"].geometry_cache
        ident = np.eye(4, dtype=np.float32)
        victim = _fake.cube_geometry(representation_index=41, half=0.5)
        entry = cache.upload(victim, ident)
        self.assertEqual(entry.representation_index, 41)
        key = cache.key_for(victim, ident)
        self.assertIn(key, cache._entries, "the upload did not register a key")

        heir = _fake.cube_geometry(representation_index=42, half=0.25)
        heir_key = cache.key_for(heir, ident)
        # Running another render module first in the same process really does put a
        # dead geometry under this address, so clear it before reading the counters.
        _retire_key(cache, heir_key)
        self.assertNotIn(heir_key, cache._entries, "the injected key must start free")
        before = cache.stats()
        cache._entries[heir_key] = entry
        try:
            again = cache.upload(heir, ident)
        finally:
            cache.release(heir)
        self.assertIsNot(again, entry, "the cache served the dead geometry buffers")
        self.assertEqual(again.representation_index, 42)
        self.assertEqual(again.vertex_count, heir.positions.shape[0])
        self.assertLess(
            float(again.bounds[1][0]), float(entry.bounds[1][0]),
            "the new entry kept the wider bounds of the dead geometry",
        )
        after = cache.stats()
        self.assertEqual(after["stale"], before["stale"] + 1)
        self.assertEqual(after["uploads"], before["uploads"] + 1)
        self.assertEqual(after["hits"], before["hits"], "a stale hit must count as a miss")
        # release(heir) must not touch the entry that still belongs to another
        # object under a different key.
        self.assertEqual(after["entries"], before["entries"])
        self.assertIn(key, cache._entries, "release dropped an unrelated entry")
        cache.release(victim)
        self.assertNotIn(key, cache._entries, "the original entry must be droppable")
        self.assertEqual(
            cache.stats()["entries"], before["entries"] - 1,
            "the entry count after releasing both cubes is wrong",
        )

    def test_a_retired_recycled_entry_keeps_drawing_for_its_holder(self):
        """Refusing a recycled address must not destroy buffers somebody is drawing.

        The guard in ``upload`` has to make sure the incoming geometry does not inherit
        the dead one's buffers, and the honest way to retire the old entry is the way
        ``_evict`` already retires one: drop the cache reference.  Calling ``release()``
        there destroyed the buffers of an entry a live item list still held, which both
        dropped representations from a frame and risks the uncatchable submit panic the method
        docstring warns about.  The phase 7 measurement hit exactly this with three
        renderers on one device, which is why the surviving holder's buffers are asserted
        here instead of the failure being argued about.
        """
        cache = _STATE["renderer"].geometry_cache
        ident = np.eye(4, dtype=np.float32)
        holder = _fake.cube_geometry(representation_index=43, half=0.5)
        entry = cache.upload(holder, ident)
        buffers = (entry.vertex_buffer, entry.index_buffer, entry.voxel_buffer)
        self.assertIsNotNone(entry.vertex_buffer)
        heir = _fake.cube_geometry(representation_index=44, half=0.25)
        heir_key = cache.key_for(heir, ident)
        _retire_key(cache, heir_key)
        cache._entries[heir_key] = entry
        before = cache.stats()
        try:
            again = cache.upload(heir, ident)
        finally:
            cache.release(heir)
        try:
            self.assertIsNot(again, entry, "the recycled address was served")
            self.assertIs(entry.vertex_buffer, buffers[0])
            self.assertIs(entry.index_buffer, buffers[1])
            self.assertIsNotNone(
                entry.vertex_buffer,
                "retiring a stale entry destroyed buffers its holder still draws",
            )
            after = cache.stats()
            self.assertEqual(after["stale"], before["stale"] + 1)
            self.assertLess(after["live_bytes"], before["live_bytes"])
        finally:
            cache.release(holder)
            self.assertIsNone(entry.vertex_buffer, "release must still destroy")

    def test_a_frame_that_loses_released_geometry_says_so(self):
        """An explicit caller release is legitimate, but the frame must neither crash nor go quiet.

        ``GeometryCache.release`` destroys, so a draw record built before it names
        buffers that no longer exist.  Handing one to the pass is the worst failure mode
        in this layer: wgpu aborts the process inside ``wgpuQueueSubmit`` with a Rust
        panic and no Python exception, which is how this case presented when the phase 7
        measurement hit it.  The record is now dropped, and contract 10.3 still wants the
        lost representations named rather than vanished, so the frame carries a runtime note.
        """
        renderer = ViewerRenderer(_STATE["device"], "rgba8unorm", 96, 72)
        self.addCleanup(renderer.dispose)
        renderer.set_materials(_STATE["default_materials"])
        renderer.set_channel("vertex_normal")
        geometry = _fake.cube_geometry(representation_index=51, half=0.7)
        renderer.set_camera(*camera_util.fit_view(geometry.bounds, 96.0 / 72.0)[:3])
        ident = np.eye(4, dtype=np.float32)
        entry = renderer.geometry_cache.upload(geometry, ident)
        renderer.set_items([RenderItem(geo=entry, node=1, representation_index=51)])
        renderer.render()
        self.assertEqual(renderer.stats()["draws"], 1)
        plain = renderer.read_pixels()
        renderer.geometry_cache.release(geometry, ident)
        self.assertIsNone(entry.vertex_buffer, "release was expected to destroy")
        frame_ms = renderer.render()
        self.assertGreater(frame_ms, 0.0, "the frame after the release was not recorded")
        pixels = renderer.read_pixels()
        # ``stats()["notes"]`` is the frame lane: the release is a fact about the frames
        # built from the released geometry, so it may not be recorded as a standing
        # property of the session (contract 10.72).
        notes = renderer.stats()["notes"]
        self.assertTrue(
            any("no buffers" in note for note in notes),
            "a frame that dropped its only geometry reported nothing: %s" % notes,
        )
        # Only the background is left, so the representation's pixels are gone as well -- the
        # note describes a real loss rather than a bookkeeping complaint.
        self.assertFalse(np.array_equal(plain[..., :3], pixels[..., :3]))

    def test_a_frame_fact_lives_in_the_frame_lane_only(self):
        """Two scopes, two lanes (contract 10.72).

        A sentence about the frame being assembled used to be written into the session
        lane, which is capped, never reset and documented as session-visible: one compute
        jitter made the status bar claim "this frame draws them through the hardware
        pipeline" for the rest of the session, in the present tense, about frames that
        were not drawn that way.  ``_note_frame`` is the frame lane and dies with the
        frame; ``_note`` keeps the session scope.
        """
        renderer = ViewerRenderer(_STATE["device"], "rgba8unorm", 96, 72)
        self.addCleanup(renderer.dispose)
        renderer.set_materials(_STATE["default_materials"])
        frame_fact = "this frame draws them through the hardware pipeline"
        session_fact = "compute voxel backend unavailable (nothing)"
        renderer._note_frame(frame_fact)
        renderer._note(session_fact)
        notes = renderer.fidelity_notes()
        self.assertIn(frame_fact, notes["frame"], notes)
        self.assertNotIn(frame_fact, notes["runtime"], notes)
        self.assertIn(session_fact, notes["runtime"], notes)
        # One shape, not two: the stats route and the note route read the same lane.
        self.assertEqual(renderer.stats()["notes"], notes["frame"], renderer.stats())
        renderer.set_items([])
        renderer.render()
        notes = renderer.fidelity_notes()
        self.assertEqual(
            notes["frame"], [],
            "a fact about one frame was still being read out of the next one: %s" % (notes,),
        )
        self.assertIn(session_fact, notes["runtime"], notes)
        self.assertEqual(renderer.stats()["notes"], [], renderer.stats())

    def test_device_and_channel_helpers(self):
        self.assertEqual(
            channels.channel_name(channels.channel_code("uv2")), channels.UV2
        )
        flags = _fake.FakeResourceFlags(num_tex_coords=1)
        described = channels.describe_channels(flags)
        self.assertEqual([item["name"] for item in described], channels.ALL_CHANNELS)
        self.assertEqual(
            [item["name"] for item in described if item["available"]],
            channels.available_channels(flags),
        )
        hidden = [item for item in described if not item["available"]]
        self.assertTrue(all(item["reason"] for item in hidden),
                        "an unavailable channel must say why")

    def test_device_describe_reports_the_environment(self):
        """``describe()`` feeds the CLI ``stats`` command, so it must be honest.

        Every value has to be JSON friendly and ASCII, and a limit the runtime
        does not expose must come back as None. Reporting an unreported limit as
        zero would tell a caller that no index buffer is allowed.
        """
        info = device_util.describe()
        dev = device_util.get_device()[1]
        for key in ("summary", "backend", "device", "vendor", "adapter_type"):
            self.assertIsInstance(info[key], str)
            self.assertTrue(info[key].isascii(), "%s is not ASCII" % key)
        self.assertTrue(info["summary"], "no adapter summary was reported")
        self.assertIn(info["backend"], ("Vulkan", "D3D12", "Metal", "GL", "OpenGL"))
        self.assertIsInstance(info["features"], list)
        self.assertGreater(len(info["features"]), 0)
        self.assertTrue(all(isinstance(f, str) and f.isascii() for f in info["features"]))
        self.assertIsInstance(info["requested_features"], list)
        limits = info["limits"]
        self.assertIn("max_texture_dimension_2d", limits)
        self.assertGreaterEqual(limits["max_texture_dimension_2d"], 2048)
        self.assertGreaterEqual(limits["max_storage_buffer_binding_size"], 1 << 20)
        reported = dict(dev.limits)
        for name, value in limits.items():
            if name.replace("_", "-") not in reported:
                self.assertIsNone(
                    value, "%s is not exposed by this runtime and must not be a zero"
                    % name
                )
        # The snake_case and kebab-case spellings must read the same limit.
        self.assertEqual(
            device_util.limit(dev, "max_bind_groups"),
            device_util.limit(dev, "max-bind-groups"),
        )
        self.assertEqual(
            device_util.limit(dev, "not-a-limit", 7), 7,
            "an unknown limit must fall back to the caller default",
        )

    def test_the_adapter_selection_says_how_it_was_made(self):
        """``describe()["selection"]`` is the record of why this GPU answers.

        A machine with an integrated and a discrete adapter can end up on either, and the
        route decides what the numbers mean: a backend filter, the runtime's own pick,
        a discrete scan, catalog order, or an override from the environment. The path
        was being thrown away before, so ``stats`` showed an adapter with no story,
        and a reader could not tell a fallback adapter from the one the tool preferred.
        The record belongs to the adapter it describes, not to the process: one module
        dict let a ``pick_adapter`` for another GPU overwrite the live adapter's story,
        so the report attributed a route the described device never went through.  And
        a pick that failed has to leave nothing behind, neither a working record nor a
        claim about the live adapter.
        """
        live = device_util.get_device()[0]
        live_route = device_util.selection_for(live)
        info = device_util.describe()
        selection = info["selection"]
        self.assertEqual(
            selection, live_route,
            "the report described a route other than the described adapter's own",
        )
        self.assertIsInstance(selection, dict)
        for key, value in selection.items():
            self.assertIsInstance(key, str)
            self.assertIsInstance(value, str)
            self.assertTrue(key.isascii() and value.isascii(), "%s=%r" % (key, value))
        path = selection.get("path")
        self.assertTrue(path, "no selection path was recorded for the live adapter")
        self.assertIn(
            path,
            ("runtime request", "catalog order", "discrete scan", "wgpu global default"),
            "an undocumented selection route reached the report: %r" % path,
        )
        # The override is a selection like any other, and it is the only route the
        # test can drive without depending on how many adapters this machine has.
        previous = os.environ.get("ATREEVIEWER_ADAPTER_INDEX")
        try:
            os.environ["ATREEVIEWER_ADAPTER_INDEX"] = "0"
            chosen = device_util.pick_adapter()
            self.assertEqual(
                device_util.selection_for(chosen).get("path"),
                "adapter index 0 override",
                "the environment override vanished from the selection record",
            )
            # Whichever adapter the override named is the one the record describes.  On
            # a single GPU machine that is the live adapter, and the report says so.
            self.assertEqual(
                device_util.describe()["selection"],
                device_util.selection_for(live),
                "the override was attributed to an adapter it did not choose",
            )
            os.environ["ATREEVIEWER_ADAPTER_INDEX"] = "99999"
            with self.assertRaises(device_util.RenderDeviceError):
                device_util.pick_adapter()
            self.assertEqual(
                device_util.last_selection(), {},
                "a pick that failed left its route on the working record",
            )
            self.assertEqual(
                device_util.selection_for(chosen).get("path"),
                "adapter index 0 override",
                "a pick that chose nothing rewrote the record of the adapter that was",
            )
            self.assertEqual(
                device_util.describe()["selection"], device_util.selection_for(live),
                "a pick that failed changed what the live adapter reports",
            )
        finally:
            if previous is None:
                os.environ.pop("ATREEVIEWER_ADAPTER_INDEX", None)
            else:
                os.environ["ATREEVIEWER_ADAPTER_INDEX"] = previous
            # The case must not leave the machine's own GPU describing an override that
            # no longer exists in the environment.
            if live_route:
                device_util.remember_selection(live, live_route)
        # Whatever this machine picked before the override has to be recoverable, so
        # the case cannot leave the process reporting an empty choice for its successors.
        device_util.pick_adapter()
        self.assertTrue(device_util.describe()["selection"].get("path"))

    # -- availability table ------------------------------------------------

    def test_available_channels_hides_what_the_asset_lacks(self):
        """The shipped assets declare no tangents, no vertex colours and one UV set.

        Two of the three are layout facts the header states and the record obeys: a
        tangent field exists only when ``bHasTangents`` is on, and there is only one uv
        record's worth of room. The colour one is not -- the shared record carries the
        field whatever the flag says and the builder fills it white, so the channel is
        hidden because the bytes are not colours, not because there is no column. That
        distinction is what the reason text has to say, since it is what the user reads.
        """
        shipped = _fake.FakeResourceFlags(
            has_tangents=False, has_vertex_colors=False, num_tex_coords=1
        )
        got = channels.available_channels(shipped)
        self.assertNotIn(channels.VERTEX_TANGENT, got)
        self.assertNotIn(channels.VERTEX_COLOR, got)
        self.assertNotIn(channels.UV1, got)
        self.assertIn(channels.UV0, got)
        for always in (channels.VERTEX_NORMAL, channels.MATERIAL_ID,
                       *channels.MATERIAL_CHANNELS):
            self.assertIn(always, got)
        self.assertEqual(got, channels.available_channels(shipped))  # stable order

        reasons = {row["name"]: row["reason"]
                   for row in channels.describe_channels(shipped)}
        self.assertIn("tangent", reasons[channels.VERTEX_TANGENT].lower())
        self.assertIn("fill", reasons[channels.VERTEX_COLOR])
        self.assertNotIn(
            "stream", reasons[channels.VERTEX_COLOR],
            "the colour channel is hidden because the field is not data, and a reason "
            "that says the stream is missing describes a layout the file does not have",
        )
        self.assertIn("1 UV set", reasons[channels.UV1])

        full = _fake.FakeResourceFlags(
            has_tangents=True, has_vertex_colors=True, num_tex_coords=4
        )
        self.assertEqual(channels.available_channels(full), channels.ALL_CHANNELS)

        two = _fake.FakeResourceFlags(
            has_tangents=True, has_vertex_colors=False, num_tex_coords=2
        )
        self.assertEqual(
            channels.available_channels(two),
            [name for name in channels.ALL_CHANNELS
             if name not in (channels.VERTEX_COLOR, channels.UV2, channels.UV3)],
        )

        # A plain dict must work too, so the CLI can pass raw json.
        self.assertEqual(
            channels.available_channels(
                {"has_tangents": True, "has_vertex_colors": True, "num_tex_coords": 4}
            ),
            channels.ALL_CHANNELS,
        )

    # -- no Qt ------------------------------------------------------------

    def test_render_package_needs_no_qt(self):
        """``import atreeviewer.render.renderer`` must not pull Qt in."""
        import subprocess

        python = sys.executable
        code = (
            "import sys; import atreeviewer.render.renderer as r; "
            "qt = [m for m in sys.modules if 'PySide' in m or 'PyQt' in m]; "
            "print(len(qt), bool(r.ViewerRenderer))"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = _ROOT + os.pathsep + env.get("PYTHONPATH", "")
        result = subprocess.run(
            [python, "-c", code], cwd=_ROOT, env=env,
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-800:])
        self.assertEqual(result.stdout.strip(), "0 True", result.stdout + result.stderr)

    def test_offscreen_module_has_no_canvas_dependency(self):
        import subprocess

        code = (
            "import sys; from atreeviewer.render import offscreen; "
            "bad = [m for m in sys.modules if 'rendercanvas' in m or 'PySide' in m]; "
            "print(len(bad))"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = _ROOT + os.pathsep + env.get("PYTHONPATH", "")
        result = subprocess.run(
            [python_executable(), "-c", code], cwd=_ROOT, env=env,
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-800:])
        self.assertEqual(result.stdout.strip(), "0", result.stdout + result.stderr)

    # -- shader diagnostics ----------------------------------------------

    def test_shader_compile_error_is_captured(self):
        """A broken wgsl source raises ShaderCompileError with one ASCII line."""
        original = renderer_module.read_shader
        renderer_module.read_shader = lambda name: (
            original("background") + "\nfn broken() -> f32 { return not_a_symbol; }\n"
        )
        try:
            with self.assertRaises(ShaderCompileError) as caught:
                ViewerRenderer(_STATE["renderer"]._device, "rgba8unorm", 32, 32)
        finally:
            renderer_module.read_shader = original
        message = str(caught.exception)
        # The capture is deliberately one ASCII line: wgpu reports validation
        # errors as multi line blocks with backslash paths and non ASCII bytes,
        # and the CLI prints this straight to a terminal.
        self.assertNotIn("\n", message, "the error was not collapsed to one line")
        self.assertIn("not_a_symbol", message, "the parser detail was dropped")
        self.assertIn("background", message, "the failing shader is not named")
        self.assertTrue(message.isascii(), "error message is not ASCII: %r" % message)
        self.assertLessEqual(len(message), 600, "the message is not bounded")

    def test_non_ascii_shader_source_is_reported(self):
        from atreeviewer.render.renderer import ShaderSourceError

        # Written with escapes: the worktree rule is that every source file is
        # pure ASCII, so the offending bytes have to be spelled out.
        original = renderer_module.common_source
        renderer_module.common_source = (
            lambda: "fn x() -> f32 { return 1.0; } " + chr(0xE9) + chr(0x20AC) + " end"
        )
        try:
            with self.assertRaises(ShaderSourceError):
                renderer_module.read_shader("background")
        finally:
            renderer_module.common_source = original

    def test_all_shaders_are_pure_ascii(self):
        shader_dir = renderer_module.SHADER_DIR
        names = sorted(
            name for name in os.listdir(shader_dir) if name.endswith(".wgsl")
        )
        self.assertEqual(
            names,
            [
                "arp_abi.wgsl",
                "arp_ao.wgsl",
                # The experimental pipeline's own stages (SPEC 14).  They live beside the
                # shipped set, which is why this exact-match list grows with them; nothing
                # shipped loads them.
                "arp_ground.wgsl",
                "arp_hiz.wgsl",
                "arp_lib_hiz.wgsl",
                # The prepass side of the two libraries: ``arp_lib_hiz`` / ``arp_lib_shadow``
                # are what a shading or AO pass includes to *read* a map, and these two are
                # what the pass that *builds* it includes. Same family, different signature,
                # so they cannot share a file -- one shading pass may not declare both.
                "arp_lib_hiz_build.wgsl",
                "arp_lib_shadow.wgsl",
                "arp_lib_shadow_paint.wgsl",
                "arp_mesh.wgsl",
                # A second entry file for the same stage, not a variant of the first:
                # ``@builtin(primitive_index)`` is refused at the vertex stage on this
                # backend and the enable directive is refused module-wide, so putting the
                # indexed trio in arp_mesh.wgsl would take the shipped path down with it.
                # SPEC 14 makes both entry files, so what they share is copied and pinned
                # equal rather than included.
                "arp_mesh_indexed.wgsl",
                "arp_post.wgsl",
                "arp_shade.wgsl",
                "arp_shadow.wgsl",
                # The two halves of the ``vis.cells`` box cull (SPEC 14). ``arp_vis_cull.wgsl`` is the
                # compute dispatch that decides which boxes reach a sample and
                # ``arp_vis_cells.wgsl`` is the raster that draws the survivors through one
                # ``draw_indirect``. They are separate modules because a pipeline layout has to
                # name every binding its module declares, and a compute entry sharing a module
                # with the raster's would drag its group 0 and group 3 into the compute layout.
                "arp_vis_cells.wgsl",
                "arp_vis_cull.wgsl",
                "background.wgsl",
                "common.wgsl",
                "debug.wgsl",
                "highlight.wgsl",
                "mesh.wgsl",
                "voxel.wgsl",
                "voxel_compute.wgsl",
                "voxel_resolve.wgsl",
            ],
        )
        for name in names:
            with open(os.path.join(shader_dir, name), "rb") as handle:
                raw = handle.read()
            try:
                raw.decode("ascii")
            except UnicodeDecodeError as exc:
                self.fail("%s is not pure ASCII at byte %d" % (name, exc.start))
            if name.startswith("arp_lib_"):
                # A library is included, never bound: it takes every resource as an argument
                # and declaring a binding for it would collide with the pass that includes it.
                continue
            self.assertIn(b"@", raw, "%s declares no bindings" % name)
        # The overlay shader is the newest member of the set, and debug_overlay.py
        # builds its pipelines against this exact text: both vertex and both fragment
        # entry points, the four vertex attributes and the three private bindings.
        with open(os.path.join(shader_dir, "debug.wgsl"), "rb") as handle:
            debug_source = handle.read().decode("ascii")
        for want in (
            "fn vs_lines(",
            "fn vs_labels(",
            "fn fs_lines(",
            "fn fs_labels(",
            "fn anchor_pixel(",
            "fn pixel_to_clip(",
            "@group(0) @binding(0)",
            "@group(1) @binding(0)",
            "@group(1) @binding(1)",
            "@group(1) @binding(2)",
            "@location(0) corner",
            "@location(1) anchor",
            "@location(2) color",
            "@location(3) uv",
        ):
            self.assertIn(want, debug_source, "debug.wgsl is missing %s" % want)
        self.assertEqual(debug_source.count("@vertex"), 2)
        self.assertEqual(debug_source.count("@fragment"), 2)

    # -- artifacts --------------------------------------------------------

    def test_offscreen_pngs_are_written(self):
        """Produce the acceptance images and assert what each one proves.

        The scene is ``_fake.fake_scene()``: a mesh cube translated to -X and a
        voxel representation standing at the origin, so one frame contains both
        representations the contract requires. Four images are written into the
        gitignored ``cache/shots`` directory; the assertions below are the ones
        quoted in the handoff, and each is tied to a contract rule rather than
        to a stored reference image.
        """
        out = os.path.join(_ROOT, "cache", "shots")
        os.makedirs(out, exist_ok=True)
        renderer = _STATE["renderer"]
        geos, transforms, materials, _flags = _fake.fake_scene()
        items = [
            RenderItem(
                geo=renderer.geometry_cache.upload(geo, matrix),
                node=index + 1,
                representation_index=geo.representation_index,
            )
            for index, (geo, matrix) in enumerate(zip(geos, transforms))
        ]
        camera = camera_util.fit_view(
            _fake.transformed_bounds(geos, transforms), WIDTH / HEIGHT
        )[:3]

        # Which pixels belong to which representation, established by drawing
        # each alone with the background off. The combined frame must then be
        # exactly the union, which is what proves both items reached the pass.
        solo = {}
        for label, item in (("cube", items[0]), ("voxels", items[1])):
            solo[label] = self._render_scene(
                [item], camera, channel="vertex_normal", background=False, materials=materials
            )
        cube_mask = solo["cube"][..., 3] > 0
        voxel_mask = solo["voxels"][..., 3] > 0
        self.assertGreater(int(cube_mask.sum()), 4000, "the cube drew almost nothing")
        self.assertGreater(int(voxel_mask.sum()), 300, "the voxel representation drew nothing")

        written = []
        frames = {}
        objects = {}
        for channel in ("vertex_normal", "uv0", "base_color", "vertex_color"):
            # Two passes per channel: one without the background so the alpha
            # channel really is a coverage mask, and the shot itself with the
            # gradient on. The object pixels must be identical in both, which is
            # the only way to see that the background pass leaves them alone.
            bare = self._render_scene(
                items, camera, channel=channel, background=False, materials=materials
            )
            pixels = self._render_scene(
                items, camera, channel=channel, background=True, materials=materials
            )
            empty = self._render_scene(
                [], camera, channel=channel, background=True, materials=materials
            )
            path = offscreen.save_png(pixels, os.path.join(out, "%s.png" % channel))
            self.assertTrue(os.path.isfile(path))
            self.assertGreater(os.path.getsize(path), 500, path)
            written.append(path)
            frames[channel] = pixels
            objects[channel] = bare
            covered = bare[..., 3] > 0
            self.assertEqual(
                int(np.count_nonzero(covered ^ (cube_mask | voxel_mask))), 0,
                "%s: the two items together did not cover the union of their parts"
                % channel,
            )
            assert_coverage_ladder(self, bare, "%s bare frame" % channel)
            # 10.98 keeps the promise above for the pixels whose every sample hit the
            # geometry and changes it for the ring. The background triangle is drawn first
            # into the multisampled target and the geometry over it, so a covered sample
            # ends up holding the attribute alone while an uncovered one keeps its gradient
            # value, and the resolve averages the four. A solid pixel therefore has no room
            # left for the background, but a ring pixel is the mixture its coverage asks for,
            # measured against the same background drawn with nothing in the scene. Of the
            # 20701 geometry pixels of this scene 433 changed between the two passes and all
            # 433 are ring pixels: not one solid pixel moved, every one of the changed pixels
            # is counted by the mixture, and the worst deviation is 1.2 LSB -- the bound
            # below is 2.0 because the weight is read off the {64, 127, 191} ladder rather
            # than exactly k/4 (half an LSB of a 255 scale) and each stored byte is itself
            # rounded (another half).
            solid = painted(bare)
            inside = np.any(bare != pixels, axis=2) & solid
            self.assertEqual(
                int(np.count_nonzero(inside)), 0,
                "%s: the background pass changed a pixel every sample of which hit the "
                "geometry, so it is laid over the frame rather than under it" % channel,
            )
            ring = ring_pixels(bare)
            if int(_STATE["renderer"].sample_count) > 1:
                self.assertGreater(
                    int(ring.sum()), 0,
                    "%s: this scene has no partially covered pixel at all" % channel,
                )
            if int(ring.sum()):
                weight = bare[..., 3].astype(np.float64) / 255.0
                mixed = (bare[..., :3].astype(np.float64)
                         + empty[..., :3].astype(np.float64) * (1.0 - weight[..., None]))
                worst = float(np.max(np.abs(
                    mixed - pixels[..., :3].astype(np.float64))[ring]))
                self.assertLessEqual(
                    worst, 2.0,
                    "%s: a ring pixel is not the geometry plus the share of background its "
                    "own coverage leaves out: worst %.1f LSB over %d pixels"
                    % (channel, worst, int(ring.sum())),
                )
                # The law above would be satisfied by nothing if the shot were identical to
                # the bare frame, so the change itself is counted: a ring pixel does move,
                # except where the gradient already is the attribute it covers.
                moved = int(np.count_nonzero(np.any(bare != pixels, axis=2) & ring))
                self.assertGreater(
                    moved, int(ring.sum()) * 0.5,
                    "%s: the background changed only %d of the %d ring pixels, so the shot "
                    "and the bare frame agree where a mixture should have been painted"
                    % (channel, moved, int(ring.sum())),
                )
            self.assertEqual(
                int(np.count_nonzero(pixels[..., 3] > 0)), WIDTH * HEIGHT,
                "%s: with the background on nothing may stay transparent" % channel,
            )

        plain_frame = frames["vertex_normal"]
        # 1. gradient endpoints, measured against the camera-anchored model for the
        #    fitted (pitched) view this shot uses: the horizon has slid up toward the
        #    top, so the top-centre byte is the model's, not the raw sky constant.
        band = _expected_gradient_rows(HEIGHT, *camera[:2])
        self.assertLessEqual(
            int(np.max(np.abs(plain_frame[0, WIDTH // 2, :3].astype(np.int16) - band[0]))),
            LSB_TOLERANCE, "the shot lost the sky end of the gradient",
        )
        self.assertLessEqual(
            int(np.max(np.abs(plain_frame[-1, WIDTH // 2, :3].astype(np.int16) - band[-1]))),
            LSB_TOLERANCE, "the shot lost the ground end of the gradient",
        )
        # 2. uv0 is the red tinted set and must only appear on the cube, which
        #    is the object carrying four sets.
        def red_dominant(image):
            arr = image[..., :3].astype(np.int16)
            return (arr[..., 0] > 60) & (arr[..., 0] - np.maximum(arr[..., 1], arr[..., 2]) > 40)

        uv = frames["uv0"]
        red_uv = red_dominant(uv)
        self.assertGreater(int(red_uv.sum()), 400, "uv0 drew no red tinted texels")
        self.assertLess(
            int(np.count_nonzero(red_uv & ~cube_mask)), int(red_uv.sum()) * 0.02,
            "uv0 leaked onto the voxel representation, which has a single zeroed uv set",
        )
        # 3. base_color is the material constant, on both representations. The scene
        #    table is a plain ``_fake`` row, so it carries no parameter overrides and
        #    the standard defaults leave base_color at the constant color.
        want = np.array([217, 140, 89], np.int16)
        near = np.max(
            np.abs(frames["base_color"][..., :3].astype(np.int16) - want), axis=2
        ) <= 2
        self.assertGreater(
            int(np.count_nonzero(near & cube_mask)), 500,
            "the material color never appeared on the cube",
        )
        self.assertGreater(
            int(np.count_nonzero(near & voxel_mask)), 100,
            "the material color never appeared on the voxels",
        )
        # 4. vertex_color carries the per face cube colors but the voxels have a
        #    constant white attribute, so the two objects must look different.
        colors = frames["vertex_color"]
        cube_colors = np.unique(colors[cube_mask][:, :3], axis=0)
        self.assertGreaterEqual(
            int(cube_colors.shape[0]), 6,
            "the cube faces collapsed to %d colors" % cube_colors.shape[0],
        )
        # The flat colour is a claim about the voxels' own attribute, and 10.98 says which
        # pixels of the silhouette carry it unambiguously: the ones every sample of which hit
        # a voxel. Two more things happen at four samples, both of them the resolve and not a
        # second attribute. A pixel the voxels cover with k of the samples holds the white
        # scaled by that share, measured [64, 64, 64], [127, 127, 127] and [191, 191, 191]
        # under a solid [255, 255, 255] -- one colour with a ladder. And where the cube is
        # behind, the samples the voxel leaves show the cube, so the resolved pixel is the two
        # records composited with those shares: the voxel's premultiplied colour plus the
        # cube's times the coverage left over. Measured against the two drawn on their own,
        # that law holds to 0.7 LSB at four samples and exactly at one; the bound is 2.0
        # because the weight comes off the {64, 127, 191} ladder rather than k/4 (half an LSB
        # of a 255 scale) and each of the two stored bytes is itself rounded (another half).
        # 105 of this scene's 142 ring pixels are that mixture, which is why the count below
        # is taken over the fully covered pixels instead of over the silhouette.
        plain = objects["vertex_color"]
        voxels_bare = self._render_scene([items[1]], camera, channel="vertex_color",
                                         background=False, materials=materials)
        cube_bare = self._render_scene([items[0]], camera, channel="vertex_color",
                                       background=False, materials=materials)
        voxel_solid = painted(voxels_bare)
        voxel_ring = ring_pixels(voxels_bare)
        self.assertGreater(int(voxel_solid.sum()), 300,
                           "the voxel block has no fully covered pixel")
        voxel_colors = np.unique(plain[voxel_solid][:, :3], axis=0)
        self.assertEqual(
            int(voxel_colors.shape[0]), 1,
            "the voxel representation should be one flat color, got %s" % voxel_colors.tolist(),
        )
        self.assertEqual(voxel_colors[0].tolist(), [255, 255, 255])
        samples = int(_STATE["renderer"].sample_count)
        weight = voxels_bare[..., 3].astype(np.float64) / 255.0
        over_rgb = (voxels_bare[..., :3].astype(np.float64)
                    + cube_bare[..., :3].astype(np.float64) * (1.0 - weight[..., None]))
        over_alpha = voxels_bare[..., 3].astype(np.float64) + (
            cube_bare[..., 3].astype(np.float64) * (1.0 - weight))
        worst_rgb = float(np.max(np.abs(over_rgb - plain[..., :3].astype(np.float64)
                                        )[voxel_mask]))
        worst_alpha = float(np.max(np.abs(over_alpha - plain[..., 3].astype(np.float64)
                                          )[voxel_mask]))
        self.assertLessEqual(
            worst_rgb, 2.0,
            "the voxel layer is not composited over the cube by its own coverage: worst "
            "%.1f LSB over %d pixels" % (worst_rgb, int(voxel_mask.sum())),
        )
        self.assertLessEqual(
            worst_alpha, 2.0,
            "the alpha lane of the two records together is not the sum of their coverages: "
            "worst %.1f LSB" % worst_alpha,
        )
        if samples > 1:
            open_ring = voxel_ring & (cube_bare[..., 3] == 0)
            self.assertGreater(
                int(open_ring.sum()), 0,
                "the voxel silhouette has no partially covered pixel of its own",
            )
            off = [min(
                float(np.max(np.abs(row - 255.0 * float(step) / float(samples))))
                for step in range(1, samples)
            ) for row in np.unique(voxels_bare[open_ring][:, :3], axis=0)]
            self.assertLessEqual(
                max(off), 1.0,
                "a ring pixel with nothing behind is not the flat white scaled by its "
                "coverage: worst %.1f LSB over %d colours" % (max(off), len(off)),
            )
        self.assertNotEqual(
            frames["vertex_normal"].tobytes(), frames["uv0"].tobytes(),
            "the normal view and uv0 produced identical frames",
        )
        _STATE["artifacts"] = written
        _STATE["artifact_masks"] = (int(cube_mask.sum()), int(voxel_mask.sum()))

    def test_material_maps_load_and_downscale(self):
        """A real 4096 map must load, downscale to max_size and bind.

        The library counters are cumulative for the whole module, so the case
        diffs them around its own uploads instead of asserting absolute values,
        and it restores the shared material table in a finally block: a leaked
        map with a variable alpha would make the fragment clip discard pixels in
        later cases and the failures would look unrelated.
        """
        library = _STATE["renderer"].material_library
        path = _write_large_tga(_STATE.get("tmpdir"))
        from atreeviewer.render.materials_gpu import load_image_rgba

        started = time.perf_counter()
        pixels, size, original = load_image_rgba(path, max_size=2048)
        decode_ms = (time.perf_counter() - started) * 1000.0
        self.assertEqual(pixels.dtype, np.uint8)
        self.assertEqual(pixels.shape[2], 4)
        self.assertEqual(max(size), 2048)
        self.assertEqual(original, (4096, 4096))
        self.assertEqual(pixels.shape[0], size[1])
        self.assertEqual(pixels.shape[1], size[0])

        materials = _fake.material_table(count=1, base_color_map_path=path)
        before = library.counters()
        try:
            started = time.perf_counter()
            rendered = render_plane("base_color", background=False, materials=materials)
            bind_ms = (time.perf_counter() - started) * 1000.0
            first = library.counters()
            self.assertEqual(
                first["decodes"] - before["decodes"], 1,
                "the map was decoded more than once on first bind",
            )
            self.assertGreaterEqual(
                first["texture_bytes"] - before["texture_bytes"], 2048 * 2048 * 4,
                "the downscaled texture was not accounted for",
            )
            entry = library.entry(0)
            self.assertIsNotNone(entry)
            self.assertTrue(entry.has_base_color_map)
            self.assertFalse(entry.has_normal_map)
            centre = rendered[HEIGHT // 2, WIDTH // 2, :3].astype(np.int16)
            self.assertGreater(int(centre.sum()), 0, "the map drew black")
            # Rebinding the same table must be a cache hit, not a second decode.
            render_plane("base_color", background=False, materials=materials)
            second = library.counters()
            self.assertEqual(second["decodes"], first["decodes"], "decoded twice")
            self.assertGreaterEqual(second["cache_hits"], first["cache_hits"] + 1)
            self.assertEqual(second["texture_bytes"], first["texture_bytes"])
        finally:
            _STATE["materials"] = _STATE["default_materials"]
            render_plane("vertex_normal", background=True, items=[])
        self.assertGreater(decode_ms, 0.0)
        self.assertGreater(bind_ms, 0.0)
        _STATE["material_timing"] = (decode_ms, bind_ms, first)

    def test_map_row_order_reaches_the_frame(self):
        """The authored top of a map draws at the top of the frame, not the bottom.

        This is the report no other case in this file could see: a map that sampled
        mirrored still drew fully shaded, plausible colour, because every fixture map
        was either flat or symmetric. ``_write_banded_map`` breaks the symmetry, and
        the geometry underneath makes the expected answer exact rather than a matter of
        taste -- ``uv_plane_geometry`` puts ``v = 0`` on the bottom edge of the quad, the
        plane camera looks down -Z with +Y up, so the bottom rows of the frame are
        precisely the texels ``v = 0`` reads. A top down upload, which is the bug,
        paints the red band there instead of the blue one.

        ``base_color`` is the channel to read it from: the standard model multiplies the
        texel by a white tint inside ``srgb_to_linear`` and re-encodes with
        ``linear_to_srgb``, so the returned bytes are the map's own.
        """
        path = _write_banded_map(_STATE.get("tmpdir"))
        materials = _fake.material_table(count=1, base_color_map_path=path,
                                         color=(1.0, 1.0, 1.0, 1.0))
        if not materials.materials[0].base_color_map_path:
            self.skipTest("no material map fixture available")
        pixels = render_plane("base_color", background=False, materials=materials)
        # Eight rows in, to stay off the quad edge where interpolation reaches outside
        # the 0..1 uv range, and away from the band boundary at the middle.
        top = pixels[8, WIDTH // 2, :3].astype(np.int16)
        bottom = pixels[HEIGHT - 9, WIDTH // 2, :3].astype(np.int16)
        for label, row, want in (
            ("top", top, BAND_TOP[:3]), ("bottom", bottom, BAND_BOTTOM[:3])
        ):
            self.assertLessEqual(
                int(np.max(np.abs(row - np.asarray(want, np.int16)))), 2,
                "the %s of the frame reads %s, not the authored %s band %s -- a map "
                "uploaded in decode order mirrors exactly like this"
                % (label, row.tolist(), label, list(want)),
            )


class TextureRowOrderTest(unittest.TestCase):
    """``load_image_rgba`` hands back rows reversed against the decode. Device free.

    That single function is where a map file becomes a texture, and the reversal in it
    is the whole fix for the report that material maps read mirrored on both the mesh
    and the voxel path. The reason is a convention mismatch, not a broken decode:
    ``.atree`` keeps the UV origin of the tool it was exported from, ``v = 0`` at the
    bottom of the image, and ``docs/FORMAT.md`` states the stored value as
    ``uv = bias + q * scale`` with no transform on top, while wgpu puts ``v = 0`` on the
    first uploaded row. PIL decodes top down for both containers the assets ship, so the
    rows have to be turned over once, here, before the upload and before the mip chain is
    derived from them.

    The reference sample reaches the same picture from the other side, baking the
    ``UsdPreviewSurface`` y-flip into the imported UVs (``Showcase_Tree.cpp``), which is
    why texel for texel the two agree and why the flip must not be applied twice.

    These four asserts are the half that has to keep holding on a machine with no
    device -- which is exactly where a regression would otherwise go unnoticed.
    """

    def test_rows_are_reversed_against_the_decode(self):
        from atreeviewer.render.materials_gpu import load_image_rgba

        path = _write_banded_map(_STATE.get("tmpdir"))
        pixels, size, original = load_image_rgba(path, max_size=0)
        self.assertEqual(pixels.shape, (64, 64, 4))
        self.assertEqual(size, (64, 64))
        self.assertEqual(original, (64, 64), "the flip was read as a resize")
        self.assertTrue(pixels.flags["C_CONTIGUOUS"], "write_texture needs C order rows")
        # Row 0 is the texel ``v = 0`` reads, so it is the authored bottom band.
        self.assertEqual(pixels[0, 0].tolist(), list(BAND_BOTTOM))
        self.assertEqual(pixels[31, 0].tolist(), list(BAND_BOTTOM))
        self.assertEqual(pixels[32, 0].tolist(), list(BAND_TOP))
        self.assertEqual(pixels[63, 0].tolist(), list(BAND_TOP))

    def test_png_and_tga_land_in_the_same_order(self):
        """The flip belongs to the upload, not to one container.

        Both files come from the same array and both decode top down -- the TGA leaves
        the descriptor origin bit clear, which is what the shipped ``.TGA`` maps do -- so
        they must come back identical. A per format special case would break the real
        assets, which are all TGA, while every synthetic case here is PNG.
        """
        from atreeviewer.render.materials_gpu import load_image_rgba

        png = load_image_rgba(_write_banded_map(ext="png"), max_size=0)[0]
        tga = load_image_rgba(_write_banded_map(ext="tga"), max_size=0)[0]
        self.assertTrue(
            np.array_equal(png, tga),
            "PNG and TGA of one image upload different rows",
        )

    def test_the_flag_hands_back_the_files_own_rows(self):
        """``flip_rows=False`` is the thumbnail answer, and it is not a second flip.

        One reversal moves between the two consumers of this loader rather than being
        applied by both: the bind wants the upload order pinned above, and
        ``cli.controller.texture_pixels`` wants the file as a person sees it, because the
        material editor puts those bytes into a ``QImage`` where row 0 is the top.  Leaving
        the default there would mirror every thumbnail in that panel while the viewport
        stayed right, which is the shape of the report this ruling came from.
        """
        from atreeviewer.render.materials_gpu import load_image_rgba

        path = _write_banded_map(_STATE.get("tmpdir"))
        stored = load_image_rgba(path, max_size=0, flip_rows=False)[0]
        uploaded = load_image_rgba(path, max_size=0)[0]
        self.assertEqual(stored[0, 0].tolist(), list(BAND_TOP))
        self.assertEqual(stored[-1, 0].tolist(), list(BAND_BOTTOM))
        self.assertTrue(
            np.array_equal(stored, uploaded[::-1]),
            "the two orders are not one reversal of each other",
        )

    def test_downscaling_keeps_the_same_order(self):
        """The resize happens on the decode, so a smaller mip mirrors too."""
        from atreeviewer.render.materials_gpu import load_image_rgba

        pixels, size, original = load_image_rgba(
            _write_banded_map(ext="tga"), max_size=16
        )
        self.assertEqual(size, (16, 16))
        self.assertEqual(original, (64, 64))
        self.assertGreater(
            int(pixels[-1, 0, 0]), int(pixels[0, 0, 0]),
            "the downscaled map lost the authored top band at its last row: %s %s"
            % (pixels[0, 0].tolist(), pixels[-1, 0].tolist()),
        )


class _StubBuffer:
    """A buffer that records whether anything called ``destroy`` on it."""

    def __init__(self, size, label):
        self.size = int(size)
        self.label = label
        self.destroyed = False

    def destroy(self):
        self.destroyed = True


class _StubQueue:
    def write_buffer(self, buffer, offset, data):
        pass


class _StubDevice:
    """Enough of ``GPUDevice`` for ``GeometryCache.upload``, no GPU involved.

    Byte accounting is computed from the packed arrays, not read back from the
    device, so the eviction rules can be tested exactly and cheaply here; the
    drawing consequences are tested against the real device below.
    """

    def __init__(self):
        self.queue = _StubQueue()
        self.buffers = []

    def create_buffer(self, label, size, usage):
        buffer = _StubBuffer(size, label)
        self.buffers.append(buffer)
        return buffer

    def destroyed_count(self):
        return sum(1 for buffer in self.buffers if buffer.destroyed)


class GeometryCacheBudgetTest(unittest.TestCase):
    """Audit 5-A3: the upload cache has to stop growing at some point.

    The audit found no budget, and the arithmetic says why one is not optional: every
    node here carries its own instance transform, so the (geometry, transform) key space
    is the whole tree, and the tree's default set is far past what a device keeps. Read
    off ``Tree_Yoshino_Cherry_01_A.atree``'s own header, the 2367 node defaults are 23 GiB
    of vertex and index bytes -- 197 of them non empty and 3.6 GiB in the first two hundred
    -- against a default budget of 1 GiB, so an unbudgeted sweep dies inside
    ``wgpuDeviceCreateBuffer`` with ``GPUValidationError: Not enough memory left``. No
    budget means no ceiling.

    What those bytes count changed with shared buffer sets, and the change is the point
    rather than a side effect: the ceiling now bounds the ``device``, one charge per buffer
    set, where it used to bound the entry map, one charge per placement. The audit's 23 GiB
    was 2367 placements of a far smaller number of representations, and a placement's vertex
    buffer holds local positions, so nearly all of it was the same payload copied per
    instance. Tier D is the exact case: 146 leaf placements over 3 representations charged
    2 990 795 520 device bytes and now charge 78 685 440, so one 1 GiB ceiling holds the
    whole draw set instead of emptying itself on every frame. ``live_bytes`` therefore no
    longer tracks how many entries are resident -- ``controller`` reports the entry count
    beside it, and ``stats`` gained ``sets`` and ``shares`` to make the difference visible.
    Every budget case below is written against distinct representations where the point is
    order or arithmetic, and against placements of one representation where the point is that
    they cost nothing extra.

    The bound is in bytes rather than entries because the two kinds of representation do
    not cost the same order of magnitude: the largest voxel representation of tier A holds
    221 829 voxels, and a voxel is a box of :data:`VERTS_PER_VOXEL` vertices at
    :data:`VERTEX_STRIDE` bytes plus :data:`INDICES_PER_VOXEL` uint32 indices, so that one
    entry is 247 MiB while one small mesh costs kilobytes. An entry count would let a single
    selection empty the device. And eviction retires without destroying, which is
    the other half of the audit: a buffer that a submitted command still reads
    aborts the process inside ``wgpuQueueSubmit``, so a cache under pressure must
    never be the one to call ``destroy()``.
    """

    def setUp(self):
        if not _runnable(None):
            self.skipTest(_STATE.get("skip", "no device"))

    def _unit(self, geo):
        """Device bytes one mesh buffer SET for ``geo`` costs, from a real upload.

        Every budget assertion in this class divides by the returned number, so the helper
        has to prove what that number is: the whole of one set -- both buffers this entry
        draws with, at the exact allocated sizes -- and the cost of the ``geo`` payload
        rather than of an entry. The second half is what sharing changed: a placement is
        still an entry and is no longer a pair of buffers, so ``N`` placements of one
        representation make one set, and the budget charges ``unit`` once for all of them.
        """
        self.assertEqual(geo.kind, "mesh", "the formula below is the mesh one")
        device = _StubDevice()
        cache = GeometryCache(device, max_bytes=-1)
        entry = cache.upload(geo, np.eye(4, dtype=np.float32))
        unit = entry.byte_size
        self.assertEqual(
            unit,
            geo.positions.shape[0] * VERTEX_STRIDE + geo.indices.size * 4,
            "byte_size is not the sum of the buffers the entry created",
        )
        self.assertEqual(len(device.buffers), 2, "one upload did not make exactly 2 buffers")
        self.assertEqual(cache.stats()["evicted"], 0)
        self.assertEqual(cache.stats()["sets"], 1)
        self.assertEqual(cache.live_bytes, unit)
        # The sharing half: another placement of the same representation is another draw,
        # not another allocation.
        second = cache.upload(geo, self._shift(9))
        self.assertIs(second.vertex_buffer, entry.vertex_buffer)
        self.assertEqual(second.byte_size, unit)
        self.assertEqual(len(device.buffers), 2, "a placement uploaded the payload again")
        self.assertEqual(cache.live_bytes, unit, "a placement charged a second set")
        self.assertEqual(cache.stats()["shares"], 1)
        cache.clear()
        self.assertEqual(cache.live_bytes, 0)
        self.assertEqual(len(cache), 0)
        # Both placements went, so the set went with the last one -- once, not twice.
        self.assertEqual(device.destroyed_count(), 2, "clear must still destroy")
        self.assertEqual(len(device.buffers), 2, "clear destroyed more than one set")
        return unit

    def _shift(self, distance):
        matrix = np.eye(4, dtype=np.float32)
        matrix[0, 3] = float(distance)
        return matrix

    def test_the_budget_bounds_entries_and_live_bytes(self):
        """A ceiling on device bytes, measured per set, and two consequences of it.

        Half one is the audit's arithmetic on distinct representations, which is what a
        sweep of a tree is: 7 representations are 7 sets, a budget of 3 holds 3, retires 4,
        and hands back every byte it retired. Half two is what sharing did to that
        arithmetic and it is a real semantic change, not a mechanical one: 7 PLACEMENTS of
        one representation are 1 set, so the same budget holds all 7 entries, retires
        nothing, and the number that used to bound the entry map now bounds the device.
        Both halves are asserted here because either one alone can be broken while the
        other stays green: charge per entry and tier D evicts itself every frame, charge per
        set without the ceiling and the device fills up behind a short entry map.
        """
        unit = self._unit(_STATE["cube"])
        # --- distinct representations: the ceiling still bites exactly as audited.
        geo = _fake.cube_geometry
        geos = [geo(representation_index=700 + step, half=0.4) for step in range(8)]
        device = _StubDevice()
        cache = GeometryCache(device, max_bytes=unit * 3)
        self.assertEqual(cache.max_bytes, unit * 3)
        entries = {}
        for step in range(7):
            entries[step] = cache.upload(geos[step], self._shift(step))
            self.assertLessEqual(
                cache.live_bytes, unit * 3,
                "the budget let %d sets through" % (step + 1),
            )
        self.assertEqual(len(cache), 3, "the cache kept more than the budget allows")
        self.assertEqual(cache.live_bytes, unit * 3)
        stats = cache.stats()
        self.assertEqual(stats["uploads"], 7)
        self.assertEqual(stats["evicted"], 4)
        self.assertEqual(stats["evicted_bytes"], unit * 4)
        self.assertEqual(stats["live_bytes"], unit * 3)
        self.assertEqual(stats["entries"], 3)
        self.assertEqual(stats["max_bytes"], unit * 3)
        self.assertEqual(stats["sets"], 7, "7 representations did not make 7 buffer sets")
        self.assertEqual(stats["shares"], 0, "distinct geometries joined one another's set")
        # One set is two device allocations, so the allocation count is the sharing proof.
        self.assertEqual(len(device.buffers), 14, "7 uploads did not make 7 sets")
        # The three most recent transforms are the ones that survived.
        for step in (4, 5, 6):
            self.assertIn(cache.key_for(geos[step], self._shift(step)), cache._entries)
        for step in (0, 1, 2, 3):
            self.assertNotIn(cache.key_for(geos[step], self._shift(step)), cache._entries)
        # Re-uploading a retired transform whose holder let go is a fresh upload, not a
        # dead hit. ``entries[0]`` is still referenced here, which is the interesting case:
        # the retired entry kept the buffers alive, so the new placement joins that set
        # instead of allocating a third copy of bytes nobody freed.
        reborn = cache.upload(geos[0], self._shift(0))
        self.assertIsNot(reborn, entries[0])
        self.assertIsNotNone(reborn.vertex_buffer)
        self.assertIs(reborn.vertex_buffer, entries[0].vertex_buffer)
        self.assertEqual(len(device.buffers), 14, "a re-upload of live bytes allocated more")
        self.assertEqual(cache.live_bytes, unit * 3)
        self.assertEqual(cache.stats()["entries"], 3)
        # The eighth representation is only reached to show the ceiling is not a one-off.
        cache.upload(geos[7], self._shift(7))
        self.assertEqual(len(cache), 3)
        self.assertLessEqual(cache.live_bytes, unit * 3)
        # Retiring created no destroy call at all: 14 buffers made for 7 sets, none
        # destroyed by eviction, because an evicted entry may still be in a live item list.
        self.assertEqual(device.destroyed_count(), 0)

    def test_placements_of_one_payload_cost_one_set(self):
        """The new half of the budget's meaning, stated on its own.

        Tier D's shape: 146 leaves, 3 representations. Under the old per entry charge a
        budget of 3 units held 3 placements and evicted the other 143 every frame, which is
        the loop that made the voxel LOD0 frame re-upload 2 990 795 520 bytes per redraw.
        Under the per set charge all of them fit, and the ceiling still stops the fourth
        representation.
        """
        geo = _STATE["cube"]
        unit = self._unit(geo)
        device = _StubDevice()
        cache = GeometryCache(device, max_bytes=unit * 3)
        rows = [cache.upload(geo, self._shift(step)) for step in range(7)]
        stats = cache.stats()
        self.assertEqual(stats["uploads"], 7, "a placement was served as a hit")
        self.assertEqual(stats["hits"], 0)
        self.assertEqual(stats["sets"], 1, "7 placements of one payload made sets again")
        self.assertEqual(stats["shares"], 6)
        self.assertEqual(stats["evicted"], 0, "the budget evicted a placement that costs 0")
        self.assertEqual(stats["evicted_bytes"], 0)
        self.assertEqual(len(cache), 7)
        self.assertEqual(cache.live_bytes, unit)
        self.assertEqual(len(device.buffers), 2, "a placement allocated buffers")
        self.assertEqual(device.destroyed_count(), 0)
        # All 7 draw through one trio, which is what makes the frame not re-read the tree.
        self.assertEqual(
            len({id(row.vertex_buffer) for row in rows}), 1,
            "placements of one payload did not share one vertex buffer",
        )
        self.assertEqual({row.byte_size for row in rows}, {unit})
        # And the ceiling is still a ceiling: a fourth representation does not fit.
        other = _fake.cube_geometry(representation_index=760, half=0.45)
        cache.upload(other, self._shift(0))
        self.assertEqual(cache.stats()["sets"], 2)
        self.assertEqual(cache.live_bytes, unit * 2)
        self.assertLessEqual(cache.live_bytes, cache.max_bytes)
        # The retired placements still draw, and only the caller's release reaches the
        # device -- then once per set, at the last holder.
        cache.clear()
        self.assertEqual(cache.live_bytes, 0)
        self.assertEqual(len(cache), 0)
        self.assertEqual(device.destroyed_count(), 4, "clear destroyed a set per placement")

    def test_a_hit_moves_the_entry_to_the_recent_end(self):
        """Reuse counts as recency, or LRU evicts what the UI keeps showing.

        Driven with distinct representations on purpose. Sharers of one payload are charged
        nothing, so they can never be the byte budget's victim, and an order test written
        with placements would pass while proving nothing about which entry retires next.
        """
        unit = self._unit(_STATE["cube"])
        device = _StubDevice()
        cache = GeometryCache(device, max_bytes=unit * 3)
        geos = [
            _fake.cube_geometry(representation_index=770 + step, half=0.4)
            for step in range(4)
        ]
        ident = np.eye(4, dtype=np.float32)
        for step in (0, 1, 2):
            cache.upload(geos[step], self._shift(step))
        self.assertEqual(
            [key[1] for key in cache._entries],
            [self._shift(step).tobytes() for step in (0, 1, 2)],
        )
        self.assertEqual(len(device.buffers), 6, "3 representations made other than 3 sets")
        oldest = cache._entries[cache.key_for(geos[0], ident)]
        hit = cache.upload(geos[0], ident)
        self.assertIs(hit, oldest, "a hit allocated a new entry")
        self.assertEqual(len(device.buffers), 6, "a hit allocated buffers")
        stats = cache.stats()
        self.assertEqual(stats["hits"], 1)
        self.assertEqual(stats["uploads"], 3, "a hit must not allocate again")
        self.assertEqual(stats["sets"], 3, "a hit allocated a buffer set")
        self.assertEqual(
            [key[1] for key in cache._entries],
            [self._shift(step).tobytes() for step in (1, 2, 0)],
            "the hit did not become the most recent entry",
        )
        # The fourth representation does not fit, and the entry the UI just refreshed has
        # to be the last thing to go.
        cache.upload(geos[3], self._shift(3))
        self.assertIn(cache.key_for(geos[0], ident), cache._entries)
        self.assertNotIn(cache.key_for(geos[1], ident), cache._entries)

    def test_an_explicit_release_still_destroys(self):
        """Only the caller's release/clear may destroy, and both account for it.

        Rewritten for shared buffer sets, keeping both halves the old case had, because a
        reference count fails in two opposite directions and each one is a product defect:

        * release the FIRST holder of a set and destroy anyway -- every other placement of
          that representation is then drawing a destroyed buffer, which is the uncatchable
          ``wgpuQueueSubmit`` panic rather than an exception. The old form of this test
          asserted exactly that half wrongly, because without sharing no neighbour could
          exist; the assertion at ``release destroyed a neighbour`` survives here as
          ``neighbour kept drawing``, and it still fails a count that ignores holders.
        * release the LAST holder and destroy nothing -- then the byte budget hands the
          device back to nothing and the cache cannot bound memory at all. The old form's
          ``destroyed`` assertion survives here as ``last release destroyed``, one step
          later, and it still fails a count that never reaches zero.

        The accounting moved with it: releasing one of two placements used to drop
        ``live_bytes`` by one set because it really did free one; now it drops nothing,
        because the neighbour still occupies the bytes, and the set leaves the account only
        when the last cache-resident holder goes.
        """
        geo = _STATE["cube"]
        unit = self._unit(geo)
        device = _StubDevice()
        cache = GeometryCache(device, max_bytes=-1)
        ident = np.eye(4, dtype=np.float32)
        entry = cache.upload(geo, ident)
        other = cache.upload(geo, self._shift(1))
        buffers = [entry.vertex_buffer, entry.index_buffer]
        self.assertIs(other.vertex_buffer, entry.vertex_buffer)
        self.assertEqual(cache.live_bytes, unit, "two placements of one payload charged twice")
        self.assertEqual(len(device.buffers), 2, "a placement uploaded the payload again")
        cache.release(geo, ident)
        self.assertEqual(len(cache), 1)
        self.assertIsNone(entry.vertex_buffer, "release left the buffers attached")
        self.assertIsNone(entry.buffers, "release left the shared set attached")
        # Half one: the neighbour is untouched, in the account and on the device.
        self.assertEqual(
            cache.live_bytes, unit,
            "release debited bytes the neighbour placement still occupies",
        )
        self.assertFalse(
            any(buffer.destroyed for buffer in buffers),
            "release destroyed a neighbour",
        )
        self.assertIsNotNone(other.vertex_buffer, "release cleared a neighbour")
        self.assertEqual(other.buffers.holders, 1, "release did not hand back its count")
        self.assertEqual(other.buffers.cached, 1, "release did not leave the cache claim")
        # Half two: the last holder really does destroy, and really does leave the account.
        cache.release(geo, self._shift(1))
        self.assertEqual(cache.live_bytes, 0, "the last release kept the bytes charged")
        self.assertEqual(len(cache), 0)
        self.assertTrue(
            all(buffer.destroyed for buffer in buffers),
            "releasing the last holder left the buffers on the device",
        )
        self.assertEqual(device.destroyed_count(), 2, "one set did not go as one set")
        # A released placement is re-created on the next upload -- as new buffers, because
        # nothing of this geometry is drawing the old ones any more.
        fresh = cache.upload(geo, ident)
        self.assertIsNot(fresh, entry)
        self.assertIsNotNone(fresh.vertex_buffer)
        self.assertFalse(fresh.vertex_buffer.destroyed)
        self.assertNotIn(fresh.vertex_buffer, buffers)
        self.assertEqual(cache.live_bytes, unit)
        cache.clear()
        self.assertEqual(cache.live_bytes, 0)
        self.assertEqual(len(cache), 0)
        self.assertEqual(cache.stats()["evicted"], 0)

    def test_the_default_and_the_environment_override_apply(self):
        device = _StubDevice()
        self.assertEqual(
            GeometryCache(device).max_bytes, GeometryCache.DEFAULT_MAX_BYTES
        )
        name = "ATREEVIEWER_GPU_CACHE_BYTES"
        saved = os.environ.get(name)
        try:
            os.environ[name] = "-1"
            self.assertIsNone(GeometryCache(device).max_bytes)
            os.environ[name] = "4096"
            self.assertEqual(GeometryCache(device).max_bytes, 4096)
            # An argument outranks the environment, which is what a benchmark needs.
            self.assertEqual(GeometryCache(device, max_bytes=8192).max_bytes, 8192)
            os.environ[name] = "not a number"
            self.assertEqual(
                GeometryCache(device).max_bytes, GeometryCache.DEFAULT_MAX_BYTES
            )
        finally:
            if saved is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = saved
        # The renderer a controller builds is the bounded one, unasked.
        self.assertEqual(
            _STATE["renderer"].geometry_cache.max_bytes,
            GeometryCache.DEFAULT_MAX_BYTES,
        )

    def test_eviction_retires_without_destroying_so_a_held_item_still_draws(self):
        """The buffer a frame may still read outlives its cache entry.

        This is the assertion that keeps the audit's abort finding out of the
        product: eviction drops the cache reference only. The caller's
        ``RenderItem`` still points at the same ``GpuGeometry``, and drawing it
        still paints the cube.
        """
        geo = _STATE["cube"]
        unit = self._unit(geo)
        cache = GeometryCache(_STATE["device"], max_bytes=unit * 3)
        ident = np.eye(4, dtype=np.float32)
        kept = cache.upload(geo, ident)
        buffer = kept.vertex_buffer
        # Distinct representations do the pressuring. Placements of ``geo`` would share its
        # one set and could never push it past the ceiling -- see the count that cannot
        # destroy in ``test_no_retirement_path_can_destroy_a_shared_buffer`` -- so the
        # budget has to be filled with bytes that really are extra.
        for step in range(1, 6):
            cache.upload(
                _fake.cube_geometry(representation_index=790 + step, half=0.4),
                self._shift(step),
            )
        self.assertNotIn(cache.key_for(geo, ident), cache._entries)
        self.assertEqual(cache.stats()["evicted"], 3)
        self.assertEqual(cache.stats()["sets"], 6)
        self.assertEqual(cache.live_bytes, unit * 3)
        self.assertIs(kept.vertex_buffer, buffer, "eviction replaced the buffer")
        self.assertIsNotNone(kept.vertex_buffer, "eviction dropped the vertex buffer")
        self.assertIsNotNone(kept.index_buffer, "eviction dropped the index buffer")
        # Releasing a retired entry finds no key, so it destroys nothing either.
        cache.release(geo, ident)
        self.assertIsNotNone(kept.vertex_buffer)
        item = RenderItem(geo=kept, node=11, representation_index=11)
        pixels = render_plane(
            "vertex_normal", background=False, items=[item], camera=_STATE["cube_camera"]
        )
        self.assertGreater(
            int(np.count_nonzero(pixels[..., 3] > 0)), 2000,
            "a retired cache entry stopped drawing",
        )

    def test_no_retirement_path_can_destroy_a_shared_buffer(self):
        """Not one cache-side retirement reaches the device, count or no count.

        The hazard is measured, not theoretical: ``destroy()`` on a buffer a submitted
        command still references aborts the process inside ``wgpuQueueSubmit`` with a Rust
        panic no Python handler catches, and phase 7 saw the shape of it on this product --
        three renderers over one device, 144 of 291 draws losing their buffers mid frame.

        Sharing did not remove that hazard, it moved callers in front of it. An evicted
        placement now very often has neighbours drawing the same set, and the neighbour's
        frame is exactly the submitted submission that must not be reading a destroyed
        buffer. So two rulings have to hold at once, and this case pins both:

        * retiring any number of placements frees no device memory and destroys nothing,
          whatever ``holders`` says, because a retired entry may still be in a live item list
          and its neighbours certainly are;
        * the count still survives the retirement, so the eventual explicit release does
          destroy -- once per set, at the last holder. A count that double-decrements on
          eviction would destroy at the first release, which is the panic again.

        Runs a real budget sweep on a device stub that counts destroys; the source level
        tripwire for the same ruling is ``test_the_retirement_paths_have_no_destroy_call``,
        because a behavioural test can only cover the orderings someone thought of.
        """
        unit = self._unit(_STATE["cube"])
        geo = _STATE["cube"]
        device = _StubDevice()
        cache = GeometryCache(device, max_bytes=unit)
        ident = np.eye(4, dtype=np.float32)
        first = cache.upload(geo, ident)
        second = cache.upload(geo, self._shift(1))
        self.assertIs(second.vertex_buffer, first.vertex_buffer)
        self.assertEqual(first.buffers.holders, 2)
        self.assertEqual(first.buffers.cached, 2)
        # A second representation is a second set, and a one set budget cannot hold both.
        other = _fake.cube_geometry(representation_index=801, half=0.4)
        resident = cache.upload(other, ident)
        stats = cache.stats()
        self.assertEqual(stats["evicted"], 2, "the budget retired neither sharer")
        self.assertEqual(stats["evicted_bytes"], unit, "retiring neighbours freed a set")
        self.assertEqual(cache.live_bytes, unit)
        self.assertEqual(len(cache), 1)
        self.assertEqual(device.destroyed_count(), 0, "eviction destroyed a shared buffer")
        for row in (first, second):
            self.assertIsNotNone(row.vertex_buffer, "eviction cleared a retired entry")
            self.assertIsNotNone(row.index_buffer, "eviction cleared a retired index buffer")
            self.assertIs(row.vertex_buffer, first.vertex_buffer)
        # The count is untouched by retirement, so the two holders are still both claimed.
        self.assertEqual(first.buffers.holders, 2, "eviction handed back a holder count")
        self.assertEqual(first.buffers.cached, 0, "the retired set is still charged")
        self.assertEqual(second.buffers.holders, 2)
        # And now the explicit release runs at a moment the caller controls: first of the
        # two destroys nothing, the second is the last holder and goes.
        first.release()
        self.assertEqual(device.destroyed_count(), 0, "the first holder destroyed the set")
        second.release()
        self.assertEqual(device.destroyed_count(), 2, "the last holder did not destroy the set")
        self.assertTrue(all(buffer.destroyed for buffer in device.buffers[:2]))
        self.assertIsNotNone(resident.vertex_buffer, "a neighbour release reached other bytes")
        cache.clear()
        self.assertEqual(cache.live_bytes, 0)

    def test_the_retirement_paths_have_no_destroy_call(self):
        """Structural half of the same ruling: the code cannot reach ``destroy`` either.

        ``test_no_retirement_path_can_destroy_a_shared_buffer`` covers the orderings anyone
        has thought to run. This one is the tripwire for the next person: eviction, detach,
        payload retirement and the stale hit path are the cache freeing its claim, and a
        ``destroy`` call added to any of them turns a budget sweep into a submitted frame
        reading a destroyed buffer. Only ``_retire`` -- reached from the caller's ``release``
        and ``clear`` -- may destroy, and only through ``GpuGeometry.release``, which declines
        unless the holder count says this was the last one.
        """
        quiet = (
            "_evict", "_detach", "upload", "release", "clear", "_forget_payloads",
            "_evict_payloads", "_drop_payload", "_touch", "_buffer_set_for",
        )
        for name in quiet:
            calls = _call_names(getattr(GeometryCache, name))
            self.assertNotIn(
                "destroy", calls,
                "GeometryCache.%s calls destroy(); eviction may now abort a submit" % name,
            )
        # The counters themselves must not decide to destroy either -- the caller does.
        for name in ("add_holder", "drop_cache", "drop_holder"):
            self.assertNotIn("destroy", _call_names(getattr(SharedBuffers, name)))
        # ``_retire`` is the one route, and it walks it through the entry's own release.
        retired = _call_names(GeometryCache._retire)
        self.assertIn("release", retired, "_retire stopped asking the entry to let go")
        self.assertNotIn("destroy", retired, "_retire destroys behind the entry's back")
        # ``GpuGeometry.release`` may destroy, but only past the holder count.
        body = _call_names(GpuGeometry.release)
        self.assertIn("destroy", body, "release stopped destroying, so the budget leaks")
        self.assertIn("drop_holder", body, "release destroys without asking the count")

    def test_an_oversized_entry_survives_long_enough_to_draw(self):
        """A geometry larger than the whole budget is still shown, once."""
        geo = _STATE["voxels"]
        ident = np.eye(4, dtype=np.float32)
        probe = GeometryCache(_StubDevice(), max_bytes=-1)
        unit = probe.upload(geo, ident).byte_size
        self.assertGreater(unit, 0)
        cache = GeometryCache(_STATE["device"], max_bytes=unit // 4)
        entry = cache.upload(geo, ident)
        self.assertEqual(len(cache), 1, "the entry the caller just asked for was evicted")
        self.assertGreater(entry.byte_size, cache.max_bytes)
        self.assertEqual(cache.stats()["evicted"], 0)
        self.assertEqual(cache.live_bytes, entry.byte_size)
        item = RenderItem(geo=entry, node=12, representation_index=12)
        pixels = render_plane(
            "vertex_normal", background=False, items=[item],
            camera=_STATE["voxel_camera"],
        )
        self.assertGreater(
            int(np.count_nonzero(pixels[..., 3] > 0)), 2000,
            "the oversized entry could not be drawn",
        )
        # The set alone is over the ceiling, so the older placement is retired on
        # re-upload -- ``protect_newest`` saves only the entry the caller just asked for.
        # What it hands back is nothing: the surviving placement still occupies every byte,
        # which is the accounting sharing introduced and the reason a retired entry must
        # never be counted as freed memory it does not hold any more.
        cache.upload(geo, self._shift(1))
        self.assertEqual(len(cache), 1)
        self.assertEqual(cache.stats()["evicted"], 1)
        self.assertEqual(cache.stats()["evicted_bytes"], 0, "a retired sharer freed a set")
        self.assertEqual(cache.stats()["sets"], 1, "the second placement uploaded it again")
        self.assertEqual(cache.live_bytes, unit)


class _TranscriptBuffer:
    """A buffer that remembers its own size so a write can be attributed to it."""

    def __init__(self, size, label):
        self.size = int(size)
        self.label = label
        self.destroyed = False

    def destroy(self):
        self.destroyed = True


class _TranscriptDevice:
    """A stub device that records what an upload put on the wire.

    ``_StubDevice`` throws the written bytes away, which is enough for the eviction
    arithmetic and not enough for the payload memo: the whole claim of that memo is
    that the bytes a rebuilt entry writes are the bytes the retired entry wrote. So
    every ``create_buffer`` lands as ``(label, size, usage)`` and every ``write_buffer``
    as ``(label, offset, sha256 of the payload)``, and a run can be compared against
    another run as a transcript rather than as a timing.
    """

    def __init__(self):
        self.queue = _TranscriptQueue(self)
        self.buffers = []
        self.created = []
        self.written = []

    def create_buffer(self, label, size, usage):
        buffer = _TranscriptBuffer(size, label)
        self.buffers.append(buffer)
        self.created.append((label, int(size), int(usage)))
        return buffer

    def transcript(self):
        return (tuple(self.created), tuple(self.written))

    def destroyed_count(self):
        return sum(1 for buffer in self.buffers if buffer.destroyed)


class _TranscriptQueue:
    def __init__(self, device):
        self._device = device

    def write_buffer(self, buffer, offset, data):
        self._device.written.append(
            (buffer.label, int(offset), hashlib.sha256(bytes(data)).hexdigest())
        )


class GeometryPayloadMemoTest(unittest.TestCase):
    """A retired entry rebuilds its buffers; it must not rebuild its geometry.

    The measured shape of the defect. Tier D with its 146 leaf voxel representations
    drawn needs 2 990 795 520 device bytes and the entry budget is 1 GiB, so the LRU
    cannot hold the draw set: every one of the 146 uploads missed, on every frame that
    asked for the draw set again (``geometry_cache_hits`` read 0 across four rebuilds of
    the same 146 rows). ``upload`` then re-ran ``build_vertex_block`` and
    ``pack_voxel_records`` for all 146 geometries -- 3.2 to 3.7 s of CPU before the frame
    encoder even opened, against 1.5 to 3.2 ms for the same frame with the draw set
    unchanged. And the eviction bought nothing: after such a frame all 146 ``GpuGeometry``
    objects were still alive holding the whole 2 990 795 520 bytes, because the renderer's
    item list and the controller's push memo both still reference them.

    The budget is kept as the audit wrote it, with one amendment that sharing makes honest:
    an entry that comes back has to have buffers to draw with, and it gets them either by
    rejoining a set a neighbour never left or by uploading a fresh one -- which is what
    ``test_the_budget_bounds_entries_and_live_bytes`` and
    ``test_placements_of_one_payload_cost_one_set`` pin from the two opposite sides. Only the
    *packing* is remembered here, because what the packing reads is the
    geometry, the drawn unit and the colour declaration, and never the transform. These cases
    hold the two halves apart: the counters say the streams were not rebuilt, and the
    transcript says the device was still handed the same bytes in the same order.
    """

    @staticmethod
    def _shift(distance):
        matrix = np.eye(4, dtype=np.float32)
        matrix[0, 3] = float(distance)
        return matrix

    def _unit(self, geo):
        """Device bytes one entry of ``geo`` costs, measured from a real upload."""
        probe = GeometryCache(_TranscriptDevice(), max_bytes=-1)
        entry = probe.upload(geo, self._shift(0))
        self.assertGreater(entry.byte_size, 0)
        return entry

    def test_a_retired_entry_rebuilds_the_buffers_and_not_the_streams(self):
        """The rebuild half, stated for a set that really is gone.

        Written against ``max_bytes=unit`` before sharing, this case retired the older of
        two placements and expected the third upload to rebuild. It no longer retires: two
        placements are one set, so they are one charge, and a budget of one set holds both of
        them -- which is the fix, not a loophole. Getting the same claim now needs the state
        the claim is about, namely buffers nobody draws with any more, so the retirement runs
        through the caller's release of the last holder. The streams still must not be
        re-packed, and the counters still say so.
        """
        geo = _fake.brick_voxel_geometry(representation_index=61)
        unit = self._unit(geo).byte_size
        device = _TranscriptDevice()
        cache = GeometryCache(device, max_bytes=unit, payload_max_bytes=-1)
        first = cache.upload(geo, self._shift(0))
        self.assertEqual(cache.stats()["payload_packs"], 1)
        self.assertEqual(cache.stats()["payload_reuses"], 0)
        second = cache.upload(geo, self._shift(1))
        self.assertEqual(cache.stats()["evicted"], 0, "a placement of a resident set retired")
        self.assertIs(second.vertex_buffer, first.vertex_buffer)
        self.assertEqual(cache.live_bytes, unit, "two placements charged the set twice")
        old_buffers = [first.vertex_buffer, first.index_buffer]
        # Nothing draws these bytes any more, and only the caller's release may say so.
        cache.release(geo, self._shift(0))
        self.assertEqual(device.destroyed_count(), 0, "releasing one holder destroyed the set")
        cache.release(geo, self._shift(1))
        # A voxel set is three buffers, not the mesh two: vertices, indices, records.
        self.assertEqual(device.destroyed_count(), 3, "the last holder did not destroy")
        again = cache.upload(geo, self._shift(0))
        after = cache.stats()
        self.assertIsNot(again, first, "a retired entry came back instead of being rebuilt")
        self.assertIsNot(again, second)
        self.assertIsNotNone(again.vertex_buffer)
        self.assertNotIn(again.vertex_buffer, old_buffers, "the destroyed set was served again")
        self.assertFalse(again.vertex_buffer.destroyed)
        self.assertEqual(after["uploads"], 3, "the device upload was skipped")
        self.assertEqual(after["hits"], 0, "a retired entry must not be reported as a hit")
        self.assertEqual(after["sets"], 2, "a rebuild did not allocate a fresh set")
        self.assertEqual(after["shares"], 1, "the rebuild was reported as a share")
        self.assertEqual(after["payload_packs"], 1, "the third upload packed the streams again")
        self.assertEqual(after["payload_reuses"], 2)
        self.assertEqual(
            [row.byte_size for row in (first, second, again)], [unit] * 3,
            "a memoised payload was charged against the budget differently",
        )
        self.assertEqual(cache.live_bytes, unit, "the rebuilt set is not charged")
        cache.clear()
        self.assertEqual(cache.live_bytes, 0)

    def test_the_written_bytes_do_not_depend_on_the_memo(self):
        """The memo may skip a pack, never change what the device is given.

        Two caches, the same seven uploads, the same entry budget. One of them is only
        allowed to remember one geometry's packed streams while the draw set names three,
        so it has to re-pack nearly every time; the other remembers everything. If skipping
        the work were also changing the result, the two transcripts would disagree.
        """
        geos = [
            _fake.brick_voxel_geometry(representation_index=i) for i in (62, 72, 82)
        ]
        probe = GeometryCache(_TranscriptDevice(), max_bytes=-1, payload_max_bytes=-1)
        probe.upload(geos[0], self._shift(0))
        one_host = probe.stats()["payload_bytes"]
        unit = min(
            self._unit(geo).byte_size for geo in geos
        )
        plan = [(step, index) for index, step in ((0, 0), (1, 1), (2, 2), (0, 0),
                                                  (1, 1), (2, 2), (0, 0))]
        runs = {}
        for ceiling in (one_host, -1):
            device = _TranscriptDevice()
            cache = GeometryCache(device, max_bytes=unit, payload_max_bytes=ceiling)
            for step, index in plan:
                cache.upload(geos[index], self._shift(step))
            runs[ceiling] = (device.transcript(), cache.stats(), device.destroyed_count())
        tight = runs[one_host]
        open_ = runs[-1]
        self.assertEqual(tight[0], open_[0], "the payload memo changed the device transcript")
        self.assertEqual(tight[2], open_[2], "the payload memo changed which buffers were destroyed")
        for key in ("uploads", "hits", "stale", "evicted", "evicted_bytes",
                    "entries", "live_bytes", "max_bytes", "vertex_bytes", "index_bytes"):
            self.assertEqual(tight[1][key], open_[1][key], "%s moved with the memo" % key)
        # The comparison above would also pass if neither run remembered anything, so pin
        # that it is the memo being engaged that the two runs disagree about.
        self.assertEqual(open_[1]["payload_packs"], 3, "three geometries packed more than three times")
        self.assertEqual(open_[1]["payload_reuses"], 4)
        self.assertGreater(tight[1]["payload_packs"], open_[1]["payload_packs"],
                           "a one geometry ceiling did not force any re-packing")

    def test_the_payload_ceiling_bounds_host_bytes_and_retires_the_oldest(self):
        a = _fake.brick_voxel_geometry(representation_index=63)
        b = _fake.brick_voxel_geometry(representation_index=64)
        probe = GeometryCache(_TranscriptDevice(), max_bytes=-1, payload_max_bytes=-1)
        probe.upload(a, self._shift(0))
        one = probe.stats()["payload_bytes"]
        probe.upload(b, self._shift(0))
        other = probe.stats()["payload_bytes"] - one
        self.assertGreater(one, 0)
        self.assertGreater(other, 0)
        cache = GeometryCache(_TranscriptDevice(), max_bytes=-1, payload_max_bytes=one)
        cache.upload(a, self._shift(0))
        cache.upload(b, self._shift(0))
        stats = cache.stats()
        self.assertLessEqual(stats["payload_bytes"], one, "the host ceiling was not engaged")
        self.assertEqual(stats["payload_evictions"], 1)
        self.assertEqual(stats["payload_entries"], 1)
        self.assertEqual(stats["payload_packs"], 2, "both uploads must still have packed")
        self.assertGreaterEqual(stats["entries"], 2, "the payload ceiling moved the entry budget")

    def test_retiring_a_placement_keeps_the_streams_and_retiring_the_geometry_drops_them(self):
        geo = _fake.brick_voxel_geometry(representation_index=65)
        cache = GeometryCache(_TranscriptDevice(), max_bytes=-1, payload_max_bytes=-1)
        cache.upload(geo, self._shift(0))
        cache.upload(geo, self._shift(1))
        self.assertEqual(cache.stats()["payload_entries"], 1)
        cache.release(geo, self._shift(0))
        self.assertEqual(
            cache.stats()["payload_entries"], 1,
            "one placement retired bytes the other placement still draws",
        )
        cache.release(geo)
        stats = cache.stats()
        self.assertEqual(stats["payload_entries"], 0, "a retired geometry kept its streams")
        self.assertEqual(stats["payload_bytes"], 0)
        self.assertEqual(stats["entries"], 0)
        cache.upload(geo, self._shift(0))
        self.assertEqual(cache.stats()["payload_packs"], 2, "the streams were not really dropped")

    def test_a_recycled_address_cannot_inherit_another_geometrys_streams(self):
        """Same hazard ``upload`` guards for an entry, guarded for a payload.

        The payload key holds ``id(geo)``. A mesh representation cannot be drawn from a
        voxel representation's expanded box stream, so serving one under the other's
        address would change the picture rather than only the time, and the collision is
        installed by hand for the same reason the entry case installs it: waiting for
        CPython to repeat an address is not reproducible.
        """
        cache = GeometryCache(_TranscriptDevice(), max_bytes=-1, payload_max_bytes=-1)
        victim = _fake.brick_voxel_geometry(representation_index=66)
        cache.upload(victim, np.eye(4, dtype=np.float32))
        stolen_key = next(iter(cache._payloads))
        self.assertEqual(stolen_key[0], id(victim), "the payload key lost the geometry address")
        self.assertEqual(stolen_key[1], "voxel", "the payload key lost the drawn unit")
        stolen = cache._payloads.pop(stolen_key)
        heir = _fake.cube_geometry(representation_index=67, half=0.25)
        heir_key = (id(heir),) + stolen_key[1:]
        cache._payloads[heir_key] = stolen
        before = cache.stats()
        entry = cache.upload(heir, np.eye(4, dtype=np.float32))
        after = cache.stats()
        self.assertEqual(after["payload_stale"], before["payload_stale"] + 1)
        self.assertEqual(after["payload_packs"], before["payload_packs"] + 1,
                         "the heir was served the victim's streams")
        self.assertEqual(after["payload_reuses"], before["payload_reuses"],
                         "a refused payload was counted as a reuse")
        self.assertEqual(entry.vertex_count, heir.positions.shape[0],
                         "the heir drew the victim's box expansion")
        self.assertEqual(entry.index_count, heir.indices.size)
        kept = cache._payloads[heir_key]
        self.assertIsNot(kept, stolen, "the refused payload stayed under the heir's address")
        self.assertEqual(kept.block.shape[0], heir.positions.shape[0])

    def test_a_payload_is_not_shared_across_colour_declarations(self):
        """The pack reads the colour declaration, so the memo key carries it.

        ``build_vertex_block`` uploads a mesh's colour column either way, so the two blocks
        are the same bytes and only ``meta["has_color"]`` differs -- and that flag is the
        gate the ``vertex_color`` channel reads, so it decides a pixel while nothing in the
        buffers records it. A key without the declaration would answer the second draw with
        the first draw's gate and no transcript could show the difference.
        """
        geo = _fake.cube_geometry(representation_index=68, with_colors=True)
        cache = GeometryCache(_TranscriptDevice(), max_bytes=-1, payload_max_bytes=-1)
        declared = cache.upload(geo, self._shift(0), has_vertex_colors=True)
        refused = cache.upload(geo, self._shift(1), has_vertex_colors=False)
        self.assertTrue(bool(declared.has_color), "the fixture stopped declaring colour data")
        self.assertFalse(bool(refused.has_color), "one declaration was served the other's gate")
        stats = cache.stats()
        self.assertEqual(stats["payload_packs"], 2,
                         "two declarations packed the same streams once")
        self.assertEqual(stats["payload_reuses"], 0, "a refused declaration counted as a reuse")


class _MapFailed(Exception):
    """Stand in for a device that refused the readback map."""


class BufferReleaseSwallowTest(unittest.TestCase):
    """Why the release paths swallow: commit 5415a4b's ruling, bound to cases.

    ``GpuGeometry.release`` and the target and readback releases in
    ``ViewerRenderer`` keep an ``except Exception: pass`` around every
    ``destroy()``/``_release()``. That reads like a leftover; it was reviewed and
    kept as a ruling, so the measured reason is written down where it can be
    falsified. On wgpu-py 0.33.0, native backend, measured directly:

    * ``destroy()`` twice is a silent no-op, and ``destroy()`` while the buffer is
      mapped is accepted -- so a healthy teardown never raises here;
    * ``map_sync()`` after ``destroy()`` raises ``GPUValidationError``, and
      ``unmap()`` on a buffer that is not currently mapped raises ``RuntimeError``
      ("Can only unmap a buffer if its currently mapped."), whether or not the
      buffer was destroyed first;
    * a buffer exposes no ``destroyed`` attribute to ask before calling, which is
      why the ``None`` that ``release`` leaves behind is the signal the draw
      records read (``renderer._buffer_unusable``).

    So the cost of dropping a swallow is not a crash on the happy path, it is what
    a raise does to the code around it. A ``release`` that aborts part way through
    its buffers leaves ``vertex_buffer`` naming a destroyed buffer while the entry
    still reads as uploaded, and the next frame that submits it aborts the process
    inside ``wgpuQueueSubmit`` -- which no Python handler can catch. A
    ``read_pixels`` whose ``finally`` re-raised the unmap would report a mapping
    failure as "Can only unmap a buffer if its currently mapped", hiding the reason
    the readback failed. The two cases below pin both shapes.
    """

    def setUp(self):
        if not _runnable(None):
            self.skipTest(_STATE.get("skip", "no device"))

    def _buffer(self, label):
        usage = int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ)
        return _STATE["device"].create_buffer(label=label, size=64, usage=usage)

    def test_a_release_that_raises_part_way_still_clears_the_entry(self):  # naming:keep
        """The guard is per buffer, and that is the whole point of it."""

        class AngryBuffer:
            def __init__(self):
                self.calls = 0

            def destroy(self):
                self.calls += 1
                raise RuntimeError("simulated teardown failure")

        cache = GeometryCache(_StubDevice(), max_bytes=-1)
        entry = cache.upload(_STATE["cube"], np.eye(4, dtype=np.float32))
        shared = entry.buffers
        index_buffer = entry.index_buffer
        angry = AngryBuffer()
        # The destroy loop now reads the shared set, not the entry's mirror of it, so the
        # threat has to be planted where the loop looks. The entry keeps its accessors for
        # the draw records, which is why an entry level patch would test dead code.
        shared.vertex_buffer = angry
        try:
            entry.release()
        except Exception as exc:
            self.fail(
                "a teardown failure escaped release(), so the entry keeps naming a "
                "buffer it could not destroy: %r" % (exc,)
            )
        self.assertEqual(angry.calls, 1, "release skipped the buffer that raised")
        self.assertTrue(
            index_buffer.destroyed,
            "the raise from the first buffer abandoned the loop, leaving the index "
            "buffer alive and the entry half released",
        )
        self.assertIsNone(entry.vertex_buffer)
        self.assertIsNone(entry.index_buffer)
        self.assertIsNone(entry.voxel_buffer)
        self.assertIsNone(entry.buffers, "release left the shared set attached")
        # The set is marked spent before it is walked, so a half failed destroy cannot be
        # retried at a second holder and hit the same buffer twice.
        self.assertTrue(shared.destroyed, "a set whose destroy raised stayed claimable")
        self.assertIs(shared.index_buffer, index_buffer)
        entry.release()
        self.assertEqual(angry.calls, 1, "a released entry destroys its buffers again")
        self.assertEqual(shared.holders, 0, "release did not hand back its count")

    def test_double_destroy_of_a_real_buffer_is_silent(self):
        """The no-op that lets a cleanup run twice without a flag."""
        buffer = self._buffer("atree-release-probe")
        try:
            buffer.destroy()
            buffer.destroy()
        except Exception as exc:
            self.fail("destroy() twice raised on this binding: %r" % (exc,))
        self.assertFalse(
            hasattr(buffer, "destroyed"),
            "wgpu-py now reports a destroyed flag, so the draw records could ask the "
            "buffer instead of relying on release() clearing it",
        )

    def test_a_teardown_call_after_destroy_does_raise(self):
        """The calls that sit next to destroy are not idempotent.

        Only the fact that they raise is asserted, not the exception class: the
        class is wgpu-py's to choose, and what the swallows exist for is that a
        cleanup step cannot be trusted to stay quiet.
        """
        buffer = self._buffer("atree-unmap-probe")
        with self.assertRaises(Exception) as caught:
            buffer.unmap()
        self.assertIn(
            "unmap", str(caught.exception).lower(),
            "the never-mapped unmap failure changed shape: %s" % caught.exception,
        )
        buffer.destroy()
        with self.assertRaises(Exception):
            buffer.map_sync(wgpu.MapMode.READ)

    def test_a_map_failure_still_reports_the_map_not_the_unmap(self):
        """The readback finally block must not replace the error it is cleaning up."""
        renderer = ViewerRenderer(
            _STATE["device"], "rgba8unorm", MEASURE_WIDTH, MEASURE_HEIGHT
        )
        self.addCleanup(renderer.dispose)
        renderer.set_items([])
        renderer.render()
        buffer_class = type(renderer._read_buffer)
        original = buffer_class.map_sync

        def refuse(self, mode):
            raise _MapFailed("simulated map failure")

        buffer_class.map_sync = refuse
        try:
            with self.assertRaises(_MapFailed) as caught:
                renderer.read_pixels()
        finally:
            buffer_class.map_sync = original
        self.assertNotIn(
            "unmap", str(caught.exception).lower(),
            "the unmap inside the readback finally block replaced the map failure, "
            "which is what removing its swallow would do: %s" % caught.exception,
        )
        self.assertEqual(renderer.stats()["runtime_notes"], [],
                         "a failed readback left a runtime note behind")


class DeviceFeatureRequestTest(unittest.TestCase):
    """``required_features`` has to reach the door that checks them.

    ``get_device`` decided whether the call was explicit from the backend and the power
    preference alone, so a call that asked for nothing but a feature fell through to
    ``wgpu.utils.get_default_device()`` -- a device wgpu or rendercanvas built without being
    told, whose adapter features this path never reads, whose ``missing`` list is never
    built, and which therefore answers an unsatisfiable request by handing back the device
    that cannot satisfy it. The tree does ask, and on both doors: ``device.PREFERRED_FEATURES``
    goes through the shared one, while ``render/gpu_time.py``, ``tools/gpu_frame_time.py``
    and ``tools/gpu_timestamps.py`` each carry their own ``required_features`` through this
    explicit one. So the fall-through was never latent for that second group: each of them
    would have gotten a device that silently lacked the ask, and the failure would have
    surfaced as a shader or a validation error far from the request.
    """

    FEATURE = "depth-clip-control"

    class _Adapter(object):
        def __init__(self, features):
            self.features = list(features)
            self.summary = "atree-fake-adapter"
            self.info = {"name": "atree-fake-adapter"}
            self.requested = None

        def request_device_sync(self, label, required_features):
            self.requested = list(required_features)
            return DeviceFeatureRequestTest._Device(self)

    class _Device(object):
        def __init__(self, adapter):
            self.adapter = adapter
            self.queue = object()

    def setUp(self):
        self.cache = dict(device_util._CACHE)
        self.forced = list(device_util._FORCED_BACKEND)
        self.selections = dict(device_util._selections)
        self.last = dict(device_util._last_selection)
        self.env = os.environ.pop("ATREEVIEWER_BACKEND", None)
        self.default_calls = []
        self.real_pick = device_util.pick_adapter
        self.real_default = wgpu.utils.get_default_device

    def tearDown(self):
        device_util._CACHE.clear()
        device_util._CACHE.update(self.cache)
        device_util._FORCED_BACKEND[:] = self.forced
        device_util._selections.clear()
        device_util._selections.update(self.selections)
        device_util._last_selection.clear()
        device_util._last_selection.update(self.last)
        wgpu.utils.get_default_device = self.real_default
        device_util.pick_adapter = self.real_pick
        if self.env is None:
            os.environ.pop("ATREEVIEWER_BACKEND", None)
        else:
            os.environ["ATREEVIEWER_BACKEND"] = self.env

    def _install(self, features):
        """A fake adapter behind the explicit door, and a default door that reports abuse."""
        adapter = self._Adapter(features)

        def fake_pick(backend=None, power_preference=None, fallback=False):
            device_util.remember_selection(adapter, {"path": "backend filter test"})
            return adapter

        def fake_default(*args, **kwargs):
            self.default_calls.append(1)
            raise AssertionError("the unchecked default device door was taken")

        device_util.pick_adapter = fake_pick
        wgpu.utils.get_default_device = fake_default
        return adapter

    def test_an_unavailable_feature_is_refused_not_ignored(self):
        self._install([])
        with self.assertRaises(device_util.RenderDeviceError) as caught:
            device_util.get_device(required_features=(self.FEATURE,))
        self.assertIn("lacks required feature", str(caught.exception))
        self.assertIn(self.FEATURE, str(caught.exception))
        self.assertEqual(self.default_calls, [],
                         "a feature ask still reached the device that never checks one")

    def test_an_available_feature_is_asked_for_by_name(self):
        adapter = self._install([self.FEATURE])
        key = ("", "", (self.FEATURE,))
        device_util._CACHE.pop(key, None)
        _adapter, device, _queue = device_util.get_device(
            required_features=(self.FEATURE,))
        self.assertEqual(adapter.requested, [self.FEATURE],
                         "the feature was checked but never requested of the device")
        self.assertIs(device.adapter, adapter)

    def test_no_arguments_still_takes_the_shared_default_device(self):
        """The door the whole app renders through is unchanged by the fix.

        Preferring a checked device for every caller would split the session across two
        adapters, and buffers created on one cannot be bound by a pipeline from the other.
        """
        taken = []

        class _Default(object):
            adapter = object()
            queue = object()

        def fake_default(*args, **kwargs):
            taken.append(1)
            return _Default()

        self._install([])
        # Installed after ``_install``, which arms the default door as a tripwire: the
        # no-argument call has to walk past the feature check and take it anyway.
        wgpu.utils.get_default_device = fake_default
        device_util._CACHE.clear()
        device_util._FORCED_BACKEND[0] = ""
        _adapter, device, _queue = device_util.get_device()
        self.assertEqual(taken, [1], "the no-argument call stopped reusing the default device")
        self.assertIsInstance(device, _Default)

    def test_an_iterator_of_features_is_not_consumed_on_the_way(self):
        """The recursion re-passes the ask, so it has to pass the tuple.

        ``features`` is built once at the top of ``get_device``; forwarding the caller's own
        argument instead would forward an iterable that pass already exhausted, and the
        retried call would ask the adapter for nothing.
        """
        adapter = self._install([self.FEATURE])
        device_util._FORCED_BACKEND[0] = "vulkan"
        device_util._CACHE.pop(("vulkan", "", (self.FEATURE,)), None)
        device_util.get_device(required_features=iter((self.FEATURE,)))
        self.assertEqual(adapter.requested, [self.FEATURE],
                         "a generator ask arrived at the adapter empty")

    def test_a_feature_ask_lands_on_the_backend_the_session_chose(self):
        """A forced backend plus a feature ask must not build a second device.

        ``_FORCED_BACKEND`` exists because two devices cannot share buffers; carrying the
        feature through the recursion is the whole point of the fix.
        """
        adapter = self._install([self.FEATURE])
        device_util._FORCED_BACKEND[0] = "vulkan"
        device_util._CACHE.pop(("vulkan", "", (self.FEATURE,)), None)
        device_util.get_device(required_features=(self.FEATURE,))
        self.assertEqual(adapter.requested, [self.FEATURE],
                         "the forced backend was dropped and a second device came back")


class OffscreenPathTest(unittest.TestCase):
    """``save_png`` has to make the directory it was handed, on this platform's paths.

    The parent was found by splitting on ``"/"``, so a native Windows path -- which is what
    the CLI actually receives, since ``controller`` only rewrites separators on its own call
    site -- reported no directory at all and let ``Image.save`` raise FileNotFoundError.
    """

    def test_a_native_path_creates_its_parent(self):
        import shutil
        import tempfile

        root = tempfile.mkdtemp(prefix="atree_png_")
        try:
            leaf = os.path.join(root, "nested", "deeper")
            target = os.path.join(leaf, "frame.png")
            self.assertNotIn("/", target.replace(os.sep, "\\"),
                             "the assertion must exercise the native separator")
            pixels = np.zeros((2, 3, 4), np.uint8)
            pixels[:, :, 3] = 255
            written = offscreen.save_png(pixels, target)
            self.assertEqual(written, target)
            self.assertTrue(os.path.isfile(target), "the png never landed")
            from PIL import Image

            with Image.open(target) as image:
                self.assertEqual(image.size, (3, 2), image.size)
            # A bare file name still has no directory to make, and must not try.
            here = os.getcwd()
            os.chdir(root)
            try:
                offscreen.save_png(pixels, "bare.png")
                self.assertTrue(os.path.isfile("bare.png"))
            finally:
                os.chdir(here)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class _RecordingBuffer:
    """A real buffer plus a counter of ``destroy`` calls made through the wrapper.

    Only ``size`` and ``destroy`` are used on the draw params buffer while it is
    being replaced, so the wrapper never reaches a native call: a growth path
    reads ``size``, optionally destroys, and then installs the new buffer.
    """

    def __init__(self, buffer):
        self._buffer = buffer
        self.destroys = 0

    @property
    def size(self):
        return int(self._buffer.size)

    def destroy(self):
        self.destroys += 1


class DrawParamsCapacityTest(unittest.TestCase):
    """The shared draw params buffer grows by retirement, not destruction.

    ``_rebuild_draws`` needs one ``DRAW_PARAMS_SIZE`` slice per (item, element
    range) record and starts with room for 16, so any wider selection takes the
    growth path. A frame submitted before that call still reads the old buffer,
    and wgpu-native does not tolerate a submitted command naming a destroyed
    buffer: measured in the phase 5 audit as a Rust panic inside
    ``wgpuQueueSubmit``, exit code 127, with no Python exception to catch. Growth
    therefore drops the reference and lets wgpu-py release the native object once
    the device is done with it, the same rule ``GeometryCache`` eviction follows.

    Both cases install a buffer of known capacity rather than trusting what an
    earlier class left behind, and upload through their own ``GeometryCache``, so
    the shared renderer keeps the entry count and item list the other classes
    assert on.
    """

    #: 64 records need 8192 bytes, twice the seeded capacity, so growth happens
    #: whatever the order of the classes in this module is.
    RECORDS = 64
    SEED_CAPACITY = 16 * DRAW_PARAMS_SIZE

    def setUp(self):
        if not _runnable(None):
            self.skipTest(_STATE.get("skip", "no device"))
        renderer = _STATE["renderer"]
        renderer.set_background_enabled(False)
        renderer.set_channel("vertex_normal")
        renderer.set_camera(*_STATE["cube_camera"])
        renderer.set_materials(_STATE["default_materials"])
        renderer.set_alpha_clip(DEFAULT_ALPHA_CLIP)

    def tearDown(self):
        # Leave the shared renderer holding only geometries that outlive the case.
        renderer = _STATE["renderer"]
        renderer.set_items([_STATE["cube_item"]])
        renderer.render()

    def _items(self):
        """One cube per record, uploaded through a cache this case owns."""
        cache = GeometryCache(_STATE["device"])
        ident = np.eye(4, dtype=np.float32)
        items = []
        for step in range(self.RECORDS):
            shift = ident.copy()
            shift[3, 0] = 0.01 * step
            items.append(
                RenderItem(
                    geo=cache.upload(_STATE["cube"], shift),
                    node=11 + step,
                    representation_index=11,
                )
            )
        return items

    def _seed_capacity(self):
        """Put a known capacity buffer under the renderer, watching destroys."""
        renderer = _STATE["renderer"]
        buffer = renderer._device.create_buffer(
            label="atree-draw-params-seed",
            size=self.SEED_CAPACITY,
            usage=int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_DST),
        )
        probe = _RecordingBuffer(buffer)
        renderer._params_buffer = probe
        return probe

    def test_growth_retires_the_previous_buffer(self):
        renderer = _STATE["renderer"]
        items = self._items()
        probe = self._seed_capacity()
        renderer.set_items(items)
        self.assertEqual(
            probe.destroys, 0,
            "growing the draw params buffer destroyed a buffer a frame submitted "
            "earlier may still read, which is the wgpu-native abort class",
        )
        self.assertIsNot(renderer._params_buffer, probe, "the buffer was never grown")
        self.assertGreaterEqual(
            int(renderer._params_buffer.size), self.RECORDS * DRAW_PARAMS_SIZE,
            "the new buffer does not hold every record of the selection",
        )
        # End to end: the replacement really is what the next frame binds.
        pixels = offscreen.render_to_array(renderer)
        self.assertGreater(
            int(np.count_nonzero(pixels[..., 3] > 0)), 2000,
            "nothing painted after the params buffer grew",
        )

    def test_a_smaller_selection_reuses_the_larger_capacity(self):
        """Capacity is kept, so alternating sizes stop reallocating."""
        renderer = _STATE["renderer"]
        items = self._items()
        self._seed_capacity()
        renderer.set_items(items)
        grown = renderer._params_buffer
        self.assertGreaterEqual(int(grown.size), self.RECORDS * DRAW_PARAMS_SIZE)
        renderer.set_items([_STATE["cube_item"]])
        self.assertIs(renderer._params_buffer, grown, "a smaller selection realloced")
        self.assertEqual(int(renderer._params_buffer.size), int(grown.size))


class MaterialReadingTest(unittest.TestCase):
    """Contract 9.5 and 10.4 material reading: table shapes and two sided chain.

    dev1 ships ``atreeviewer.core.materials.MaterialTable`` as an iterable
    container: ``len(table)``, ``table[index]``, ``iter(table)`` and ``materials``
    all reach the same live ``MaterialParams`` objects, and every parameter set
    leaves the constructor with a resolved ``double_sided`` bool. Contract 10.4
    keeps the guarantee that matters: the reader has to work through the
    ``len`` plus ``params(index)`` access path as well, because that is the shape
    the renderer historically used, and it has to upload exactly ``len(table)``
    materials either way. One reader, ``channels.material_entries``, knows every
    shape, and two sided resolves as resolved field, then an older spelling, then
    the material name rule of decision 15, then the renderer wide fallback.
    """

    def setUp(self):
        if not _runnable(None):
            self.skipTest(_STATE.get("skip", "no device"))

    def test_core_table_is_read_through_len_and_item_access(self):
        from atreeviewer.core.materials import MaterialParams, MaterialTable

        table = MaterialTable(
            ["/Tree/Materials/Bark", "/Tree/Materials/Leaf_TwoSided"],
            [
                MaterialParams(
                    base_color_map_path="textures/bark.png", alpha_clip=0.25
                ),
                MaterialParams(normal_map_path="textures/leaf_n.png"),
            ],
        )
        # Contract 10.4: the table is iterable on purpose, so an ``iter`` based
        # reader is allowed to see the materials instead of nothing.
        self.assertTrue(hasattr(table, "__iter__"))
        rows = list(table)
        self.assertEqual(len(rows), len(table), "iterating dropped a material")
        self.assertEqual(rows, [table[0], table[1]], "__getitem__ disagrees with iter")
        self.assertEqual([id(row) for row in rows], [id(row) for row in table.materials])
        self.assertEqual(len(table), 2)
        # The len plus index path has to read the same two materials, which is
        # what channels.material_entries walks.
        entries = channels.material_entries(table)
        self.assertEqual(len(entries), len(table), "the reader lost a material")
        self.assertEqual(
            [entry["name"] for entry in entries],
            ["/Tree/Materials/Bark", "/Tree/Materials/Leaf_TwoSided"],
        )
        self.assertEqual(entries[0]["base_color_map_path"], "textures/bark.png")
        self.assertIsNone(entries[0]["normal_map_path"])
        self.assertEqual(entries[1]["normal_map_path"], "textures/leaf_n.png")
        self.assertEqual(entries[0]["alpha_clip"], 0.25)
        self.assertEqual(entries[1]["alpha_clip"], DEFAULT_ALPHA_CLIP)
        # dev1 resolves double_sided at construction, so the reader sees a bool.
        self.assertFalse(entries[0]["double_sided"])
        self.assertTrue(entries[1]["double_sided"])
        self.assertEqual(
            [bool(entry["double_sided"]) for entry in entries],
            [bool(table.double_sided(i)) for i in range(len(table))],
            "the reader and dev1 disagree on two sided",
        )
        library = MaterialLibrary(_STATE["device"])
        try:
            uploaded = library.sync(table)
            self.assertEqual(
                len(uploaded), len(table), "the library uploaded %d of %d" % (
                    len(uploaded), len(table))
            )
            self.assertEqual(library.stats()["materials"], len(table))
        finally:
            library.dispose()

    def test_the_library_notes_a_material_it_had_to_pack_from_defaults(self):
        """The reader-side half of the same disclosure.

        ``channels.material_entries`` keeps the reason; the library is what turns it into the
        note a frame carries.  Without this half a silently defaulted material reaches the
        picture with no trace of it anywhere in the reply, the log or the overlay.
        """
        class _RefusingTable:
            names = ["/M/Bark", "/M/Leaf_Foliage_CA"]

            def __len__(self):
                return 2

            def params(self, index):
                if index == 1:
                    raise KeyError("no parameter block stored for material 1")
                return {"roughness": 0.4}

        library = MaterialLibrary(_STATE["device"])
        try:
            library.sync(_RefusingTable())
            joined = " || ".join(library.notes)
            self.assertIn("shading parameters unreadable", joined, library.notes)
            self.assertIn("KeyError", joined, library.notes)
            self.assertIn("Leaf_Foliage_CA", joined, library.notes)
            # The good row is not apologised for: the note names the material that failed.
            self.assertEqual(
                [line for line in library.notes if "shading parameters" in line],
                [line for line in library.notes if "material 1" in line],
                library.notes,
            )
            stats = library.stats()
            # A cap that is not printed is a cap that will be read as "no limit", and the
            # published number has to be the one the code actually truncates against.
            self.assertEqual(stats["material_cap"], _MAX_MATERIALS_PER_TABLE, stats)
            self.assertEqual(stats["max_size"], DEFAULT_MAX_SIZE, stats)
            self.assertEqual(stats["resized_textures"], 0, stats)
        finally:
            library.dispose()

    def test_a_dropped_texture_stops_being_reported_as_resized(self):
        """The scaling note describes a bound texture, so it expires with the binding.

        ``notes`` renders :attr:`_resized` in the present tense -- "is 64x64 in the file
        and bound as 16x16".  ``clear_textures`` released every handle and bumped the
        generation so the sync gate rebuilds, but left that table alone, so the note kept
        being published about textures that were no longer bound, and a reload reported the
        previous file's texture sizes.  (Contract 10.72.)
        """
        from atreeviewer.render.materials_gpu import MaterialLibrary

        library = MaterialLibrary(_STATE["device"], max_size=16)
        try:
            path = _write_banded_map(ext="png")
            library.texture(path)
            joined = " || ".join(library.notes)
            self.assertIn("is 64x64 in the file and bound as 16x16", joined, library.notes)
            self.assertEqual(library.stats()["resized_textures"], 1, library.stats())
            library.clear_textures()
            self.assertEqual(
                library.notes, [],
                "a released texture was still announced as bound",
            )
            self.assertEqual(library.stats()["resized_textures"], 0, library.stats())
            # The cap is a property of the library, not of the note, so the next upload
            # has to record it again rather than stay quiet about a second resize.
            library.texture(path)
            self.assertIn(
                "bound as 16x16", " || ".join(library.notes), library.notes)
        finally:
            library.dispose()

    def test_table_installed_double_sided_reaches_the_reader(self):
        """A flag set through dev1's own API must not be re-derived away."""
        from atreeviewer.core.materials import MaterialParams, MaterialTable

        table = MaterialTable(
            ["/M/Leaf_TwoSided", "/M/Bark"],
            [MaterialParams(double_sided=False), MaterialParams(double_sided=True)],
        )
        rows = channels.material_entries(table)
        self.assertEqual(
            [row["double_sided"] for row in rows], [False, True],
            "an explicit field lost to the name rule",
        )
        self.assertTrue(all(row["double_sided"] is not None for row in rows))

    def test_resolved_field_beats_the_name_rule(self):
        rows = channels.material_entries(
            [
                {"name": "/M/Tileable_TwoSided_Material", "double_sided": False},
                {"name": "/M/Bark", "double_sided": True},
                {"name": "/M/Bark", "two_sided": True},
                {"name": "/M/Bark", "is_two_sided": True},
                {"name": "/M/Bark"},
            ]
        )
        self.assertEqual(
            [row["double_sided"] for row in rows], [False, True, True, True, False]
        )

    def test_table_without_an_answer_leaves_it_undetermined(self):
        rows = channels.material_entries([{"alpha_clip": 0.5}])
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["double_sided"], "a name was invented for the rule")
        self.assertEqual(rows[0]["alpha_clip"], 0.5)

    def test_a_lone_record_with_a_params_map_is_a_row_not_a_table(self):
        """One material spelled as a dict is the row the comment promises.

        The wrapper scan asked which *keys* were present instead of what sat under them, so
        ``{"name": "bark", "params": {"roughness": 0.2}}`` -- the spelling a hand written
        asset or a CLI argument uses for a single material -- was read as a table whose
        ``params`` column could not be walked, and answered with no materials at all.
        ``MaterialLibrary.sync`` takes its "material has no table at all" door on an empty
        list, which skips every draw, so the whole model left the frame rather than drawing
        with defaults.
        """
        rows = channels.material_entries(
            {"name": "/M/Bark", "params": {"roughness": 0.2}})
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["name"], "/M/Bark", rows[0])
        self.assertEqual(rows[0]["params"], {"roughness": 0.2}, rows[0])
        self.assertIsNone(rows[0]["params_error"], rows[0])
        # The other lone record spellings stayed what they were.
        self.assertEqual(len(channels.material_entries({"name": "/M/Bark"})), 1)
        self.assertEqual(
            len(channels.material_entries({"name": "/M/Bark", "roughness": 0.2})), 1)
        # A real table is still a table, under any of the three keys and in any order.
        self.assertEqual(len(channels.material_entries(
            {"materials": [{"name": "/M/A"}, {"name": "/M/B"}]})), 2)
        self.assertEqual(len(channels.material_entries(
            {"entries": [{"name": "/M/A"}]})), 1)
        self.assertEqual(len(channels.material_entries(
            {"params": [{"roughness": 0.1}, {"roughness": 0.2}]})), 2)
        rows = channels.material_entries(
            {"name": "/M/A", "materials": [{"name": "/M/B"}]})
        self.assertEqual([row["name"] for row in rows], ["/M/B"],
                         "a wrapper key was outranked by the dict that wrapped it")
        # An unusable wrapper stays the empty table it always was: only ``params`` may be
        # a field of a single record, because only ``params`` means both things.
        self.assertEqual(channels.material_entries({"materials": None}), [])
        self.assertEqual(channels.material_entries({"entries": "not rows"}), [])

    def test_a_row_whose_parameters_cannot_be_read_carries_the_reason(self):
        """The swallowed read is the defect; the reason travelling with it is the fix.

        ``params(index)`` failing used to append ``None`` and drop the exception, so the
        packed record went out with the neutral defaults and the frame looked exactly like
        a material that legitimately declares no parameters.  Contract 9.5 asks the
        unfilled slot to stay visibly unfilled, so the failure name is kept on the row.
        """
        class _RefusingTable:
            names = ["/M/Bark", "/M/Leaf_Foliage_CA"]

            def __len__(self):
                return 2

            def params(self, index):
                if index == 1:
                    raise KeyError("no parameter block stored for material 1")
                return {"roughness": 0.4}

        rows = channels.material_entries(_RefusingTable())
        self.assertEqual(len(rows), 2, rows)
        self.assertIsNone(rows[0]["params_error"], rows[0])
        self.assertIn("KeyError", rows[1]["params_error"], rows[1])
        self.assertIn("no parameter block", rows[1]["params_error"], rows[1])
        # One line, so the note it becomes survives the status bar and the log.
        self.assertNotIn("\n", rows[1]["params_error"], rows[1])
        # The row is still bindable: the refusal is disclosed, not propagated, because an
        # unreadable material still has to draw rather than take the frame down.
        self.assertEqual(rows[1]["name"], "/M/Leaf_Foliage_CA", rows[1])
        self.assertEqual(
            channels.material_entries(None), [], "an absent table is not a material"
        )
        self.assertEqual(channels.material_entries([]), [])

    def test_library_sync_reads_the_core_table(self):
        from atreeviewer.core.materials import MaterialParams, MaterialTable

        table = MaterialTable(
            ["/Tree/Materials/Bark", "/Tree/Materials/Leaf_TwoSided"],
            [
                MaterialParams(alpha_clip=0.4),
                MaterialParams(base_color_map_path="missing/leaf.png"),
            ],
        )
        library = MaterialLibrary(_STATE["device"])
        try:
            entries = library.sync(table)
            self.assertEqual(len(entries), 2, "the core table uploaded no materials")
            self.assertEqual(entries[0].alpha_clip, 0.4)
            self.assertFalse(entries[0].has_base_color_map)
            self.assertTrue(entries[1].two_sided, "the name rule was ignored")
            self.assertEqual(entries[1].index, 1)
            self.assertTrue(
                any("base_color map missing" in note for note in library.notes),
                library.notes,
            )
            self.assertEqual(library.entry(1).name, "/Tree/Materials/Leaf_TwoSided")
        finally:
            library.dispose()

    def test_global_two_sided_is_a_fallback_not_an_override(self):
        silent = [{"alpha_clip": DEFAULT_ALPHA_CLIP}, {"name": "/M/Leaf_TwoSided"}]
        library = MaterialLibrary(_STATE["device"])
        try:
            off = library.sync(silent, two_sided=False)
            self.assertEqual(
                [entry.two_sided for entry in off], [False, True],
                "the fallback reached a row that declares its own answer",
            )
            on = library.sync(silent, two_sided=True)
            self.assertEqual([entry.two_sided for entry in on], [True, True])
            self.assertFalse(on[0].two_sided_declared)
            self.assertTrue(on[1].two_sided_declared)
            self.assertTrue(
                any("global default on" in note for note in library.notes),
                library.notes,
            )
            # Flipping the default re packs only the silent rows, no re decode.
            counters = library.counters()
            self.assertTrue(library.set_two_sided_default(False))
            self.assertFalse(on[0].two_sided)
            self.assertTrue(on[1].two_sided, "a declared material was overridden")
            self.assertEqual(library.counters(), counters, "textures were re decoded")
            self.assertFalse(library.set_two_sided_default(False))
            stats = library.stats()
            self.assertEqual(stats["two_sided_declared"], 1)
            self.assertEqual(stats["two_sided_fallback"], 1)
            self.assertFalse(stats["two_sided_default"])
            for key in ("name", "index", "two_sided", "two_sided_declared"):
                self.assertTrue(hasattr(on[1], key), "MaterialEntry lacks %s" % key)
        finally:
            library.dispose()

    def test_two_sided_reaches_the_pixels(self):
        """A back facing quad is culled unless the material says two sided."""
        renderer = _STATE["renderer"]
        aspect = float(WIDTH) / float(HEIGHT)
        plane = _fake.uv_plane_geometry(representation_index=10, half_x=aspect, half_y=1.0)
        # A half turn about X: the normal points away from the camera and the screen
        # winding reverses, so every triangle of the quad is a back face.
        flip = np.diag([1.0, -1.0, -1.0, 1.0]).astype(np.float32)
        item = RenderItem(
            geo=renderer.geometry_cache.upload(plane, flip), node=10, representation_index=10
        )
        front = render_plane("vertex_normal", background=False)
        single = render_plane(
            "vertex_normal", background=False, items=[item],
            materials=_fake.material_table(count=1, two_sided=False),
        )
        double = render_plane(
            "vertex_normal", background=False, items=[item],
            materials=_fake.material_table(count=1, two_sided=True),
        )
        front_pixels = int(np.count_nonzero(front[..., 3] > 0))
        single_pixels = int(np.count_nonzero(single[..., 3] > 0))
        double_pixels = int(np.count_nonzero(double[..., 3] > 0))
        print(
            "two sided culling: front %d px, back single sided %d px, "
            "back two sided %d px" % (front_pixels, single_pixels, double_pixels)
        )
        self.assertGreater(front_pixels, WIDTH * HEIGHT * 0.9)
        self.assertEqual(single_pixels, 0, "a culled back face still painted")
        self.assertGreater(double_pixels, WIDTH * HEIGHT * 0.9)

    def test_voxel_normal_ignores_the_double_sided_flag(self):
        """A voxel's normal is an axis, so its stored sign is not surface orientation.

        ``docs/CONTRACT.md`` 10.54: the builder writes the principal axis of the
        voxel's normal distribution function in place of the interpolated mesh
        normal, and an eigenvector is only defined up to sign. Reading that sign as
        orientation put a third of every voxel leaf in the opposite hemisphere from
        the same leaf drawn as a mesh, which is the report this case gates.

        The mesh rows are the control, not decoration: ``vertex_normal`` is the one
        channel that has to keep showing the stored attribute for a row, because a
        bad bake and a double sided material are different facts and that channel is
        how a person tells them apart. So the voxel answer must not depend on the
        material flag, and the mesh answer must not be dragged along with it.
        """
        renderer = _STATE["renderer"]
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        aspect = float(WIDTH) / float(HEIGHT)

        # Front facing winding carrying an attribute that points away from the eye:
        # the bad bake shape, so nothing here depends on culling to be visible.
        baked = _fake.uv_plane_geometry(representation_index=10, half_x=aspect, half_y=1.0)
        baked.normals[:, 2] = -1.0
        mesh_item = RenderItem(
            geo=renderer.geometry_cache.upload(baked, ident), node=10, representation_index=10
        )

        # brick_voxel_geometry authors +Z, which already faces this camera; -Z is the
        # case the ruling is about, an axis whose sign happens to point away.
        # The byte goes to 0 because from 10.58 the normal channels read the whole
        # byte, not just its upper half: a byte above 0 says the lobe has width, and
        # then the direction the surface presents is the mean of that lobe's visible
        # half, which leans off the axis toward the eye. A byte of 0 is the needle,
        # where that mean is the axis itself and only the turned lane may move.
        away = _fake.brick_voxel_geometry(representation_index=12, lod_error=0.12)
        away.normals[:, 2] = -1.0
        away.colors[:, 3] = np.float32(0.0)
        voxel_item = RenderItem(
            geo=renderer.geometry_cache.upload(away, ident), node=12, representation_index=12
        )

        def blue(item, camera, two_sided):
            frame = render_plane(
                "vertex_normal", background=False, camera=camera,
                materials=_fake.material_table(count=1, two_sided=two_sided),
                items=[item],
            )
            mask = frame[..., 3] > 0
            self.assertGreater(int(mask.sum()), 2000, "drew nothing")
            # The turn flips one axis, so the other two stay at their half value in
            # every row: a case that only watched blue would pass on a wrong axis too.
            for axis in (0, 1):
                self.assertLessEqual(
                    abs(int(np.median(frame[..., axis][mask])) - 127), 2,
                    "axis %d moved, so the whole normal was rewritten" % axis,
                )
            return int(np.median(frame[..., 2][mask]))

        mesh_camera = _STATE["plane_camera"]
        voxel_camera = _STATE["voxel_camera"]
        self.assertLess(
            blue(mesh_item, mesh_camera, False), 8,
            "vertex_normal turned a single sided mesh's stored normal, so a bad bake "
            "and a double sided material became the same picture",
        )
        self.assertGreater(
            blue(voxel_item, voxel_camera, False), 247,
            "the voxel kept an axis sign it cannot know the meaning of",
        )
        self.assertGreater(
            blue(voxel_item, voxel_camera, True), 247,
            "the voxel answer moved with the material flag, so the axis rule and the "
            "double sided rule are one rule",
        )

    def test_renderer_two_sided_default_reaches_a_silent_material(self):
        renderer = _STATE["renderer"]
        aspect = float(WIDTH) / float(HEIGHT)
        plane = _fake.uv_plane_geometry(representation_index=10, half_x=aspect, half_y=1.0)
        flip = np.diag([1.0, -1.0, -1.0, 1.0]).astype(np.float32)
        item = RenderItem(
            geo=renderer.geometry_cache.upload(plane, flip), node=10, representation_index=10
        )
        silent = [{"alpha_clip": DEFAULT_ALPHA_CLIP}]
        try:
            renderer.set_two_sided(False)
            hidden = render_plane("vertex_normal", background=False, items=[item],
                                  materials=silent)
            renderer.set_two_sided(True)
            shown = render_plane("vertex_normal", background=False, items=[item],
                                 materials=silent)
            self.assertEqual(int(np.count_nonzero(hidden[..., 3] > 0)), 0)
            self.assertGreater(
                int(np.count_nonzero(shown[..., 3] > 0)), WIDTH * HEIGHT * 0.9,
                "the global fallback never reached the pipeline",
            )
            # Turning the default off has to re pack without a new table, which is
            # what set_two_sided_default is for.
            renderer.set_two_sided(False)
            renderer.render()
            again = renderer.read_pixels()
            self.assertEqual(int(np.count_nonzero(again[..., 3] > 0)), 0)
        finally:
            renderer.set_two_sided(False)
            render_plane("vertex_normal", background=True, items=[])


class VoxelNormalByteTest(unittest.TestCase):
    """What a voxel's colour byte is allowed to decide.

    ``docs/FORMAT.md`` section 5 says the alpha of a voxel colour "carries the NDF
    anisotropy or the coverage, not opacity", and section 5.1 says the same byte
    also states whether the stored axis is the surface normal at all. The pipeline
    honoured neither sentence. It multiplied the byte into alpha, so the alpha clip
    threw away the voxels whose distribution happened to be tight -- the ordinary
    flat leaf -- and it painted the axes that are tangents as though they were
    normals. Either way the voxel representation of a source mesh stopped matching the mesh
    representation of that same source mesh in the two normal channels, which is the report
    this class gates.

    The three cases are one per decision, and each keeps a control on the other
    side of its rule: the byte stops being opacity without stopping opacity from
    being opacity, the two normal channels meet without erasing the difference a
    single sided draw is there to show, and the byte is read as the shape of the
    distribution it encodes without being read that way on a mesh or in a channel
    that is not about normals.
    """

    IDENT = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)

    def setUp(self):
        self._geometries = []
        if not _runnable(None):
            self.skipTest(_STATE.get("skip", "no device"))

    def tearDown(self):
        # The geometry cache keys on id(geo), which CPython recycles as soon as a
        # fixture is dropped, so an entry left here would be handed to the next
        # case's unrelated object.
        self._geometries = []

    def _voxel(self, byte, representation_index, away_share=0, axis=(0.0, 0.0, 1.0)):
        """A voxel fixture whose colour alpha is ``byte`` on every voxel.

        The rgb stays white so nothing in the frame has to depend on a lit colour;
        the byte rule itself is written to stay silent for a mesh draw whose colour field
        holds no data, which ``geometry`` decides from the header's
        ``bHasVertexColors`` rather than from the bytes -- in format 5 the field exists
        for both kinds, and for a voxel the alpha lane is the payload whatever the flag
        says. ``away_share`` of the axes
        are negated, which is the shape a solver produces: an axis, not a direction.
        ``axis`` is the stored direction itself, because what the viewer paints from a
        lobe depends on how that lobe lies against the camera: an axis across the frame
        has a perpendicular to offer the eye and an axis pointing at the eye does not.
        """
        geo = _fake.brick_voxel_geometry(representation_index=representation_index, lod_error=0.12)
        geo.colors[:, 3] = np.float32(byte)
        geo.normals[:] = np.asarray(axis, np.float32)[None, :]
        count = int(geo.normals.shape[0] * away_share)
        if count:
            geo.normals[:count] = -np.asarray(axis, np.float32)[None, :]
        self._geometries.append(geo)
        return geo

    def _mesh(self, sign, representation_index, byte=None):
        """A plane whose stored normal is ``sign`` along Z, optionally coloured."""
        aspect = float(WIDTH) / float(HEIGHT)
        geo = _fake.uv_plane_geometry(representation_index=representation_index, half_x=aspect, half_y=1.0)
        geo.normals[:, 2] = np.float32(sign)
        if byte is not None:
            geo.colors = np.ones((geo.vertex_count, 4), np.float32)
            geo.colors[:, 3] = np.float32(byte)
        self._geometries.append(geo)
        return geo

    def _frame(self, channel, geo, camera, materials=None, alpha_clip=None,
               matrix=None):
        item = RenderItem(
            geo=_STATE["renderer"].geometry_cache.upload(
                geo, self.IDENT if matrix is None else matrix),
            node=int(geo.representation_index),
            representation_index=int(geo.representation_index),
        )
        return render_plane(
            channel,
            background=False,
            items=[item],
            camera=camera,
            materials=materials if materials is not None else _material_row(),
            alpha_clip=alpha_clip,
        )

    @staticmethod
    def _painted(frame):
        return int(np.count_nonzero(frame[..., 3] > 0))

    def test_voxel_colour_byte_is_not_opacity(self):
        """A tight distribution must not clip a voxel out of a material channel.

        The byte measures the spread of a normal distribution function, so it runs
        over the whole interval while the voxels it describes are exactly as solid
        as any others. Multiplying it into alpha let a threshold that was never
        about them decide whether they were drawn: on node 1979 of asset A the
        finest voxel level lost 0.57 of its pixels that way in ``world_normal`` and
        kept ``vertex_normal`` whole, because the attribute channels are exempt from
        the clip. That asymmetry is the whole of why the two channels of one voxel
        branch looked like two different branches.
        """
        camera = _STATE["voxel_camera"]
        counts = {}
        for byte in (0.02, 0.25, 0.5, 0.9, 1.0):
            counts[byte] = self._painted(
                self._frame("world_normal", self._voxel(byte, 41), camera)
            )
        self.assertGreater(
            counts[1.0], 2000, "the voxel drew nothing, so nothing was compared"
        )
        for byte in sorted(counts):
            self.assertEqual(
                counts[byte], counts[1.0],
                "a byte of %s painted %d pixels against %d for a byte of 1.0, so the "
                "spread of the distribution is still being read as opacity"
                % (byte, counts[byte], counts[1.0]),
            )
        # Removing the byte from the product is not the same as removing the
        # product: the material's own opacity still has to clear the threshold.
        translucent = _material_row(base_color=(0.3, 0.6, 0.9, 0.2))
        self.assertEqual(
            self._painted(
                self._frame("world_normal", self._voxel(1.0, 42), camera,
                            materials=translucent)
            ),
            0,
            "a voxel with a translucent material stopped being clipped at all",
        )
        # And the exemption is the voxel's, not a general distrust of vertex alpha.
        mesh_byte = self._mesh(1.0, 43, byte=0.25)
        self.assertEqual(
            self._painted(self._frame("world_normal", mesh_byte,
                                      _STATE["plane_camera"])),
            0,
            "a mesh's vertex alpha stopped clipping, so the rule was applied to "
            "every draw instead of to the one kind of record that is not opacity",
        )

    def test_the_two_normal_channels_agree_without_a_normal_map(self):
        """One surface, one camera, one answer whichever channel is asked for.

        ``vertex_normal`` shows the attribute and ``world_normal`` shows the frame
        the material shades against, so the two only part company when a normal map
        bends one of them. Without a map they are the same direction, and a viewer
        that puts colour between them is showing an artefact of its own decode. Two
        artefacts did that here: the clip above, which made the two channels cover
        different pixels, and a sign rule that turned a voxel axis toward the eye but
        left a mesh attribute alone, so 0.24 of the mesh pixels of node 11 sat in the
        opposite hemisphere from the same branch drawn as voxels.

        The single sided mesh rows are the control. That pair has to stay
        interchangeable for a reason other than being turned: neither is turned, so
        this case cannot be satisfied by making every draw two sided.
        """
        cases = [
            ("mesh facing the eye, single sided", self._mesh(1.0, 44),
             _STATE["plane_camera"], None),
            ("mesh facing away, single sided", self._mesh(-1.0, 45),
             _STATE["plane_camera"], None),
            ("mesh facing away, two sided", self._mesh(-1.0, 46),
             _STATE["plane_camera"], _fake.material_table(count=1, two_sided=True)),
            ("voxel axes, half written backwards", self._voxel(0.25, 47, away_share=0.6),
             _STATE["voxel_camera"], None),
            ("voxel axes the byte calls tangents",
             self._voxel(0.9, 48, axis=(1.0, 0.0, 0.0)),
             _STATE["voxel_camera"], None),
        ]
        for label, geo, camera, materials in cases:
            stored = self._frame("vertex_normal", geo, camera, materials=materials)
            shaded = self._frame("world_normal", geo, camera, materials=materials)
            mask = stored[..., 3] > 0
            self.assertGreater(
                int(mask.sum()), 2000, "%s: nothing was drawn" % label
            )
            self.assertEqual(
                self._painted(shaded), int(mask.sum()),
                "%s: the two normal channels cover different pixels, so one of them "
                "is being clipped by something the other is not" % label,
            )
            delta = np.abs(
                stored[..., :3].astype(np.int16) - shaded[..., :3].astype(np.int16)
            )
            self.assertLessEqual(
                int(delta[mask].max()), 1,
                "%s: vertex_normal and world_normal differ by %d LSB"
                % (label, int(delta[mask].max())),
            )

    @staticmethod
    def _directions(frame):
        """Every solid foreground pixel's painted direction, back on the unit sphere.

        Contract 10.98 decides which pixels this returns. The resolve hands a partially
        covered pixel the geometry multiplied by its coverage, so the octahedral decode of a
        ring pixel is not a direction of that lobe at all: shrinking the vector by w pulls it
        toward (128, 128, 128), which decodes to the origin, and the remainder points where
        the missing coverage was. Measured on the byte 0 of the tilted axis fixture, 430 ring
        pixels decode to vectors of length 0.62 against a solid minimum of 1.000 and their
        mean cosine against the reference is -0.05, so the whole silhouette reads 0.940 where
        the solid interior reads 1.000; at byte 0.5 it is 0.887 against 0.967. The gates below
        are about what a voxel points at, so they are asked of the pixels that hold a whole
        voxel, which is also what the same case measured before the geometry pass went to four
        samples: at one sample per pixel the two masks are the same set.
        """
        mask = painted(frame)
        directions = (frame[..., :3].astype(np.float64) / 255.0 - 0.5) * 2.0
        return directions[mask], mask

    @staticmethod
    def _view_of(camera):
        """The direction the frame's camera looks, in world axes.

        The view matrix takes world to camera and the camera looks down its own
        negative Z, so the third row of its rotation is the eye into the scene --
        the same direction the shader's ``view_dir`` is measured against.
        """
        d = -np.asarray(camera[0], np.float64)[2, :3]
        return d / float(np.linalg.norm(d))

    def test_voxel_normal_paints_the_visible_mean_of_the_stored_lobe(self):
        """The byte is the aspect of an ellipsoid and the channel shows its mean.

        ``SGGX.h`` ``FitIsotropic`` (195-202) collapses the area weighted tensor to its
        most isotropic eigen pair with scale X and keeps the leftover axis with scale Y,
        and ``Builder/Representation.cpp`` 2152-2164 writes the byte from that pair as
        ``0.5 * X / Y`` or ``1 - 0.5 * Y / X``. Both branches invert to one number,
        t = Y / X, so the record carries an ellipsoid with second moment
        Sigma = X^2 (I + (t^2 - 1) A A^T) and nothing else. The mean of the half of that
        ellipsoid the eye sees is proportional to Sigma . to_eye, which is the whole
        rule, and it returns each case the byte can name without a switch: the axis for
        a needle because the term is quadratic in an axis whose sign is solver noise, the
        view direction for a sphere because that is the mean of a visible hemisphere, and
        the perpendicular through the axis facing the eye for a disk.

        The closed form was checked against UE's own sampler of the same distribution,
        ``SGGX.ush`` ``SGGX_DvisSample`` (32-43), at 200k cosine samples per cell: it sits
        0.0 to 2.5 degrees off the sampled mean for every byte at or above 0.5 and every
        viewing angle, and 12.9 degrees at its worst, which is a sharp lobe seen across
        its own axis. What it replaces here mixed the axis toward that perpendicular by
        ``saturate((a - 0.5) * 2)``, a weight fitted to how a branch should look rather
        than read off the record, and that stood 81 degrees off the sampled mean at
        t = 1. The fit only ever governed a band the assets barely contain: on the finest
        voxel representation of the woody node 1981 of asset A 0.47 of the voxels are below
        0.1 and 0.31 above 0.9, with 0.03 in between 0.2 and 0.5.
        """
        camera = _STATE["voxel_camera"]
        view = self._view_of(camera)
        to_eye = -view
        axis = np.array([1.0, 0.0, 0.0])

        def expect(byte):
            """The CPU reference: normalize(Sigma . to_eye) for one stored lobe."""
            t = 2.0 * (1.0 - byte) if byte > 0.5 else 0.5 / max(byte, 1.0e-4)
            k = t * t - 1.0
            n = to_eye + (k * float(np.dot(axis, to_eye))) * axis
            return n / float(np.linalg.norm(n))

        on_axis = []
        for byte, representation_index in ((0.0, 55), (0.25, 56), (0.5, 57), (0.75, 58),
                              (0.9, 51), (1.0, 61)):
            ref = expect(byte)
            # How much of the answer is still the stored axis. That is the reading of
            # the field a camera moves least: the frame is a volume of bricks, so every
            # pixel has its own eye direction and the angles below carry that fan,
            # measured here at 6.8 to 15.0 degrees of median and 20.7 at p90.
            share = abs(float(np.dot(ref, axis)))
            for channel in ("vertex_normal", "world_normal"):
                painted, mask = self._directions(
                    self._frame(channel, self._voxel(byte, representation_index, axis=axis), camera))
                self.assertGreater(
                    int(mask.sum()), 2000,
                    "%s byte %.2f: nothing was drawn" % (channel, byte))
                self.assertEqual(
                    int((np.linalg.norm(painted, axis=1) < 0.02).sum()), 0,
                    "%s byte %.2f paints a zero length direction, which is the blank "
                    "trunk 10.56 left behind" % (channel, byte))
                cos = painted @ ref
                angle = np.degrees(np.arccos(np.clip(cos, -1.0, 1.0)))
                self.assertGreater(
                    float(cos.mean()), 0.95,
                    "%s byte %.2f disagrees with the visible mean of its own lobe: mean "
                    "cosine %.3f, median %.1f deg, %.1f at p90" % (
                        channel, byte, float(cos.mean()), float(np.median(angle)),
                        float(np.percentile(angle, 90))))
                self.assertGreater(
                    float((painted @ view < 0.0).mean()), 0.95,
                    "%s byte %.2f painted the far side of the surface" % (channel, byte))
                axis_share = float(np.median(np.abs(painted @ axis)))
                self.assertLess(
                    abs(axis_share - share), 0.16,
                    "%s byte %.2f leaves %.3f of the pixel on the stored axis where the "
                    "lobe leaves %.3f, which is a reading the byte does not support"
                    % (channel, byte, axis_share, share))
                if channel == "vertex_normal":
                    on_axis.append(axis_share)

        # The endpoints are what the two readings of the byte disagree about, so they are
        # named as well: a needle keeps its axis, a disk shows the surface through it, and
        # between them the answer moves with the byte instead of jumping at a threshold
        # the encoding does not contain.
        self.assertGreater(
            on_axis[0], 0.95,
            "a byte of 0 does not keep the axis it stores: %.3f" % on_axis[0])
        self.assertLess(
            on_axis[-1], 0.08,
            "a byte of 1 still paints the tangent as the normal: %.3f" % on_axis[-1])
        for i in range(1, len(on_axis)):
            self.assertLess(
                on_axis[i], on_axis[i - 1] + 0.02,
                "the axis share rose as the byte widened the lobe: %s"
                % ["%.3f" % v for v in on_axis])

        # An axis whose sign was thrown away reads the same either way, which is the
        # other half of 10.54 and no longer needs the turn to be applied first.
        turned = self._directions(self._frame(
            "vertex_normal", self._voxel(0.25, 59, axis=axis, away_share=0.6),
            camera))[0]
        kept = self._directions(self._frame(
            "vertex_normal", self._voxel(0.25, 60, axis=axis), camera))[0]
        self.assertLess(
            float(np.median(np.abs(turned - kept))), 0.02,
            "the sign of a stored axis still reaches the picture")

        # The rule is about a voxel axis, not about a colour alpha in general.
        mesh_byte = self._frame("vertex_normal", self._mesh(1.0, 53, byte=0.9),
                                _STATE["plane_camera"])
        self.assertGreater(
            int((mesh_byte[..., 2] > 200)[mesh_byte[..., 3] > 0].mean()), 0.9,
            "a mesh colour alpha was read as an anisotropy byte",
        )
        # And a channel that has a real answer keeps showing it.
        coloured = self._frame("base_color", self._voxel(0.9, 51, axis=axis), camera)
        self.assertGreater(
            int(np.abs(coloured[..., :3][coloured[..., 3] > 0].astype(np.int16)
                       - 128).max()), 20,
            "the axis rule leaked into a channel that is not about axes",
        )

    @staticmethod
    def _rotation(axis, angle_deg):
        """Rodrigues' matrix for ``axis`` through ``angle_deg``."""
        u = np.asarray(axis, np.float64)
        u = u / float(np.linalg.norm(u))
        c = math.cos(math.radians(angle_deg))
        s = math.sin(math.radians(angle_deg))
        x, y, z = u
        skew = np.array([[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]])
        return c * np.eye(3) + s * skew + (1.0 - c) * np.outer(u, u)

    @staticmethod
    def _turned(camera, matrix):
        """``camera`` moved along with the frame, so the shot is the scene spun.

        A draw transform ``M`` sends a world point ``p`` to ``M p``, so a view of
        ``V M^-1`` and an eye of ``M eye`` watch the turned geometry from the turned
        seat: the pixels stay where the unrotated fixtures put them and only the world
        directions the case reads change.
        """
        m = np.asarray(matrix, np.float64)
        view = np.asarray(camera[0], np.float64) @ np.linalg.inv(m)
        eye = np.asarray(camera[2], np.float64).reshape(-1)
        if eye.size == 3:
            eye = np.append(eye, 1.0)
        return (
            view.astype(np.float32),
            camera[1],
            (m @ eye)[:3].astype(np.float32),
        )

    def test_a_voxel_axis_and_a_mesh_normal_share_the_instance_basis(self):
        """One matrix turns a stored direction whichever representation stored it.

        The report 10.58 was told to live with is that a branch drawn as voxels and the
        same branch drawn as meshes disagree in the normal channels while a leaf agrees.
        The instruction that follows names the suspicion: a basis one, that the voxel flow
        reads its axes in a different frame from the mesh flow.  That was checked against
        the builder, against UE, and against the shipped asset, and the error is not there
        -- see 10.59 for the measurements.  What survives the check is the claim this case
        pins, which is the half of it a gate can hold: two directions stored in one representation
        space and drawn under one non identity matrix have to reach one world direction.

        Why the two spaces are one rule rather than two.  A leaf ladder is built in a ray
        tracing scene whose only instance is the source mesh at the identity
        (``ATreeBuilder.cpp`` 79-88, and the mesh scene of the same file at 46), so its
        axes are local space and the local branch of ``transform_for`` places them
        (``render/geometry.py`` 1129-1130).  A BVH proxy is built from instances that do
        carry the node transform (``AssemblyTree.cpp`` 245-246 and 312, with the identity
        ``getTransform`` returns for a plain node child at 358-362), and its normals reach
        the accumulator through the normal matrix of that instance
        (``Representation.cpp`` 302 and 376) while its positions go through
        ``transformPoint`` of the same instance (212), so its axes and its positions are
        assembly space together and the identity places them.  ``voxelsToBricks`` (607) only
        masks coordinate bits, ``voxel.x & ~3``, so no position is mirrored or permuted on the
        way into a brick and there is no half applied turn to look for.  UE is the same in
        that respect: its octahedral coder stores the normal unrotated
        (``NaniteEncodeGeometryData.cpp`` 786 with 128-166), the assembly instance reaches the
        normal where the hit is collected and with the scale taken out (``Representation.cpp``
        1891-1897, ``Transform.GetMatrixWithoutScale().TransformVector``), and the draw turns
        the decoded vector by ``LocalToWorldNoScale`` (``NaniteVertexFactory.ush`` 723 and 767,
        792) -- a matrix on a decoded float3, never on an encoded pair.  All three of this
        tree's backends apply the one matrix they are given, to the normal and to the position
        the eye direction is measured from: ``mesh.wgsl`` 41-46 with 70-71, ``voxel.wgsl``
        54-56 with 79-80, and ``voxel_compute.wgsl`` 222-223 with 310.
        """
        # 79.9 degrees about (1, 1, 2) carries +Z to (0.677, -0.127, 0.725): far enough
        # off every reading of the field that a wrong one cannot pass, and a rotation, so
        # the plain matrix of the shaders and an inverse transpose cannot be told apart.
        # The assets do not ask for that distinction -- instance determinants run 0.68 to
        # 1.71 with no reflection -- and inventing it here would pin a convention no record
        # states.
        matrix = np.eye(4, dtype=np.float32)
        matrix[:3, :3] = self._rotation((1.0, 1.0, 2.0), 79.9).astype(np.float32)
        rot = matrix[:3, :3].astype(np.float64)
        stored = np.array([0.0, 0.0, 1.0])
        turned = rot @ stored

        # The pose has to be able to tell the readings apart or it proves nothing, so the
        # wrong ones are named before the renderer is asked.
        for label, alt in (
            ("the axis left in representation space", stored),
            ("the axis turned the other way", rot.T @ stored),
            ("the axis exchanged with another edge of the box",
             rot @ np.array([1.0, 0.0, 0.0])),
        ):
            self.assertLess(
                abs(float(turned @ alt)), 0.80,
                "the chosen turn leaves %s within %.3f cosine of the answer, so this "
                "case could not tell the two apart"
                % (label, abs(float(turned @ alt))),
            )

        means = {}
        for label, geo, base in (
            ("voxel", self._voxel(0.0, 66), _STATE["voxel_camera"]),
            ("mesh", self._mesh(1.0, 67), _STATE["plane_camera"]),
        ):
            for channel in ("vertex_normal", "world_normal"):
                painted, mask = self._directions(
                    self._frame(channel, geo, self._turned(base, matrix),
                                matrix=matrix)
                )
                self.assertGreater(
                    int(mask.sum()), 2000,
                    "%s %s: turning the frame deleted the draw" % (label, channel),
                )
                cos = painted @ turned
                self.assertGreater(
                    float(cos.mean()), 0.985,
                    "%s %s does not reach the turned direction: mean cosine %.3f, "
                    "%.1f deg at the median"
                    % (label, channel, float(cos.mean()),
                       float(np.degrees(np.arccos(np.clip(
                           float(np.median(cos)), -1.0, 1.0))))),
                )
                self.assertGreater(
                    float((cos > 0.0).mean()), 0.99,
                    "%s %s paints the far hemisphere for %.3f of its pixels"
                    % (label, channel, 1.0 - float((cos > 0.0).mean())),
                )
                means[(label, channel)] = painted.mean(axis=0)

        # The claim, stated between the two representations rather than against a number:
        # one branch, one representation space, one matrix, one painted direction.
        for channel in ("vertex_normal", "world_normal"):
            a = means[("voxel", channel)]
            b = means[("mesh", channel)]
            dot = float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))
            self.assertGreater(
                dot, 0.995,
                "%s puts a voxel axis and a mesh normal of the same space %.1f degrees "
                "apart, which is the branch report this case exists to catch"
                % (channel, float(np.degrees(np.arccos(np.clip(dot, -1.0, 1.0))))),
            )


class _RecordingQueue:
    """Forwards to the real queue and counts frame uniform uploads.

    The point is to prove the deferral without trusting the renderer's own
    counters: ``frame_writes`` only increases when a write targets the buffer the
    constructor created for the frame uniform.
    """

    def __init__(self, real, watched):
        self._real = real
        self._watched = watched
        self.frame_writes = 0
        self.all_writes = 0

    def write_buffer(self, buffer, offset, data):
        self.all_writes += 1
        if buffer is self._watched:
            self.frame_writes += 1
        return self._real.write_buffer(buffer, offset, data)

    def __getattr__(self, name):
        return getattr(self._real, name)


class FirstFrameStateTest(unittest.TestCase):
    """State setters must be safe before the first frame (contract section 4).

    A session restores channel, colour mode, voxel backend and debug layers from
    its settings the moment a renderer exists, which is before it has a camera, an
    item list or an attached target. The state therefore has to be stored on the
    Python side and the uniform upload deferred to the frame that needs it, and the
    frame a deferred path paints has to be identical to the eager one.
    """

    def setUp(self):
        if not _runnable(None):
            self.skipTest(_STATE.get("skip", "no device"))

    def _fresh(self):
        renderer = ViewerRenderer(_STATE["device"], "rgba8unorm", WIDTH, HEIGHT)
        self.addCleanup(renderer.dispose)
        return renderer

    def _load_scene(self, renderer):
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        cache = renderer.geometry_cache
        renderer.set_materials(_STATE["scene_materials"])
        renderer.set_items(
            [
                RenderItem(geo=cache.upload(_STATE["cube"], ident), node=11, representation_index=11),
                RenderItem(geo=cache.upload(_STATE["voxels"], ident), node=12, representation_index=12),
            ]
        )

    def test_setters_before_the_first_frame_upload_nothing(self):
        renderer = self._fresh()
        real_queue = renderer._queue
        counter = _RecordingQueue(real_queue, renderer._frame_buffer)
        renderer._queue = counter
        self.addCleanup(setattr, renderer, "_queue", real_queue)
        start = renderer.stats()
        self.assertEqual(start["frames"], 0)
        self.assertTrue(start["frame_pending"], "the constructor must leave it pending")
        self.assertEqual(start["frame_flushes"], 0)
        # Four setters, no camera and no items yet: they must not raise, must not
        # create the overlay, and must not write the frame uniform.
        renderer.set_channel("vertex_color")
        renderer.set_vertex_color_mode("semantic")
        renderer.set_voxel_backend("compute")
        renderer.set_debug_layers(["mip_label", "selection_hull"])
        self.assertEqual(counter.frame_writes, 0, "a setter uploaded before frame one")
        after = renderer.stats()
        self.assertEqual(after["frame_flushes"], 0)
        self.assertTrue(after["frame_pending"])
        # The state itself is stored immediately, so the getters answer at once.
        self.assertEqual(after["channel"], "vertex_color")
        self.assertEqual(after["vertex_color_mode"], "semantic")
        self.assertEqual(after["voxel_backend"], "compute")
        self.assertEqual(after["channel_code"], channels.channel_code("vertex_color"))
        self.assertEqual(
            [name for name, on in after["debug_layers"].items() if on],
            ["mip_label", "selection_hull"],
        )
        # The overlay stays uncreated, yet its reported flags are the truth.
        self.assertIsNone(renderer._overlay)
        self.assertTrue(after["overlay"]["enabled"])
        self.assertEqual(after["overlay"]["lines"], 0)
        # An empty scene still renders: nothing in the deferred path needs items.
        renderer.set_camera(*_STATE["scene_camera"])
        self.assertGreater(renderer.render(), 0.0)
        self.assertEqual(counter.frame_writes, 1, "four setters, one upload")
        self.assertFalse(renderer.stats()["frame_pending"])

    def test_deferred_state_reaches_the_first_frame(self):
        """The frame painted after a deferred burst equals the eager one."""
        renderer = self._fresh()
        self._load_scene(renderer)
        renderer.set_background_enabled(False)
        renderer.set_debug_source(_fake.node_table())
        renderer.set_debug_selection([11])
        renderer.set_channel("vertex_color")
        renderer.set_vertex_color_mode("semantic")
        renderer.set_voxel_backend("compute")
        renderer.set_debug_layers(["bvh_box", "mip_label"])
        renderer.set_camera(*_STATE["scene_camera"])
        renderer.render()
        deferred = renderer.read_pixels()
        self.assertEqual(renderer.stats()["frame_flushes"], 1)
        # Same state again, now that frames exist every setter writes through at
        # once, which is the eager path. A no-op re-set is skipped by the backend.
        renderer.set_channel("uv0")
        renderer.set_channel("vertex_color")
        renderer.set_vertex_color_mode("raw")
        renderer.set_vertex_color_mode("semantic")
        renderer.set_debug_layers(["bvh_box", "mip_label"])
        self.assertGreater(renderer.stats()["frame_flushes"], 1)
        self.assertFalse(renderer.stats()["frame_pending"])
        renderer.render()
        eager = renderer.read_pixels()
        np.testing.assert_array_equal(deferred, eager)
        # And the deferred frame really did carry the state: geometry plus overlay.
        self.assertGreater(int(np.count_nonzero(deferred[..., 3] > 0)), 0)
        renderer.set_debug_layers([])
        renderer.render()
        plain = renderer.read_pixels()
        changed = int(np.count_nonzero(np.any(plain != deferred, axis=-1)))
        self.assertGreater(changed, 0, "the deferred debug flags never reached a frame")

    def test_rejected_values_stay_rejected_before_the_first_frame(self):
        """Deferring the upload must not soften the validation."""
        renderer = self._fresh()
        with self.assertRaises(KeyError):
            renderer.set_channel("reflectance")
        with self.assertRaises(ValueError):
            renderer.set_vertex_color_mode("luminance")
        with self.assertRaises(ValueError):
            renderer.set_voxel_backend("raycast")
        # Nothing was stored by the calls that raised.
        state = renderer.stats()
        self.assertEqual(state["channel"], channels.DEFAULT_CHANNEL)
        self.assertEqual(state["vertex_color_mode"], "raw")
        self.assertEqual(state["voxel_backend"], "hardware")
        self.assertTrue(state["frame_pending"])

    def test_a_frame_sentence_dies_with_the_frame_that_wrote_it(self):
        """The scope of the call site, not of the lane helpers (contract 10.72).

        ``_note_frame`` versus ``_note`` is only worth having if the sentences that name
        one frame are put down by the frames that name them, so this drives the real
        branch: a compute backend whose raster cannot build a job for any range hands the
        ranges to the hardware path and says so. The claim a reader makes from
        ``fidelity_notes()["runtime"]`` is that everything in it is still true, and
        "this frame draws them through the hardware pipeline" stops being true the moment
        a frame does not.
        """
        renderer = self._fresh()
        self._load_scene(renderer)
        renderer.set_voxel_backend("compute")
        renderer.set_camera(*_STATE["scene_camera"])
        renderer.render()
        real = renderer._raster
        self.assertIsNotNone(real, "the compute backend never built a raster")

        class _NoJobRaster(object):
            """The real raster, except that no range can build a job."""

            def __init__(self, inner):
                self._inner = inner

            def job_for(self, draw):
                return None

            def __getattr__(self, name):
                return getattr(self._inner, name)

        renderer._raster = _NoJobRaster(real)
        self.addCleanup(setattr, renderer, "_raster", real)
        renderer.render()
        notes = renderer.fidelity_notes()
        sentence = [note for note in notes["frame"] if "this frame draws" in note]
        self.assertEqual(len(sentence), 1, notes["frame"])
        self.assertNotIn(
            sentence[0], notes["runtime"],
            "a frame claim was written into the session lane, which is capped, never "
            "reset and documented as still true: %r" % (notes["runtime"],),
        )
        # A frame drawn the other way round: the compute pass is off the path entirely,
        # so the sentence it provokes has to be gone rather than on screen forever.
        renderer._raster = real
        renderer.set_voxel_backend("hardware")
        renderer.render()
        after = renderer.fidelity_notes()
        for lane, lines in sorted(after.items()):
            frame_tense = [note for note in (lines or ()) if "this frame" in note]
            self.assertEqual(
                frame_tense, [], "%s still reports %s" % (lane, frame_tense))


class EmptyViewportFrameTest(unittest.TestCase):


    """Contract 10.20: an empty viewport is a rendered frame, not a black rectangle.

    Requirement 4.3 fixes the gradient and requirement 1 starts the application with an
    empty 1280x800 window, so the frame the user sees before the first asset and after
    the last tab is closed has to come out of the renderer with nothing to draw. These
    cases hold the render layer to that promise offscreen; the ui asking for the frame
    at all is dev3's half of 10.20.
    """

    def setUp(self):
        if not _runnable(None):
            self.skipTest(_STATE.get("skip", "no device"))

    def test_one_render_with_no_asset_no_camera_and_no_items_is_the_gradient(self):
        """The startup state: nothing was ever handed to this renderer."""
        renderer = ViewerRenderer(
            _STATE["device"], "rgba8unorm", STARTUP_WIDTH, STARTUP_HEIGHT
        )
        self.addCleanup(renderer.dispose)
        before = renderer.stats()
        self.assertEqual(before["draws"], 0, "a fresh renderer already has draw records")
        took_ms = renderer.render()
        self.assertGreater(took_ms, 0.0, "the empty frame reported no time at all")
        pixels = renderer.read_pixels()
        self.assertEqual(pixels.shape, (STARTUP_HEIGHT, STARTUP_WIDTH, 4))
        worst = assert_gradient_frame(self, pixels, "empty startup frame")
        state = renderer.stats()
        self.assertEqual(state["draws"], 0, "an empty scene produced draw records")
        self.assertEqual(
            state["runtime_notes"], [],
            "the empty frame reported runtime notes: %r" % (state["runtime_notes"],),
        )
        print(
            "empty viewport %dx%d: worst row %d LSB from the gradient, top %s bottom %s,"
            " frame %.2f ms"
            % (STARTUP_WIDTH, STARTUP_HEIGHT, worst,
               pixels[0, STARTUP_WIDTH // 2, :3].tolist(),
               pixels[-1, STARTUP_WIDTH // 2, :3].tolist(), took_ms)
        )

    def test_the_empty_ramp_is_dithered_and_repeats(self):
        """Contract 10.40: the ramp must not posterise, and the noise must be stable.

        An 8 bit target fits only about fifty of this gradient's levels in a column, so the
        analytic ramp rounds into bands: at this size and pose the undithered model lays down
        fourteen rows that are one flat colour across the whole width and holds a byte for
        nineteen rows. The shader adds an interleaved-gradient-noise offset of one byte peak
        to peak, which spreads each boundary over the rows around it. The offset is a function
        of the pixel alone, so the picture is still reproducible and the frame signature in
        the CLI keeps meaning one frame.
        """
        from atreeviewer.render import background as _bgmodel

        renderer = ViewerRenderer(
            _STATE["device"], "rgba8unorm", STARTUP_WIDTH, STARTUP_HEIGHT
        )
        self.addCleanup(renderer.dispose)
        renderer.render()
        pixels = renderer.read_pixels()
        renderer.render()
        again = renderer.read_pixels()
        self.assertTrue(
            np.array_equal(pixels, again),
            "the background changed between two renders of one camera, so the noise is not "
            "a function of the pixel alone",
        )
        painted = _banding_stats(pixels)
        map_pixels = np.round(_expected_gradient_frame(pixels))
        off = np.abs(pixels[..., :3].astype(np.int16) - map_pixels.astype(np.int16))
        twin = _banding_stats(map_pixels)
        banded = _banding_stats(
            np.round(_bgmodel.expected_bytes(
                STARTUP_HEIGHT, STARTUP_WIDTH, dither=False)).astype(np.uint8)
        )
        self.assertLessEqual(
            int(off.max()), LSB_TOLERANCE,
            "the painted background is %d LSB from the model's dithered map over %d pixels"
            % (int(off.max()), int(np.count_nonzero(off.max(axis=-1)))),
        )
        self.assertEqual(
            painted["solid_rows"], 0,
            "%d rows of the painted background are one flat colour, which is the banding "
            "10.40 retires (worst row share %.3f, longest run %d rows)"
            % (painted["solid_rows"], painted["worst_modal_share"], painted["max_run"]),
        )
        self.assertLess(
            painted["worst_modal_share"], 0.99,
            "a row is %.3f one colour, so the ramp still has a hard edge"
            % painted["worst_modal_share"],
        )
        self.assertLessEqual(
            painted["max_run"], twin["max_run"] + 1,
            "a byte holds for %d rows in the picture but %d in the dithered model"
            % (painted["max_run"], twin["max_run"]),
        )
        # The gate has to be able to fail: this is what the same frame looked like before.
        self.assertGreater(
            banded["solid_rows"], 0,
            "the undithered model shows no banding here, so these numbers prove nothing",
        )
        self.assertGreater(
            banded["max_run"], painted["max_run"],
            "the dither did not shorten the flat runs (model %d, picture %d)"
            % (banded["max_run"], painted["max_run"]),
        )
        print(
            "dither at %dx%d: solid rows %d -> %d, longest run %d -> %d, colors %d -> %d"
            % (STARTUP_WIDTH, STARTUP_HEIGHT, banded["solid_rows"], painted["solid_rows"],
               banded["max_run"], painted["max_run"], banded["distinct_colors"],
               painted["distinct_colors"])
        )

    def test_the_frame_after_the_last_geometry_is_pure_gradient(self):
        """Closing the last tab must clear the model out of the target, not over it."""
        with_geometry = render_plane(
            "vertex_normal", background=True, items=[_STATE["cube_item"]],
            camera=_STATE["cube_camera"],
        )
        covered = int(np.count_nonzero(
            np.max(np.abs(with_geometry[..., :3].astype(np.int16)
                          - _expected_gradient_frame(with_geometry,
                                                     *_STATE["cube_camera"][:2])),
                   axis=-1) > LSB_TOLERANCE
        ))
        self.assertGreater(
            covered, 2000,
            "the cube frame does not differ from the gradient, so it drew nothing and "
            "this case would prove nothing",
        )
        empty = render_plane("vertex_normal", background=True, items=[])
        assert_gradient_frame(self, empty, "frame after the last item",
                              *_STATE["plane_camera"][:2])
        changed = int(np.count_nonzero(np.any(empty != with_geometry, axis=-1)))
        self.assertGreater(
            changed, covered - 1,
            "only %d pixels changed when the geometry disappeared, so the old frame "
            "was partly left behind" % changed,
        )


class BackgroundAnchoredToCameraTest(unittest.TestCase):
    """The gradient follows the view orientation, not the window edges.

    Contract 4.3 fixes the sky and ground colors; it never says the ramp is welded
    to the top and bottom of the image. A background that stands for the world has
    to swing round when the view rolls. ``background.wgsl`` drives the ramp from the
    elevation of each pixel's world ray, which is the dot product of that ray with
    column 1 of the view matrix. A look at or orbit camera keeps that column on the
    screen's vertical axis, which is why the ramp still reads top to bottom there;
    these cases feed in a rolled view -- the one orientation the orbit camera cannot
    reach -- and show sky move to the direction it actually points.
    """

    def setUp(self):
        if not _runnable(None):
            self.skipTest(_STATE.get("skip", "no device"))

    def _render_view(self, view):
        """Draw an empty scene through ``view`` on a throwaway renderer."""
        return self._render_camera(view, np.eye(4, dtype=np.float32))

    def _render_camera(self, view, proj):
        """Draw an empty scene through ``view``/``proj`` on a throwaway renderer."""
        renderer = ViewerRenderer(_STATE["device"], "rgba8unorm", WIDTH, HEIGHT)
        try:
            renderer.set_background_enabled(True)
            renderer.set_channel("vertex_normal")
            renderer.set_camera(
                np.asarray(view, np.float32), np.asarray(proj, np.float32),
                np.zeros(3, np.float32),
            )
            renderer.set_items([])
            return offscreen.render_to_array(renderer)
        finally:
            renderer.dispose()

    def test_a_level_view_still_reads_as_the_vertical_gradient(self):
        """Anchoring must not move the image for the cameras the viewer uses.

        The identity view is what a fresh renderer starts with, so this is the
        contract's startup frame drawn back through the anchored shader.
        """
        pixels = self._render_view(np.eye(4, dtype=np.float32))
        assert_gradient_frame(self, pixels, "anchored level view")

    def test_a_rolled_view_swings_the_gradient_to_horizontal(self):
        """Roll the view 90 degrees and the ramp has to rotate with it.

        Rotating the view about its own axis puts the world up axis toward the
        left of the screen, so the ramp goes sideways -- sky toward the left edge,
        ground toward the right -- instead of top to bottom. The bytes are the
        model's, not the literal endpoints: the most sky a 90 degree column reaches
        is the elevation of its mid row ray, well under the zenith.
        """
        rolled = np.asarray(camera_util.rotate_z(90.0), np.float32)
        pixels = self._render_view(rolled)
        mid_row = HEIGHT // 2
        expected = _expected_gradient_frame(pixels, rolled, np.eye(4, dtype=np.float32))
        left = pixels[mid_row, 2, :3].astype(np.int16)
        right = pixels[mid_row, WIDTH - 3, :3].astype(np.int16)
        self.assertLessEqual(
            int(np.max(np.abs(left - expected[mid_row, 2]))), LSB_TOLERANCE,
            "a 90 degree roll left edge %s is not the model's %s"
            % (left.tolist(), [int(v) for v in expected[mid_row, 2]]),
        )
        self.assertLessEqual(
            int(np.max(np.abs(right - expected[mid_row, WIDTH - 3]))), LSB_TOLERANCE,
            "a 90 degree roll right edge %s is not the model's %s"
            % (right.tolist(), [int(v) for v in expected[mid_row, WIDTH - 3]]),
        )
        self.assertGreater(
            int(left[0]) - int(right[0]), 90,
            "sky did not swing to the left of a 90 degree roll: left %s, right %s"
            % (left.tolist(), right.tolist()),
        )
        # The vertical ramp must be gone: the centre column now sits mid-gradient
        # from top to bottom, so it barely changes down the image, while the same
        # midpoint row swings across most of the range from left to right.
        centre = pixels[:, WIDTH // 2, 0].astype(np.int16)
        self.assertLess(
            abs(int(centre[0]) - int(centre[-1])), 8,
            "the ramp did not rotate: the centre column still runs top to bottom",
        )
        row = pixels[mid_row, :, 0].astype(np.int16)
        self.assertGreater(
            abs(int(row[2]) - int(row[WIDTH - 3])), 90,
            "the rotated ramp does not span the gradient across the width",
        )

    def test_a_pitched_view_slides_the_horizon(self):
        """Pitching the camera must move the sky/ground boundary, not pin it to the frame.

        A look at a cube from above pitches the view down, so the world horizon
        slides up toward the top of the window: the top-centre byte is well below
        the sky colour, while a level view keeps it at #bdc3c7. The whole band must
        still match the shared camera-anchored model, which is the point the shader
        and the reference have to agree on.
        """
        view, proj, _eye = _STATE["cube_camera"]
        pitched = self._render_camera(view, proj)
        assert_gradient_frame(self, pitched, "pitched cube view", view, proj)
        # Same view kept level for contrast: a fresh renderer's identity start.
        level = self._render_camera(np.eye(4, dtype=np.float32), np.eye(4, dtype=np.float32))
        centre = WIDTH // 2
        top_pitched = int(pitched[0, centre, 0])
        top_level = int(level[0, centre, 0])
        self.assertGreater(
            top_level - top_pitched, 40,
            "pitching down did not pull the sky down off the top edge: pitched top %d, level top %d"
            % (top_pitched, top_level),
        )
        self.assertLessEqual(top_pitched, int(SKY_TOP[0]) - LSB_TOLERANCE)


class BackgroundModelMemoTest(unittest.TestCase):
    """The CPU background twin is pure, so it is memoed -- and a memo needs pinning.

    ``atreeviewer.render/background.py`` is the ground truth every byte gate in this
    repository compares a frame against: :meth:`HeadlessController._frame_stats` grades a
    presented frame with :func:`background.expected_bytes`, ``cli/_stub_renderer`` paints its
    background with it, and both acceptance doors compare a capture against it. At 1280x720 that
    measured 105 ms of numpy per call -- 56 ms for the ray field, 13 ms for the noise table, the
    rest the byte mix -- and a caller that grades several frames from one pose asked for the
    identical map every time.

    These cases hold the two things that make the memo safe rather than a shortcut: a hit is
    bit-for-bit the value the uncached body computes, and the key is exactly the model's real
    dependence, so a pose, a size or a dither change cannot be served a stale map. The counters
    are read as deltas because the caches are module level and shared by every suite in the
    process.
    """

    def setUp(self):
        # type: () -> None
        from atreeviewer.render import background as bg

        self.bg = bg

    def _pose(self, distance=4.0, yaw=0.0):
        # type: (float, float) -> tuple
        """A view/projection pair built by the same camera code the renderer is fed."""
        angle = float(yaw)
        eye = np.array([distance * math.sin(angle), 1.0, distance * math.cos(angle)], np.float32)
        view = np.asarray(camera_util.look_at(eye, np.array([0.0, 1.0, 0.0], np.float32),
                                             np.array([0.0, 0.0, -1.0], np.float32)), np.float32)
        proj = np.asarray(camera_util.perspective(50.0, 1.6, 0.01, 200.0), np.float32)
        return view, proj

    def _delta(self, before):
        # type: (dict) -> dict
        after = self.bg.cache_stats()
        return {key: after[key] - before[key] for key in after
                if key.endswith("_hits") or key.endswith("_misses")}

    def test_a_second_call_for_one_pose_is_bit_identical_and_free(self):
        view, proj = self._pose()
        self.bg.clear_caches()
        cold = self.bg._compute_expected_bytes(HEIGHT, WIDTH, view, proj, True)
        first = self.bg.expected_bytes(HEIGHT, WIDTH, view, proj)
        self.assertEqual(self.bg.cache_stats()["expected_entries"], 1,
                         "the cold call stored nothing, so the hit below proves nothing")
        before = self.bg.cache_stats()
        second = self.bg.expected_bytes(HEIGHT, WIDTH, view, proj)
        delta = self._delta(before)
        self.assertEqual(delta["expected_hits"], 1,
                         "a repeated pose did not hit the memo: %r" % (delta,))
        self.assertIs(second, first, "a hit must be the stored map, not a rebuild")
        self.assertTrue(np.array_equal(second, cold),
                        "the memo changed the answer: max %s"
                        % float(np.abs(second - cold).max()))

    def test_the_key_is_the_models_real_dependence(self):
        """Every input the ramp reads has to split the entry, and nothing else may."""
        view, proj = self._pose()
        tilted, _same = self._pose(yaw=0.7)
        wider = np.asarray(proj * 1.01, np.float32)
        self.bg.clear_caches()
        base = self.bg.expected_bytes(HEIGHT, WIDTH, view, proj)
        for what, value in (
            ("a different view", self.bg.expected_bytes(HEIGHT, WIDTH, tilted, proj)),
            ("a different projection", self.bg.expected_bytes(HEIGHT, WIDTH, view, wider)),
            ("another size", self.bg.expected_bytes(HEIGHT + 7, WIDTH, view, proj)),
            ("the undithered map", self.bg.expected_bytes(HEIGHT, WIDTH, view, proj, dither=False)),
        ):
            self.assertFalse(np.array_equal(value, base),
                             "%s was served the map of a different frame" % what)
        # Each distinct input above had to reach the compute path, and the memo is two entries
        # deep, so the sharing checks below start from a cache that holds only the pair they ask
        # about. Otherwise a legitimate eviction reads as a key that is too narrow.
        self.bg.clear_caches()
        base = self.bg.expected_bytes(HEIGHT, WIDTH, view, proj)
        # A dtype spelling is not an input: ray_basis upcasts both matrices itself, so the
        # float64 pair and the float32 pair describe one camera and must give one answer.
        exact = self.bg.expected_bytes(HEIGHT, WIDTH,
                                       np.asarray(view, np.float64), np.asarray(proj, np.float64))
        self.assertTrue(np.array_equal(exact, base),
                        "the same pose in float64 disagrees with the float32 map: max %s"
                        % float(np.abs(exact - base).max()))
        self.assertIs(exact, base, "a wider spelling of one pose cost a second entry")
        # None is the identity pose, and the body substitutes exactly that matrix.
        self.bg.clear_caches()
        named = self.bg.expected_bytes(HEIGHT, WIDTH, np.eye(4), np.eye(4))
        self.assertIs(self.bg.expected_bytes(HEIGHT, WIDTH, None, None), named,
                      "the identity pose spelled two ways cost two entries and two answers")

    def test_the_caches_are_bounded_and_report_what_they_hold(self):
        view, proj = self._pose()
        self.bg.clear_caches()
        stats = self.bg.cache_stats()
        self.assertEqual(stats["expected_entries"], 0, "clear_caches left an entry behind")
        self.assertEqual(stats["dither_entries"], 0, stats)
        for index in range(self.bg._EXPECTED_CACHE_ITEMS + 2):
            self.bg.expected_bytes(HEIGHT, WIDTH + 13 * index, view, proj)
        stats = self.bg.cache_stats()
        self.assertLessEqual(stats["expected_entries"], stats["expected_limit"],
                             "the memo grew past its own limit: %r" % (stats,))
        self.assertEqual(stats["expected_entries"], stats["expected_limit"],
                         "a bounded cache that never evicts is not bounded: %r" % (stats,))
        self.assertGreater(stats["expected_bytes"], 0, stats)

    def test_the_model_does_not_write_through_its_callers_matrices(self):
        """A key made of a matrix's bytes is only honest if the function leaves them alone.

        If the model wrote into ``view`` or ``proj``, a second call would compute from altered
        input while the memo served the first answer -- the two paths would disagree without any
        test here being able to see the edit.
        """
        view, proj = self._pose()
        held = (view.copy(), proj.copy())
        self.bg.clear_caches()
        self.bg.expected_bytes(HEIGHT, WIDTH, view, proj)
        self.bg.expected_pixels(HEIGHT, WIDTH, view, proj)
        self.bg.dither_offsets(HEIGHT, WIDTH)
        self.assertTrue(np.array_equal(view, held[0]), "the model altered the caller's view matrix")
        self.assertTrue(np.array_equal(proj, held[1]), "the model altered the caller's projection")

    def test_the_noise_table_is_shared_by_size_and_still_the_same_noise(self):
        """Contract 10.40's dither is a function of position only, so one table serves a size."""
        self.bg.clear_caches()
        table = self.bg.dither_offsets(HEIGHT, WIDTH)
        before = self.bg.cache_stats()
        again = self.bg.dither_offsets(HEIGHT, WIDTH)
        self.assertEqual(self._delta(before)["dither_hits"], 1,
                         "a repeat size did not hit the noise memo")
        self.assertIs(again, table)
        self.assertTrue(np.array_equal(again, self.bg._compute_dither_offsets(HEIGHT, WIDTH)),
                        "the memoised noise is not the noise the shader paints")
        self.assertGreaterEqual(float(again.min()), -0.5 * self.bg.DITHER_STEP, again.min())
        self.assertLess(float(again.max()), 0.5 * self.bg.DITHER_STEP + 1.0e-6, again.max())
        other = self.bg.dither_offsets(HEIGHT, WIDTH + 1)
        self.assertEqual(other.shape, (HEIGHT, WIDTH + 1), other.shape)


class _CallForwarder:
    """Forwards every attribute to ``target`` so one renderer can be watched.

    Assigning this to ``renderer._device`` keeps the shared device instance clean:
    no other test's renderer sees the patched attribute, and nothing has to be
    restored on a library class.
    """

    def __init__(self, target):
        self._target = target

    def __getattr__(self, name):
        return getattr(self._target, name)


class BackgroundRecordCostTest(unittest.TestCase):
    """Contract 4.3 and 10.20: the background frame costs one record, not an allocation.

    10.20 keeps the gradient alive when the draw list is empty, so on an empty
    viewport the background record is all a frame contains. That has to stay cheap,
    and cheap needs a number rather than a claim. ``stats()["last_background_ms"]``
    brackets the two binds and the one triangle, measured here over 15 frames per
    cell with the private renderer (wgpu-py 0.33.0, native backend), medians and the
    top of the spread::

        scene  draws  1280x800 median   p90     800x500 median   p90
        empty      0      0.0035     0.0045      0.0055     0.0066
        asset     50      0.0040     0.0062      0.0033     0.0048

    The whole frame around it, background on minus off, 9 repeats of the same build
    interleaved so clock drift hits both halves equally (from a scratch probe that ran
    outside the tree and is gone; noise is the half-split floor of the same run; 1280x800
    then 800x500. The ``shade`` rows name the channel requirement 3.3 removed, and stay
    because they are the readings that set the bound; a re-measurement uses
    ``base_color``)::

        scene  backend  channel       on      off    delta    noise
        empty  hardware shade       0.135   0.123  +0.011   0.022
        empty  hardware base_color  0.130   0.109  +0.021   0.006
        empty  compute  shade       0.148   0.120  +0.028   0.035
        empty  compute  base_color  0.132   0.121  +0.011   0.012
        asset  hardware shade       0.611   0.574  +0.037   0.182
        asset  hardware base_color  0.424   0.408  +0.016   0.127
        asset  compute  shade       2.412   2.217  +0.195   0.373
        asset  compute  base_color  2.273   2.261  +0.012   0.282
        empty  hardware shade       0.124   0.106  +0.018   0.013
        empty  hardware base_color  0.130   0.116  +0.014   0.013
        empty  compute  shade       0.128   0.118  +0.010   0.010
        empty  compute  base_color  0.139   0.122  +0.017   0.014
        asset  hardware shade       0.416   0.412  +0.004   0.009
        asset  hardware base_color  0.431   0.503  -0.072   0.387
        asset  compute  shade       2.460   3.003  -0.544   1.211
        asset  compute  base_color  2.057   2.070  -0.013   0.134

    Every empty-scene delta is 10 to 30 microseconds, the same three render pass
    calls at the roughly 5 microseconds each the same pass measured per record, and
    none of them separates from its own noise floor. The
    only negative readings are the two cells whose noise is a quarter to one and a
    quarter millisecond, which is GPU queue depth, not this record. So contract 10.20
    stands as written: the extra record is real and it is free to keep.

    What the bound covers was checked by injection, not assumed: one extra per-frame
    ``create_bind_group``,
    ``create_buffer``, ``write_buffer``, ``create_command_encoder`` or ``submit``
    inside the bracket moves the median to 0.0079, 0.0110, 0.0115, 0.0079 and
    0.0324 ms -- a 2 to 9x jump each, and the deterministic cases below fail on
    every one of them because they count device calls, where the budget is zero.
    ``BOUND_MS`` at ~10x the measured median is therefore the tripwire for what a
    count cannot see: a stall recorded inside the background record, a second
    submit, a map or a fence wait, which cost milliseconds and blow far past it.
    """

    BOUND_MS = 0.05
    FRAMES = 12

    @classmethod
    def setUpClass(cls):
        if not _runnable(None):
            raise unittest.SkipTest(_STATE.get("skip", "no device"))
        # One renderer for the class: building one costs a shader compile, which is
        # half a second and has nothing to do with what these cases measure.
        cls.renderer = ViewerRenderer(
            _STATE["device"], "rgba8unorm", MEASURE_WIDTH, MEASURE_HEIGHT
        )
        cls.renderer.set_materials(_STATE["default_materials"])
        cls.renderer.set_items([])

    @classmethod
    def tearDownClass(cls):
        renderer = getattr(cls, "renderer", None)
        if renderer is not None:
            renderer.dispose()

    def _background_ms(self, frames):
        samples = []
        for _ in range(frames):
            self.renderer.render()
            samples.append(float(self.renderer.stats()["last_background_ms"]))
        return samples

    def _pass_calls(self, background):
        """Count render pass calls for one frame with the background on or off."""
        counts = dict.fromkeys(
            ("draw", "draw_indexed", "set_pipeline", "set_bind_group"), 0)
        renderer = self.renderer
        renderer.set_background_enabled(background)
        renderer.render()
        real_device = renderer._device
        forwarder = _CallForwarder(real_device)
        real_encoder = real_device.create_command_encoder

        def create_encoder(*args, **kwargs):
            encoder = real_encoder(*args, **kwargs)
            real_begin = encoder.begin_render_pass

            def begin(*begin_args, **begin_kwargs):
                render_pass = real_begin(*begin_args, **begin_kwargs)
                for name in counts:
                    real_call = getattr(render_pass, name)

                    def record(*call_args, _fn=real_call, _name=name, **call_kwargs):
                        counts[_name] += 1
                        return _fn(*call_args, **call_kwargs)

                    setattr(render_pass, name, record)
                return render_pass

            encoder.begin_render_pass = begin
            return encoder

        forwarder.create_command_encoder = create_encoder
        renderer._device = forwarder
        try:
            renderer.render()
        finally:
            # Restore here, not in a cleanup: a second call would otherwise read the
            # first forwarder back out of the renderer and count the same frames twice.
            renderer._device = real_device
        return counts

    def test_the_background_record_stays_under_the_measured_bound(self):
        renderer = self.renderer
        renderer.set_background_enabled(True)
        for _ in range(3):
            # Warm up: the first frame after a target is created pays the driver's
            # lazy pipeline compile, measured at 7.7 ms once against 0.0035 ms steady
            # state. A steady state bound is what has to hold.
            renderer.render()
        samples = self._background_ms(self.FRAMES)
        median = statistics.median(samples)
        self.assertLessEqual(
            median, self.BOUND_MS,
            "the background record costs %.4f ms of the frame, over a bound of %s ms "
            "(measured median 0.0033 to 0.0055 ms at 800x500 and 1280x800, empty draw "
            "list and 50 draw asset selection; samples %s)"
            % (median, self.BOUND_MS, samples),
        )
        self.assertGreater(median, 0.0, "the background draw was never timed")
        frame = renderer.last_frame_ms()
        self.assertLess(
            median, frame,
            "the background measured %.4f ms of a %.4f ms frame" % (median, frame),
        )

    def test_the_timer_is_zero_when_the_background_is_off(self):
        renderer = self.renderer
        renderer.set_background_enabled(False)
        samples = self._background_ms(4)
        self.assertEqual(samples, [0.0, 0.0, 0.0, 0.0],
                         "the background timer ran with the background off")
        self.assertGreater(renderer.last_frame_ms(), 0.0, "no frame was timed at all")
        renderer.set_background_enabled(True)
        renderer.render()
        self.assertGreater(renderer.stats()["last_background_ms"], 0.0,
                           "turning the background back on timed nothing")

    def test_the_background_creates_and_writes_nothing_per_frame(self):
        """No per-frame allocation between the two draws, in either state.

        Timers drift; this does not. Both states get the same number of frames and
        must show the same device calls, and the only ones allowed are the encoder
        and the submit that every frame needs.
        """
        def count_state(background):
            renderer = self.renderer
            renderer.set_background_enabled(background)
            renderer.render()
            real_device = renderer._device
            forwarder = _CallForwarder(real_device)
            names = ("create_command_encoder", "create_buffer", "create_texture",
                     "create_bind_group", "create_pipeline_layout",
                     "create_render_pipeline", "create_sampler")
            calls = dict.fromkeys(names, 0)
            for name in names:
                real_call = getattr(real_device, name)

                def record(*args, _fn=real_call, _name=name, **kwargs):
                    calls[_name] += 1
                    return _fn(*args, **kwargs)

                setattr(forwarder, name, record)
            real_queue = renderer._queue
            queue_forwarder = _CallForwarder(real_queue)
            queue_calls = dict.fromkeys(("submit", "write_buffer"), 0)
            for name in queue_calls:
                real_call = getattr(real_queue, name)

                def record(*args, _fn=real_call, _name=name, **kwargs):
                    queue_calls[_name] += 1
                    return _fn(*args, **kwargs)

                setattr(queue_forwarder, name, record)
            renderer._device = forwarder
            renderer._queue = queue_forwarder
            frames = 3
            try:
                for _ in range(frames):
                    renderer.render()
            finally:
                renderer._device = real_device
                renderer._queue = real_queue
            calls.update(queue_calls)
            return calls

        frames = 3
        on = count_state(True)
        off = count_state(False)
        self.assertEqual(
            on, off,
            "the background on/off states make different device calls: %s versus %s"
            % (on, off),
        )
        self.assertEqual(on["create_command_encoder"], frames, on)
        self.assertEqual(on["submit"], frames, on)
        for name in ("create_buffer", "create_texture", "create_bind_group",
                     "create_pipeline_layout", "create_render_pipeline",
                     "create_sampler", "write_buffer"):
            self.assertEqual(on[name], 0,
                             "%s ran %d times over %d frames: %s"
                             % (name, on[name], frames, on))

    def test_the_gradient_adds_exactly_one_draw_record(self):
        """One draw for the whole gradient, and the scene draw count does not see it."""
        on = self._pass_calls(True)
        off = self._pass_calls(False)
        self.assertEqual(on["draw"] - off["draw"], 1,
                         "the gradient is not one full screen triangle: %s versus %s"
                         % (on, off))
        self.assertEqual(off["draw"], 0, "an empty scene drew something anyway")
        self.assertEqual(on["draw_indexed"], 0, on)
        self.assertEqual(
            on["set_bind_group"] - off["set_bind_group"], 1,
            "the gradient binds more than the frame group: %s versus %s"
            % (on, off),
        )
        self.assertEqual(
            on["set_pipeline"] - off["set_pipeline"], 1,
            "the gradient binds more than its pipeline: %s versus %s" % (on, off),
        )
        self.assertEqual(
            self.renderer.stats()["draws"], 0,
            "the background leaked into stats draws, which the ui and the culling "
            "counters read as scene geometry",
        )


class _CallCounter:
    """Forward ``target`` while counting the calls named in ``counts``.

    Only attribute lookup is wrapped, so the real device and queue are untouched and
    every object created before the watch keeps working: the counters see exactly the
    wgpu calls made inside the watched block.
    """

    def __init__(self, target, counts):
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_counts", counts)

    def __getattr__(self, name):
        value = getattr(object.__getattribute__(self, "_target"), name)
        counts = object.__getattribute__(self, "_counts")
        if name not in counts or not callable(value):
            return value

        def counted(*args, **kwargs):
            counts[name] += 1
            return value(*args, **kwargs)

        return counted


#: Device and queue calls the contract 10.32 gates are written in terms of.
WATCHED_CALLS = (
    "create_buffer",
    "create_bind_group",
    "create_texture",
    "create_sampler",
    "create_render_pipeline",
    "create_pipeline_layout",
    "create_command_encoder",
    "submit",
    "write_buffer",
    "write_texture",
)


class _Watched:
    """Device call counts and renderer gate counters for one code block.

    The device counts are the ground truth: they are taken at the real wgpu calls, so
    they read the same on a build that keeps no gate counters. ``gates`` is the
    renderer's own account of why a call was made or skipped, and reads as zeros on a
    build that does not count, which is the shape this file had before wave A.
    """

    def __init__(self, renderer):
        self.renderer = renderer
        self.seen = dict.fromkeys(WATCHED_CALLS, 0)
        self._device = renderer._device
        self._queue = renderer._queue
        self._before = dict(renderer.stats().get("gates") or {})

    def __enter__(self):
        self.renderer._device = _CallCounter(self._device, self.seen)
        self.renderer._queue = _CallCounter(self._queue, self.seen)
        return self

    def __exit__(self, *_exc):
        self.renderer._device = self._device
        self.renderer._queue = self._queue
        return False

    @property
    def gates(self):
        after = dict(self.renderer.stats().get("gates") or {})
        keys = set(after) | set(self._before)
        return {
            key: int(after.get(key, 0)) - int(self._before.get(key, 0))
            for key in sorted(keys)
        }


class PresentedFrameGateTest(unittest.TestCase):
    """Contract 10.32 wave A: one readback per frame, no steady state allocation.

    The controller pushes the whole scene description on every presented frame and
    then reads the target twice, once for its pixel evidence and once for the viewport
    bitmap. On the phase 15 build that cost, per frame at 1280x720 with a 291 item
    selection (the count the probe pushed, not a fact about any file), measured by a
    scratch probe outside the tree that is gone, baseline against working, both on a quiet
    machine)::

        cost per presented frame     baseline  working
        create_buffer                2.0      0
        create_bind_group          582.0      0
        create_command_encoder       3.0    2.0
        submit                       3.0    2.0
        write_buffer                 3.0    1.0
        buffer map_sync              2.0    1.0
        set_items                  5.611ms 0.075ms
        set_materials              5.669ms 0.021ms
        ten presented frames       19.34ms  6.99ms
        the same frame read 200 times  235.1ms  0.04ms

    The cases below are the structural half of that: they count calls, so no ceiling
    moves and no absolute millisecond figure is asserted anywhere in this class. Over
    the same window the working build reports, per scenario, 13 readbacks with 13 hits
    and 0 download buffers, one draw rebuild against 12 gated skips, and 291 params bind
    groups created once for the whole run instead of 582 per frame. The pixel digests of
    the three scenarios are identical between the two builds
    (``162682040236fe7f`` empty, ``19f446cd171b8c19`` one item, ``a6c4ed0251d261e1``
    291 items), which is the half that says the saving did not change what is drawn.

    The material dirty gate sits inside ``MaterialLibrary.sync``, not in front of it, so
    a table the gate skips still has its map paths resolved and its texture reuse
    counted. ``RenderChannelTest.test_material_maps_load_and_downscale`` is the evidence
    for that choice: a gate that hid the resolve would have quietly broken it, and the
    last case below pins the other half, a map whose file only appears after the table
    was first read.

    Each case is the report of one broken chain. A scratch probe outside the tree ran this
    class in seven subprocesses, kept the tracebacks in its own log and printed the first
    failure of each; restoring the
    mechanism returns the class to five passes and no errors:

    * the whole wave off, i.e. the phase 15 build: all five cases fail, the rebuild case
      on ``72 != 0 : 72 bind groups were created over three clean frames``, the late map
      on ``0 != 1 : a table naming a map that is not on disk did not upload: {}`` (that
      build has no gate to report, so the stats key is simply absent) and the readback
      cases on ``the second reader of a frame nobody redrew got its own copy``.
    * memo off (every call takes the device path): three cases fail, all on that same
      identity message. The rebuild case and the late map stay green, so the break is
      confined to the read it should be confined to.
    * download buffer reuse off (a fresh buffer per read): the two readback cases fail on
      ``create_buffer``, with 1 and with 4 over four steady frames, and the identity
      assertions stay green -- the memo still answers, the allocation is what came back.
    * draw gate off (rebuild on every presented frame): the steady state case fails on
      ``write_buffer`` with 8 for four frames (48 bind groups behind it) and the rebuild
      case on ``draw_rebuilds == 0`` with 3; the readback cases stay green.
    * material dirty gate off (the library key is forced to differ on every call): three
      cases fail -- the steady state one on ``write_buffer`` 8, the rebuild one on
      ``material_syncs == 0`` with 3, and the late map on ``2 != 0 : the same unresolved
      map re-uploaded on every call``. That is the per frame table re-upload this wave
      removes, and its red proves the gate is what the late map case is measuring.
    * draw signature blind to the library sync generation: the rebuild case fails on
      ``an external sync released the bind groups the draw records name and the draw set
      did not notice``. Without that term the records keep bind groups a
      ``MaterialLibrary.sync`` the caller ran behind ``set_materials`` already destroyed.
    """

    #: Twelve single cube uploads: wide enough that a rebuild is unmistakable in a bind
    #: group count, small enough that the case costs milliseconds.
    ITEMS = 12
    FRAMES = 4

    @classmethod
    def setUpClass(cls):
        if not _runnable(None):
            raise unittest.SkipTest(_STATE.get("skip", "no device"))
        cls.device = _STATE["device"]
        # Their own cache, so the shared renderer keeps the entry count the other
        # classes assert on and a release here cannot touch another case.
        cls.cache = GeometryCache(cls.device)
        cls.renderer = ViewerRenderer(
            cls.device, "rgba8unorm", MEASURE_WIDTH, MEASURE_HEIGHT
        )
        cls.renderer.set_background_enabled(False)
        cls.renderer.set_channel("vertex_normal")
        cls.renderer.set_alpha_clip(DEFAULT_ALPHA_CLIP)
        cls.rows = [{"name": "gate-mat", "alpha_clip": 0.333}]
        cls.other_rows = [
            {
                "name": "gate-mat",
                "alpha_clip": 0.333,
                "base_color": (0.2, 0.6, 0.9, 1.0),
            }
        ]
        cls.renderer.set_materials(cls.rows)
        cls.triples = cls._upload(0.0)
        # A different selection, offset along y so every upload is a new geometry.
        cls.other = cls._upload(0.9)
        cls.renderer.set_items(cls._wrap(cls.triples))
        cls.renderer.render()

    @classmethod
    def tearDownClass(cls):
        renderer = getattr(cls, "renderer", None)
        if renderer is not None:
            renderer.set_two_sided(False)
            renderer.dispose()
        cache = getattr(cls, "cache", None)
        if cache is not None:
            cache.clear()

    @classmethod
    def _upload(cls, offset):
        """``ITEMS`` distinct cube uploads as (geo, node, representation) triples."""
        triples = []
        for index in range(cls.ITEMS):
            matrix = np.eye(4, dtype=np.float32)
            matrix[3, 0] = 0.05 * index
            matrix[3, 1] = offset
            triples.append((cls.cache.upload(_STATE["cube"], matrix), 11 + index, 11))
        return triples

    @staticmethod
    def _wrap(triples):
        """Fresh ``RenderItem`` objects around existing uploads.

        This is what the controller hands the renderer on every frame: new wrappers,
        cache identical contents. The rebuild gate has to read through the wrapper
        identity, so every case here goes through this.
        """
        return [
            RenderItem(geo=geo, node=node, representation_index=representation_index)
            for geo, node, representation_index in triples
        ]

    def _presented_frame(self, triples=None):
        """One controller frame: camera, materials, items, render, two readers."""
        renderer = self.renderer
        renderer.set_camera(*_STATE["cube_camera"])
        renderer.set_materials(self.rows)
        renderer.set_items(self._wrap(triples if triples is not None else self.triples))
        renderer.render()
        first = renderer.read_pixels()
        second = renderer.read_pixels()
        return first, second

    def test_the_two_readers_of_a_frame_cost_one_readback(self):
        """Gate: one readback submit per presented frame, and it is one array."""
        renderer = self.renderer
        self._presented_frame()
        self._presented_frame()
        renderer.set_camera(*_STATE["cube_camera"])
        renderer.set_materials(self.rows)
        renderer.set_items(self._wrap(self.triples))
        renderer.render()
        with _Watched(renderer) as watch:
            first = renderer.read_pixels()
            second = renderer.read_pixels()
        self.assertTrue(
            second is first,
            "the second reader of a frame nobody redrew got its own copy of a %s MB "
            "target and a second submit for bytes that cannot differ"
            % round(MEASURE_WIDTH * MEASURE_HEIGHT * 4 / 1048576.0, 2),
        )
        self.assertEqual(
            watch.seen["submit"], 1,
            "two readers of one presented frame submitted %d command buffers; the "
            "contract 10.32 gate is one (gates %s)"
            % (watch.seen["submit"], watch.gates),
        )
        self.assertEqual(
            watch.seen["create_command_encoder"], 1,
            "one readback per frame needs one encoder, saw %d"
            % watch.seen["create_command_encoder"],
        )
        self.assertEqual(
            watch.seen["create_buffer"], 0,
            "the readback allocated a download buffer instead of reusing the target "
            "sized one (gates %s)" % watch.gates,
        )
        self.assertEqual(watch.gates.get("readbacks", 0), 1, watch.gates)
        self.assertEqual(watch.gates.get("readback_hits", 0), 1, watch.gates)
        # A forced read still goes to the device and returns the same bytes, so the
        # memo is a saving and not a stale frame.
        with _Watched(renderer) as forced:
            third = renderer.read_pixels(refresh=True)
        self.assertEqual(
            forced.seen["submit"], 1, "refresh=True never reached the device"
        )
        self.assertTrue(third is not first, "refresh=True returned the memo object")
        self.assertTrue(
            np.array_equal(third, first),
            "the forced read of an untouched target disagreed with the memo",
        )
        # A re-render always re-downloads, even of an unchanged scene.
        renderer.render()
        with _Watched(renderer) as again:
            fourth = renderer.read_pixels()
        self.assertEqual(
            again.seen["submit"], 1, "a new frame reused the previous readback"
        )
        self.assertTrue(
            fourth is not first,
            "a re-render handed back the previous frame's array object",
        )

    def test_a_steady_state_frame_allocates_nothing(self):
        """Gate: an interaction frame that changes nothing creates no GPU object."""
        renderer = self.renderer
        for _ in range(3):
            self._presented_frame()
        with _Watched(renderer) as watch:
            for _ in range(self.FRAMES):
                first, second = self._presented_frame()
                self.assertTrue(
                    second is first, "the second reader of a steady frame re-downloaded"
                )
        counts = watch.seen
        for name in (
            "create_buffer",
            "create_bind_group",
            "create_texture",
            "create_sampler",
            "create_render_pipeline",
            "create_pipeline_layout",
            "write_texture",
        ):
            self.assertEqual(
                counts[name], 0,
                "%s ran %d times over %d steady frames; the contract 10.32 steady "
                "state frame creates no GPU object (gates %s)"
                % (name, counts[name], self.FRAMES, watch.gates),
            )
        self.assertEqual(
            counts["submit"], 2 * self.FRAMES,
            "a steady frame is one draw and one readback, saw %d submits"
            % counts["submit"],
        )
        self.assertEqual(
            counts["create_command_encoder"], 2 * self.FRAMES,
            "a steady frame records two encoders, saw %d"
            % counts["create_command_encoder"],
        )
        self.assertEqual(
            counts["write_buffer"], self.FRAMES,
            "only the frame uniform should be written per frame, saw %d writes"
            % counts["write_buffer"],
        )
        gates = watch.gates
        self.assertEqual(gates.get("draw_rebuilds", 0), 0, gates)
        self.assertEqual(gates.get("material_syncs", 0), 0, gates)
        self.assertEqual(gates.get("params_groups", 0), 0, gates)
        self.assertEqual(gates.get("readbacks", 0), self.FRAMES, gates)
        self.assertEqual(gates.get("readback_hits", 0), self.FRAMES, gates)
        # Zero allocation is not zero information: the same target has to keep
        # answering with the bytes a camera change produces.
        before = renderer.read_pixels()
        self.assertGreater(int(np.count_nonzero(before[..., 3] > 0)), 200,
                           "the steady frame painted nothing to read")
        renderer.set_camera(*_STATE["scene_camera"])
        renderer.render()
        after = renderer.read_pixels()
        self.assertTrue(after is not before, "a new frame reused the old array")
        self.assertFalse(
            np.array_equal(after, before),
            "a different camera produced the same pixels, the frame is frozen",
        )
        renderer.set_camera(*_STATE["cube_camera"])
        renderer.render()

    def test_the_draw_set_rebuilds_only_when_a_bound_input_moves(self):
        """Gate: no rebuild while clean, exactly one when a bound input changed."""
        renderer = self.renderer
        self._presented_frame()
        self._presented_frame()
        # Clean: equal content through fresh wrappers and a rebuilt row list. The row
        # list is a new object holding the same values every frame, which is how the
        # controller builds it, so neither the wrapper identity nor the list object
        # may be what gates the rebuild.
        with _Watched(renderer) as clean:
            for _ in range(3):
                renderer.set_items(self._wrap(self.triples))
                renderer.set_materials([dict(row) for row in self.rows])
                renderer.set_camera(*_STATE["cube_camera"])
                renderer.set_channel("vertex_normal")
                renderer.set_alpha_clip(DEFAULT_ALPHA_CLIP)
                renderer.render()
        self.assertEqual(
            clean.gates.get("draw_rebuilds", 0), 0,
            "an unchanged selection rebuilt the draw set: %s" % clean.gates,
        )
        self.assertEqual(
            clean.gates.get("material_syncs", 0), 0,
            "an unchanged material table re-uploaded: %s" % clean.gates,
        )
        self.assertEqual(
            clean.seen["create_bind_group"], 0,
            "%d bind groups were created over three clean frames"
            % clean.seen["create_bind_group"],
        )
        cases = (
            (
                "the selection changed",
                lambda: renderer.set_items(self._wrap(self.other)),
            ),
            (
                "the material table changed",
                lambda: renderer.set_materials(self.other_rows),
            ),
            ("the two sided default changed", lambda: renderer.set_two_sided(True)),
        )
        for label, apply in cases:
            with _Watched(renderer) as dirty:
                apply()
                renderer.set_items(self._wrap(self.triples))
            self.assertGreaterEqual(
                dirty.gates.get("draw_rebuilds", 0), 1,
                "the draw set survived %s without being rebuilt, so the frame still "
                "binds state that no longer describes it: %s" % (label, dirty.gates),
            )
            with _Watched(renderer) as settled:
                renderer.set_items(self._wrap(self.triples))
                renderer.render()
            self.assertEqual(
                settled.gates.get("draw_rebuilds", 0), 0,
                "still rebuilding every frame after %s: %s" % (label, settled.gates),
            )
        renderer.set_two_sided(False)
        renderer.set_materials(self.rows)
        # A caller that syncs the library behind the renderer is only safe because the
        # entries are read through the library. Two things follow, and both are gates.
        # An identical table is genuinely idempotent: the library hands back the bind
        # groups it already made, nothing is released, so the renderer has nothing to
        # re-upload and the frame still paints. A different table does release them, and
        # the only thing standing between that and a frame binding dead groups is the
        # library sync generation inside the draw signature.
        with _Watched(renderer) as quiet_sync:
            renderer._materials.sync(self.rows)
            renderer.set_materials(self.rows)
            renderer.set_items(self._wrap(self.triples))
            renderer.render()
        self.assertEqual(
            quiet_sync.gates.get("material_syncs", 0), 0,
            "an external sync of the table already bound made the renderer re-upload it "
            "and rebuild: %s" % quiet_sync.gates,
        )
        self.assertEqual(quiet_sync.gates.get("draw_rebuilds", 0), 0, quiet_sync.gates)
        with _Watched(renderer) as dirty_sync:
            renderer._materials.sync(self.other_rows)
            renderer.set_items(self._wrap(self.triples))
        self.assertGreaterEqual(
            dirty_sync.gates.get("draw_rebuilds", 0), 1,
            "an external sync released the bind groups the draw records name and the draw "
            "set did not notice: %s" % dirty_sync.gates,
        )
        with _Watched(renderer) as dirty_settled:
            renderer.set_items(self._wrap(self.triples))
            renderer.render()
        self.assertEqual(
            dirty_settled.gates.get("draw_rebuilds", 0), 0, dirty_settled.gates
        )
        self.assertEqual(
            dirty_settled.gates.get("material_syncs", 0), 0, dirty_settled.gates
        )
        renderer.set_materials(self.rows)
        self._presented_frame()
        with _Watched(renderer) as revived_settled:
            self._presented_frame()
        self.assertEqual(
            revived_settled.gates.get("draw_rebuilds", 0), 0, revived_settled.gates
        )
        self.assertEqual(
            revived_settled.gates.get("material_syncs", 0), 0, revived_settled.gates
        )
        # The gate is not a frozen draw list: what is bound follows what is in.
        renderer.set_items([])
        self.assertEqual(int(renderer.stats()["draws"]), 0)
        renderer.set_items(self._wrap(self.triples))
        self.assertGreaterEqual(int(renderer.stats()["draws"]), self.ITEMS)
        pixels = offscreen.render_to_array(renderer)
        self.assertGreater(
            int(np.count_nonzero(pixels[..., 3] > 0)), 200,
            "nothing painted after the rebuild gates ran",
        )

    def test_a_map_that_appears_after_it_was_first_resolved_still_uploads(self):
        """Gate: skipping an unchanged table may not freeze which paths resolve."""
        renderer = self.renderer
        path = os.path.join(_tmp_dir(), "gate_late_map.png")
        if os.path.isfile(path):
            os.remove(path)
        rows = [dict(row, base_color_map_path=path) for row in self.rows]
        try:
            with _Watched(renderer) as missing:
                renderer.set_materials(rows)
                renderer.set_items(self._wrap(self.triples))
                renderer.render()
            self.assertEqual(
                missing.gates.get("material_syncs", 0), 1,
                "a table naming a map that is not on disk did not upload: %s"
                % missing.gates,
            )
            gated_before = renderer._materials.counters()
            with _Watched(renderer) as gated:
                renderer.set_materials(rows)
                renderer.set_materials(rows)
            self.assertEqual(
                gated.gates.get("material_syncs", 0), 0,
                "the same unresolved map re-uploaded on every call: %s" % gated.gates,
            )
            self.assertEqual(
                renderer._materials.counters()["decodes"], gated_before["decodes"],
                "an unresolved map still decoded a texture: %s -> %s"
                % (gated_before["decodes"], renderer._materials.counters()["decodes"]),
            )
            import PIL.Image

            array = np.zeros((8, 8, 4), np.uint8)
            array[..., 0] = 180
            array[..., 3] = 255
            PIL.Image.fromarray(array, "RGBA").save(path)
            with _Watched(renderer) as arrived:
                renderer.set_materials(rows)
            self.assertEqual(
                arrived.gates.get("material_syncs", 0), 1,
                "a map that appeared after it was first resolved stayed gated away, so "
                "the material keeps binding the entry built without it: %s"
                % arrived.gates,
            )
            entry = renderer._material_entries[0]
            self.assertTrue(
                entry.has_base_color_map,
                "the upload ran but the entry still says it has no map",
            )
            self.assertEqual(
                renderer._materials.counters()["decodes"], gated_before["decodes"] + 1,
                "the map that appeared was not decoded by the upload it forced: %s -> %s"
                % (gated_before["decodes"], renderer._materials.counters()["decodes"]),
            )
        finally:
            if os.path.isfile(path):
                os.remove(path)
            renderer.set_materials(self.rows)
            renderer.set_items(self._wrap(self.triples))
            renderer.render()

    def test_a_new_target_invalidates_the_memo(self):
        """The memo key is the target, its size and the frame drawn into it."""
        renderer = self.renderer
        self._presented_frame()
        cached = renderer.read_pixels()
        self.assertEqual(cached.shape, (MEASURE_HEIGHT, MEASURE_WIDTH, 4))
        with _Watched(renderer) as hit:
            again = renderer.read_pixels()
        self.assertTrue(again is cached, "the second reader of an idle target re-downloaded")
        self.assertEqual(hit.seen["submit"], 0, "the memo re-downloaded an idle target")
        renderer.resize(MEASURE_WIDTH // 2, MEASURE_HEIGHT // 2)
        renderer.render()
        with _Watched(renderer) as miss:
            small = renderer.read_pixels()
        self.assertEqual(
            miss.seen["submit"], 1, "a resized target reused the old readback"
        )
        self.assertEqual(small.shape, (MEASURE_HEIGHT // 2, MEASURE_WIDTH // 2, 4))
        renderer.resize(MEASURE_WIDTH, MEASURE_HEIGHT)
        renderer.render()
        self._presented_frame()
        with _Watched(renderer) as dropped:
            renderer.invalidate_readback()
            fresh = renderer.read_pixels()
        self.assertEqual(
            dropped.seen["submit"], 1,
            "invalidate_readback did not force the next read back to the device",
        )
        self.assertTrue(fresh is not cached, "invalidate_readback returned the memo")

class RenderTargetLifecycleTest(unittest.TestCase):
    """Contract 9.2 ``attach_target`` / ``detach_target`` ownership rules.

    The canvas owns the swapchain texture, so the renderer may only borrow the
    view. Two properties matter and both are checked against a real texture: the
    borrowed view is the one that receives the draw, and after ``detach_target``
    the renderer holds nothing that a destroyed canvas can make it touch.
    """

    def _make_target(self, width, height, fmt="rgba8unorm"):
        renderer = _STATE["renderer"]
        device = renderer._device
        texture = device.create_texture(
            label="atree-external-target",
            size=(width, height, 1),
            sample_count=1,
            dimension="2d",
            mip_level_count=1,
            format=fmt,
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT)
            | int(wgpu.TextureUsage.COPY_SRC),
        )
        return texture, texture.create_view()

    def _read(self, texture, width, height):
        renderer = _STATE["renderer"]
        stride = ((width * 4 + 255) // 256) * 256
        buffer = renderer._device.create_buffer(
            label="atree-external-read",
            size=stride * height,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
        )
        encoder = renderer._device.create_command_encoder(label="atree-external-copy")
        encoder.copy_texture_to_buffer(
            {"texture": texture, "mip_level": 0, "origin": (0, 0, 0)},
            {"buffer": buffer, "offset": 0, "bytes_per_row": stride,
             "rows_per_image": height},
            (width, height, 1),
        )
        renderer._queue.submit([encoder.finish()])
        try:
            buffer.map_sync(wgpu.MapMode.READ)
            raw = np.frombuffer(buffer.read_mapped()[: stride * height], np.uint8)
        finally:
            try:
                buffer.unmap()
            except Exception:
                pass
        return raw.reshape(height, stride // 4, 4)[:, :width, :].copy()

    def _scene(self):
        renderer = _STATE["renderer"]
        renderer.set_background_enabled(False)
        renderer.set_channel("vertex_normal")
        renderer.set_camera(*_STATE["cube_camera"])
        renderer.set_materials(_STATE["default_materials"])
        renderer.set_voxel_backend("hardware")
        renderer.set_items([_STATE["cube_item"]])

    def _detach(self):
        renderer = _STATE["renderer"]
        renderer.detach_target()
        renderer.resize(WIDTH, HEIGHT)
        self._scene()

    def test_an_attached_view_gets_the_gradient_when_there_is_nothing_to_draw(self):
        """Contract 10.20 on the canvas route: a borrowed view is filled while empty.

        The black acceptance frame was taken with a canvas attached, so the render side
        question that screenshot raises is whether a caller supplied view still receives
        the background pass when the draw list is empty. It has to, because that is the
        state before the first asset loads and after the last tab closes.
        """
        renderer = _STATE["renderer"]
        renderer.set_background_enabled(True)
        renderer.set_channel("vertex_normal")
        renderer.set_camera(*_STATE["cube_camera"])
        renderer.set_materials(_STATE["default_materials"])
        renderer.set_voxel_backend("hardware")
        renderer.set_items([])
        self.assertEqual(
            renderer.stats()["draws"], 0, "the empty session still queued draw records")
        texture, view = self._make_target(WIDTH, HEIGHT)
        try:
            renderer.attach_target(view, WIDTH, HEIGHT)
            renderer.render()
            pixels = self._read(texture, WIDTH, HEIGHT)
            self.assertEqual(pixels.shape, (HEIGHT, WIDTH, 4))
            assert_gradient_frame(self, pixels, "attached empty view",
                                  *_STATE["cube_camera"][:2])
        finally:
            self._detach()
            texture.destroy()

    def test_attach_renders_into_the_callers_view(self):
        if _STATE.get("skip"):
            self.skipTest(_STATE["skip"])
        renderer = _STATE["renderer"]
        self._scene()
        self.assertFalse(renderer.target_attached, "a fresh renderer is attached")
        self.assertEqual(renderer.stats()["attached"], False)
        texture, view = self._make_target(WIDTH, HEIGHT)
        try:
            before_internal = renderer.read_pixels()
            renderer.attach_target(view, WIDTH, HEIGHT)
            self.assertTrue(renderer.target_attached)
            self.assertEqual(renderer.stats()["attached"], True)
            took_ms = renderer.render()
            self.assertGreater(took_ms, 0.0)
            pixels = self._read(texture, WIDTH, HEIGHT)
            self.assertEqual(pixels.shape, (HEIGHT, WIDTH, 4))
            painted = int(np.count_nonzero(pixels[..., 3] > 0))
            self.assertGreater(painted, 2000, "nothing landed in the attached view")
            # The internal target must not have been drawn as well, or the
            # renderer would pay for two attachments every frame. It still holds
            # an earlier frame, so what is asserted is that it did not change.
            after_internal = renderer.read_pixels()
            self.assertTrue(
                np.array_equal(before_internal, after_internal),
                "the internal target was redrawn while a view was attached",
            )
            self.assertGreater(
                int(np.count_nonzero(after_internal[..., 3] > 0)), 0,
                "the internal target is blank, so the comparison proves nothing",
            )
            # A size the caller reports is the size the renderer draws at.
            small, small_view = self._make_target(WIDTH // 2, HEIGHT // 2)
            renderer.attach_target(small_view, WIDTH // 2, HEIGHT // 2)
            self.assertEqual((renderer.width, renderer.height),
                             (WIDTH // 2, HEIGHT // 2))
            renderer.render()
            half = self._read(small, WIDTH // 2, HEIGHT // 2)
            self.assertEqual(half.shape, (HEIGHT // 2, WIDTH // 2, 4))
            self.assertGreater(
                int(np.count_nonzero(half[..., 3] > 0)), 400,
                "the resized attachment drew nothing at the new size",
            )
        finally:
            self._detach()
            texture.destroy()

    def _held_views(self, renderer, view):
        """Names of renderer attributes that still reference ``view``."""
        held = []
        for name, value in vars(renderer).items():
            if value is view:
                held.append(name)
            elif isinstance(value, dict):
                if any(item is view for item in value.values()):
                    held.append(name)
            elif isinstance(value, (list, tuple)):
                if any(item is view for item in value):
                    held.append(name)
        return held

    def test_detach_leaves_no_reference_to_a_destroyed_view(self):
        """The acceptance rule: destroy the canvas view, then keep rendering."""
        if _STATE.get("skip"):
            self.skipTest(_STATE["skip"])
        renderer = _STATE["renderer"]
        self._scene()
        texture, view = self._make_target(WIDTH, HEIGHT)
        renderer.attach_target(view, WIDTH, HEIGHT)
        renderer.render()
        self.assertEqual(self._held_views(renderer, view), ["_attached"],
                         "attach_target copied the view somewhere unexpected")
        renderer.detach_target()
        self.assertFalse(renderer.target_attached)
        self.assertIsNone(renderer._attached, "detach kept the entry alive")
        # Now destroy it. A renderer that cached the view would submit it here.
        texture.destroy()
        self.assertEqual(
            self._held_views(renderer, view), [],
            "the renderer still references a view the canvas destroyed",
        )
        renderer.render()
        pixels = renderer.read_pixels()
        self.assertEqual(pixels.shape, (HEIGHT, WIDTH, 4))
        self.assertGreater(int(np.count_nonzero(pixels[..., 3] > 0)), 2000,
                           "the frame after detach is empty")
        self.assertEqual(renderer.stats()["attached"], False)

    def test_stale_view_falls_back_instead_of_failing(self):
        """Attached, then unusable underneath: ``render`` must still draw.

        A wgpu view whose texture was destroyed cannot be probed from Python, and
        submitting one aborts inside wgpu-native rather than raising, so the live
        failure path is exercised with a view object that reports itself dead the
        way ``mark_target_destroyed`` makes a real one do.
        """
        if _STATE.get("skip"):
            self.skipTest(_STATE["skip"])
        renderer = _STATE["renderer"]
        self._scene()

        class _GoneView:
            def __getattr__(self, name):
                raise RuntimeError("the canvas took this view back")

        view = _GoneView()
        renderer.attach_target(view, WIDTH, HEIGHT)
        self.assertTrue(renderer.target_attached)
        try:
            renderer.render()
        except Exception as exc:  # pragma: no cover - the point of the case
            self.fail("render() raised on a view the canvas took back: %s" % exc)
        self.assertFalse(
            renderer.target_attached,
            "a failed attachment must be dropped, notes %s"
            % renderer.stats()["runtime_notes"],
        )
        pixels = renderer.read_pixels()
        self.assertGreater(int(np.count_nonzero(pixels[..., 3] > 0)), 2000)
        notes = renderer.stats()["runtime_notes"]
        self.assertTrue(
            any("attached target" in n for n in notes),
            "the fallback was not reported: %s" % notes,
        )
        self._detach()

    def test_mark_target_destroyed_stops_the_next_submit(self):
        """The flag the canvas teardown sets must be the one ``render`` reads."""
        if _STATE.get("skip"):
            self.skipTest(_STATE["skip"])
        renderer = _STATE["renderer"]
        self._scene()
        texture, view = self._make_target(WIDTH, HEIGHT)
        renderer.attach_target(view, WIDTH, HEIGHT)
        renderer.render()
        renderer.mark_target_destroyed()
        self.assertTrue(renderer.target_attached, "marking is not detaching")
        try:
            renderer.render()
        finally:
            texture.destroy()
        self.assertFalse(
            renderer.target_attached,
            "a marked view must not survive into the next frame",
        )
        self.assertGreater(
            int(np.count_nonzero(renderer.read_pixels()[..., 3] > 0)), 2000
        )
        notes = renderer.stats()["runtime_notes"]
        self.assertTrue(any("destroyed" in n for n in notes), str(notes))

    def test_mark_after_detach_still_blocks_the_dead_view(self):
        """The canvas teardown detaches first and marks afterwards.

        ``atreeviewer/ui/viewport_tab.py`` calls ``_release_targets()`` (detach) and
        then ``_mark_targets_destroyed()`` (mark), and that order is pinned by the ui
        suite, so the mark may not depend on an entry that is already gone. It used to:
        with ``_attached`` cleared the flag was written nowhere, the guard never fired,
        and the only thing standing between the viewer and a wgpu-native abort was that
        nobody re-attached the dead view. The mark now records the view object itself,
        weakly, so the same view stays refused while a new swapchain view is drawn into.
        """
        if _STATE.get("skip"):
            self.skipTest(_STATE["skip"])
        renderer = _STATE["renderer"]
        self._scene()
        texture, view = self._make_target(WIDTH, HEIGHT)
        renderer.attach_target(view, WIDTH, HEIGHT)
        renderer.render()
        renderer.detach_target()
        self.assertFalse(renderer.target_attached)
        # The order the ui uses: mark with nothing attached.
        renderer.mark_target_destroyed()
        texture.destroy()
        self.assertEqual(
            self._held_views(renderer, view), [],
            "remembering a destroyed view may not keep it alive",
        )
        try:
            # Re-attaching that same view is refused, and the frame still draws.
            renderer.attach_target(view, WIDTH, HEIGHT)
            self.assertTrue(renderer.target_attached)
            renderer.render()
            self.assertFalse(
                renderer.target_attached,
                "a view marked destroyed while detached survived the frame",
            )
            notes = renderer.stats()["runtime_notes"]
            self.assertTrue(
                any("destroyed" in n for n in notes),
                "the detached-then-marked view was not reported: %s" % notes,
            )
            pixels = renderer.read_pixels()
            self.assertGreater(
                int(np.count_nonzero(pixels[..., 3] > 0)), 2000,
                "the fallback frame drew nothing",
            )
            # A new swapchain view is a different object and must not be poisoned by
            # the mark that came before it.
            fresh, fresh_view = self._make_target(WIDTH, HEIGHT)
            try:
                renderer.attach_target(fresh_view, WIDTH, HEIGHT)
                renderer.render()
                self.assertTrue(
                    renderer.target_attached,
                    "the mark poisoned a view that was never destroyed",
                )
                painted = self._read(fresh, WIDTH, HEIGHT)
                self.assertGreater(
                    int(np.count_nonzero(painted[..., 3] > 0)), 2000,
                    "the new view was not drawn into",
                )
            finally:
                self._detach()
                fresh.destroy()
        finally:
            self._detach()

    def test_attach_target_argument_validation(self):
        renderer = _STATE["renderer"]
        if _STATE.get("skip"):
            self.skipTest(_STATE["skip"])
        with self.assertRaises(ValueError):
            renderer.attach_target(None, WIDTH, HEIGHT)
        self.assertFalse(renderer.target_attached)
        # A canvas that is being minimized reports a zero extent. Clamping keeps
        # the renderer on a one pixel attachment instead of raising inside the
        # draw handler, which is what a live window does every resize.
        texture, view = self._make_target(64, 48)
        try:
            renderer.attach_target(view, 0, 0)
            self.assertEqual((renderer.width, renderer.height), (1, 1))
            self.assertTrue(renderer.target_attached)
            renderer.render()
        finally:
            self._detach()
            texture.destroy()
        self.assertEqual((renderer.width, renderer.height), (WIDTH, HEIGHT))
        renderer.render()
        self.assertGreater(int(np.count_nonzero(renderer.read_pixels()[..., 3] > 0)),
                           2000, "the renderer never recovered its own size")

    def test_render_to_view_alias_leaves_nothing_attached(self):
        """Phase one callers pass the view per frame; that must keep working."""
        if _STATE.get("skip"):
            self.skipTest(_STATE["skip"])
        renderer = _STATE["renderer"]
        self._scene()
        texture, view = self._make_target(WIDTH, HEIGHT)
        try:
            took_ms = renderer.render_to_view(view, WIDTH, HEIGHT)
            self.assertGreater(took_ms, 0.0)
            self.assertFalse(renderer.target_attached,
                             "render_to_view stored a reference")
            pixels = self._read(texture, WIDTH, HEIGHT)
            self.assertGreater(int(np.count_nonzero(pixels[..., 3] > 0)), 2000)
        finally:
            texture.destroy()
            self._detach()


def python_executable():
    return sys.executable


def _alpha_ramp_geometry(representation_index=14):
    """A quad whose interpolated vertex alpha sweeps 0..1 across the screen."""
    aspect = float(WIDTH) / float(HEIGHT)
    geo = _fake.uv_plane_geometry(representation_index=representation_index, half_x=aspect, half_y=1.0)
    geo.colors = np.array(
        [[1, 1, 1, 0.0], [1, 1, 1, 1.0], [1, 1, 1, 1.0], [1, 1, 1, 0.0]], np.float32
    )
    return geo


def _blank_pixels(pixels: np.ndarray) -> int:
    """Count pixels nothing was written to.

    With the background pass disabled the attachment clears to (0, 0, 0, 0), so a
    discarded fragment is exactly all zero. Testing the alpha byte alone would
    also catch a fragment that *painted* with alpha 0, which contract 9.2 allows a
    material channel to do whenever the frame alpha is the material opacity: the
    alpha ramp fixture reaches 0 at its edges without clipping.
    """
    return int(np.count_nonzero(np.all(np.asarray(pixels) == 0, axis=-1)))


def _time_frames(renderer, items, repeat):
    renderer.set_items(list(items))
    renderer.set_camera(*_STATE["cube_camera"])
    renderer.set_channel("vertex_normal")
    for _ in range(repeat):
        renderer.render()
    return renderer.last_frame_ms()


def _median_frame_ms(renderer, items, repeat=5):
    renderer.set_items(list(items))
    renderer.set_camera(*_STATE["cube_camera"])
    renderer.set_channel("vertex_normal")
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        renderer.render()
        samples.append((time.perf_counter() - started) * 1000.0)
    samples.sort()
    return samples[len(samples) // 2]


def _tmp_dir():
    directory = os.path.join(_ROOT, "cache", "material_probe")
    os.makedirs(directory, exist_ok=True)
    return directory


def _write_normal_map(_unused=None):
    """A tangent space map whose +XY diagonal tilt must move the shading normal."""
    import PIL.Image

    directory = _tmp_dir()
    path = os.path.join(directory, "tilt_normal.png")
    if not os.path.isfile(path):
        size = 64
        array = np.zeros((size, size, 4), np.uint8)
        array[..., 0] = np.linspace(90, 165, size, dtype=np.uint8)[None, :]
        array[..., 1] = np.linspace(90, 165, size, dtype=np.uint8)[:, None]
        array[..., 2] = 255
        array[..., 3] = 255
        PIL.Image.fromarray(array, "RGBA").save(path)
    return path


def _write_base_color_map(_unused=None):
    """A flat opaque red RGBA map: multiplies any white material tint away."""
    import PIL.Image

    directory = _tmp_dir()
    path = os.path.join(directory, "base_color_flat.png")
    if not os.path.isfile(path):
        array = np.zeros((16, 16, 4), np.uint8)
        array[..., 0] = 210
        array[..., 1] = 40
        array[..., 2] = 60
        array[..., 3] = 255
        PIL.Image.fromarray(array, "RGBA").save(path)
    return path


#: The two halves of ``_write_banded_map``, in authored file order: ``BAND_TOP`` is the
#: row a colour picker calls y = 0, which is not the row ``v = 0`` samples.
BAND_TOP = (240, 30, 30, 255)
BAND_BOTTOM = (30, 60, 240, 255)


def _write_banded_map(_unused=None, ext="png"):
    """A 64x64 map that is red on its top half and blue on its bottom half.

    Row asymmetry is the whole point. Every other map fixture here is flat or
    symmetric enough that an upside down upload still draws the same picture, so none
    of them can tell a mirrored map from a correct one.
    """
    import PIL.Image

    directory = _tmp_dir()
    path = os.path.join(directory, "banded_rows.%s" % ext)
    if not os.path.isfile(path):
        array = np.zeros((64, 64, 4), np.uint8)
        array[:32] = BAND_TOP
        array[32:] = BAND_BOTTOM
        PIL.Image.fromarray(array, "RGBA").save(path)
    return path


def _write_large_tga(_unused=None):
    """A 4096x4096 TGA, the size class the real assets ship."""
    import PIL.Image

    directory = _tmp_dir()
    path = os.path.join(directory, "big_4096.tga")
    if not os.path.isfile(path) or os.path.getsize(path) < 1000000:
        rng = np.random.RandomState(7)
        block = rng.randint(0, 256, (128, 128, 4), dtype=np.uint8)
        array = np.tile(block, (32, 32, 1))
        PIL.Image.fromarray(array, "RGBA").save(path)
    return path


class DrawStateCallTest(unittest.TestCase):
    """The frame loop binds changed state only, and still draws every material run.

    Contract 10.12 makes a representation one draw record per material run, and the phase 7
    measurement put the cost of that at 5 to 9 microseconds of CPU per extra draw on this
    machine -- nearly all of it repeated ``render_pass`` calls that cannot have changed any
    state.  Binding only what changed is what the elision buys.  A timing assertion cannot
    protect that on shared hardware (the same build produced a 58 ms outlier frame once),
    but a recording pass makes the call sequence exact, so that is what is asserted here:
    one geometry means one pipeline, one frame group and one buffer pair for the whole run
    sequence, while the per run params slice, material group, ``first_index`` and ``count``
    stay distinct.  A private renderer keeps the shared one's items, material table and
    session notes untouched; it is built once for the class because a renderer is the
    expensive part (shader compile), not the asserts.
    """

    @classmethod
    def setUpClass(cls):
        if not _runnable(None):
            raise unittest.SkipTest(_STATE.get("skip", "no device"))
        cls.renderer = ViewerRenderer(_STATE["renderer"]._device, "rgba8unorm", 64, 48)
        cls.renderer.set_materials(_STATE["default_materials"])

    @classmethod
    def tearDownClass(cls):
        renderer = getattr(cls, "renderer", None)
        if renderer is not None:
            renderer.dispose()

    def setUp(self):
        self.renderer.set_items([])
        self.renderer.set_background_enabled(True)
        self.ident = np.eye(4, dtype=np.float32)

    def _encode(self, resolve=False):
        """Run one draw encode against a pass that only records what it was told."""
        calls = []

        class _Pass:
            def set_pipeline(self, pipeline):
                calls.append(("pipeline", id(pipeline)))

            def set_bind_group(self, slot, group):
                calls.append(("bind%d" % slot, id(group)))

            def set_vertex_buffer(self, slot, buffer):
                calls.append(("vertex", id(buffer)))

            def set_index_buffer(self, buffer, fmt, offset):
                calls.append(("index", id(buffer)))

            def draw_indexed(self, count, instance_count=1, first_index=0, base_vertex=0):
                calls.append(("draw", int(count), int(first_index)))

        return calls, self.renderer._encode_draws(_Pass(), resolve)

    def test_runs_of_one_geometry_repeat_no_state_call(self):
        voxels = _fake.brick_voxel_geometry(representation_index=61, lod_error=0.25)
        entry = self.renderer.geometry_cache.upload(voxels, self.ident)
        self.renderer.set_items([RenderItem(geo=entry, node=61, representation_index=61)])
        self.assertGreater(
            len(entry.ranges), 1, "the fixture has no material split to measure"
        )
        self.assertTrue(self.renderer._draws, "no draw records were built")
        calls, skipped = self._encode()
        self.assertEqual(skipped, 0, "a usable record was treated as released")
        draws = [call for call in calls if call[0] == "draw"]
        self.assertEqual(len(draws), len(self.renderer._draws), "a run was not drawn")
        for kind in ("pipeline", "vertex", "index"):
            self.assertEqual(
                len([call for call in calls if call[0] == kind]), 1,
                "%s was repeated per run: %s" % (kind, calls),
            )
        # Slot 0 is the frame group and is identical for every record.  The background
        # pass binds it just before this loop runs, so the loop must not bind it again.
        self.assertTrue(self.renderer._background_enabled, "the fixture lost its background")
        self.assertEqual(
            len([call for call in calls if call[0] == "bind0"]), 0,
            "the frame group was rebound after the background pass: %s" % calls,
        )
        # Every run still gets its own draw params slice: that is the part of the cost
        # the current ABI cannot remove, see the phase 7 report.
        self.assertEqual(
            len([call for call in calls if call[0] == "bind1"]), len(draws)
        )
        # The material group is bound once per distinct group, not once per run.
        self.assertEqual(
            len([call for call in calls if call[0] == "bind2"]),
            len(set(id(draw.material_group) for draw in self.renderer._draws)),
        )
        self.assertEqual(
            [call[2] for call in draws],
            [int(item.first_element) for item in entry.ranges],
            "the elision changed which range is drawn",
        )
        self.assertEqual(
            [call[1] for call in draws],
            [int(item.count) for item in entry.ranges],
            "the elision changed how much of a range is drawn",
        )

    def test_a_frame_without_background_binds_the_frame_group(self):
        """Nothing else bound slot 0, so the loop has to.

        The elision seeds ``bound_frame`` from the background pass.  Seeding it when no
        background was drawn would leave every geometry draw reading whatever group the
        previous command left in slot 0, which is a wrong camera rather than a crash.
        """
        voxels = _fake.brick_voxel_geometry(representation_index=64, lod_error=0.25)
        entry = self.renderer.geometry_cache.upload(voxels, self.ident)
        self.renderer.set_items([RenderItem(geo=entry, node=64, representation_index=64)])
        self.renderer.set_background_enabled(False)
        calls, skipped = self._encode()
        self.assertEqual(skipped, 0)
        self.assertEqual(
            [call[0] for call in calls].count("bind0"), 1,
            "the frame group is not bound at all without a background pass: %s" % calls,
        )
        self.assertEqual(
            [call[0] for call in calls].count("draw"), len(self.renderer._draws)
        )

    def test_a_record_without_buffers_is_skipped_and_said(self):
        """``_encode_draws`` drops unusable records instead of naming them to wgpu."""
        voxels = _fake.brick_voxel_geometry(representation_index=62, lod_error=0.25)
        entry = self.renderer.geometry_cache.upload(voxels, self.ident)
        self.renderer.set_items([RenderItem(geo=entry, node=62, representation_index=62)])
        calls, skipped = self._encode()
        self.assertEqual(skipped, 0)
        self.assertIn("draw", [call[0] for call in calls])
        # The caller released the geometry, so every record built from it now names
        # buffers that no longer exist.  wgpu aborts the process when a submitted command
        # names a destroyed buffer -- no Python exception -- so the frame has to skip
        # them and say so, rather than draw a scene that quietly lost a representation.
        self.renderer.geometry_cache.release(voxels, self.ident)
        self.assertIsNone(entry.vertex_buffer, "release must null the buffers")
        calls, skipped = self._encode()
        self.assertEqual(skipped, len(self.renderer._draws))
        self.assertEqual(calls, [], "a released buffer was named to the device")
        notes = self.renderer.stats()["notes"]
        self.assertTrue(any("no buffers" in note for note in notes), notes)

    def test_resolving_skips_voxel_records(self):
        """The elided loop must not lose the voxel/mesh resolve split either."""
        voxels = _fake.brick_voxel_geometry(representation_index=63, lod_error=0.25)
        entry = self.renderer.geometry_cache.upload(voxels, self.ident)
        self.renderer.set_items([RenderItem(geo=entry, node=63, representation_index=63)])
        total = len(self.renderer._draws)
        self.assertGreater(total, 1)
        calls, skipped = self._encode(resolve=True)
        self.assertEqual(
            [call for call in calls if call[0] == "draw"], [],
            "the raster resolve pass was given voxel records",
        )
        self.renderer.set_items([])


#: ``struct Material`` is the GPU half of the material ABI and the trailing comment
#: on each field is the text that names what its lanes hold, so those comments are a
#: second copy of ``MATERIAL_SLOTS``. ``f4 alpha_clip`` names one float, the range
#: spelling ``f0..f3`` covers a lane whose contents are named by component instead
#: ("x saturation, y brightness, z power"), and a float no comment claims is spare.
_LANE_FIELD = re.compile(r"^([a-z_][a-z0-9_]*)\s*:")
_LANE_RANGE = re.compile(r"f(\d+)\.\.f(\d+)")
_LANE_LABEL = re.compile(r"f(\d+)\s+([a-z_][a-z0-9_]*)")
_LANE_COMPONENT = re.compile(r"\b([xyzw])\s+[a-z_]+")
_MATERIAL_STRUCT = re.compile(r"struct Material \{(.*?)\n\};", re.S)


def _material_struct(source):
    """Return ``({float index: (field, label)}, {field: joined comment})``."""
    body = _MATERIAL_STRUCT.search(source)
    if body is None:
        raise AssertionError("common.wgsl declares no struct Material")
    layout = {}
    comments = {}
    field = None
    for line in body.group(1).splitlines():
        text = line.strip()
        declared = _LANE_FIELD.match(text)
        if declared:
            field = declared.group(1)
            comments.setdefault(field, "")
        if field is None or "//" not in text:
            continue
        comment = text.split("//", 1)[1]
        comments[field] += " " + comment
        for first, last in _LANE_RANGE.findall(comment):
            for index in range(int(first), int(last) + 1):
                layout[index] = (field, "")
        for index, label in _LANE_LABEL.findall(comment):
            layout[int(index)] = (field, label)
    return layout, comments


class ChannelAbiPinTest(unittest.TestCase):
    """The fourteen channel codes and the three places that restate them.

    ``render/channels.py``, ``cli/protocol.py`` and ``shaders/common.wgsl`` all
    describe the same table, and a caller only ever reads two of the three: the
    shader compares an integer from a uniform, the CLI validates names against a
    tuple, and the UI lists whatever the render layer reports. So this case parses
    the shader as text instead of importing it -- a code that drifted by one still
    compiles, and would just draw a plausible picture of the wrong channel.

    Nothing here needs a device, so the pins hold on a machine that skips the pixel
    cases.
    """

    @classmethod
    def setUpClass(cls):
        cls.common = renderer_module.read_source_file("common")

    def shader_codes(self):
        found = re.findall(
            r"^const\s+CH_([A-Z0-9_]+):\s*u32\s*=\s*(\d+)u;", self.common, re.M
        )
        self.assertTrue(found, "common.wgsl declares no CH_* channel codes")
        return {name.lower(): int(code) for name, code in found}

    def test_shader_codes_are_the_python_codes(self):
        self.assertEqual(
            self.shader_codes(),
            dict(channels.CHANNEL_CODE),
            "a channel id means a different number to the shader than to Python",
        )
        self.assertEqual(
            sorted(channels.CHANNEL_NAME),
            list(range(len(channels.CHANNEL_CODE))),
            "the reverse table does not cover every code",
        )
        self.assertEqual(
            [channels.channel_name(channels.channel_code(name))
             for name in channels.ALL_CHANNELS],
            channels.ALL_CHANNELS,
            "channel_name and channel_code are not inverses",
        )
        self.assertEqual(
            [channels.channel_code(name) for name in channels.ALL_CHANNELS],
            [channels.CHANNEL_CODE[name] for name in channels.ALL_CHANNELS],
        )

    def test_groups_partition_the_table_and_the_shader_relies_on_it(self):
        self.assertEqual(
            list(channels.VERTEX_CHANNELS) + list(channels.MATERIAL_CHANNELS),
            channels.ALL_CHANNELS,
            "a channel joined the display order without joining a group",
        )
        self.assertEqual(
            set(channels.VERTEX_CHANNELS) & set(channels.MATERIAL_CHANNELS), set()
        )
        self.assertEqual(
            channels.UV_CHANNELS,
            tuple(name for name in channels.VERTEX_CHANNELS if name.startswith("uv")),
        )
        self.assertEqual(channels.DEFAULT_CHANNEL, channels.VERTEX_CHANNELS[0])
        self.assertTrue(
            set(channels.UNCONDITIONAL_CHANNELS) <= set(channels.ALL_CHANNELS),
            "an unconditional channel is not a channel",
        )
        # ``is_material_channel`` and ``is_attribute_channel`` each answer with one
        # integer compare, so the two groups have to be contiguous runs of codes, not
        # merely disjoint sets.
        codes = channels.CHANNEL_CODE
        vertex = sorted(codes[name] for name in channels.VERTEX_CHANNELS)
        material = sorted(codes[name] for name in channels.MATERIAL_CHANNELS)
        self.assertEqual(vertex, list(range(len(vertex))))
        self.assertEqual(material, list(range(len(vertex), len(codes))))
        self.assertIn("channel >= CH_BASE_COLOR", self.common)
        self.assertIn("channel <= CH_MATERIAL_ID", self.common)

    def test_protocol_restates_the_render_table_exactly(self):
        from atreeviewer.cli import protocol

        self.assertEqual(tuple(protocol.CHANNELS), tuple(channels.ALL_CHANNELS))
        self.assertEqual(
            tuple(protocol.VERTEX_CHANNELS), tuple(channels.VERTEX_CHANNELS)
        )
        self.assertEqual(
            tuple(protocol.MATERIAL_CHANNELS), tuple(channels.MATERIAL_CHANNELS)
        )
        self.assertEqual(tuple(protocol.UV_CHANNELS), tuple(channels.UV_CHANNELS))
        self.assertEqual(
            tuple(protocol.UNCONDITIONAL_CHANNELS),
            tuple(channels.UNCONDITIONAL_CHANNELS),
        )
        self.assertEqual(protocol.DEFAULT_CHANNEL, channels.DEFAULT_CHANNEL)


class MaterialAbiPinTest(unittest.TestCase):
    """The 256 byte material record, pinned from both sides.

    One record is written by ``geometry.pack_material`` from three Python tables --
    ``MATERIAL_SLOTS``, ``MATERIAL_DEFAULTS`` and the ``MATERIAL_*_INDEX``/``MODEL_*``
    /``FLAG_*`` constants -- and read back by name in ``common.wgsl``. The defaults
    additionally mirror ``core.materials.PARAM_SPEC``, which the render layer must
    not import at runtime. Every copy is checked here against the struct comments,
    which is the promise ``common.wgsl`` makes about its own layout.

    Device free, like ``ChannelAbiPinTest``.
    """

    @classmethod
    def setUpClass(cls):
        cls.common = renderer_module.read_source_file("common")
        cls.layout, cls.comments = _material_struct(cls.common)
        # field -> {component position: float index}, for the swizzles below.
        cls.lanes = {}
        for index, (field, _label) in cls.layout.items():
            cls.lanes.setdefault(field, {})[index % 4] = index

    def shader_constants(self, prefix):
        found = re.findall(
            r"^const\s+%s([A-Z0-9_]+):\s*u32\s*=\s*(\d+)u;" % prefix, self.common, re.M
        )
        self.assertTrue(found, "common.wgsl declares no %s* constants" % prefix)
        return {name: int(value) for name, value in found}

    def test_record_size_matches_the_declared_lanes(self):
        self.assertEqual(MATERIAL_FLOATS, MATERIAL_SIZE // 4)
        self.assertEqual(MATERIAL_SIZE % 16, 0, "the record is not vec4 aligned")
        # f11 and f15 are the unwritten .w of the two three component controls.
        # Everything else in the record is documented by the struct.
        self.assertEqual(
            set(self.layout),
            set(range(MATERIAL_FLOATS)) - {11, 15},
            "the struct comments do not describe a whole record",
        )
        self.assertEqual(
            len(self.comments), 9, "struct Material grew or lost a named lane"
        )
        self.assertEqual(self.layout[31], ("tail", "spare"))

    def test_every_slot_lands_on_the_lane_and_component_named(self):
        for name, index in sorted(MATERIAL_SLOTS.items(), key=lambda kv: kv[1]):
            field, label = self.layout[index]
            base, dotted, suffix = name.partition(".")
            if dotted:
                self.assertEqual(field, base, "%s does not live in %s" % (name, base))
                component = "xyzw"[index % 4]
                self.assertEqual(
                    component,
                    "xyz"[int(suffix)],
                    "%s claims component %s of its lane at f%d" % (name, suffix, index),
                )
                self.assertIn(
                    component,
                    "".join(_LANE_COMPONENT.findall(self.comments[base])),
                    "%s: lane %s never documents component %s"
                    % (name, base, component),
                )
            else:
                self.assertEqual(
                    label,
                    name,
                    "f%d is named %r in the shader and %r in the packer"
                    % (index, label, name),
                )
        self.assertEqual(
            self.layout[MATERIAL_ALPHA_CLIP_INDEX], ("standard", "alpha_clip")
        )
        self.assertEqual(self.layout[MATERIAL_FLAGS_INDEX], ("tail", "flags"))
        self.assertEqual(self.layout[MATERIAL_MODEL_INDEX], ("tail", "model"))

    def test_the_shader_reads_exactly_the_claimed_lanes(self):
        claimed = set(MATERIAL_SLOTS.values()) | {
            MATERIAL_ALPHA_CLIP_INDEX,
            MATERIAL_FLAGS_INDEX,
            MATERIAL_MODEL_INDEX,
            0,
            1,
            2,
            3,
        }
        # WGSL spells the fourth lane of a vec4 either ``w`` or ``a``.
        swizzle = {ord("r"): ord("x"), ord("g"): ord("y"), ord("b"): ord("z"),
                   ord("a"): ord("w")}
        reads = set()
        for field, components in re.findall(
            r"\bmat\.([a-z_0-9]+)\.([rgbaxyzw]{1,4})\b", self.common
        ):
            self.assertIn(field, self.lanes, "the shader reads an undeclared lane")
            letters = components.translate(swizzle)
            for letter in letters:
                position = "xyzw".index(letter)
                self.assertIn(
                    position,
                    self.lanes[field],
                    "the shader reads %s.%s, a lane no comment claims"
                    % (field, letter),
                )
                reads.add(self.lanes[field][position])
        self.assertEqual(
            reads,
            claimed,
            "read but unclaimed: %s / claimed but unread: %s"
            % (sorted(reads - claimed), sorted(claimed - reads)),
        )
        self.assertEqual(
            reads & {11, 15, 31}, set(), "a documented spare lane is in use"
        )

    def test_defaults_mirror_the_authored_parameter_spec(self):
        from atreeviewer.core import materials as core_materials

        self.assertEqual(sorted(MATERIAL_SLOTS), sorted(MATERIAL_DEFAULTS))
        expected = {}
        for spec in core_materials.PARAM_SPECS:
            if spec.kind == core_materials.COLOR:
                for position, value in enumerate(spec.default):
                    expected["%s.%d" % (spec.name, position)] = float(value)
            else:
                expected[spec.name] = float(spec.default)
        self.assertEqual(
            expected,
            dict(MATERIAL_DEFAULTS),
            "a parameter default drifted between core and the packed record",
        )
        for name, value in MATERIAL_DEFAULTS.items():
            spec = core_materials.PARAM_SPEC[name.partition(".")[0]]
            self.assertTrue(
                spec.minimum <= value <= spec.maximum,
                "%s defaults outside its authored range" % name,
            )

    def test_model_and_flag_codes_agree_with_the_shader(self):
        models = self.shader_constants("MODEL_")
        flags = self.shader_constants("FLAG_")
        self.assertEqual(MODEL_STANDARD, models["STANDARD"])
        self.assertEqual(MODEL_LEAVES, models["LEAVES"])
        self.assertEqual(MODEL_TRUNK, models["TRUNK"])
        self.assertEqual(FLAG_TWO_SIDED, flags["TWO_SIDED"])
        self.assertEqual(FLAG_BASE_COLOR_MAP, flags["BASE_COLOR_MAP"])
        self.assertEqual(FLAG_NORMAL_MAP, flags["NORMAL_MAP"])
        self.assertEqual(
            sorted(set(flags.values())), [1, 2, 4], "flag bits overlap"
        )
        from atreeviewer.core import materials as core_materials

        spelled = {"standard": "STANDARD", core_materials.MODEL_LEAVES: "LEAVES",
                   core_materials.MODEL_TRUNK: "TRUNK"}
        self.assertTrue(
            set(spelled) <= set(MODEL_CODES),
            "the packer lost one of the authored model names",
        )
        for name, code in MODEL_CODES.items():
            self.assertEqual(
                core_materials._clean_model(name),
                [model for model, constant in spelled.items()
                 if models[constant] == code][0],
                "the packer maps %s to a different model than core resolves" % name,
            )

    def test_packed_record_lands_where_the_shader_reads_it(self):
        from atreeviewer.core import materials as core_materials

        values = {
            name: round(0.05 + index * 0.01, 4)
            for name, index in MATERIAL_SLOTS.items()
        }
        block = pack_material(
            (0.2, 0.4, 0.6, 0.9), 0.3, 1, 1, two_sided=1, model="leaves", params=values
        )
        self.assertEqual(block.shape, (MATERIAL_FLOATS,))
        self.assertEqual(block.dtype, np.float32)
        self.assertEqual(block.nbytes, MATERIAL_SIZE)
        for name, index in MATERIAL_SLOTS.items():
            self.assertAlmostEqual(float(block[index]), values[name], places=5, msg=name)
        self.assertAlmostEqual(float(block[3]), 0.9, places=5, msg="opacity")
        self.assertAlmostEqual(float(block[MATERIAL_ALPHA_CLIP_INDEX]), 0.3, places=5)
        ints = block.view(np.uint32)
        self.assertEqual(
            int(ints[MATERIAL_FLAGS_INDEX]),
            FLAG_TWO_SIDED | FLAG_BASE_COLOR_MAP | FLAG_NORMAL_MAP,
        )
        self.assertEqual(int(ints[MATERIAL_MODEL_INDEX]), MODEL_LEAVES)
        self.assertEqual(float(block[11]), 0.0, "an unwritten control component was filled")
        self.assertEqual(float(block[15]), 0.0, "an unwritten control component was filled")
        self.assertEqual(float(block[31]), 0.0, "the spare lane is in use")
        self.assertEqual(np.count_nonzero(block[32:]), 0, "the reserved tail is written")

        silent = pack_material((1, 1, 1, 1), None, 0, 0)
        self.assertAlmostEqual(float(silent[MATERIAL_ALPHA_CLIP_INDEX]),
                              ALPHA_CLIP_UNSET, places=6)
        self.assertEqual(int(silent.view(np.uint32)[MATERIAL_MODEL_INDEX]), MODEL_STANDARD)
        for name, index in MATERIAL_SLOTS.items():
            self.assertAlmostEqual(
                float(silent[index]), MATERIAL_DEFAULTS[name], places=6, msg=name
            )
        # The nested spelling a resolved MaterialParams produces must reach the same
        # three floats as the flat one.
        nested = pack_material(
            (1, 1, 1, 1), 0.5, 0, 0,
            params={"base_color_controls": (0.7, 0.8, 0.9)},
        )
        self.assertEqual(
            [round(float(nested[i]), 5) for i in (8, 9, 10)], [0.7, 0.8, 0.9]
        )
        self.assertEqual(
            [round(float(nested[i]), 5) for i in (12, 13, 14)],
            [MATERIAL_DEFAULTS["translucency_controls.%d" % p] for p in range(3)],
        )
        for model in core_materials.MODELS:
            packed = pack_material((1, 1, 1, 1), 0.5, 0, 0, model=model)
            self.assertEqual(
                int(packed.view(np.uint32)[MATERIAL_MODEL_INDEX]),
                MODEL_CODES[model],
                "%s reaches the shader as another model" % model,
            )


class ColorFieldGateTest(unittest.TestCase):
    """The colour field is layout; whether it holds colours is a value.

    Format 5 gives a mesh representation and a voxel representation one attribute record
    read at one ``attribute_stride``, and that record names a colour field
    unconditionally, so the only thing entitled to answer "this asset has no colours" is
    the header flag. A renderer that asks the column instead gets two wrong readings from
    one shortcut: ``vertex_color`` paints the white fill the builder wrote, and -- with
    ``has_color`` down -- the opacity gate, the semantic blue lane and the voxel normal
    byte all stop working. All four shipped assets are exactly that case
    (``bHasVertexColors`` off), which is why the distinction has to be pinned here rather
    than left to whichever fixture happens to carry colours.

    Nothing here needs a device: ``build_vertex_block`` is where the decision is made, and
    the slot the answer lands in is read out of ``common.wgsl`` and out of
    ``vertex_attributes`` rather than remembered as a number.
    """

    @classmethod
    def setUpClass(cls):
        cls.common = renderer_module.read_source_file("common")

    def color_slot(self):
        """The vertex location the shader reads colour at, and its width in floats."""
        found = re.search(r"@location\((\d+)\)\s+color:\s*vec4<f32>", self.common)
        self.assertTrue(found, "common.wgsl reads no vec4 colour attribute")
        slot = int(found.group(1))
        attributes = vertex_attributes()
        self.assertEqual(
            attributes[slot]["offset"] % 16, 0,
            "the colour slot the shader names is not a 16 byte boundary of the block",
        )
        self.assertEqual(attributes[slot]["format"], "float32x4")
        return slot

    def test_a_filled_field_uploads_and_reports_no_data(self):
        slot = self.color_slot()
        fill = _fake.cube_geometry(representation_index=91, half=0.6, with_colors="fill")
        self.assertIsNotNone(fill.colors, "the fixture is the format 5 case")
        self.assertTrue(bool(np.all(fill.colors == 1.0)),
                        "the fill is what the builder writes: every byte 255")
        block, indices, meta = build_vertex_block(fill, has_vertex_colors=False)
        self.assertFalse(
            meta["has_color"],
            "the gate reported the builder's white fill as asset colour data, so every "
            "shader rule keyed off has_color would read a stream the asset never authored",
        )
        self.assertEqual(block.shape[1] * 4, VERTEX_STRIDE)
        self.assertEqual(
            block[:, slot * 4:slot * 4 + 4].tolist(),
            np.ones((block.shape[0], 4), np.float32).tolist(),
            "a field the gate calls filler stopped being uploaded, which changes the "
            "vertex layout -- the field is layout, the flag is a value",
        )
        self.assertEqual(indices.size, fill.indices.size)

    def test_the_flag_alone_turns_the_same_field_into_data(self):
        slot = self.color_slot()
        authored = _fake.cube_geometry(representation_index=92, half=0.6)
        authored.colors = np.ones((authored.colors.shape[0], 4), np.float32)
        block, _indices, meta = build_vertex_block(authored, has_vertex_colors=True)
        self.assertTrue(
            meta["has_color"],
            "an asset that declares colours lost them because the bytes happened to be "
            "uniform -- presence of the data was asked, not whether the asset declared it",
        )
        self.assertEqual(block[:, slot * 4:slot * 4 + 4].sum(), block.shape[0] * 4.0)

    def test_a_voxel_field_is_data_whatever_the_flag_says(self):
        voxels = _fake.brick_voxel_geometry(representation_index=93, lod_error=0.12)
        _block, _indices, meta = build_vertex_block(voxels, has_vertex_colors=False)
        self.assertTrue(
            meta["has_color"],
            "a voxel's colour column is rgb plus the normal byte in alpha, so the mesh "
            "flag cannot speak for it",
        )
        _block, _indices, default = build_vertex_block(voxels)
        self.assertEqual(meta["has_color"], default["has_color"])

    def test_an_absent_column_is_absent_even_when_the_flag_lies(self):
        bare = _fake.cube_geometry(representation_index=94, half=0.6, with_colors=False)
        self.assertIsNone(bare.colors, "no column at all")
        _block, _indices, meta = build_vertex_block(bare, has_vertex_colors=True)
        self.assertFalse(
            meta["has_color"],
            "the gate raised has_color for a geometry with nothing to read",
        )

    def test_without_the_flag_presence_is_all_the_answer_gets(self):
        """The fallback the loader has to know about: no flag, no opinion."""
        fill = _fake.cube_geometry(representation_index=95, half=0.6, with_colors="fill")
        _block, _indices, meta = build_vertex_block(fill)
        self.assertTrue(
            meta["has_color"],
            "with no flag named, the column's presence decides, which is the reading a "
            "builder intends -- so a caller that has the header has to pass it on",
        )


class _TimingResult(unittest.TextTestResult):
    """Per test wall clock, printed at the end."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timings = []
        self._started = 0.0

    def startTest(self, test):
        self._started = time.perf_counter()
        super().startTest(test)

    def addSuccess(self, test):
        self.timings.append((test.id().split(".")[-1], (time.perf_counter() - self._started) * 1000.0))
        super().addSuccess(test)

    def addFailure(self, test, err):
        self.timings.append((test.id().split(".")[-1], (time.perf_counter() - self._started) * 1000.0))
        super().addFailure(test, err)

    def addError(self, test, err):
        self.timings.append((test.id().split(".")[-1], (time.perf_counter() - self._started) * 1000.0))
        super().addError(test, err)


def main():
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    runner = unittest.TextTestRunner(verbosity=2, resultclass=_TimingResult)
    started = time.perf_counter()
    result = runner.run(suite)
    total = (time.perf_counter() - started) * 1000.0
    print("")
    print("=" * 68)
    print("%-46s %9s" % ("case", "ms"))
    for name, ms in getattr(result, "timings", []):
        print("%-46s %9.1f" % (name, ms))
    print("=" * 68)
    if _STATE.get("skip"):
        print("skipped: %s" % _STATE["skip"])
    info = _STATE.get("material_timing")
    if info:
        print("material decode %.1f ms, first render with map %.1f ms, vram %d bytes"
              % (info[0], info[1], info[2]["texture_bytes"]))
    print("total %.1f ms for %d tests" % (total, result.testsRun))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
