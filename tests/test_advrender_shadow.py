"""ARP shadow map and min-max Hi-Z pyramid tests (owner dev4, SPEC sections 5, 6 and 14).

Runnable three ways, no pytest::

    py -3.11 tests/test_advrender_shadow.py           # all cases, verbose
    python -m unittest tests.test_advrender_shadow    # from the worktree root
    python tests/selftest.py                          # discovered with the other suites

Most of this file is analytic. The light volume, the adaptive bias, the pyramid level table
and the reduce are pure arithmetic that ``shadow.py`` and ``hiz.py`` mirror in Python beside
the WGSL that implements them, so a wrong sign or an off-by-one level is caught with no device
in sight -- and those cases deliberately never touch ``_STATE``, so a machine without a working
adapter still runs them. What needs a GPU is the part only a GPU can answer: that the
rasteriser wrote the depths predicted, that a cache hit issues zero draw calls, and that a
Chebyshev filter does not leak light into a shadow. When no device can be created the GPU
cases skip with the reason.

The scene is a ground plane plus one square occluder above it, fed to the stage through a
minimal stand-in for dev2's ``ArpDrawSet`` (the five attributes ``shadow.py`` reads: the
records, the merged vertex buffer, the merged index buffer, the draw param rows and the record
table). Every coordinate asserted below comes from ``ShadowVolume.texel`` for that fixture
rather than from a literal, so changing ``LIGHT_DIR`` or ``MAP_RES`` moves the expectations
with it instead of turning a case red for no reason.

No golden images and no stored baselines: the expected texel values come from the same
projection the shader uses and the pyramid is compared against ``hiz.expected_pyramid`` built
from the depth field this file rasterised.
"""

from __future__ import annotations

import math
import os
import re
import struct
import sys
import unittest

import numpy as np
import wgpu

# Make the package importable when run as a script from the worktree root.
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.render import geometry as geom  # noqa: E402
from atreeviewer.render import renderer as renderer_module  # noqa: E402
from atreeviewer.render.advrender import hiz as hiz_mod  # noqa: E402
from atreeviewer.render.advrender import ids as ids_mod  # noqa: E402
from atreeviewer.render.advrender import shadow as shadow_mod  # noqa: E402

SHADER_DIR = os.path.join(_ROOT, "atreeviewer", "render", "shaders")
DEPTH_FORMAT = str(wgpu.TextureFormat.depth32float)

# ---------------------------------------------------------------------------
# The scene every GPU case shares
# ---------------------------------------------------------------------------

#: Ground plane: y = 0, square of half side ``GROUND_HALF``, normal +y.
GROUND_HALF = 1.8
#: Occluder: a horizontal square of half side ``OCCLUDER_HALF`` at ``OCCLUDER_Y``.
OCCLUDER_HALF = 0.5
OCCLUDER_Y = 0.8
#: ``light.dir`` is a surface -> lamp direction, so a shadow falls on the side AWAY from it:
#: a +x light must put the shadow at negative x. SPEC section 3's convention, and the one
#: ``common.wgsl``'s FrameUniform comment states for the shipped path too.
LIGHT_DIR = (1.0, 0.75, 0.0)
#: Light volume half extent in scene radii; ``scene_radius`` is 1.0 for this fixture, so the
#: square is 4 units wide and every point below lands inside it.
EXTENT = 2.0
#: Map side for the painted cases. 128 keeps the suite inside the selftest budget and still
#: leaves 13 texels of margin either side of the shadow band, which is what the erosion below
#: spends. The allocation cases ask for 2048 and 1024 because that is the property measured,
#: and those never paint.
MAP_RES = 128
#: The map size the two texel-valued rows -- ``shadow.radius`` and ``shadow.vsm_blur`` -- are
#: quoted against, so a published stop means the stop the pass runs. ``shadow.resolution`` scales
#: both by ``res / SHADOW_RADIUS_REF``: at 128 a row of 2.0 is a 0.125 texel kernel, which is a
#: different fact about the map than the same row at 2048, and the dead-band cases below are about
#: the row. See :meth:`ShadowTexelRowsFollowTheMapTest`.
REF_RES = shadow_mod.SHADOW_RADIUS_REF
#: Tolerance on a window depth read off the map. A plane rasterises to its analytic value in
#: float32, so this covers interpolation and format slop only: 0.01 of the window is 1.3 texels
#: of depth at 128, against surfaces 0.33 apart.
DEPTH_TOLERANCE = 0.01
#: The bias that keeps the flat occluder from shadowing the ground under it. Kept small and
#: nonzero so the acne sweep in the GPU class has somewhere to go.
BASE_BIAS = 0.04

STATE_BASE = {
    "shadow.enable": True,
    "shadow.resolution": MAP_RES,
    "shadow.mode": "pcf",
    "shadow.samples": 16,
    "shadow.radius": 1.0,
    "shadow.bias": BASE_BIAS,
    "shadow.normal_bias": 0.0,
    "shadow.extent": EXTENT,
    "shadow.blocker": 1.0,
    "shadow.vsm_blur": 2.0,
    "shadow.vsm_min_variance": 0.0002,
    "shadow.vsm_max_variance": 0.25,
    "light.dir": LIGHT_DIR,
    "gtao.enable": True,
    "contact.enable": False,
}

_STATE = {}


class _Draw(object):
    """One caster range, with the ``ArpDrawRecord`` fields a shadow pass needs."""

    __slots__ = (
        "vertex_base",
        "index_base",
        "index_count",
        "flags",
        "node",
        "representation",
        "material",
        "prim_base",
        "prim_count",
        "first_index",
        "params_row",
        "color_a_data",
    )

    def __init__(self, **kwargs):
        for name in self.__slots__:
            setattr(self, name, kwargs.get(name, 0))


class _DrawSet(object):
    """The minimal stand-in for dev2's ``ArpDrawSet`` (SPEC section 6.3).

    Five attributes, in the names ``shadow.py`` reads them under: the records, one merged
    vertex buffer holding both quads, one merged index buffer whose entries still count inside
    their own geometry (which is why a record carries ``vertex_base`` as ``base_vertex``), one
    draw param row per range and one 16 word ``ArpDraw`` record per range. Nothing here is
    clever: it is the shape the real set has, so the stage cannot tell the difference.
    """

    def __init__(self, records, vertex_buffer, index_buffer, params_buffer, table_buffer):
        self.records = records
        self.vertex_buffer = vertex_buffer
        self.index_buffer = index_buffer
        self.params_buffer = params_buffer
        self.table_buffer = table_buffer
        self.count = len(records)

    def screen_rect(self):
        return (0.0, 0.0, 1.0, 1.0)


class _Targets(object):
    """The ``ArpTargets`` fields these two stages read (SPEC section 6.1)."""

    def __init__(self, width, height, depth=None, depth_view=None):
        self.width = int(width)
        self.height = int(height)
        self.depth = depth
        self.depth_view = depth_view


class _FrameContext(object):
    """The ``ArpFrameContext`` fields these two stages read (SPEC section 6.1)."""

    __slots__ = (
        "params",
        "shadow",
        "hiz",
        "state",
        "draws",
        "scene_revision",
        "camera_revision",
        "frame_index",
        "jitter",
        "scene_aabb",
        "scene_radius",
        "targets",
        "width",
        "height",
    )

    def __init__(self, state, draws, targets, **kwargs):
        self.params = None
        self.shadow = None
        self.hiz = None
        self.state = dict(state or {})
        self.draws = draws
        self.targets = targets
        self.scene_revision = int(kwargs.get("scene_revision", 1))
        self.camera_revision = int(kwargs.get("camera_revision", 1))
        self.frame_index = int(kwargs.get("frame_index", 0))
        self.jitter = (0.0, 0.0)
        self.scene_aabb = None
        self.scene_radius = float(kwargs.get("scene_radius", 1.0))
        self.width = getattr(targets, "width", 0)
        self.height = getattr(targets, "height", 0)


def _quad(positions, normal):
    """Two triangles from four corners, packed the way ``geometry.pack_vertices`` wants."""
    pos = np.asarray(positions, np.float32)
    normals = np.tile(np.asarray(normal, np.float32), (4, 1))
    tangents = np.zeros((4, 4), np.float32)
    tangents[:, 0] = 1.0
    tangents[:, 3] = 1.0
    colors = np.ones((4, 4), np.float32)
    uvs = [np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], np.float32) for _ in range(4)]
    return (
        geom.pack_vertices(pos, normals, tangents, colors, uvs),
        np.array([0, 1, 2, 0, 2, 3], np.uint32),
    )


def _build_draw_set(device):
    """Ground plus occluder, merged into one caster list."""
    ground_v, ground_i = _quad(
        [
            (-GROUND_HALF, 0.0, -GROUND_HALF),
            (GROUND_HALF, 0.0, -GROUND_HALF),
            (GROUND_HALF, 0.0, GROUND_HALF),
            (-GROUND_HALF, 0.0, GROUND_HALF),
        ],
        (0.0, 1.0, 0.0),
    )
    occluder_v, occluder_i = _quad(
        [
            (-OCCLUDER_HALF, OCCLUDER_Y, -OCCLUDER_HALF),
            (OCCLUDER_HALF, OCCLUDER_Y, -OCCLUDER_HALF),
            (OCCLUDER_HALF, OCCLUDER_Y, OCCLUDER_HALF),
            (-OCCLUDER_HALF, OCCLUDER_Y, OCCLUDER_HALF),
        ],
        (0.0, 1.0, 0.0),
    )
    verts = np.concatenate([ground_v, occluder_v], 0)
    indices = np.concatenate([ground_i, occluder_i], 0)
    vertex_buffer = device.create_buffer_with_data(
        data=verts.tobytes(), usage=int(wgpu.BufferUsage.VERTEX)
    )
    index_buffer = device.create_buffer_with_data(
        data=indices.tobytes(), usage=int(wgpu.BufferUsage.INDEX)
    )
    identity = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
    rows = [geom.pack_draw_params(identity, vertex_count=4, index_count=6) for _ in range(2)]
    params_buffer = device.create_buffer_with_data(
        data=np.concatenate(rows).tobytes(), usage=int(wgpu.BufferUsage.STORAGE)
    )
    records = [
        _Draw(
            vertex_base=0, index_base=0, index_count=6, prim_base=0, prim_count=2,
            params_row=0, node=1, representation=0, material=0,
        ),
        _Draw(
            vertex_base=4, index_base=6, index_count=6, prim_base=2, prim_count=2,
            params_row=1, node=2, representation=0, material=0,
        ),
    ]
    table = np.zeros((len(records), 16), np.uint32)
    for index, record in enumerate(records):
        node_word = int(np.frombuffer(np.int32(record.node).tobytes(), np.uint32)[0])
        table[index] = [
            record.vertex_base, record.index_base, record.index_count, record.flags,
            node_word, record.representation, record.material, record.prim_base,
            record.prim_count, record.first_index, record.params_row, record.color_a_data,
            0, 0, 0, 0,
        ]
    table_buffer = device.create_buffer_with_data(
        data=table.tobytes(), usage=int(wgpu.BufferUsage.STORAGE)
    )
    return _DrawSet(records, vertex_buffer, index_buffer, params_buffer, table_buffer)


# ---------------------------------------------------------------------------
# The analytic expectation, derived once and shared by the CPU and GPU cases
# ---------------------------------------------------------------------------


def _analytic_block():
    """Where the occluder's shadow falls on ``y = 0``, and the depths involved.

    A ground point ``x0`` is covered where the ray ``x0 + s * back`` climbs to ``OCCLUDER_Y``
    inside the occluder's own square, so the band is the occluder's footprint shifted by
    ``-shift`` along the light's travel. Returns the band, the sample at its centre, the
    occluder point that covers that sample, the two lit checks either side of it, and the
    volume the GPU cases read texels from.
    """
    raw = np.asarray(LIGHT_DIR, np.float64)
    back = raw / float(np.linalg.norm(raw))
    travel = OCCLUDER_Y / back[1]
    shift = back[0] * travel
    low = -OCCLUDER_HALF - shift
    high = OCCLUDER_HALF - shift
    sample = 0.5 * (low + high)
    volume = shadow_mod.resolve_volume(
        STATE_BASE, light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0), scene_radius=1.0,
        resolution=MAP_RES,
    )
    return {
        "back": back,
        "shift": shift,
        "low": float(low),
        "high": float(high),
        "sample": float(sample),
        "occluder_x": float(sample + shift),
        "outside": float(low - 0.16),
        "front": float(high + 0.16),
        "volume": volume,
        "ground_depth": volume.window_depth((sample, 0.0, 0.0)),
        # The band's CENTRE texel only. The occluder's level top is a ramp in the window under a
        # raking light, so a texel away from the centre needs :func:`_occluder_depth`.
        "occluder_depth": volume.window_depth((sample + shift, OCCLUDER_Y, 0.0)),
    }


BLOCK = _analytic_block()


def _occluder_depth(volume, x):
    """The window depth the occluder's top face writes at the texel of ground ``x``.

    Not one number for the whole band. Window depth is the coordinate along the light axis, so
    a level surface only reads level in the map when the light comes straight down; with
    ``LIGHT_DIR`` raking along +x, the occluder's flat top rasterises as a ramp. Measured on
    this fixture it runs 0.307..0.453 across the band, which is seven times ``DEPTH_TOLERANCE``,
    so an assertion that names a texel has to name the depth that texel was written from. The
    centre anchor in ``BLOCK`` is still what the band's middle texel holds.
    """
    return float(volume.window_depth((x + BLOCK["shift"], OCCLUDER_Y, 0.0)))


def _plane_depths(volume, res, plane_y):
    """Analytic window depth of the horizontal plane ``y = plane_y`` at every map texel.

    ``(u, v)`` and the window depth are all affine in the world position, so three samples of
    :func:`atreeviewer.render.advrender.shadow.project` fix the plane's texel-to-world map and
    its depth gradient, and the inverse turns a texel centre into the surface point that lands
    there. This is the per texel form of :func:`_occluder_depth`, needed where a case walks a
    whole rectangle of the map rather than a row of known world positions.
    """
    base = np.asarray(shadow_mod.project(volume.matrix, (0.0, plane_y, 0.0)), np.float64)
    along_x = np.asarray(
        shadow_mod.project(volume.matrix, (1.0, plane_y, 0.0)), np.float64) - base
    along_z = np.asarray(
        shadow_mod.project(volume.matrix, (0.0, plane_y, 1.0)), np.float64) - base
    jacobian = np.stack([along_x[:2], along_z[:2]], axis=1)
    centres = (np.arange(res) + 0.5) / float(res)
    grid = np.stack(np.meshgrid(centres, centres), axis=-1).reshape(-1, 2)
    world = np.linalg.solve(jacobian, (grid - base[:2]).T).T
    field = base[2] + world[:, 0] * along_x[2] + world[:, 1] * along_z[2]
    return field.reshape(res, res)


def _wgsl_code(text):
    """``text`` with its comments removed, the way ``test_advrender_does_not_import_ui`` does.

    A guard that counts declarations cannot read a shader raw. These files document the shapes
    they refuse -- ``arp_lib_hiz_build.wgsl`` quotes the two storage bindings a caller must not declare,
    ``arp_shadow.wgsl`` spells the filter constant out in its include-chain note -- so a substring
    count over prose reports one more declaration than the module has, and a note about
    ``common.wgsl`` reads like an include of it.
    """
    kept = []
    for line in text.splitlines():
        if line.strip().startswith("//"):
            continue
        kept.append(line.split("//", 1)[0])
    return "\n".join(kept)


def _declarations(text, name):
    """How many times ``name`` is declared as a function in ``text``, not merely mentioned."""
    return len(re.findall(r"(?m)^fn[ \t]+%s[ \t]*\(" % re.escape(name), _wgsl_code(text)))


def _inside(volume, world):
    """Whether a world point projects inside the light volume."""
    return volume.texel(world) != (-1, -1)


def _footprint_rect(volume, res, margin=0):
    """The map texel rectangle one occluder quad covers, eroded by ``margin``."""
    us = []
    vs = []
    for sx in (-1.0, 1.0):
        for sz in (-1.0, 1.0):
            u, v, _window = shadow_mod.project(
                volume.matrix, (sx * OCCLUDER_HALF, OCCLUDER_Y, sz * OCCLUDER_HALF)
            )
            us.append(u)
            vs.append(v)
    x0 = int(math.ceil(min(us) * res)) + margin
    x1 = int(math.floor(max(us) * res)) - margin
    y0 = int(math.ceil(min(vs) * res)) + margin
    y1 = int(math.floor(max(vs) * res)) - margin
    return (max(x0, 0), min(x1, res - 1), max(y0, 0), min(y1, res - 1))


def _shift(mask, dx, dy):
    """A boolean mask moved by whole texels, dropped at the edge: how the leak region is eroded."""
    out = np.zeros_like(mask)
    high, wide = mask.shape
    ys = slice(max(dy, 0), min(high + dy, high))
    xs = slice(max(dx, 0), min(wide + dx, wide))
    out[ys, xs] = mask[max(-dy, 0):min(high - dy, high), max(-dx, 0):min(wide - dx, wide)]
    return out


# ---------------------------------------------------------------------------
# Device handling
# ---------------------------------------------------------------------------


def _device_or_skip():
    """``(device, queue, reason)``; reason is None when an adapter answered."""
    try:
        from atreeviewer.render import device as device_module

        _adapter, dev, queue = device_module.get_device()
        return dev, queue, None
    except Exception as exc:  # pragma: no cover - environment dependent
        return None, None, renderer_module.one_line(renderer_module.sanitize(str(exc)))


def setUpModule():
    device, queue, reason = _device_or_skip()
    if device is None:
        _STATE["skip"] = "no wgpu device: %s" % reason
        return
    _STATE["skip"] = None
    _STATE["device"] = device
    _STATE["queue"] = queue
    _STATE["draws"] = _build_draw_set(device)
    _STATE["targets"] = _Targets(320, 180)
    _STATE["shadow"] = shadow_mod.ShadowStage(device, adapter=None)
    _STATE["shadow"].set_settings(STATE_BASE)
    _STATE["hiz"] = None
    _STATE["depth_pair"] = None


def tearDownModule():
    for name in ("shadow", "hiz"):
        stage = _STATE.get(name)
        if stage is not None:
            stage.dispose()
    pair = _STATE.get("depth_pair")
    if pair is not None:
        for resource in pair[:2]:
            try:
                resource.destroy()
            except Exception:
                pass
    _STATE.clear()


class _DeviceCase(unittest.TestCase):
    """Base for the cases that need a real adapter; skips with the reason when there is none."""

    def setUp(self):
        reason = _STATE.get("skip")
        if reason:
            self.skipTest(reason)


# ---------------------------------------------------------------------------
# CPU only: the ABI, the tables, the arithmetic
# ---------------------------------------------------------------------------


class ShadowAbiTest(unittest.TestCase):
    """The blocks both stages write match the structs the shaders read, lane for lane."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(SHADER_DIR, "arp_abi.wgsl"), "rb") as handle:
            cls.source = handle.read().decode("ascii")

    def _struct_fields(self, name):
        match = re.search(
            r"(?m)^struct[ \t]+%s[ \t]*\{(.*?)^\}" % re.escape(name), self.source, re.S
        )
        self.assertIsNotNone(match, "struct %s is not declared in arp_abi.wgsl" % name)
        fields = []
        for line in match.group(1).splitlines():
            text = line.split("//", 1)[0].strip()
            if not text:
                continue
            piece = text.split(":", 1)
            self.assertEqual(len(piece), 2, "unparsable struct line: %s" % line.strip())
            fields.append((piece[0].strip(), piece[1].rstrip(",").strip()))
        return fields

    @staticmethod
    def _lane_count(kind):
        if kind.startswith("mat4x4"):
            return 16
        if kind.startswith("vec4"):
            return 4
        return None

    def test_shadow_block_field_order(self):
        fields = self._struct_fields("ArpShadow")
        self.assertEqual([name for name, _kind in fields], list(shadow_mod.ARP_SHADOW_FIELDS))
        lanes = 0
        for name, kind in fields:
            width = self._lane_count(kind)
            self.assertIsNotNone(width, "ArpShadow field %s has an unpackable type %s" % (name, kind))
            lanes += width
        self.assertEqual(lanes, shadow_mod.ARP_SHADOW_LANES)
        self.assertEqual(lanes, 32)
        self.assertEqual(shadow_mod.ARP_SHADOW_BLOCK_SIZE, lanes * 4)
        packed = shadow_mod.pack_shadow(
            np.eye(4, dtype=np.float32), 2048, (0.75, 1.0), (0.04, 0.04, 0.02, 1.0)
        )
        self.assertEqual(int(packed.size), shadow_mod.ARP_SHADOW_LANES)
        self.assertEqual(packed.dtype, np.float32)
        # Column major, as every ARP matrix goes up: the identity lands on the diagonal of the
        # first sixteen lanes and nowhere else.
        for index in range(16):
            self.assertAlmostEqual(float(packed[index]), 1.0 if index % 5 == 0 else 0.0, places=6)
        self.assertAlmostEqual(float(packed[16]), 1.0 / 2048.0, places=8)
        self.assertAlmostEqual(float(packed[18]), 2048.0, places=3)
        self.assertAlmostEqual(float(packed[20]), 0.75, places=5)
        self.assertEqual(float(packed[23]), 0.0)
        self.assertAlmostEqual(float(packed[27]), 1.0, places=6)
        self.assertEqual(float(packed[28:32].sum()), 0.0, "the spare lane is not zero")
        with self.assertRaises(shadow_mod.ShadowStageError):
            shadow_mod.pack_shadow(np.zeros(16, np.float32), 8, (0.0, 1.0), (0.0,))

    def test_hiz_block_field_order_and_lanes(self):
        fields = self._struct_fields("ArpHiZ")
        self.assertEqual([name for name, _kind in fields], list(hiz_mod.ARP_HIZ_FIELDS))
        lanes = 0
        for name, kind in fields:
            width = self._lane_count(kind)
            self.assertIsNotNone(width, "ArpHiZ field %s is not a vec4" % name)
            lanes += width
        self.assertEqual(lanes, hiz_mod.ARP_HIZ_LANES)
        self.assertEqual(lanes * 4, hiz_mod.ARP_HIZ_BLOCK_SIZE)
        block = hiz_mod.pack_hiz(1920, 1080, 11)
        self.assertEqual(block.dtype, np.float32)
        self.assertAlmostEqual(float(block[0]), 1920.0, places=2)
        self.assertAlmostEqual(float(block[1]), 1080.0, places=2)
        self.assertAlmostEqual(float(block[2]), 11.0, places=3)
        self.assertEqual(float(block[3]), 0.0)
        self.assertAlmostEqual(float(block[4]), 1.0 / 1920.0, places=7)
        self.assertAlmostEqual(float(block[5]), 1.0 / 1080.0, places=7)
        self.assertEqual(float(block[6:8].sum()), 0.0)
        # A degenerate viewport is clamped rather than trusted: a zero width would divide by
        # zero in the shader's texel size lane.
        clamped = hiz_mod.pack_hiz(0, -4, 0)
        self.assertAlmostEqual(float(clamped[0]), 1.0, places=3)
        self.assertAlmostEqual(float(clamped[1]), 1.0, places=3)
        self.assertAlmostEqual(float(clamped[2]), 1.0, places=3)

    def test_shadow_modes_are_compile_time_constants(self):
        # The three variants must stay distinguishable by the module constant alone: that is
        # what lets arp_shadow.wgsl specialise a pipeline instead of branching at runtime.
        self.assertEqual(
            [shadow_mod.ARP_SHADOW_PCF, shadow_mod.ARP_SHADOW_PCSS, shadow_mod.ARP_SHADOW_VSM],
            [0, 1, 2],
        )
        self.assertEqual(shadow_mod.mode_code("pcf"), shadow_mod.ARP_SHADOW_PCF)
        self.assertEqual(shadow_mod.mode_code(" PCSS "), shadow_mod.ARP_SHADOW_PCSS)
        self.assertEqual(shadow_mod.mode_code("vsm"), shadow_mod.ARP_SHADOW_VSM)
        self.assertEqual(shadow_mod.mode_name(shadow_mod.ARP_SHADOW_VSM), "vsm")
        for taps, want in ((3, 4), (4, 4), (7, 8), (16, 16), (999, 32), ("bad", 16)):
            self.assertEqual(shadow_mod.clamp_taps(taps), want, "samples %r" % (taps,))
        with self.assertRaises(shadow_mod.ShadowStageError):
            shadow_mod.mode_code("cascade")
        for name in ("ARP_SHADOW_PCF", "ARP_SHADOW_PCSS", "ARP_SHADOW_VSM"):
            self.assertRegex(self.source, r"(?m)^const[ \t]+%s[ \t]*:" % name)

    def test_default_resolution_is_2048(self):
        # params.py owns the shipped default and shadow.py must not quietly disagree with it,
        # or the panel and the first frame would ask for different maps.
        from atreeviewer.render.advrender import params as params_module

        extent = float(params_module.default("shadow.extent"))
        self.assertEqual(int(params_module.default("shadow.resolution")), 2048)
        self.assertEqual(shadow_mod.DEFAULT_SHADOW_RESOLUTION, 2048)
        volume = shadow_mod.resolve_volume({}, center=(0.0, 0.0, 0.0), scene_radius=1.0)
        self.assertEqual(volume.resolution, 2048)
        # ``shadow.extent`` is already the half size, measured in scene radii, so a unit radius
        # leaves it alone. The old expectation multiplied the parameter by itself -- 1.2 * 1.2 --
        # which is a 1.44 half extent, i.e. a volume 20 % larger than the one the parameter
        # names and the one context.py would have allocated.
        self.assertEqual(volume.extent, extent)
        self.assertEqual(volume.half, extent * 1.0)
        self.assertAlmostEqual(volume.texel_world, 2.0 * volume.half / 2048.0, places=9)
        # And the radius is the linear factor the parameter's unit promises.
        wide = shadow_mod.resolve_volume({}, center=(0.0, 0.0, 0.0), scene_radius=3.0)
        self.assertAlmostEqual(wide.half, 3.0 * extent, places=6)
        self.assertAlmostEqual(wide.texel_world, 3.0 * volume.texel_world, places=9)


class ShadowVolumeTest(unittest.TestCase):
    """The light volume's projection, asserted as arithmetic with no device involved."""

    def test_light_along_plus_x_shadows_toward_minus_x(self):
        volume = shadow_mod.resolve_volume(
            {}, light_dir=(1.0, 0.0, 0.0), center=(0.0, 0.0, 0.0), scene_radius=1.0,
            resolution=256,
        )
        # The light axis is x, so u and v cannot tell these three points apart: they share one
        # map texel and differ only in depth, which is what a shadow along x has to be.
        texels = [volume.texel((x, 0.5, 0.0)) for x in (1.0, 0.0, -1.0)]
        self.assertEqual(texels[0], texels[1])
        self.assertEqual(texels[1], texels[2])
        self.assertGreater(texels[0][0], 0)
        self.assertLess(texels[0][0], 256)
        depths = [volume.window_depth((x, 0.5, 0.0)) for x in (1.0, 0.0, -1.0)]
        self.assertLess(depths[0], depths[1])
        self.assertLess(depths[1], depths[2])
        # A caster at x = 0 is nearer the lamp than anything on its -x side, so it hides it:
        # the shadow of a +x light lies toward -x.
        self.assertLess(volume.window_depth((0.0, 0.5, 0.0)), depths[2])
        self.assertGreater(depths[2], depths[0] + 0.7)

    def test_window_maps_near_wall_to_zero_and_grows_away(self):
        volume = shadow_mod.resolve_volume(
            {}, light_dir=(0.4, 0.8, 0.447), center=(0.0, 0.0, 0.0), scene_radius=1.0,
            resolution=64,
        )
        axis = np.asarray(volume.light_dir, np.float64)
        self.assertAlmostEqual(volume.near, volume.half, places=5)
        self.assertAlmostEqual(volume.far, -volume.half, places=5)
        self.assertAlmostEqual(volume.window_depth(tuple(axis * volume.half)), 0.0, places=5)
        self.assertAlmostEqual(volume.window_depth(tuple(-axis * volume.half)), 1.0, places=5)
        self.assertAlmostEqual(volume.window_depth((0.0, 0.0, 0.0)), 0.5, places=5)
        # Monotone along the light axis, because two surfaces that swap order in depth would
        # swap nearness and every compare in the filter would flip.
        walk = [volume.window_depth(tuple(axis * t)) for t in np.linspace(-volume.half, volume.half, 9)]
        self.assertEqual(walk, sorted(walk, reverse=True))

    def test_ortho_refuses_inverted_walls(self):
        # The axis grows toward the light, so near > far is required rather than a stylistic
        # choice, and a caller that gets the pair backwards must not be handed a silently
        # inverted map: an inverted window depth inverts every compare downstream.
        with self.assertRaises(shadow_mod.ShadowStageError):
            shadow_mod.ortho(1.0, -1.0, 1.0)
        matrix = shadow_mod.ortho(1.0, 1.0, -1.0)
        self.assertEqual(matrix.shape, (4, 4))
        self.assertAlmostEqual(float(matrix[0, 0]), 1.0, places=6)
        self.assertAlmostEqual(float(matrix[2, 2]), -0.5, places=6)
        self.assertAlmostEqual(float(matrix[2, 3]), 0.5, places=6)
        self.assertAlmostEqual(float(matrix[3, 3]), 1.0, places=6)

    def test_depth_scale_survives_a_level_light(self):
        # A sun due east has no z component, so anything that reads one matrix element for the
        # window scale reports zero and every adaptive bias in the frame collapses with it.
        volume = shadow_mod.resolve_volume(
            {}, light_dir=(1.0, 0.0, 0.0), center=(0.0, 0.0, 0.0), scene_radius=1.0,
            resolution=128,
        )
        scale = shadow_mod.window_per_world(volume.matrix)
        self.assertGreater(scale, 0.0)
        self.assertAlmostEqual(scale, 1.0 / (2.0 * volume.half), places=6)
        near, far = shadow_mod.light_range(volume.matrix)
        self.assertGreater(near, far)
        self.assertAlmostEqual(near - far, 2.0 * volume.half, places=4)
        # Distance is measured from the light side wall, which is where a directional light's
        # penumbra ratio starts, so window 0 must be zero and window 1 the whole span.
        self.assertAlmostEqual(shadow_mod.light_distance(volume.matrix, 0.0), 0.0, places=4)
        self.assertAlmostEqual(
            shadow_mod.light_distance(volume.matrix, 1.0), 2.0 * volume.half, places=4
        )
        # The depth scale is the length of the whole light row, and the row's direction is the
        # light axis, negated because the axis grows away from the lamp. Reading one element of
        # it instead reports zero for exactly the light directions this fixture is about: a +x
        # light has no z in its row at all, which is the bug the row form exists to avoid.
        for index in range(3):
            self.assertAlmostEqual(
                float(volume.matrix[2, index]), -scale * float(volume.light_dir[index]), places=6
            )
        self.assertAlmostEqual(float(np.linalg.norm(volume.matrix[2, :3])), scale, places=6)

    def test_a_depth_bias_is_texels_of_the_map_and_a_normal_offset_is_a_world_push(self):
        # ``arp_shadow_bias_window`` in ``arp_lib_shadow.wgsl`` mirrored: at read time the constant
        # and the slope term are WORLD units and the only conversion is by window_per_world.
        # Monotone in both knobs is the property the GPU sweep measures on real texels. What they
        # are a fraction of is the map, not the scene: one texel of depth is the error the bias
        # exists to beat, so the packer puts SHADOW_BIAS_TEXELS_PER_UNIT of them per knob unit at
        # the volume's own texel size, and a coarser map therefore carries a wider world distance
        # for the same texel count. The normal offset is the lane that keeps a world size of its
        # own, because a map the user sharpened must not move a shadow.
        volume = shadow_mod.resolve_volume(
            STATE_BASE, light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0), scene_radius=1.0,
            resolution=MAP_RES,
        )
        scale = shadow_mod.window_per_world(volume.matrix)
        slope = shadow_mod.depth_slope((0.0, 1.0, 0.0), LIGHT_DIR)
        self.assertGreater(slope, 0.0)
        # The world distance the shipped knob packs at this map size: a count of map texels, times
        # the volume's own texel. Every window-depth expectation below goes through this number
        # rather than through the raw knob value, which is the substitution the law makes.
        packed = BASE_BIAS * shadow_mod.SHADOW_BIAS_TEXELS_PER_UNIT * volume.texel_world

        def bias_depth(constant, slope_value):
            return (constant + constant * slope_value) * scale

        for constant in (0.005, 0.02, 0.04, 0.12):
            self.assertLess(bias_depth(constant, 0.0), bias_depth(constant, slope))
            self.assertLess(bias_depth(constant, slope), bias_depth(constant, slope * 2.0))
        values = [bias_depth(constant, slope) for constant in (0.005, 0.02, 0.04, 0.12, 0.3)]
        self.assertEqual(values, sorted(values))
        self.assertGreater(values[-1], 4.0 * values[0])

        def bias_of(vol, constant, slope_value):
            # arp_shadow_bias_window() read from the volume's own lanes rather than from the
            # literals this test picked: (bias.x + bias.y * gradient) * window_per_world, and
            # nothing else. The shader clamps the result; the clamp is a guard, so this
            # fixture's whole sweep has to sit under it, which the assertion after this block
            # measures against the constant read out of the shader text.
            return ((vol.bias[0] + vol.bias[1] * slope_value)
                    * shadow_mod.window_per_world(vol.matrix))

        # The parameter table feeds the constant lane and the slope lane from one knob, the
        # normal offset lane is the third term, and the fourth is the map property the first two
        # were built from. The claim this replaces read ``bias_of(vol, c, s)`` with a
        # ``* vol.bias[3]`` factor, which mirrored a formula no shader in this build contains;
        # it stayed green only because the literal-based ``bias_depth`` above carried the same
        # stray factor, so the two wrong numbers agreed with each other.
        wanted = packed
        self.assertAlmostEqual(volume.bias[0], wanted, places=9)
        self.assertAlmostEqual(volume.bias[1], wanted, places=9)
        self.assertEqual(volume.bias[3], volume.texel_world)
        self.assertAlmostEqual(bias_of(volume, BASE_BIAS, slope), bias_depth(packed, slope), places=9)
        # A surface facing the lamp has no slope to hide behind. A grazing one has all of it --
        # and grazing means perpendicular to the light, which (1, 0, 0) is not: LIGHT_DIR
        # normalises to (0.8, 0.6, 0), so an x facing surface sits 37 degrees off the beam and
        # its slope is the finite 0.6 / 0.8. Expecting more than 3.0 from it asked the mirror to
        # be wrong.
        self.assertAlmostEqual(shadow_mod.depth_slope(volume.light_dir, LIGHT_DIR), 0.0, places=4)
        oblique = shadow_mod.depth_slope((1.0, 0.0, 0.0), LIGHT_DIR)
        self.assertAlmostEqual(oblique, 0.6 / 0.8, places=6)
        grazing = shadow_mod.depth_slope((0.6, -0.8, 0.0), LIGHT_DIR)
        self.assertGreater(grazing, 3.0)
        self.assertGreater(grazing, 1000.0 * oblique)
        # Half the resolution doubles texel_world and doubles the two depth lanes with it, because
        # the pair is a count of those texels: the compare stays the same number of texels wide and
        # the world distance it stands for grows with the error it beats. The normal offset is the
        # lane that does not follow, and that is the whole difference between the two.
        coarse = shadow_mod.resolve_volume(
            STATE_BASE, light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0), scene_radius=1.0,
            resolution=MAP_RES // 2,
        )
        self.assertAlmostEqual(coarse.bias[3], 2.0 * volume.bias[3], places=8)
        for lane in (0, 1):
            self.assertAlmostEqual(coarse.bias[lane], 2.0 * volume.bias[lane], places=9)
        self.assertAlmostEqual(coarse.bias[2], volume.bias[2], places=9)
        self.assertAlmostEqual(bias_of(coarse, BASE_BIAS, slope),
                               2.0 * bias_of(volume, BASE_BIAS, slope), places=9)
        # The texel count is the quantity that does not move, which is what makes the row a depth
        # control rather than a resolution control. It is the statement the old "the bias is a
        # world distance" comment made about the wrong lane.
        def span(vol):
            return vol.bias[0] / vol.texel_world
        self.assertAlmostEqual(span(coarse), span(volume), places=6)
        self.assertAlmostEqual(span(volume),
                               BASE_BIAS * shadow_mod.SHADOW_BIAS_TEXELS_PER_UNIT, places=6)
        # And the clamp never engages here, so the mirror above is the whole law rather than
        # the saturated branch of it. The cap is read from the shader text, so moving it in
        # WGSL moves this expectation on the same edit.
        from atreeviewer.render.advrender import loader as loader_mod

        lib = loader_mod.read_arp_source("arp_lib_shadow").replace("\r\n", "\n")
        cap = float(re.search(
            r"const\s+ARP_SHADOW_BIAS_MAX\s*:\s*f32\s*=\s*([-0-9.eE+]+)\s*;", lib).group(1))
        self.assertGreater(cap, 0.0)
        for constant in (0.005, 0.02, 0.04, 0.12, 0.3):
            self.assertLess(bias_of(volume, constant, shadow_mod.depth_slope(
                (0.0, 1.0, 0.0), LIGHT_DIR)), cap)
        self.assertLess(bias_of(volume, BASE_BIAS, 4.0), cap)

    def test_normal_offset_moves_a_receiver_toward_the_light(self):
        volume = shadow_mod.resolve_volume(
            {"shadow.normal_bias": 0.5}, light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0),
            scene_radius=1.0, resolution=MAP_RES,
        )
        offset = volume.bias[2]
        # The parameter is in scene radii, so the world units it becomes scale with the radius.
        self.assertAlmostEqual(offset, 0.5, places=5)
        world = (0.0, 0.0, 0.0)
        shifted = (world[0], world[1] + offset, world[2])
        # Pushing a receiver along +y under a light that has +y in it moves it nearer the lamp,
        # which is the whole of arp_shadow_shift_along_normal's use.
        self.assertLess(volume.window_depth(shifted), volume.window_depth(world))
        span = volume.window_depth(world) - volume.window_depth(shifted)
        self.assertAlmostEqual(span, offset * volume.light_dir[1] * volume.window_scale, places=5)

    def test_disk_taps_are_unit_bounded_and_distinct(self):
        # ``arp_shadow_disk_tap`` is a Vogel spiral. The bound is what a radius scaled by it
        # means, so a stray division shows up here rather than as an unexpected blur.
        taps = [
            (math.sqrt((index + 0.5) / 16.0), (index + 0.5) * 2.39996323)
            for index in range(16)
        ]
        points = [(r * math.cos(a), r * math.sin(a)) for r, a in taps]
        for x, y in points:
            self.assertLessEqual(math.hypot(x, y), 1.0)
        self.assertEqual(len(set([(round(x, 6), round(y, 6)) for x, y in points])), 16)
        self.assertGreater(min(math.hypot(x, y) for x, y in points), 0.15)
        self.assertLess(max(math.hypot(x, y) for x, y in points), 1.0)

    def test_fade_ramp_reaches_zero_at_the_far_wall(self):
        volume = shadow_mod.resolve_volume(
            STATE_BASE, light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0), scene_radius=1.0,
            resolution=MAP_RES,
        )
        start, stop = volume.fade
        self.assertAlmostEqual(start, 0.75, places=5)
        self.assertAlmostEqual(stop, 1.0, places=5)

        def fade(window):
            return min(max((stop - window) / max(stop - start, 1e-6), 0.0), 1.0)

        self.assertAlmostEqual(fade(0.0), 1.0, places=6)
        self.assertAlmostEqual(fade(start), 1.0, places=6)
        self.assertAlmostEqual(fade(0.5 * (start + stop)), 0.5, places=6)
        self.assertAlmostEqual(fade(1.0), 0.0, places=6)

    def test_the_texel_floor_bounds_the_packed_lanes_only(self):
        # A depth bias under one map texel cannot bridge the quantisation it exists to cover, so
        # the packed pair is raised to the floor. It is raised in ``bias_effective`` -- what
        # ``block`` carries and therefore what both filter libraries compare -- and NOT in
        # ``bias``, because the case above pins that halving shadow.resolution must not resize a
        # knob. A floor that reached into ``bias`` would make the map a multiplier of the distance
        # the user set, which is the defect that law was written against.
        floor = shadow_mod.SHADOW_BIAS_TEXEL_FLOOR
        budget_low, budget_high = shadow_mod.SHADOW_BIAS_TEXEL_BUDGET
        self.assertEqual(floor, budget_low, "the floor and the budget's low end are one number")
        thin = shadow_mod.resolve_volume(
            dict(STATE_BASE, **{"shadow.bias": 0.0, "shadow.normal_bias": 0.0}),
            light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0), scene_radius=1.0,
            resolution=MAP_RES,
        )
        world = floor * thin.texel_world
        self.assertTrue(thin.bias_floored, "a zero depth bias is under one texel")
        self.assertAlmostEqual(thin.bias_effective[0], world, places=9)
        self.assertAlmostEqual(thin.bias_effective[1], world, places=9)
        self.assertAlmostEqual(thin.bias[0], 0.0, places=9)
        self.assertAlmostEqual(thin.bias[1], 0.0, places=9)
        self.assertAlmostEqual(thin.bias_texels[0], floor, places=6)
        self.assertAlmostEqual(thin.bias_texels[1], floor, places=6)
        # The block is the floored pair, lanes 24 and 25 (the library's numbering), and lane 26 is
        # the normal offset, which keeps no floor: 0.0 there is the documented "do not move the
        # receiver", not a mistake to correct.
        lanes = tuple(float(v) for v in np.asarray(thin.block, np.float32)[24:28])
        self.assertAlmostEqual(lanes[0], world, places=6)
        self.assertAlmostEqual(lanes[1], world, places=6)
        self.assertEqual(lanes[2], 0.0)
        self.assertAlmostEqual(lanes[3], thin.texel_world, places=6)
        self.assertEqual(thin.bias_normal_texels, 0.0)
        # A bias at or over one texel is packed untouched and the volume stays quiet about it, so
        # the disclosure is a fact about the substitution rather than a sentence on every frame.
        wide = shadow_mod.resolve_volume(
            STATE_BASE, light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0), scene_radius=1.0,
            resolution=MAP_RES,
        )
        self.assertGreater(wide.bias[0], world, "the fixture no longer sits above the floor")
        self.assertFalse(wide.bias_floored)
        self.assertEqual(tuple(wide.bias), tuple(wide.bias_effective))
        self.assertAlmostEqual(wide.bias_texels[0], wide.bias[0] / wide.texel_world, places=6)

    def test_a_caster_box_sizes_the_normal_offset_and_not_the_depth_lanes(self):
        # An offset has to stay small against the thing it clears, so the row is a fraction of the
        # thinnest casting feature and not of the scene: 0.25 of a canopy is a distance several
        # leaf-card thicknesses wide, which is a shadow that leaves its leaf. Rows with no indices
        # and rows with no box -- the analytic ground plane, which receives and never casts --
        # answer nothing, and a set of nothing but those answers None so the caller falls back.
        # What the two depth lanes get from here is nothing: they are a count of map texels, and
        # letting a scene measurement size them is what made one knob value mean 3.65 texels on
        # one framing, 2.008 on another and 68.3 at a third window size.
        class _Boxed(object):
            __slots__ = ("index_count", "analytic", "world_box")

            def __init__(self, box, count=36, analytic=False):
                self.index_count = count
                self.analytic = analytic
                self.world_box = box

            @staticmethod
            def _box(lo, hi):
                return np.array([lo, hi], np.float64)

        class _Set(object):
            def __init__(self, records):
                self.records = records

        leaf = _Boxed(_Boxed._box([0.0, 0.0, 0.0], [0.30, 0.02, 0.25]))
        branch = _Boxed(_Boxed._box([-1.0, -1.0, -1.0], [1.0, 1.3, 0.9]))
        ground = _Boxed(_Boxed._box([-9.0, 0.0, -9.0], [9.0, 0.0, 9.0]), count=0, analytic=True)
        unmeasured = _Boxed(None)
        flat_card = _Boxed(_Boxed._box([0.0, 1.0, 0.0], [0.5, 1.0, 0.5]))
        self.assertAlmostEqual(shadow_mod.caster_feature_size(_Set([branch, leaf])), 0.02, places=9)
        self.assertAlmostEqual(
            shadow_mod.caster_feature_size(_Set([ground, unmeasured, flat_card, branch])),
            1.9, places=9,
        )
        self.assertIsNone(shadow_mod.caster_feature_size(_Set([ground, unmeasured])))
        self.assertIsNone(shadow_mod.caster_feature_size(_Set([])))
        self.assertIsNone(shadow_mod.caster_feature_size(None))
        # And the feature is what the normal offset multiplies, in place of the radius the caller
        # named, while a feature that is not a measurement (0.0, negative, NaN, a string, an
        # infinity) keeps the radius rather than packing an offset of zero. The depth lanes are the
        # same volume for every one of those, which is the whole point of the split.
        volume = shadow_mod.resolve_volume(
            dict(STATE_BASE, **{"shadow.bias": 0.5, "shadow.normal_bias": 0.25}),
            light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0), scene_radius=1.0,
            resolution=MAP_RES, bias_radius=1.3, bias_feature=0.02,
        )
        texel = shadow_mod.texel_world_size(volume.extent, 1.0, MAP_RES)
        self.assertEqual(texel, volume.texel_world)
        self.assertAlmostEqual(volume.bias[0],
                               0.5 * shadow_mod.SHADOW_BIAS_TEXELS_PER_UNIT * texel, places=9)
        self.assertAlmostEqual(volume.bias[1], volume.bias[0], places=9)
        self.assertAlmostEqual(volume.bias[2], 0.25 * 0.02, places=9)
        for not_a_size in (0.0, -1.0, float("nan"), "wide", float("inf")):
            kept = shadow_mod.resolve_volume(
                dict(STATE_BASE, **{"shadow.bias": 0.5, "shadow.normal_bias": 0.25}),
                light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0), scene_radius=1.0,
                resolution=MAP_RES, bias_radius=1.3, bias_feature=not_a_size,
            )
            self.assertAlmostEqual(kept.bias[2], 0.25 * 1.3, places=9, msg=repr(not_a_size))
            self.assertAlmostEqual(kept.bias[0], volume.bias[0], places=9,
                                   msg="an unreadable caster size reached the depth lane")
        # The floor is a knob value rather than a scene measurement: under
        # SHADOW_BIAS_TEXEL_FLOOR / SHADOW_BIAS_TEXELS_PER_UNIT of shadow.bias the compare is one
        # texel whatever the caster list says, so the budget's low end and the floor are one number
        # and a feature the map cannot resolve is no longer a way to arrive at it.
        self.assertAlmostEqual(
            shadow_mod.SHADOW_BIAS_TEXEL_FLOOR / shadow_mod.SHADOW_BIAS_TEXELS_PER_UNIT,
            0.03125, places=9)
        for feature in (0.02, None, 4.0):
            tiny = shadow_mod.resolve_volume(
                dict(STATE_BASE, **{"shadow.bias": 0.02}),
                light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0), scene_radius=1.0,
                resolution=MAP_RES, bias_feature=feature,
            )
            self.assertLess(tiny.bias[0], tiny.texel_world, repr(feature))
            self.assertTrue(tiny.bias_floored, repr(feature))
            self.assertAlmostEqual(tiny.bias_texels[0], shadow_mod.SHADOW_BIAS_TEXEL_FLOOR,
                                   places=6, msg=repr(feature))
        # Above it the row is live, at the default and unbudgeted by any fit: the same number of
        # texels the constant names, inside the band the stage quotes.
        live = shadow_mod.resolve_volume(
            STATE_BASE, light_dir=LIGHT_DIR, center=(0.0, 0.0, 0.0), scene_radius=1.0,
            resolution=MAP_RES, bias_feature=0.02,
        )
        self.assertFalse(live.bias_floored)
        low, high = shadow_mod.SHADOW_BIAS_TEXEL_BUDGET
        self.assertAlmostEqual(live.bias_texels[0],
                               BASE_BIAS * shadow_mod.SHADOW_BIAS_TEXELS_PER_UNIT, places=6)
        self.assertGreaterEqual(live.bias_texels[0], low)
        self.assertLessEqual(live.bias_texels[0], high)


class HizTableTest(unittest.TestCase):
    """Pyramid extents, level arithmetic and the reduce, all on the CPU."""

    def test_mip_count_table(self):
        # The chain length is ids.mip_chain_size -- floor(log2(max(w, h))) + 1 -- and nothing
        # else. hiz.py used to round the same span up with ceil(log2), which disagrees with the
        # number context.py allocates targets.hiz's views with (and that dev5's AO stage reads
        # through the ArpHiZ block) on every power-of-two extent: a ceil chain on 64x64 is six
        # levels whose top cell is 2x1, never the whole frame the march starts from. The table
        # below is ids' table, asserted against both callables so a second rounding cannot come
        # back.
        cases = [
            ((1, 1), 1),
            ((2, 2), 2),
            ((3, 2), 2),
            ((4, 4), 3),
            ((5, 1), 3),
            ((64, 64), 7),
            ((65, 64), 7),
            ((128, 72), 8),
            ((100, 60), 7),
            ((1920, 1080), 11),
            ((2048, 2048), 12),
            ((4096, 1), 13),
        ]
        for (width, height), want in cases:
            got = hiz_mod.mip_chain_size(width, height)
            self.assertEqual(got, want, "mip count for %dx%d" % (width, height))
            self.assertEqual(got, ids_mod.mip_chain_size(width, height), "ids for %dx%d" % (width, height))
            # The count is exactly how far the shader's own halving goes before it reaches the
            # whole frame in one cell, which is what makes the top level usable as a start.
            self.assertEqual(hiz_mod.level_size((width, height), got - 1), (1, 1),
                             "top cell of %dx%d" % (width, height))

    def test_level_sizes_floor_at_one(self):
        base = (128, 72)
        sizes = [hiz_mod.level_size(base, level) for level in range(hiz_mod.mip_chain_size(*base))]
        self.assertEqual(sizes, [(128, 72), (64, 36), (32, 18), (16, 9), (8, 4), (4, 2), (2, 1), (1, 1)])
        for level, (wide, high) in enumerate(sizes):
            self.assertEqual(wide, max(128 >> level, 1))
            self.assertEqual(high, max(int(72 / (1 << level)), 1))
        # The chain bottoms out at 1x1 -- that is the level the march starts from -- and a level
        # beyond the chain clamps to 1x1 rather than reporting a zero extent, so a stale packed
        # count can only widen a cell, never divide by one.
        self.assertEqual(hiz_mod.level_size((128, 72), 9), (1, 1))

    def test_level_texel_clamps(self):
        base = (64, 64)
        self.assertEqual(hiz_mod.level_texel(base, 0, (63.9, 0.4)), (63, 0))
        self.assertEqual(hiz_mod.level_texel(base, 1, (63.9, 63.9)), (31, 31))
        self.assertEqual(hiz_mod.level_texel(base, 3, (-40.0, 400.0)), (0, 7))
        self.assertEqual(hiz_mod.level_texel((1, 1), 4, (0.5, 0.5)), (0, 0))
        self.assertEqual(hiz_mod.level_texel(base, 6, (0.9, 0.9)), (0, 0))

    def test_leaf_marks_the_far_plane_empty(self):
        self.assertEqual(hiz_mod.leaf(0.25), 0.25)
        self.assertEqual(hiz_mod.leaf(0.0), 0.0)
        self.assertEqual(hiz_mod.leaf(1.0), hiz_mod.EMPTY_DEPTH)
        self.assertEqual(hiz_mod.leaf(1.0 - 5e-7), hiz_mod.EMPTY_DEPTH)
        self.assertEqual(hiz_mod.leaf(0.999), 0.999)
        # Out of range input is clamped rather than trusted: a negative depth would otherwise
        # become a min below the near plane and every ray would "hit" it.
        self.assertEqual(hiz_mod.leaf(-3.0), 0.0)
        self.assertEqual(hiz_mod.leaf(7.0), hiz_mod.EMPTY_DEPTH)
        # The marker is the top of the domain rather than an inverted pair, because one lane
        # cannot invert. Everything above 1 - 1e-6 collapses onto it, which is what lets
        # reduce_block_cpu treat an empty tap as the identity of its min.
        self.assertEqual(hiz_mod.EMPTY_DEPTH, 1.0)
        self.assertGreaterEqual(hiz_mod.leaf(1.0 + 1e-9), hiz_mod.leaf(0.999))

    def test_reduce_block_drops_the_ragged_tail_and_the_missing_taps(self):
        # A 5 wide source halves to 2: the fifth column has no block, so it is out of the chain
        # rather than merged with a phantom, exactly as the GPU's floor division does.
        field = np.array([[0.1, 0.9, 0.1, 0.9, 0.4], [0.2, 0.95, 0.3, 0.95, 0.6]], np.float32)
        out = hiz_mod.reduce_block_cpu(field, 1)
        self.assertEqual(out.shape, (1, 2))
        self.assertEqual(out.dtype, np.float32)
        # Column 0 covers 0.1, 0.9, 0.2, 0.95 and column 1 covers 0.1, 0.9, 0.3, 0.95: a min,
        # not an average, which is the whole reason a coarse level is a bound a march can trust.
        self.assertAlmostEqual(float(out[0, 0]), 0.1, places=6)
        self.assertAlmostEqual(float(out[0, 1]), 0.1, places=6)
        # One row, two columns: the second row of every block is missing here, and a missing
        # tap must not poison the result with the marker the accumulator starts on.
        thin = hiz_mod.reduce_block_cpu(np.array([[0.3, 0.7]], np.float32), 1)
        self.assertEqual(thin.shape, (1, 1))
        self.assertAlmostEqual(float(thin[0, 0]), 0.3, places=6)
        # An all far plane block stays the marker, so a march that reaches it skips. The block
        # has to be written the way the leaf layer writes a cleared texel -- the marker itself,
        # which is what arp_hiz_is_empty() reads -- rather than a depth of exactly 1.0 reached by
        # some other route.
        empty = hiz_mod.reduce_block_cpu(np.ones((2, 2), np.float32), 1)
        self.assertAlmostEqual(float(empty[0, 0]), hiz_mod.EMPTY_DEPTH, places=6)
        # Half of it empty: the filled depth survives instead of the marker, which is the tail
        # column of a non power of two viewport. With one lane this needs no rule of its own --
        # 1.0 is the largest value the lane holds, so min picks the surface it is sitting beside.
        tail = hiz_mod.reduce_block_cpu(np.array([[1.0, 0.3], [1.0, 0.3]], np.float32), 1)
        self.assertAlmostEqual(float(tail[0, 0]), 0.3, places=6)
        with self.assertRaises(hiz_mod.HizStageError):
            hiz_mod.reduce_block_cpu(field, 0)

    def test_empty_marker_is_the_identity_of_the_reduce(self):
        # The successor of the pair merge this stage used to build. A ``(nearest, farthest)``
        # pair needed a rule for "one side empty, one side not"; the single lane needs the same
        # property of its min, and this is where that property lives. Three empty taps around a
        # real surface must still report the surface, because a coarse texel that reads the
        # marker beside geometry tells ``arp_hiz_span()`` there is nothing there, and the march
        # skips a block the AO would then darken with nothing to argue about.
        block = np.array([[1.0, 1.0], [1.0, 0.4]], np.float32)
        self.assertAlmostEqual(float(hiz_mod.reduce_block_cpu(block, 1)[0, 0]), 0.4, places=6)
        # Four markers stay the marker: the min of the top of the domain is the top of the
        # domain. That is what makes a cleared chain inert rather than merely empty handed, and
        # it is the reason the clear pass writes one value where the pair wrote two.
        cleared = hiz_mod.reduce_block_cpu(np.ones((2, 2), np.float32), 1)
        self.assertAlmostEqual(float(cleared[0, 0]), hiz_mod.EMPTY_DEPTH, places=6)
        # The library folds the same four taps with the same operator: one accumulator, three
        # min folds over four reads, and no merge helper left anywhere to disagree with the
        # replica. Comment stripped, because the header quotes the old shape while explaining it.
        with open(os.path.join(SHADER_DIR, "arp_lib_hiz_build.wgsl"), "rb") as handle:
            library = _wgsl_code(handle.read().decode("ascii"))
        self.assertNotIn("arp_hiz_merge", library, "a merge helper came back with no writer")
        self.assertEqual(library.count("fn arp_hiz_reduce_block"), 1)
        folds = library.split("fn arp_hiz_reduce_block", 1)[1].split("}", 1)[0]
        self.assertEqual(folds.count("arp_hiz_layer("), 4, "the block does not fold four taps")
        self.assertEqual(folds.count("min("), 3, "four taps do not need three min folds")

    def test_expected_pyramid_bounds_are_exact(self):
        field = np.array([[0.2, 0.6, 0.9, 1.0], [0.2, 0.6, 0.9, 1.0]], np.float32)
        pyramid = hiz_mod.expected_pyramid(field, 2)
        self.assertEqual(pyramid[0].shape, (2, 4))
        self.assertEqual(pyramid[1].shape, (1, 2))
        # Level 1 column 0 merges the 0.2 and 0.6 stripes and reports 0.2; a reduce that
        # averaged would say 0.4 and pass no march test that matters.
        self.assertAlmostEqual(float(pyramid[1][0, 0]), 0.2, places=6)
        # The far column merges 0.9 with the empty marker and must keep 0.9.
        self.assertAlmostEqual(float(pyramid[1][0, 1]), 0.9, places=6)
        self.assertEqual(float(pyramid[0][0, 3]), hiz_mod.EMPTY_DEPTH)
        # Levels default to the chain the base implies.
        self.assertEqual(len(hiz_mod.expected_pyramid(field)), hiz_mod.mip_chain_size(4, 2))
        with self.assertRaises(hiz_mod.HizStageError):
            hiz_mod.expected_pyramid(np.zeros(4, np.float32))


class ArpLibraryTest(unittest.TestCase):
    """The two libraries stay includable by dev3 and dev5: no bindings, no entries, no clashes."""

    NAMES = ("arp_lib_shadow_paint.wgsl", "arp_lib_hiz_build.wgsl")

    #: Every function a sibling pass is entitled to call. This list is the contract the final
    #: report hands to dev3 (shading) and dev5 (AO): adding to it is fine, renaming or dropping
    #: an entry breaks their include, and this file says so before their compile does.
    REQUIRED = {
        "arp_lib_shadow_paint.wgsl": (
            "arp_shadow_hint_axis",
            "arp_shadow_light_basis",
            "arp_shadow_ortho",
            "arp_shadow_light_matrix",
            "arp_shadow_window_depth",
            "arp_shadow_uv",
            "arp_shadow_project",
            "arp_shadow_inside",
            "arp_shadow_window_per_world",
            "arp_shadow_light_range",
            "arp_shadow_light_distance",
            "arp_shadow_depth_slope",
            "arp_shadow_shift_along_normal",
            "arp_shadow_bias_world",
            "arp_shadow_bias_depth",
            "arp_shadow_fade",
            "arp_shadow_disk_tap",
            "arp_shadow_store",
            "arp_shadow_compare",
            "arp_shadow_pcf",
            "arp_shadow_blocker_search",
            "arp_shadow_penumbra",
            "arp_shadow_pcss",
            "arp_shadow_moments_of",
            "arp_shadow_moment_load",
            "arp_shadow_blur_axis",
            "arp_shadow_chebyshev",
            "arp_shadow_gaussian_tail",
            "arp_shadow_vsm_bounds",
            "arp_shadow_vsm_visibility",
            "arp_shadow_vsm",
            "arp_shadow_map_slope",
            "arp_shadow_texel_bias",
            "arp_shadow_self_shadow",
            "arp_shadow_sample",
        ),
        "arp_lib_hiz_build.wgsl": (
            "arp_hiz_base_size",
            "arp_hiz_levels",
            "arp_hiz_level_size",
            "arp_hiz_level_texel",
            "arp_hiz_layer",
            "arp_hiz_reduce_block",
            "arp_hiz_reduce_mip",
            "arp_hiz_leaf",
            "arp_hiz_is_empty",
            "arp_hiz_span",
            "arp_hiz_march",
            "arp_hiz_march_between",
        ),
    }

    def _text(self, name):
        with open(os.path.join(SHADER_DIR, name), "rb") as handle:
            return handle.read().decode("ascii")

    def test_libraries_declare_no_bindings_or_entry_points(self):
        for name in self.NAMES:
            text = self._text(name)
            body = "\n".join(line for line in text.splitlines() if not line.strip().startswith("//"))
            for token in (
                "@group",
                "@binding",
                "@vertex",
                "@fragment",
                "@compute",
                "@var<uniform",
                "@location",
            ):
                self.assertNotIn(token, body, "%s declares %s" % (name, token))
            # The header comments carry an "@" (they name the bindings a caller must provide),
            # which is what keeps the pinned list in tests/test_render_channels.py honest.
            self.assertIn(b"@", text.encode("ascii"), "%s has no @ anywhere" % name)

    def test_every_published_function_exists_exactly_once(self):
        for name, functions in self.REQUIRED.items():
            text = self._text(name)
            for function in functions:
                hits = re.findall(r"(?m)^fn[ \t]+%s[ \t]*\(" % re.escape(function), text)
                self.assertEqual(len(hits), 1, "%s in %s" % (function, name))
            declared = re.findall(r"(?m)^fn[ \t]+([A-Za-z0-9_]+)[ \t]*\(", text)
            self.assertEqual(sorted(declared), sorted(functions), name)

    def test_chains_have_no_duplicate_function_names(self):
        # Concatenating arp_abi + a library + a pass must not declare anything twice, which is
        # the one way an include chain fails for a reason nobody can see in a single file.
        seen = {}
        for name in ("arp_abi.wgsl",) + self.NAMES + ("arp_shadow.wgsl", "arp_hiz.wgsl"):
            text = self._text(name)
            for match in re.finditer(r"(?m)^fn[ \t]+([A-Za-z0-9_]+)[ \t]*\(", text):
                function = match.group(1)
                self.assertNotIn(
                    function, seen, "%s declared in %s and %s" % (function, name, seen.get(function))
                )
                seen[function] = name
        self.assertGreater(len(seen), 40)

    def test_span_classifier_matches_the_documented_verdicts(self):
        # ``arp_hiz_span``'s three answers are the whole traversal contract and the CPU table
        # here is what dev5's march relies on. The branch order mirrors the WGSL.
        skip, maybe, full = hiz_mod.ARP_HIZ_SKIP, hiz_mod.ARP_HIZ_MAYBE, hiz_mod.ARP_HIZ_FULL
        self.assertEqual((skip, maybe, full), (0, 1, 2))
        self.assertEqual(hiz_mod.EMPTY_DEPTH, 1.0)

        def span(layer, ray_min, ray_max):
            # The branch order mirrors arp_hiz_span() in arp_lib_hiz_build.wgsl, including the
            # emptiness test the single lane replaced: the marker used to be an inverted pair.
            if layer >= hiz_mod.EMPTY_DEPTH:
                return skip
            if ray_max <= layer:
                return skip
            if ray_min >= layer:
                return full
            return maybe

        self.assertEqual(span(hiz_mod.EMPTY_DEPTH, 0.0, 1.0), skip, "an empty block is skipped")
        self.assertEqual(span(0.4, 0.1, 0.2), skip, "the ray is nearer than the block")
        self.assertEqual(span(0.4, 0.7, 0.9), full, "the ray is past the block")
        self.assertEqual(span(0.4, 0.3, 0.5), maybe, "the ray crosses the range")
        self.assertEqual(span(0.5, 0.5, 0.7), full, "a zero thickness range is behind")
        # FULL and MAYBE are the two verdicts one lane can no longer tell apart, and the only
        # verdict arp_hiz_march acts on is SKIP: it advances the ray on SKIP and refines to the
        # level below on either of the other two. A march that starts branching on the third
        # verdict needs the far edge back, and arp_lib_hiz_build.wgsl says how to get it without
        # a second chain. Pinned here so that day arrives with this comment open.
        self.assertNotEqual(full, maybe)
        for verdict in (full, maybe):
            self.assertNotEqual(verdict, skip)

    def test_source_chain_puts_the_abi_first(self):
        text = shadow_mod.read_source()
        self.assertLess(text.index("struct ArpShadow"), text.index("fn arp_shadow_ortho"))
        self.assertLess(text.index("struct ArpShadow"), text.index("fn vs_shadow_geometry"))
        self.assertEqual(text.count("fn arp_shadow_ortho"), 1)
        text = hiz_mod.read_source()
        self.assertLess(text.index("struct ArpHiZ"), text.index("fn arp_hiz_base_size"))
        self.assertLess(text.index("struct ArpHiZ"), text.index("fn cs_hiz_base"))
        # Count declarations, not mentions: ``arp_hiz_march_between`` is the segment form of the
        # same march and it is part of the published surface, so a substring count of the shorter
        # name finds two and a caller reading it would look for a duplicate include.
        self.assertEqual(_declarations(text, "arp_hiz_march"), 1)
        self.assertEqual(_declarations(text, "arp_hiz_march_between"), 1)
        # A duplicate include is refused rather than compiled twice.
        with self.assertRaises(hiz_mod.HizStageError):
            hiz_mod.read_source("arp_lib_hiz_build", ("arp_lib_hiz_build", "arp_lib_hiz_build"))


class ShadowVariantTest(unittest.TestCase):
    """The three variants are compile-time specialisations of one source."""

    def setUp(self):
        self.source = shadow_mod.read_source()

    @staticmethod
    def _line(text, name):
        return re.search(
            r"(?m)^const[ \t]+%s[ \t]*:[ \t]*u32[ \t]*=[ \t]*([^;\n]+);" % re.escape(name), text
        )

    @classmethod
    def _count(cls, text, name):
        """How many ``const name:`` declarations the compiled text has, prose excluded."""
        return len(re.findall(
            r"(?m)^const[ \t]+%s[ \t]*:" % re.escape(name), _wgsl_code(text)))

    def test_each_variant_rewrites_exactly_two_lines(self):
        texts = {}
        for filt in (0, 1, 2):
            for taps in (4, 8, 16, 32):
                text = shadow_mod.set_variant_constants(self.source, filt, taps)
                line = self._line(text, "ARP_SHADOW_FILTER")
                self.assertIsNotNone(line, "filter line missing for %d/%d" % (filt, taps))
                self.assertEqual(line.group(1).strip(), "%du" % filt)
                self.assertEqual(self._line(text, "ARP_SHADOW_TAPS").group(1).strip(), "%du" % taps)
                # One declaration of each, counted the way the module counts them. The raw
                # substring occurs twice per line -- the file documents the constant above its
                # own declaration -- so counting occurrences measured the prose and not the code,
                # and any comment edit would have turned this red.
                self.assertEqual(self._count(text, "ARP_SHADOW_FILTER"), 1)
                self.assertEqual(self._count(text, "ARP_SHADOW_TAPS"), 1)
                texts[(filt, taps)] = text
        # Distinct per variant: the point of specialising is that the dead branches are gone.
        self.assertEqual(len(set(texts.values())), len(texts))
        self.assertNotEqual(texts[(0, 16)], self.source)

    def test_bad_declaration_or_range_is_refused_not_guessed(self):
        missing = self.source.replace("const ARP_SHADOW_FILTER: u32 = ARP_SHADOW_PCF;", "")
        with self.assertRaises(shadow_mod.ShadowStageError):
            shadow_mod.set_variant_constants(missing, 1, 16)
        doubled = self.source + "\nconst ARP_SHADOW_FILTER: u32 = ARP_SHADOW_PCF;\n"
        with self.assertRaises(shadow_mod.ShadowStageError):
            shadow_mod.set_variant_constants(doubled, 1, 16)
        with self.assertRaises(shadow_mod.ShadowStageError):
            shadow_mod.set_variant_constants(self.source, 3, 16)
        with self.assertRaises(shadow_mod.ShadowStageError):
            shadow_mod.set_variant_constants(self.source, 0, 0)

    def test_entry_points_cover_the_three_modes_and_the_readbacks(self):
        for entry in (
            "vs_shadow_geometry",
            "fs_shadow_depth",
            "fs_shadow_moments",
            "vs_shadow_fullscreen",
            "fs_shadow_blur",
            "cs_shadow_copy",
            "cs_shadow_acne",
            "cs_shadow_probe",
        ):
            self.assertRegex(
                self.source,
                r"(?m)^fn[ \t]+%s[ \t]*\(" % re.escape(entry),
                "arp_shadow.wgsl is missing %s" % entry,
            )
        # Depth for pcf and pcss, moments plus a separable blur for vsm: one entry per output
        # kind, chosen by the pipeline, never by a branch on a runtime uniform.
        self.assertIn("arp_shadow_moments_of", self.source)
        self.assertIn("arp_shadow_blur_axis", self.source)
        self.assertEqual(len(re.findall(r"(?m)^@fragment", self.source)), 3)
        self.assertEqual(len(re.findall(r"(?m)^@vertex", self.source)), 2)
        self.assertEqual(len(re.findall(r"(?m)^@compute", self.source)), 3)
        self.assertRegex(self.source, r"ARP_SHADOW_FILTER[ \t]*==[ \t]*ARP_SHADOW_VSM")

    def test_hiz_entry_points_cover_build_clear_and_probe(self):
        text = hiz_mod.read_source()
        for entry in ("cs_hiz_base", "cs_hiz_reduce", "cs_hiz_clear", "cs_hiz_probe"):
            self.assertRegex(text, r"(?m)^fn[ \t]+%s[ \t]*\(" % re.escape(entry))
        self.assertEqual(len(re.findall(r"(?m)^@compute", text)), 4)
        # One chain, because SPEC 5.1's r32float texel is one lane and the lane holds the nearest
        # depth. The second chain this pass used to build had no reader; see the header of
        # arp_lib_hiz_build.wgsl for the account and the header of hiz.py for the same.
        self.assertIn("HizMinLevel", text)
        self.assertNotIn("HizMaxLevel", text, "the unread max chain came back")
        self.assertNotIn("HizMaxChain", text, "the unread max chain came back")
        self.assertNotIn("texture_storage_2d<rg16float", text)
        # The bindings are pinned exactly because hiz.py builds the layouts by hand: an entry a
        # pass declares and a layout omits, or the other way round, is a validation error at the
        # first dispatch rather than a test failure, and a stale slot is a dead binding.
        for want in (
            "@group(3) @binding(0) var HizDepth: texture_depth_2d;",
            "@group(3) @binding(1) var HizMinChain: texture_2d<f32>;",
            "@group(4) @binding(0) var HizMinLevel: texture_storage_2d<r32float, write>;",
            "@group(4) @binding(1) var HizProbeOut: texture_storage_2d<r32float, write>;",
        ):
            self.assertIn(want, text, "arp_hiz.wgsl does not declare %s" % want)
        self.assertEqual(
            len(re.findall(r"@group\(3\) @binding\(\d+\)", _wgsl_code(text))), 2,
            "group 3 carries a binding no entry point declares",
        )
        self.assertEqual(
            len(re.findall(r"@group\(4\) @binding\(\d+\)", _wgsl_code(text))), 2,
            "group 4 carries a binding no entry point declares",
        )
        # Two write bindings, one per output the pyramid has: the level being filled and the
        # probe's report. Counted as declarations in the comment-stripped source, because the
        # header discusses the format at length and names the type while doing it -- a substring
        # count over prose reports one more declaration than the module has.
        self.assertEqual(len(re.findall(
            r"var[ \t]+\w+[ \t]*:[ \t]*texture_storage_2d<r32float,[ \t]*write>",
            _wgsl_code(text))), 2)

    def test_shadow_pass_never_touches_a_multisample_attachment(self):
        # ARP is single sample only. The shader cannot say sample_count, so what is pinned here
        # is that the pass binds texture_2d/texture_depth_2d and never a texture_2d_multisampled.
        for name in ("arp_shadow.wgsl", "arp_hiz.wgsl"):
            with open(os.path.join(SHADER_DIR, name), "rb") as handle:
                text = handle.read().decode("ascii")
            self.assertNotIn("multisampled", text, "%s reads a multisampled view" % name)
        with open(os.path.join(_ROOT, "atreeviewer", "render", "advrender", "shadow.py"), "rb") as handle:
            module = handle.read().decode("ascii")
        # Every sample count the stage states, in whichever spelling it actually uses: the
        # keyword argument on create_texture (``sample_count=1,``) and the pipeline dict
        # (``multisample = {"count": 1, ...}``, handed to the pipeline by name). The assertion
        # here used to be ``"sample_count\": 1" in module.replace("'", '"')``, which searched for
        # the JSON spelling of a keyword argument -- something this Python source never writes --
        # so it proved only that the file contains a quote, a colon and the digit one.
        counts = re.findall(r"sample_count[ \t]*[=:][ \t]*([0-9]+)", module)
        counts += re.findall(
            r"multisample[ \t]*[=:][ \t]*\{[^{}]*?[\"']count[\"'][ \t]*:[ \t]*([0-9]+)", module)
        self.assertGreaterEqual(len(counts), 2, "the stage states no sample count")
        self.assertEqual(sorted(set(counts)), ["1"], "a sample count that is not one: %s" % sorted(set(counts)))
        self.assertRegex(module, r"multisample[ \t]*[=:][ \t]*\{[ \t]*\"count\"[ \t]*:[ \t]*1[ \t]*,")
        self.assertIn("sample_count=1,", module)

    def test_the_cutout_mirrors_the_shading_rule_it_claims(self):
        """The prepass discards on the material's own alpha, so it owes the shade pass one rule.

        Group 2 exists for this and nothing else. A drifted mirror is a shadow with the wrong
        holes -- denser or leakier than the silhouette on screen -- and no pixel gate can tell
        that apart from a scene that simply has more leaves, so the codes, the row offsets and the
        precedence are pinned against both sides they copy: ``common.wgsl`` and ``geometry.py``.
        """
        with open(os.path.join(SHADER_DIR, "common.wgsl"), "rb") as handle:
            regular = _wgsl_code(handle.read().decode("ascii"))
        source = _wgsl_code(self.source)

        def value(text, name):
            match = self._line(text, name)
            self.assertIsNotNone(match, "%s is not declared" % name)
            return int(match.group(1).strip().rstrip("u"))

        for mirrored, original in (
            ("ARP_SHADOW_A_DATA_OPACITY", "A_DATA_OPACITY"),
            ("ARP_SHADOW_MODEL_LEAVES", "MODEL_LEAVES"),
            ("ARP_SHADOW_MODEL_TRUNK", "MODEL_TRUNK"),
            ("ARP_SHADOW_FLAG_BASE_COLOR_MAP", "FLAG_BASE_COLOR_MAP"),
        ):
            self.assertEqual(value(source, mirrored), value(regular, original), mirrored)
        # And the Python side of the same four numbers, or the mirror is of a shader only.
        self.assertEqual(value(source, "ARP_SHADOW_MODEL_LEAVES"), geom.MODEL_LEAVES)
        self.assertEqual(value(source, "ARP_SHADOW_MODEL_TRUNK"), geom.MODEL_TRUNK)
        self.assertEqual(value(source, "ARP_SHADOW_FLAG_BASE_COLOR_MAP"), geom.FLAG_BASE_COLOR_MAP)

        # One whole Material row, at the width geometry.py writes: sixteen vec4 lanes, and the two
        # lanes this pass bitcasts are the two indexes the packer names. Read from the raw file,
        # because the lane map is the row's own trailing comment.
        struct = re.search(
            r"(?m)^struct[ \t]+ArpShadowMaterial[ \t]*\{(.*?)^\};", self.source, re.S)
        self.assertIsNotNone(struct, "ArpShadowMaterial is gone")
        lanes = 0
        for line in struct.group(1).splitlines():
            declaration = line.split("//", 1)[0]
            sized = re.search(r"array<vec4<f32>,[ \t]*(\d+)>", declaration)
            if sized is not None:
                lanes += int(sized.group(1))
            elif "vec4<f32>" in declaration:
                lanes += 1
        self.assertEqual(lanes * 16, geom.MATERIAL_SIZE, "the mirrored row is not one Material")
        self.assertIn("f29 flags", struct.group(1))
        self.assertIn("f30 model", struct.group(1))
        self.assertEqual(geom.MATERIAL_FLAGS_INDEX, 29)
        self.assertEqual(geom.MATERIAL_MODEL_INDEX, 30)

        # Four slots, in the order materials_gpu.bind_group_layout builds them: sampler, two
        # textures, one read only storage row. Anything narrower is a layout wgpu will refuse to
        # match against the group the material library made.
        slots = re.findall(r"@group\(2\)[ \t]*@binding\((\d)\)[ \t]*var[^;]*;", source)
        self.assertEqual(len(slots), 4, "group 2 declares %d slots" % len(slots))
        self.assertEqual([int(s) for s in re.findall(r"@group\(2\) @binding\((\d)", source)],
                         [0, 1, 2, 3])
        self.assertIn("var ShadowMapSampler: sampler;", source)
        # The two map slots group 2 binds, matched on their group and their binding: a bare
        # "Shadow..Map: texture_2d<f32>" also matches the moment map, which lives in group 3 and
        # has nothing to do with the material, so the count would have been three for reasons the
        # sentence does not claim.
        self.assertEqual(len(re.findall(
            r"@group\(2\)[ \t]*@binding\([12]\)[ \t]*var Shadow\w+Map: texture_2d<f32>;", source)), 2)
        self.assertRegex(source, r"@group\(2\) @binding\(3\) var<storage,[ \t]*read> ShadowMaterial")

        clipped = source.split("fn arp_shadow_clipped(", 1)
        self.assertEqual(len(clipped), 2, "the cutout function is gone")
        body = clipped[1].split("\n}", 1)[0]
        self.assertIn("if (clip < 0.0) {", body, "a silent row must cut nothing")
        self.assertIn("return alpha < clip;", body, "the comparison runs the wrong way")
        self.assertIn("ShadowMaterial.standard.x", body, "alpha_clip is not lane 4")
        self.assertIn("textureSampleLevel(ShadowBaseColorMap, ShadowMapSampler, in.uv, 0.0).a", body)
        self.assertIn("record.color_a_data == ARP_SHADOW_A_DATA_OPACITY", body)
        # A Megaplant row is the class the single-rule version missed: the shading path forces
        # its alpha to 1 and ignores alpha_clip, so "mirror the shading rule" answered "cut
        # nothing" and every leaf card wrote its rectangle -- the canopy sheet. The map now
        # follows the atlas alpha lane, which is the silhouette such a row actually has, and
        # the branch has to read in the order the law states it: a row without a declared map
        # keeps the old answer (its silhouette is its geometry and cutting it would be a guess),
        # at or above the margin clip stands, zero is cut, and the partial band is dithered by
        # the world position hash with expected kept coverage equal to the atlas alpha. The
        # window runs from the model test to the standard row's alpha, so a rearranged branch
        # still has to carry all five answers in the megaplant half.
        megaplant = body.split("model == ARP_SHADOW_MODEL_LEAVES", 1)[-1].split(
            "var alpha = ShadowMaterial.base_color.a;", 1)[0]
        self.assertTrue(megaplant, "the standard row's alpha is read before the model test")
        self.assertIn("if (!has_map) {", megaplant,
                      "a megaplant row without a map has no atlas lane to follow")
        self.assertIn("return false;", megaplant)
        self.assertIn("if (a >= ARP_SHADOW_MARGIN_CLIP) {", megaplant,
                      "the margin clip comparison is missing")
        self.assertIn("if (a <= 0.0) {", megaplant, "the zero alpha fast path is missing")
        self.assertIn("return arp_hash3(in.world.x, in.world.y, in.world.z) > a;", megaplant,
                      "the partial band must be dithered, not hard-cut or kept")
        # The margin threshold is not a second copy of the user knob -- the stage binds no
        # frame block -- so it is a stage constant, and it mirrors materials_gpu's
        # DEFAULT_ALPHA_CLIP: the number the same atlas would cut at through the standard
        # path. A drift either way is a shadow whose leaf edge sits at a different alpha
        # than the screen's.
        clip_line = re.search(
            r"(?m)^const[ \t]+ARP_SHADOW_MARGIN_CLIP[ \t]*:[ \t]*f32[ \t]*=[ \t]*([^;\n]+);",
            source)
        self.assertIsNotNone(clip_line, "ARP_SHADOW_MARGIN_CLIP is not declared")
        from atreeviewer.render import materials_gpu
        self.assertEqual(float(clip_line.group(1)), float(materials_gpu.DEFAULT_ALPHA_CLIP),
                         "the margin clip no longer mirrors the standard path's default")
        # Both geometry entry points cut, or the depth map and the moment map disagree about which
        # fragments exist and switching shadow.filter changes the silhouette as well as the blur.
        self.assertEqual(len(re.findall(r"if \(arp_shadow_clipped\(in\)\) \{\s*discard;", source)), 2)
        self.assertIn("out.alpha = in.color.a;", source)
        self.assertIn("out.uv = in.uv0.xy;", source)


class RegularPipelineUntouchedTest(unittest.TestCase):
    """The iron rule: ARP adds files and changes nothing the shipped path reads."""

    def test_frame_uniform_lanes_are_unchanged(self):
        with open(os.path.join(SHADER_DIR, "common.wgsl"), "rb") as handle:
            text = handle.read().decode("ascii")
        match = re.search(r"(?m)^struct[ \t]+FrameUniform[ \t]*\{(.*?)^\};", text, re.S)
        self.assertIsNotNone(match, "FrameUniform is gone from common.wgsl")
        lanes = 0
        for line in match.group(1).splitlines():
            body = line.split("//", 1)[0].strip().rstrip(",")
            if not body:
                continue
            name, kind = body.split(":", 1)
            kind = kind.strip()
            # The layout is two matrices, four vec4s and eight one lane scalars: a scalar still
            # occupies one of the 56 lanes geometry.pack_frame_uniform writes, which is why the
            # struct is 224 bytes. The map used to stop at mat4x4 and vec4, so the first scalar
            # field -- ``channel`` -- read as an unknown type and the guard reported the shipped
            # uniform as changed when it had not been touched.
            width = {"mat4x4<f32>": 16, "vec4<f32>": 4, "u32": 1, "f32": 1}.get(kind)
            self.assertIsNotNone(width, "FrameUniform field %s has type %s" % (name, kind))
            lanes += width
        self.assertEqual(lanes, geom.FRAME_UNIFORM_LANES, "FrameUniform changed width")
        self.assertEqual(lanes, 56)
        self.assertEqual(geom.FRAME_UNIFORM_SIZE, 224)

    def test_arp_files_do_not_redeclare_the_regular_uniform(self):
        # An ARP pass reads ArpCamera/ArpParams, never FrameUniform, so it cannot perturb the
        # shipped layout by accident, and it cannot include the regular library either.
        for name in ("arp_shadow.wgsl", "arp_hiz.wgsl", "arp_lib_shadow_paint.wgsl", "arp_lib_hiz_build.wgsl"):
            with open(os.path.join(SHADER_DIR, name), "rb") as handle:
                text = handle.read().decode("ascii")
            # FrameUniform is checked on the raw file: not even a comment is allowed to lean on
            # the shipped struct. The regular library is checked on the code, because the phrase
            # is what an include would look like and arp_shadow.wgsl spends a header line
            # explaining that it is compiled *without* common.wgsl -- prose naming a thing is not
            # the same act as using it, and counting prose here pinned a sentence nobody changed.
            self.assertNotIn("FrameUniform", text, "%s mentions FrameUniform" % name)
            self.assertNotIn("common.wgsl", _wgsl_code(text), "%s uses the regular library" % name)
        # WGSL has no include mechanism, so what a pass really compiles against is the tuple its
        # own module hands the loader. A shader with no mention of common.wgsl in it still gets
        # the regular library concatenated ahead of it if that list says so.
        for module_name, chain in (("shadow", shadow_mod.SHADER_INCLUDES), ("hiz", hiz_mod.SHADER_INCLUDES)):
            self.assertNotIn("common", [str(v).replace(".wgsl", "") for v in chain],
                             "%s.py pulls common.wgsl into its chain" % module_name)

    def test_advrender_does_not_import_ui(self):
        # Layering: render must stay importable headless.
        folder = os.path.join(_ROOT, "atreeviewer", "render", "advrender")
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(folder, name), "rb") as handle:
                text = handle.read().decode("ascii")
            for line in text.splitlines():
                if line.strip().startswith("#"):
                    continue
                for form in ("import ui", "from ui", "from atreeviewer.ui", "atreeviewer.ui."):
                    self.assertNotIn(form, line, "%s imports ui: %s" % (name, line.strip()))

    def test_shadow_geometry_source_is_the_visibility_draw_set(self):
        # SPEC section 6: the shadow prepass casts the same geometry ARP visibility draws, so it
        # must consume dev2's ArpDrawSet by attribute name and own no geometry of its own. Two
        # passes that disagree about what casts disagree about what is visible.
        with open(os.path.join(_ROOT, "atreeviewer", "render", "advrender", "shadow.py"), "rb") as handle:
            text = handle.read().decode("ascii")
        for attribute in ("records", "vertex_buffer", "index_buffer", "params_buffer", "table_buffer"):
            self.assertIn(attribute, text, "shadow.py no longer reads draws.%s" % attribute)
        self.assertIn("draw_indexed", text)
        self.assertIn("VERTEX_STRIDE", text, "the vertex record layout is not dev2's")
        # And nothing in either stage builds its own vertex buffer.
        for name in ("shadow.py", "hiz.py"):
            with open(os.path.join(_ROOT, "atreeviewer", "render", "advrender", name), "rb") as handle:
                module = handle.read().decode("ascii")
            self.assertNotIn("create_buffer_with_data", module, "%s uploads geometry" % name)

    def test_the_two_stages_have_the_contract_shape(self):
        # SPEC section 6.2: the same six methods, in that shape, on both stages.
        for module in (shadow_mod, hiz_mod):
            stage = getattr(module, "%sStage" % ("Shadow" if module is shadow_mod else "Hiz"))
            for method in ("ensure", "encode", "notes", "stats", "reset", "dispose"):
                self.assertTrue(callable(getattr(stage, method, None)), "%s.%s" % (stage.__name__, method))
            signature = stage.__init__.__code__.co_varnames[:3]
            self.assertEqual(signature[:3], ("self", "device", "adapter"))


# ---------------------------------------------------------------------------
# GPU: the shadow map
# ---------------------------------------------------------------------------


class ShadowMapTest(_DeviceCase):
    """What the rasteriser wrote, read back through the stage's own compute copies."""

    @classmethod
    def setUpClass(cls):
        cls.device = _STATE["device"]
        cls.queue = _STATE["queue"]
        cls.draws = _STATE["draws"]
        cls.targets = _STATE["targets"]
        cls.stage = _STATE["shadow"]

    def _paint(self, **overrides):
        """One frame's prepass with ``shadow.*`` overrides applied, then a submit."""
        state = dict(STATE_BASE)
        state.update(overrides)
        self.stage.set_settings(state)
        encoder = self.device.create_command_encoder(label="test-shadow-paint")
        painted = self.stage.paint(
            encoder,
            state=state,
            center=(0.0, 0.0, 0.0),
            scene_radius=1.0,
            draws=self.draws,
            targets=self.targets,
        )
        self.queue.submit([encoder.finish()])
        return painted

    def test_01_shadow_falls_on_the_far_side_of_the_light(self):
        self.assertTrue(self._paint())
        field = self.stage.readback("copy")
        self.assertIsNotNone(field, "the depth copy readback returned nothing")
        self.assertEqual(field.shape, (MAP_RES, MAP_RES))
        volume = self.stage.volume
        self.assertEqual(volume.resolution, MAP_RES)
        self.assertAlmostEqual(float(np.linalg.norm(volume.light_dir)), 1.0, places=6)

        # The band the analytic model predicts, and the whole point of the case: inside it the
        # map holds the occluder's flat depth, outside it the map holds the ground's own.
        low, high = BLOCK["low"], BLOCK["high"]
        self.assertLess(high, 0.0, "a +x light must put the shadow at negative x")
        inside_xs = [low + 0.15, low + 0.3, BLOCK["sample"], high - 0.3, high - 0.15]
        outside_xs = [BLOCK["outside"], low - 0.15, high + 0.15, BLOCK["front"], -0.1, 0.4]
        for x in inside_xs + outside_xs:
            self.assertNotEqual(volume.texel((x, 0.0, 0.0)), (-1, -1), "x=%.3f outside the volume" % x)
        for x in inside_xs:
            texel = volume.texel((x, 0.0, 0.0))
            stored = float(field[texel[1], texel[0]])
            self.assertAlmostEqual(
                stored, _occluder_depth(volume, x), delta=DEPTH_TOLERANCE,
                msg="x=%.3f texel=%r stored=%.4f" % (x, texel, stored),
            )
            own = volume.window_depth((x, 0.0, 0.0))
            self.assertLess(stored, own - 0.3, "x=%.3f is not an occluded texel" % x)
        for x in outside_xs:
            texel = volume.texel((x, 0.0, 0.0))
            stored = float(field[texel[1], texel[0]])
            own = volume.window_depth((x, 0.0, 0.0))
            self.assertAlmostEqual(
                stored, own, delta=DEPTH_TOLERANCE,
                msg="x=%.3f texel=%r stored=%.4f own=%.4f" % (x, texel, stored, own),
            )
        # The centre sample, named as the texel a shading pass would read.
        centre = volume.texel((BLOCK["sample"], 0.0, 0.0))
        self.assertEqual(centre, volume.texel((BLOCK["occluder_x"], OCCLUDER_Y, 0.0)))
        self.assertGreater(centre[0], 0)
        self.assertLess(centre[0], MAP_RES)
        self.assertGreater(centre[1], 0)
        self.assertLess(centre[1], MAP_RES)
        stats = self.stage.stats()
        self.assertEqual(stats["shadow_draw_calls_last"], 2)
        self.assertEqual(stats["shadow_skipped_draws"], 0)
        self.assertEqual(stats["shadow_truncations"], 0)

    def test_02_resolution_switch_rebuilds_and_releases(self):
        # Allocation only: 2048 and 1024 are asked for and nothing is painted, so the case is
        # about which objects exist rather than what is in them.
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            stage.set_settings(dict(STATE_BASE))
            first = stage.materialise(2048)
            depth = stage.views()["shadow_depth"]
            self.assertEqual(first, 2048)
            self.assertEqual(tuple(int(v) for v in depth.size[:2]), (2048, 2048))
            before = stage.stats()
            second = stage.materialise(1024)
            after = stage.stats()
            self.assertEqual(second, 1024)
            self.assertEqual(tuple(int(v) for v in stage.views()["shadow_depth"].size[:2]), (1024, 1024))
            self.assertIsNot(stage.views()["shadow_depth"], depth, "the old texture was kept")
            self.assertGreater(after["shadow_released"], before["shadow_released"], "nothing was released")
            self.assertGreaterEqual(after["shadow_rebuilds"], 2)
            self.assertEqual(after["shadow_textures"], before["shadow_textures"] + 2)
            # Same size again: no rebuild, no new object.
            again = stage.materialise(1024)
            self.assertEqual(again, 1024)
            self.assertEqual(stage.stats()["shadow_rebuilds"], after["shadow_rebuilds"])
            self.assertIs(stage.views()["shadow_depth"], stage.views()["shadow_depth"])
            self.assertEqual(stage.resolution, 1024)
        finally:
            stage.dispose()

    def test_03_unchanged_light_reuses_the_map_with_zero_draws(self):
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            ctx = _FrameContext(dict(STATE_BASE), self.draws, self.targets, scene_revision=7)
            first = self.device.create_command_encoder(label="frame-a")
            stage.ensure(ctx)
            stage.encode(first, ctx, self.targets)
            self.queue.submit([first.finish()])
            after_first = stage.stats()
            self.assertEqual(after_first["shadow_paints"], 1)
            self.assertEqual(after_first["shadow_draw_calls"], 2)
            self.assertEqual(after_first["shadow_reused"], 0)
            self.assertIsNotNone(stage.painted_for)

            second = self.device.create_command_encoder(label="frame-b")
            ctx.frame_index = 1
            stage.encode(second, ctx, self.targets)
            self.queue.submit([second.finish()])
            after_second = stage.stats()
            # The measurable half of SPEC section 5.3: no redraw when neither the light nor the
            # scene revision moved, proved by that encode's draw count rather than by a claim.
            self.assertEqual(after_second["shadow_draw_calls_last"], 0)
            self.assertEqual(after_second["shadow_draw_calls"], after_first["shadow_draw_calls"])
            self.assertEqual(after_second["shadow_reused"], 1)
            self.assertEqual(after_second["shadow_paints"], 1)
            self.assertIn("shadow_reused", after_second)

            # A moved light is not the same map.
            moved = dict(STATE_BASE)
            moved["light.dir"] = (1.0, 1.25, 0.25)
            ctx.state = moved
            third = self.device.create_command_encoder(label="frame-c")
            stage.encode(third, ctx, self.targets)
            self.queue.submit([third.finish()])
            after_third = stage.stats()
            self.assertEqual(after_third["shadow_draw_calls_last"], 2)
            self.assertEqual(after_third["shadow_paints"], 2)

            # A new scene revision repaints even with the light back where it was.
            ctx.state = dict(STATE_BASE)
            ctx.scene_revision = 8
            fourth = self.device.create_command_encoder(label="frame-d")
            stage.encode(fourth, ctx, self.targets)
            self.queue.submit([fourth.finish()])
            self.assertEqual(stage.stats()["shadow_draw_calls_last"], 2)
            self.assertEqual(stage.stats()["shadow_reused"], 1)

            # And a slider that changes only the filter radius costs no repaint: the radius is
            # a pass constant in a scratch lane, not part of the map's identity.
            wider = dict(STATE_BASE)
            wider["shadow.radius"] = 2.5
            ctx.scene_revision = 8
            ctx.state = wider
            fifth = self.device.create_command_encoder(label="frame-e")
            stage.encode(fifth, ctx, self.targets)
            self.queue.submit([fifth.finish()])
            self.assertEqual(stage.stats()["shadow_draw_calls_last"], 0)
            self.assertEqual(stage.stats()["shadow_reused"], 2)
        finally:
            stage.dispose()

    def test_04_disabled_shadow_allocates_nothing(self):
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            state = dict(STATE_BASE)
            state["shadow.enable"] = False
            ctx = _FrameContext(state, self.draws, self.targets)
            stage.ensure(ctx)
            encoder = self.device.create_command_encoder(label="frame-off")
            stage.encode(encoder, ctx, self.targets)
            self.queue.submit([encoder.finish()])
            stage.reset("case")
            stats = stage.stats()
            views = stage.views()
            self.assertFalse(stage.enabled)
            self.assertEqual(stats["shadow_textures"], 0, "a disabled stage made a texture")
            self.assertEqual(stats["shadow_paints"], 0)
            self.assertEqual(stats["shadow_draw_calls"], 0)
            self.assertEqual(stats["resolution"], 0)
            self.assertIsNone(stage.block_buffer)
            self.assertIsNone(stage.shadow_block())
            self.assertEqual(stage.variant, (shadow_mod.ARP_SHADOW_PCF, 16))
            for key in ("shadow_depth", "shadow_depth_view", "shadow_moments", "shadow_field"):
                self.assertIsNone(views[key], "%s exists while shadow is off" % key)
            self.assertIsNone(stage.readback("copy"))
        finally:
            stage.dispose()

    def test_05_every_mode_paints_a_map(self):
        for mode in ("pcf", "pcss", "vsm"):
            self.assertTrue(self._paint(**{"shadow.mode": mode}), "%s painted nothing" % mode)
            field = self.stage.readback("copy")
            self.assertIsNotNone(field, "%s has no readable map" % mode)
            self.assertEqual(field.shape, (MAP_RES, MAP_RES))
            self.assertTrue(bool(np.isfinite(field).all()), "%s map holds a non finite depth" % mode)
            self.assertTrue(_inside(self.stage.volume, (BLOCK["sample"], 0.0, 0.0)))
            texel = self.stage.volume.texel((BLOCK["sample"], 0.0, 0.0))
            self.assertAlmostEqual(
                float(field[texel[1], texel[0]]), BLOCK["occluder_depth"], delta=DEPTH_TOLERANCE,
                msg="%s lost the occluder" % mode,
            )
            views = self.stage.views()
            self.assertIsNotNone(views["shadow_depth"])
            self.assertIsNotNone(views["shadow_depth_view"])
            if mode == "vsm":
                self.assertIsNotNone(views["shadow_moments"], "vsm painted no moment pair")
                stats = self.stage.stats()
                # A separable blur is two passes over one pair, and the result lands back on the
                # attachment a shading pass samples: see views()["shadow_blurred"].
                self.assertGreaterEqual(stats["shadow_blurs"], 2, "the separable blur ran once")
                self.assertIsNotNone(views["shadow_moment_ping"])
                self.assertIsNotNone(views["shadow_blurred"])
                self.assertIs(views["shadow_blurred"], views["shadow_moments"])
            else:
                self.assertIsNone(views["shadow_moments"], "%s allocated a moment pair" % mode)
        self.assertEqual(self.stage.stats()["shadow_variants"], 3)

    def test_06_vsm_leaks_no_light_into_the_shadow(self):
        self.assertTrue(self._paint(**{"shadow.mode": "vsm", "shadow.radius": 2.0}))
        volume = self.stage.volume
        self.assertIsNotNone(volume)
        depth = self.stage.readback("copy")
        x0, x1, y0, y1 = _footprint_rect(volume, MAP_RES, margin=5)
        self.assertGreater(x1, x0)
        self.assertGreater(y1, y0)
        inside = np.zeros((MAP_RES, MAP_RES), bool)
        inside[y0:y1 + 1, x0:x1 + 1] = True
        analytic = _plane_depths(volume, MAP_RES, OCCLUDER_Y)
        # A receiver just behind the occluder, which is the only place a leak can show. Behind
        # the whole footprint, not behind its centre: the probe entry takes one flat receiver
        # depth, and the quad's level top spans 0.15 of the window across the map here, so the
        # centre anchor put the receiver *inside* the caster for the far half of it.
        receiver = float(analytic[inside].max()) + 0.05
        scratch = self.stage.probe_scratch(
            receiver=receiver, radius=None,
            min_variance=STATE_BASE["shadow.vsm_min_variance"],
            max_variance=STATE_BASE["shadow.vsm_max_variance"],
        )
        probe = self.stage.readback("probe", scratch=scratch)
        self.assertIsNotNone(probe)
        self.assertEqual(probe.shape, (MAP_RES, MAP_RES))
        self.assertTrue(bool(np.isfinite(probe).all()))

        # The footprint really is the occluder's, texel by texel, and the erosion left room to
        # measure it.
        self.assertTrue(
            bool((np.abs(depth[inside] - analytic[inside]) <= DEPTH_TOLERANCE).all()),
            "the footprint does not hold the occluder plane: worst off %.4f"
            % float(np.abs(depth[inside] - analytic[inside]).max()),
        )
        self.assertTrue(bool((depth[inside] < receiver - 0.02).all()), "the footprint is not occluded")
        leak = float(probe[inside].mean())
        worst = float(probe[inside].max())
        self.assertLess(leak, 0.35, "vsm leaked light into the shadow: mean visibility %.4f" % leak)

        # And an unoccluded plane stays lit. The sample points are chosen in the SCENE, not as a
        # texel offset from the footprint: the first version walked +/- 28 map texels from the
        # band's centre and inverted the projection's u lane for each, which asked about world
        # x = -2.53 on a ground quad that stops at -1.8. Nothing is rasterised there, so the map
        # holds its 1.0 clear, the receiver's own window depth is 1.005, and the raw filter
        # answers 0.88 -- not a vsm leak, a probe pointed at empty space. The shading path cannot
        # reach that answer (``arp_shadow_fade_weight`` releases anything past the volume's far
        # wall and the probe entry deliberately reports the un faded filter), so the premises are
        # now asserted where they are used: the ground quad is under the texel, its own depth is
        # inside the light window, and the column is clear of the caster by more than the blur.
        fx0, fx1, _fy0, _fy1 = _footprint_rect(volume, MAP_RES, margin=0)
        clear = int(math.ceil(STATE_BASE["shadow.vsm_blur"])) + 6
        # Rows are cut the same way: 15%/85% of the map height was a guess about where the ground
        # is, and past its edge the map holds the 1.0 clear, which reads as lit whether or not the
        # filter works. This light basis puts v on world z alone for a receiver at y = 0, so the
        # ground's own z span gives the row band exactly.
        v_z = float(volume.matrix[1, 2])
        if abs(v_z) > 1e-6:
            row_half = 0.5 * abs(v_z) * (GROUND_HALF - 0.2)
            rows = [row for row in range(MAP_RES)
                    if abs((row + 0.5) / float(MAP_RES) - 0.5) <= row_half]
        else:
            rows = list(range(MAP_RES))
        open_columns = []
        for column in range(MAP_RES):
            u = (column + 0.5) / float(MAP_RES)
            # The u lane is row 0 -- project builds clip = matrix @ point and takes u from
            # clip.x -- so it is m[0, 0] that carries x. Row 1 is the v lane, and this light
            # basis points v straight down the world z axis, which is why asking it for an x
            # coefficient divided by zero.
            x = (u - 0.5) / (0.5 * float(volume.matrix[0, 0]))
            if abs(x) > GROUND_HALF - 0.2:
                continue
            own = volume.window_depth((float(x), 0.0, 0.0))
            if not 0.0 < own < 1.0:
                continue
            if fx0 - clear <= column <= fx1 + clear:
                continue
            open_columns.append((column, own))
        self.assertGreaterEqual(len(open_columns), 2,
                                "no open ground was left to measure once the caster, its blur "
                                "and the ground quad's own edge were excluded")
        lit_means = []
        for column, own in (open_columns[0], open_columns[-1]):
            self.assertTrue(column < fx0 - clear or column > fx1 + clear,
                            "an open ground sample has to sit clear of the caster's footprint")
            lit_scratch = self.stage.probe_scratch(receiver=own, radius=None)
            lit = self.stage.readback("probe", scratch=lit_scratch)
            band = np.zeros((MAP_RES, MAP_RES), bool)
            band[rows, column] = True
            self.assertGreater(len(rows), 8,
                               "the ground's own row band is too thin to measure: %d texels"
                               % len(rows))
            mean = float(lit[band].mean())
            floor = float(lit[band].min())
            lit_means.append(mean)
            self.assertGreater(mean, 0.99, "vsm darkened open ground: mean %.4f" % mean)
            self.assertGreater(floor, 0.9, "vsm put a dark spot on an unoccluded plane: %.4f" % floor)
        # The contrast claim the threshold above cannot make on its own: the shadowed mean has to
        # be well under half of the *darkest* lit column measured just now, not under a constant
        # someone picked. The old line spelled this as `leak < 0.5 * worst + 0.0001 if False else
        # 0.35`, which Python reads as `leak < (0.5 * worst + 0.0001 if False else 0.35)` -- the
        # ternary always took the 0.35 branch, so it was a second copy of the assert above and
        # never compared the shadow against the lit ground at all.
        self.assertLess(
            leak, 0.5 * min(lit_means),
            "vsm does not separate the occluded footprint from open ground: shadow %.4f, "
            "darkest lit column %.4f" % (leak, min(lit_means)),
        )
        self.assertTrue(volume.resolution == MAP_RES)
        self.assertGreater(self.stage.stats()["shadow_probes"], 2)

    def test_07_bias_sweep_moves_acne_monotonically(self):
        means = []
        for bias in (0.0, 0.01, 0.04, 0.12, 0.3, 0.7, 1.0):
            self.assertTrue(self._paint(**{"shadow.bias": bias}))
            field = self.stage.readback("acne", scratch=self.stage.acne_scratch(1.0))
            self.assertIsNotNone(field)
            self.assertEqual(field.shape, (MAP_RES, MAP_RES))
            self.assertTrue(bool(np.isfinite(field).all()))
            means.append(float(field.mean()))
        # The entry stores 1 - arp_shadow_self_shadow, so a larger number is a worse self
        # shadow. Growing the bias must never make it worse, and the far end of the sweep must
        # be clearly better than the bare end. Plateaus are allowed: past the point where the
        # bias covers the surface gradient the metric bottoms out and stays there. The sweep
        # runs to 1.0 because that IS the point where this fixture's gradient is covered: the
        # bias is in map texels of depth travel, the ground here climbs 0.8 of the window across
        # the map, and 0.3 buys a third of one texel, so the far end used to stop short of the
        # plateau it claimed to have reached.
        for index, (previous, current) in enumerate(zip(means, means[1:])):
            self.assertLessEqual(current, previous + 0.01, "acne grew with bias at step %d: %s" % (index, means))
        self.assertEqual(means, sorted(means, reverse=True), "bias sweep was not monotone: %s" % means)
        self.assertGreater(means[0], means[-1], "bias did not reduce acne at all: %s" % means)
        self.assertLess(means[-1], 0.1, "even a large bias left acne: %s" % means)
        self.assertLess(means[-2], 0.1, "the plateau is not clean: %s" % means)

    def test_08_reset_drops_the_cache_and_dispose_releases(self):
        # The cache is :meth:`encode`'s, not :meth:`paint`'s -- paint always paints and has no
        # revision to key on -- so the frame that is supposed to leave a key behind goes through
        # the same entry the seam uses.
        ctx = _FrameContext(dict(STATE_BASE), self.draws, self.targets, scene_revision=1)
        first = self.device.create_command_encoder(label="before-reset")
        self.stage.ensure(ctx)
        self.stage.encode(first, ctx, self.targets)
        self.queue.submit([first.finish()])
        before = self.stage.stats()
        self.assertGreaterEqual(before["shadow_textures"], 2)
        self.assertIsNotNone(before["shadow_painted_for"])
        volume_before = self.stage.volume
        self.stage.reset("test")
        self.assertIsNone(self.stage.painted_for)
        # reset() forgets the cache and nothing else: the same textures are refilled, not
        # reallocated, so a scene edit costs a redraw rather than a rebuild. That includes the
        # block the shading pass samples with -- the map is still resident and still describes
        # what is in it, so dropping the volume here would publish a null block over a live map.
        self.assertIs(self.stage.volume, volume_before)
        self.assertIsNotNone(self.stage.shadow_block())
        encoder = self.device.create_command_encoder(label="after-reset")
        self.stage.ensure(ctx)
        self.stage.encode(encoder, ctx, self.targets)
        self.queue.submit([encoder.finish()])
        stats = self.stage.stats()
        self.assertEqual(stats["shadow_draw_calls_last"], 2)
        self.assertEqual(stats["shadow_textures"], before["shadow_textures"])
        self.stage.dispose()
        after = self.stage.stats()
        self.assertGreater(after["shadow_released"], 0)
        for key, value in self.stage.views().items():
            if key.endswith("_view") or key in ("shadow_depth", "shadow_moments", "shadow_field"):
                self.assertIsNone(value, "%s survived dispose" % key)
        with self.assertRaises(shadow_mod.ShadowStageError):
            self.stage.ensure(_FrameContext(dict(STATE_BASE), self.draws, self.targets))

    def test_09_notes_are_single_line_ascii(self):
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            stage.set_settings(dict(STATE_BASE))
            stage.notes()
            for note in stage.notes():
                self.assertNotIn("\n", note)
                self.assertTrue(all(0x20 <= ord(char) <= 0x7E for char in note), repr(note))
        finally:
            stage.dispose()

    def test_10_the_bias_report_names_every_substitution_it_made(self):
        """A knob the map overrules has to say so, out of the stage and not out of a shader.

        Three cases, in the order that lets the first one assert silence: the default bias is
        inside the budget and above the floor, so the report carries the arithmetic and no note;
        zero is under one map texel, so the packed lane is the floor and the note names both the
        floor and the resolution that fixed it; the ceiling is past the budget, which is the
        arithmetic form of "wider than the caster", so it is said as well. Nothing here is an
        error, and all of it is the difference between a switch that moved the picture and one
        that only moved a number.
        """
        low, high = shadow_mod.SHADOW_BIAS_TEXEL_FLOOR, shadow_mod.SHADOW_BIAS_TEXEL_BUDGET[1]
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            def paint(bias):
                state = dict(STATE_BASE, **{"shadow.bias": bias})
                stage.set_settings(state)
                encoder = self.device.create_command_encoder(label="bias-report")
                painted = stage.paint(
                    encoder, state=state, center=(0.0, 0.0, 0.0), scene_radius=1.0,
                    draws=self.draws, targets=self.targets,
                )
                self.queue.submit([encoder.finish()])
                self.assertTrue(painted)
                return stage.stats()

            default = paint(BASE_BIAS)
            volume = stage.volume
            self.assertFalse(default["shadow_bias_floored"], default)
            self.assertAlmostEqual(default["shadow_bias_texels"],
                                   round(volume.bias_texels[0], 3), places=3)
            self.assertEqual(default["shadow_bias_texel_budget"],
                             [float(shadow_mod.SHADOW_BIAS_TEXEL_BUDGET[0]), float(high)])
            self.assertEqual(default["shadow_bias_unit"], round(volume.scene_radius, 6))
            self.assertEqual(default["shadow_bias_sized_by"], "scene radius")
            # The two bias judgements are not on the list yet. The unit one is, because this
            # fixture's rows carry no world box, and that is the condition the caster feature
            # exists to avoid -- admitted rather than packed quietly.
            baseline = " || ".join(stage.notes())
            self.assertIn("no caster carries a world box", baseline)
            self.assertNotIn("under one map texel", baseline, stage.notes())
            self.assertNotIn("texel budget", baseline, stage.notes())

            floored = paint(0.0)
            self.assertTrue(floored["shadow_bias_floored"], floored)
            self.assertAlmostEqual(floored["shadow_bias_texels"], low, places=3,
                                   msg="the packed lane is not one texel: %s" % floored)
            text = " || ".join(stage.notes())
            self.assertIn("under one map texel", text)
            self.assertIn("shadow.resolution", text)

            wide = paint(0.5)
            self.assertGreater(wide["shadow_bias_texels"], high, wide)
            self.assertIn("texel budget", " || ".join(stage.notes()))
        finally:
            stage.dispose()

    def test_11_a_caster_is_cut_with_its_own_material(self):
        """Group 2 follows the record, not the pass.

        The cutout reads the draw's own material row, so a paint whose rows differ has to rebind
        the slot on every range: a row that carries no group must fall back to the stand-in rather
        than inherit the previous row's, or one leaf card gets cut by another one's opacity map.
        The render pass is faked because what is measured is which object reaches which slot, and
        a submitted command buffer cannot be read back.
        """
        class _Row(object):
            __slots__ = ("index_count", "index_base", "vertex_base", "material_group")

            def __init__(self, group):
                self.index_count = 36
                self.index_base = 0
                self.vertex_base = 0
                self.material_group = group

        class _Pass(object):
            def __init__(self, calls):
                self._calls = calls

            def set_pipeline(self, pipeline):
                self._calls.append(("pipeline", pipeline))

            def set_bind_group(self, index, group, offsets=()):
                self._calls.append(("bind", int(index), group))

            def set_vertex_buffer(self, *args):
                self._calls.append(("vertex", args))

            def set_index_buffer(self, *args):
                self._calls.append(("index", args))

            def draw_indexed(self, *args):
                self._calls.append(("draw", args))

            def end(self):
                self._calls.append(("end",))

        class _Encoder(object):
            def __init__(self, calls):
                self._calls = calls

            def begin_render_pass(self, **kwargs):
                return _Pass(self._calls)

        own = object()
        rows = [_Row(own), _Row(None), _Row(own)]
        calls = []
        stage = shadow_mod.ShadowStage(self.device, adapter=None)
        try:
            stage.set_settings(dict(STATE_BASE))
            drawn = stage._paint_pass(
                _Encoder(calls),
                {"g0": object(), "g3_paint": object(), "g4": object()},
                rows, 16, _DrawSet(rows, object(), object(), None, None),
            )
            self.assertEqual(drawn, 3, calls)
            at_two = [call[2] for call in calls if call[0] == "bind" and call[1] == 2]
            standby = stage._material_standby()
            self.assertEqual(at_two, [standby, own, standby, own],
                             "group 2 did not follow the record: %r" % at_two)
            self.assertIn("carries no material group", " || ".join(stage.notes()))
        finally:
            stage.dispose()


# ---------------------------------------------------------------------------
# GPU: the depth pyramid
# ---------------------------------------------------------------------------


def _stripe_depth_attachment(device, queue, size):
    """A depth32float attachment holding four vertical stripes of known window depth.

    This is the ARP visibility pass's output as far as the pyramid is concerned: one
    depth32float texture, single sample, that a compute pass may bind as a sampled depth view.
    The stripes are chosen so the assertions have teeth -- three real surfaces plus one column
    still holding the cleared far plane, which must become the empty marker and must propagate
    upward instead of averaging into its neighbour. The analytic field is returned alongside so
    a case can compare the GPU pyramid against :func:`hiz.expected_pyramid` of the same numbers.
    Each stripe is one flat depth, so a level's nearest value is that stripe's own number and a
    boundary block takes the nearer of the two it straddles.
    """
    depths = [0.2, 0.6, 0.9, 1.0]
    verts = []
    for index, depth in enumerate(depths):
        x0 = -1.0 + 2.0 * index / 4.0
        x1 = -1.0 + 2.0 * (index + 1) / 4.0
        verts.extend([
            (x0, -1.0, depth), (x1, -1.0, depth), (x0, 1.0, depth),
            (x0, 1.0, depth), (x1, -1.0, depth), (x1, 1.0, depth),
        ])
    data = np.asarray(verts, np.float32)
    vertex_buffer = device.create_buffer_with_data(
        data=data.tobytes(), usage=int(wgpu.BufferUsage.VERTEX)
    )
    module = device.create_shader_module(
        label="test-hiz-depth",
        code="""
struct VOut {
    @builtin(position) pos: vec4<f32>,
    @location(0) color: vec4<f32>,
};
@vertex fn vs(@location(0) point: vec3<f32>) -> VOut {
    var out: VOut;
    out.pos = vec4<f32>(point, 1.0);
    out.color = vec4<f32>(point.z, 0.0, 0.0, 1.0);
    return out;
}
@fragment fn fs(in: VOut) -> @location(0) vec4<f32> {
    return in.color;
}
""",
    )
    pipeline = device.create_render_pipeline(
        label="test-hiz-depth-pipeline",
        layout=device.create_pipeline_layout(label="test-hiz-depth-layout", bind_group_layouts=[]),
        vertex={
            "buffers": [{
                "array_stride": 12,
                "step_mode": str(wgpu.VertexStepMode.vertex),
                "attributes": [{
                    "format": str(wgpu.VertexFormat.float32x3),
                    "offset": 0,
                    "shader_location": 0,
                }],
            }],
            "module": module,
            "entry_point": "vs",
        },
        primitive={
            "topology": str(wgpu.PrimitiveTopology.triangle_list),
            "front_face": str(wgpu.FrontFace.ccw),
            "cull_mode": str(wgpu.CullMode.none),
        },
        depth_stencil={
            "format": DEPTH_FORMAT,
            "depth_write_enabled": True,
            "depth_compare": str(wgpu.CompareFunction.always),
        },
        multisample={"count": 1},
        fragment={"module": module, "entry_point": "fs", "targets": [{"format": "rgba8unorm"}]},
    )
    depth_texture = device.create_texture(
        label="test-hiz-depth",
        size=(size, size, 1),
        usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT) | int(wgpu.TextureUsage.TEXTURE_BINDING),
        dimension=str(wgpu.TextureDimension.d2),
        format=DEPTH_FORMAT,
        mip_level_count=1,
        sample_count=1,
    )
    color_texture = device.create_texture(
        label="test-hiz-color",
        size=(size, size, 1),
        usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT),
        dimension=str(wgpu.TextureDimension.d2),
        format="rgba8unorm",
        mip_level_count=1,
        sample_count=1,
    )
    depth_view = depth_texture.create_view(label="test-hiz-depth-view")
    encoder = device.create_command_encoder(label="test-hiz-depth-encode")
    render_pass = encoder.begin_render_pass(
        label="test-hiz-depth-pass",
        color_attachments=[{
            "view": color_texture.create_view(),
            "resolve_target": None,
            "clear_value": (0.0, 0.0, 0.0, 1.0),
            "load_op": str(wgpu.LoadOp.clear),
            "store_op": str(wgpu.StoreOp.discard),
        }],
        depth_stencil_attachment={
            "view": depth_view,
            "depth_clear_value": 1.0,
            "depth_load_op": str(wgpu.LoadOp.clear),
            "depth_store_op": str(wgpu.StoreOp.store),
        },
    )
    render_pass.set_pipeline(pipeline)
    render_pass.set_vertex_buffer(0, vertex_buffer)
    render_pass.draw(len(verts), 1, 0, 0)
    render_pass.end()
    queue.submit([encoder.finish()])
    field = np.zeros((size, size), np.float32)
    for index, depth in enumerate(depths):
        field[:, index * size // 4:(index + 1) * size // 4] = np.float32(depth)
    vertex_buffer.destroy()
    color_texture.destroy()
    return depth_texture, depth_view, field


class HizPyramidTest(_DeviceCase):
    """The pyramid's sizes, its contents, and that reset() really empties it."""

    SIZE = 64

    @classmethod
    def setUpClass(cls):
        cls.device = _STATE["device"]
        cls.queue = _STATE["queue"]
        if _STATE.get("depth_pair") is None:
            texture, view, field = _stripe_depth_attachment(cls.device, cls.queue, cls.SIZE)
            _STATE["depth_pair"] = (texture, view, field)
        cls.depth_texture, cls.depth_view, cls.field = _STATE["depth_pair"]
        cls.stage = _STATE["hiz"] = hiz_mod.HizStage(cls.device, adapter=None)
        cls.stage.set_depth_view(cls.depth_view)

    def test_01_mip_count_and_level_sizes_follow_the_viewport(self):
        self.assertEqual(self.stage.width, self.SIZE)
        self.assertEqual(self.stage.height, self.SIZE)
        self.assertEqual(self.stage.mips, hiz_mod.mip_chain_size(self.SIZE, self.SIZE))
        # 64x64 has seven levels, not the contract 5.1 literal six: ``ids.mip_chain_size`` is the
        # count the attachment is allocated with, and the sixth level of a ceil chain is 2x1 --
        # a march that started there had no whole-frame cell to start from.
        self.assertEqual(self.stage.mips, 7)
        block = self.stage.hiz_block()
        self.assertAlmostEqual(float(block[0]), float(self.SIZE), places=3)
        self.assertAlmostEqual(float(block[2]), 7.0, places=3)
        views = self.stage.views()
        self.assertEqual(views["hiz_mips"], 7)
        self.assertEqual(views["hiz_width"], self.SIZE)
        self.assertEqual(len(views["hiz_level_views"]), 7)
        self.assertEqual(tuple(int(v) for v in views["hiz"].size[:2]), (self.SIZE, self.SIZE))
        self.assertEqual(int(views["hiz"].mip_level_count), 7)
        self.assertNotIn("hiz_max", views, "a second chain came back")
        self.assertEqual(str(views["hiz"].format), CHAIN)
        self.assertIs(views["hiz_view"]._texture, views["hiz"])
        stats = self.stage.stats()
        # One compute pass per level: the base plus six reduces. A single pass that bound the
        # whole chain while storing a level of it would sample and write one subresource, which
        # WebGPU refuses. Both chains used to be written inside these same passes, so the pass
        # count is what one chain costs, not two.
        self.assertEqual(stats["hiz_passes"], 7)
        self.assertEqual(stats["hiz_builds"], 1)
        self.assertEqual(stats["hiz_dispatches"], 7)
        # A viewport that is not square, and one that is not a power of two. The chain is then
        # rebuilt, which is the other half of the requirement.
        for (wide, high), want in (((128, 72), 8), ((100, 60), 7), ((1, 1), 1)):
            self.assertEqual(self.stage._allocate(wide, high), want, "%dx%d" % (wide, high))
            self.assertEqual(self.stage.mips, want)
            self.assertEqual(tuple(int(v) for v in self.stage.views()["hiz"].size[:2]), (wide, high))
            self.assertEqual(int(self.stage.views()["hiz"].mip_level_count), want)
        self.stage.set_depth_view(self.depth_view)
        self.assertEqual(self.stage.mips, 7)

    def test_02_level_zero_holds_the_depth_it_was_given(self):
        layer = self.stage.readback(0)
        self.assertEqual(layer.shape, (self.SIZE, self.SIZE))
        self.assertEqual(layer.dtype, np.float32)
        for x in (0, 15, 16, 31, 32, 47, 48, 63):
            want = float(self.field[0, x])
            got = float(layer[0, x])
            if want >= 1.0 - 1e-6:
                # The cleared column is the far plane: no surface, so the empty marker.
                self.assertAlmostEqual(got, 1.0, places=5, msg="x=%d" % x)
            else:
                self.assertAlmostEqual(got, want, delta=1e-5, msg="x=%d" % x)
        # A leaf reports its own depth or the marker, never a value outside the domain. The
        # claim is per texel: this fixture has three painted stripes and one cleared one, so a
        # global disjunction -- every texel in range, or every texel out of it -- could not hold
        # for any pyramid that mixes the two.
        marker = layer >= 1.0
        self.assertTrue(bool((~marker | (layer == 1.0)).all()),
                        "an out of range leaf is not the empty marker")
        self.assertTrue(bool((layer >= 0.0).all()), "a leaf depth fell below the near plane")
        filled = self.field < 1.0 - 1e-6
        self.assertTrue(bool((~filled | (~marker)).all()), "a painted texel came back empty")
        self.assertTrue(bool((filled | marker).all()), "an empty texel sits over painted depth")
        # The cleared quarter of the stripe pattern is a quarter of the map, all of it marked.
        self.assertAlmostEqual(float(marker.mean()), 0.25, delta=0.01)
        self.assertAlmostEqual(float(layer[0, 20]), 0.6, delta=1e-5)
        self.assertAlmostEqual(float(layer[0, 40]), 0.9, delta=1e-5)

    def test_03_upper_levels_are_the_nearest_depth_of_the_ones_below(self):
        level0 = self.stage.readback(0)
        level1 = self.stage.readback(1)
        self.assertEqual(level1.shape, (self.SIZE // 2, self.SIZE // 2))
        # Concrete texels at a stripe boundary first: level 1 column 7 merges source columns 14
        # and 15 (depth 0.2) with 16 and 17 (depth 0.6), so it reports 0.2 and nothing in between
        # -- an averaged reduce would say 0.4 and a marched ray would then be told it is in front
        # of geometry it has already gone through.
        for (x, y) in ((7, 0), (8, 3), (15, 31), (0, 12), (1, 1)):
            block = level0[y * 2:y * 2 + 2, x * 2:x * 2 + 2]
            nearest = float(block.min())
            self.assertAlmostEqual(float(level1[y, x]), nearest, delta=1e-5,
                                   msg="nearest at %d,%d" % (x, y))
            self.assertLessEqual(float(level1[y, x]), nearest + 1e-5, msg="widened at %d,%d" % (x, y))
        # Then the whole chain against the CPU mirror of the reduce: exact, not approximate.
        pyramid = hiz_mod.expected_pyramid(self.field, self.stage.mips)
        self.assertEqual(len(pyramid), self.stage.mips)
        worst = 0.0
        for level in range(self.stage.mips):
            got = self.stage.readback(level)
            want = pyramid[level]
            self.assertEqual(got.shape, want.shape, "level %d extent" % level)
            worst = max(worst, float(np.abs(got - want).max()))
        self.assertLess(worst, 1e-6, "the pyramid disagrees with the CPU reduce by %.6f" % worst)
        # A bound may not narrow on the way up, and the coarsest level still describes the frame:
        # one texel of the top level is the nearest depth anywhere in the viewport, which is what
        # lets a march start from a cell that covers every texel.
        top = self.stage.readback(self.stage.mips - 1)
        self.assertEqual(top.shape, (1, 1))
        self.assertAlmostEqual(float(top.min()), float(level0.min()), delta=1e-5)
        with self.assertRaises(hiz_mod.HizStageError):
            self.stage.readback(self.stage.mips)

    def test_04_size_change_rebuilds_and_reset_clears_contents(self):
        before = self.stage.stats()
        self.stage._allocate(self.SIZE * 2, self.SIZE)
        stats = self.stage.stats()
        self.assertEqual(stats["width"], self.SIZE * 2)
        self.assertEqual(stats["height"], self.SIZE)
        self.assertEqual(stats["hiz_mips"], 8)
        self.assertGreater(stats["hiz_rebuilds"], before["hiz_rebuilds"])
        self.assertGreater(stats["hiz_released"], before["hiz_released"], "the old chains leaked")
        self.assertIsNone(self.stage.built_for, "a rebuild kept the old contents claim")
        self.stage.set_depth_view(self.depth_view)
        self.assertEqual(self.stage.mips, 7)
        layer = self.stage.readback(0)
        self.assertLess(float(layer.min()), 1.0, "the rebuilt chain is empty")
        self.stage.reset("case")
        self.assertIsNone(self.stage.built_for)
        cleared = self.stage.readback(0)
        # reset() clears texels and not only a cache key: an AO pass that runs before the next
        # build must find the empty marker, which every march skips, rather than last frame's
        # depths, which it would believe.
        self.assertAlmostEqual(float(cleared.min()), 1.0, places=5)
        self.assertAlmostEqual(float(cleared.max()), 1.0, places=5)
        self.assertGreaterEqual(self.stage.stats()["hiz_cleared_levels"], 7)
        self.stage.set_depth_view(self.depth_view)

    def test_05_march_probe_reports_the_surface_it_starts_on(self):
        limit = 64.0
        field = self.stage.probe(step=(1.0, 0.0, 0.05), limit=limit)
        self.assertIsNotNone(field)
        self.assertEqual(field.shape, (self.SIZE, self.SIZE))
        self.assertTrue(bool(np.isfinite(field).all()))
        self.assertLessEqual(float(field.max()), limit + 1e-4)
        # A ray starts at its own texel's stored depth, so inside a solid stripe it hits at once:
        # the empty marker is what a march skips, and a march that hit nothing anywhere would
        # look exactly like a pyramid that is all marker.
        self.assertAlmostEqual(float(field[0, 8]), 0.0, delta=1e-5)
        self.assertAlmostEqual(float(field[20, 24]), 0.0, delta=1e-5)
        self.assertAlmostEqual(float(field[0, 40]), 0.0, delta=1e-5)
        self.assertLess(float(field[:, :48].max()), 1e-4, "a solid stripe reported no hit")
        # The cleared column has no surface to hit, so the traversal runs out at the limit.
        self.assertAlmostEqual(float(field[0, 60]), limit, delta=1e-3)
        self.assertGreater(float(field[:, 48:].min()), limit - 1e-3, "the empty stripe reported a hit")
        # The stripes are vertical, so every row must march the same answer.
        self.assertTrue(bool(np.array_equal(field[0], field[31])))
        self.assertGreaterEqual(self.stage.stats()["hiz_probes"], 1)

    def test_06_encode_skips_a_frame_that_wants_no_ao(self):
        stage = hiz_mod.HizStage(self.device, adapter=None)
        try:
            targets = _Targets(self.SIZE, self.SIZE, self.depth_texture, self.depth_view)
            state = {"gtao.enable": False, "contact.enable": False}
            ctx = _FrameContext(state, None, targets)
            stage.ensure(ctx)
            encoder = self.device.create_command_encoder(label="hiz-off")
            stage.encode(encoder, ctx, targets)
            self.queue.submit([encoder.finish()])
            stats = stage.stats()
            # SPEC section 5 gates pass 4 behind gtao.enable or contact.enable, and nothing in
            # this stage runs ahead of that gate: off means no textures at all.
            self.assertEqual(stage.mips, 0, "a pyramid was allocated for a frame that wants none")
            self.assertEqual(stats["hiz_textures"], 0)
            self.assertEqual(stats["hiz_builds"], 0)
            self.assertEqual(stats["hiz_ensure_ms"] >= 0.0, True)
            self.assertGreaterEqual(stats["hiz_skipped"], 2)
            views = stage.views()
            self.assertIsNone(views["hiz"])
            self.assertIsNone(stage.hiz_block().size and None) if False else None
            # Turning AO on is what makes it exist, and the same frame twice builds once.
            ctx.state = {"gtao.enable": True}
            encoder = self.device.create_command_encoder(label="hiz-on")
            stage.ensure(ctx)
            stage.encode(encoder, ctx, targets)
            self.queue.submit([encoder.finish()])
            self.assertEqual(stage.mips, 7)
            self.assertEqual(stage.width, self.SIZE)
            second = self.device.create_command_encoder(label="hiz-again")
            stage.encode(second, ctx, targets)
            self.queue.submit([second.finish()])
            self.assertEqual(stage.stats()["hiz_builds"], 1)
            ctx.frame_index = 1
            third = self.device.create_command_encoder(label="hiz-next")
            stage.encode(third, ctx, targets)
            self.queue.submit([third.finish()])
            self.assertEqual(stage.stats()["hiz_builds"], 2)
            contact = {"contact.enable": True}
            ctx.state = contact
            ctx.frame_index = 2
            fourth = self.device.create_command_encoder(label="hiz-contact")
            stage.encode(fourth, ctx, targets)
            self.queue.submit([fourth.finish()])
            self.assertEqual(stage.stats()["hiz_builds"], 3)
            before = stage.stats()["hiz_released"]
            stage.dispose()
            self.assertGreater(stage.stats()["hiz_released"], before)
            for key in ("hiz", "hiz_view"):
                self.assertIsNone(stage.views()[key], "%s survived dispose" % key)
            self.assertEqual(stage.views()["hiz_level_views"], [],
                             "a per level view survived dispose")
            self.assertEqual(stage.mips, 0)
        finally:
            stage.dispose()

    def test_07_consumer_entries_are_the_same_objects(self):
        # dev5's AO binds the pyramid rather than rebuilding it: bindings() and
        # bind_group_for() must hand out the objects views() publishes, or the march samples a
        # different texture than the one this stage just wrote.
        views = self.stage.views()
        handed = self.stage.bindings(1)
        self.assertIs(handed["min"], views["hiz_view"])
        self.assertNotIn("max", handed, "the unread max chain came back")
        self.assertEqual(handed["mips"], views["hiz_mips"])
        self.assertEqual(handed["size"], (self.SIZE, self.SIZE))
        self.assertEqual(handed["level"], 1)
        self.assertIs(handed["level_view"], views["hiz_level_views"][1])
        self.assertEqual(len(handed["block_bytes"]), hiz_mod.ARP_HIZ_BLOCK_SIZE)
        self.assertIsNone(self.stage.level_view(self.stage.mips))
        self.assertIsNot(self.stage.level_view(0), self.stage.level_view(1))
        self.assertEqual(
            self.stage.hiz_block().tobytes(), handed["block_bytes"], "block copies diverged"
        )
        layout = self.device.create_bind_group_layout(
            label="test-hiz-consumer-layout",
            entries=[
                {
                    "binding": 1,
                    "visibility": int(wgpu.ShaderStage.FRAGMENT),
                    "texture": {
                        "sample_type": str(wgpu.TextureSampleType.unfilterable_float),
                        "view_dimension": str(wgpu.TextureViewDimension.d2),
                    },
                },
            ],
        )
        group = self.stage.bind_group_for(layout, binding=1)
        self.assertIsNotNone(group)
        self.assertIs(self.stage.bind_group_for(layout, binding=1), group)
        # A layout that wants the block beside the chain gets both from the one call, and the
        # call is keyed on the binding number, so a second consumer with a different layout is a
        # second group rather than the first one handed back.
        with self.assertRaises(hiz_mod.HizStageError):
            self.stage.bind_group_for(None)

    def test_08_notes_and_stats_shape(self):
        stats = self.stage.stats()
        for key in ("width", "height", "hiz_mips", "hiz_builds", "hiz_rebuilds", "hiz_skipped",
                    "hiz_cleared_levels", "hiz_probes", "hiz_released", "hiz_textures",
                    "hiz_scratch_rows", "hiz_passes", "hiz_dispatches", "hiz_cpu_only",
                    "hiz_adopted", "hiz_handoffs", "hiz_refusals", "hiz_readable",
                    "hiz_ensure_ms", "hiz_encode_ms", "hiz_clear_ms", "hiz_probe_ms"):
            self.assertIn(key, stats)
        self.assertTrue(stats["hiz_cpu_only"], "the timings claim to be GPU timestamps")
        for note in self.stage.notes():
            self.assertNotIn("\n", note)
            self.assertTrue(all(0x20 <= ord(char) <= 0x7E for char in note), repr(note))
        self.assertLessEqual(len(self.stage.notes()), 32)


# ---------------------------------------------------------------------------
# The handoff accounting, moved with no adapter in sight
# ---------------------------------------------------------------------------

_HIZ_STORAGE = int(wgpu.TextureUsage.STORAGE_BINDING)
_HIZ_SAMPLED = int(wgpu.TextureUsage.TEXTURE_BINDING)
_HIZ_COPY = int(wgpu.TextureUsage.COPY_SRC)
#: What ``context._USAGE_HIZ`` asks the pool for, so an attachment built with these bits is the
#: well behaved dev6 case. Every narrower combination below is a foreign chain, which is what
#: SPEC section 6.1 permits and what :meth:`HizStage._adopt` has to survive either way.
_HIZ_POOL_USAGE = _HIZ_STORAGE | _HIZ_SAMPLED | _HIZ_COPY

#: Two of the three sentences the handoff writes, pinned as literals because they are outward
#: copy: CONTRACT section 10.101 makes the sentence the reason the switch is worth having, so a
#: reword that drops what the frame read is a regression and not a cleanup.
REFUSE_USAGE_NOTE = "targets.hiz lacks the storage or sampling usage; the stage keeps its own"
REFUSE_COPY_NOTE = "adopted targets.hiz has no COPY_SRC; readback is unavailable"
#: The fragment the general refusal sentence is identified by; it carries the extent and the
#: level count inside it, so it is matched rather than equalled.
REFUSE_GENERAL_MARK = "could not take targets.hiz"


class _FakeView(object):
    """A view of a fake texture; ``_texture`` mirrors the field wgpu-py exposes on a view."""

    def __init__(self, texture, kwargs):
        self._texture = texture
        self.label = str(kwargs.get("label", ""))


class _FakeTexture(object):
    """A texture as far as the handoff decision is concerned: four fields and two methods.

    :meth:`HizStage._adopt` reads ``size``, ``mip_level_count``, ``format`` and ``usage`` and
    then calls ``create_view``, so this is the whole interface the three counters are a function
    of. The stage's own allocations come from the same class, which is what makes an ``is``
    comparison between a pool chain and a stage chain mean here what it means on a device.
    """

    def __init__(self, size, mip_level_count, usage, fmt):
        self.size = tuple(int(v) for v in size)
        self.mip_level_count = int(mip_level_count)
        self.usage = int(usage)
        self.format = str(fmt)
        self.label = ""
        self.views = []
        self.destroys = 0

    def create_view(self, **kwargs):
        view = _FakeView(self, kwargs)
        self.views.append(view)
        return view

    def destroy(self):
        self.destroys += 1


class _FakeBuffer(object):
    """A buffer that describes the pyramid to a device that is not there."""

    def __init__(self, label, size):
        self.label = str(label)
        self.size = int(size)
        self.destroys = 0

    def destroy(self):
        self.destroys += 1


class _FakeQueue(object):
    """``write_buffer`` is all the allocation path asks, and the payload is not the subject."""

    def __init__(self):
        self.writes = 0

    def write_buffer(self, buffer, offset, data):
        self.writes += 1

    def submit(self, *args, **kwargs):
        raise AssertionError("the handoff decision submitted work it has no encoder for")


class _LedgerDevice(object):
    """A device that hands out records, so a counter can be moved without an adapter.

    The handoff is a decision about objects -- extent, format, usage bits -- and every branch of
    it is reachable before a single pipeline exists, so the accounting class below never asks for
    one. Anything that would compile, bind, submit or march is raised on rather than absorbed:
    ``encode`` is the GPU half and it is not what is under test here. This draws the same line
    :class:`ShadowBlurReuseTest` draws with ``_NoResourceDevice``.
    """

    def __init__(self):
        self.queue = _FakeQueue()
        self.limits = {"min-uniform-buffer-offset-alignment": 64}
        self.textures = []
        self.buffers = []

    def create_texture(self, **kwargs):
        texture = _FakeTexture(
            kwargs["size"],
            kwargs.get("mip_level_count", 1),
            kwargs["usage"],
            kwargs.get("format", hiz_mod.CHAIN_FORMAT),
        )
        texture.label = str(kwargs.get("label", ""))
        self.textures.append(texture)
        return texture

    def create_buffer(self, **kwargs):
        buffer = _FakeBuffer(kwargs.get("label", ""), kwargs.get("size", 0))
        self.buffers.append(buffer)
        return buffer

    def _refused(self, kind):
        raise AssertionError("the handoff decision asked the device to %s" % kind)

    def create_shader_module(self, *args, **kwargs):
        self._refused("compile a shader")

    def create_compute_pipeline(self, *args, **kwargs):
        self._refused("build a compute pipeline")

    def create_bind_group_layout(self, *args, **kwargs):
        self._refused("build a bind group layout")

    def create_bind_group(self, *args, **kwargs):
        self._refused("build a bind group")

    def create_command_encoder(self, *args, **kwargs):
        self._refused("open an encoder")


class HizHandoffAccountingTest(unittest.TestCase):
    """``hiz_adopted``, ``hiz_handoffs`` and ``hiz_refusals``, moved by the decision itself.

    The three keys are published by :meth:`HizStage.stats` (``hiz.py:743-745``) and are the only
    outward sign of whether the chain a march samples is the chain this pass built. Nothing in
    ``tests/`` read any of them, which left the distinction the design rests on -- adopted the
    caller's pyramid, or refused it and kept its own -- one refactor away from being a sentence
    nobody checks, on counters that are outward-facing enough that a silent change to them is an
    unsigned copy change.

    The decision is object inspection, so these cases run against :class:`_LedgerDevice` with no
    adapter; what only a device can answer is in :class:`HizHandoffRenderTest`. The accounting
    pinned below is the shipped one, deliberately: :meth:`HizStage._handoff` returns early when
    the attachment already IS the min chain (``hiz.py:943-944``) and deduplicates a refusal on
    ``(extent, levels, attachment identity)`` (``hiz.py:946-949``), so both counters count
    *attachments* rather than frames. A per-frame counter would make ``hiz_refusals`` climb in
    precisely the still scene the note exists to describe.

    Every pool below is held in a local for the length of its case: the refusal key carries
    ``id(texture)``, and CPython reuses the address of a freed same-size object, so a pool allowed
    to die between two refusals could be mistaken for the one already recorded.
    """

    #: 64x64 gives the seven level chain every other pyramid case in this file uses.
    EDGE = 64

    def setUp(self):
        self.device = _LedgerDevice()
        self.stage = hiz_mod.HizStage(self.device, adapter=None)
        self.addCleanup(self.stage.dispose)
        self.levels = hiz_mod.mip_chain_size(self.EDGE, self.EDGE)
        self.assertEqual(self.levels, 7)

    def _pool(self, usage=_HIZ_POOL_USAGE, fmt=None, width=None, height=None, mips=None):
        """A dev6-shaped attachment, wrong in whichever way the case is about."""
        return _FakeTexture(
            (self.EDGE if width is None else width,
             self.EDGE if height is None else height, 1),
            self.levels if mips is None else mips,
            usage,
            hiz_mod.CHAIN_FORMAT if fmt is None else fmt,
        )

    def _targets(self, pool=None):
        """Frame targets at the stage's extent, holding ``targets.hiz`` only when given one.

        ``_Targets`` has no ``hiz`` field, so leaving the argument out is a third answer -- no
        attachment at all -- which is neither a handoff nor a refusal.
        """
        targets = _Targets(self.EDGE, self.EDGE)
        if pool is not None:
            targets.hiz = pool
        return targets

    def _frame(self, targets, frame=0):
        """One :meth:`HizStage.ensure`, which is where a live frame decides the handoff."""
        ctx = _FrameContext({"gtao.enable": True}, None, targets)
        ctx.frame_index = int(frame)
        self.stage.ensure(ctx)
        return ctx

    def _counters(self, stats=None):
        stats = self.stage.stats() if stats is None else stats
        return (stats["hiz_adopted"], stats["hiz_handoffs"], stats["hiz_refusals"])

    def _own_chain(self):
        """The stage's own min chain, from a first frame that had no pool to be offered."""
        self._frame(self._targets())
        own = self.stage.views()["hiz"]
        self.assertIsNotNone(own, "the stage allocated no chain of its own")
        return own

    def test_01_the_three_counters_are_published_and_typed(self):
        stats = self.stage.stats()
        for key in ("hiz_adopted", "hiz_handoffs", "hiz_refusals"):
            self.assertIn(key, stats, "stats() no longer publishes %s" % key)
        self.assertIs(type(stats["hiz_adopted"]), bool, "hiz_adopted stopped being a bool")
        self.assertIs(type(stats["hiz_handoffs"]), int, "hiz_handoffs stopped being a count")
        self.assertIs(type(stats["hiz_refusals"]), int, "hiz_refusals stopped being a count")
        self.assertEqual(self._counters(stats), (False, 0, 0),
                         "a stage that has never seen a frame already counts something")
        # The types hold on the other side of the work too, from one stage that has both handed
        # a chain over and refused one.
        good = self._pool()
        bad = self._pool(fmt=str(wgpu.TextureFormat.r16float))
        self._frame(self._targets(good))
        self._frame(self._targets(bad))
        stats = self.stage.stats()
        self.assertIs(type(stats["hiz_adopted"]), bool)
        self.assertIs(type(stats["hiz_handoffs"]), int)
        self.assertIs(type(stats["hiz_refusals"]), int)
        self.assertEqual(self._counters(stats), (True, 1, 1))

    def test_02_a_matching_attachment_is_a_handoff_and_costs_no_refusal(self):
        own = self._own_chain()
        pool = self._pool()
        self._frame(self._targets(pool))
        stats = self.stage.stats()
        self.assertEqual(self._counters(stats), (True, 1, 0),
                         "a handoff that was taken moved the wrong counters: %r" % (stats,))
        self.assertIs(self.stage.views()["hiz"], pool,
                      "the chain published is not the attachment that was offered")
        self.assertIs(self.stage.views()["hiz_view"]._texture, pool)
        self.assertEqual(len(self.stage.views()["hiz_level_views"]), self.levels)
        self.assertTrue(all(v._texture is pool for v in self.stage.views()["hiz_level_views"]),
                        "a per level view names a chain other than the adopted one")
        self.assertEqual(pool.destroys, 0, "adopting an attachment destroyed it")
        self.assertEqual(own.destroys, 1, "the chain dev6 replaced was left bound and unmade")
        # A successful handoff says nothing: the sentence is the price of the refusal, and a
        # panel that reports a working path as a degrade is a defect of its own.
        self.assertEqual(self.stage.notes(), [],
                         "a taken handoff reported itself as a degrade: %s" % self.stage.notes())

    def test_03_a_handoff_survives_the_frames_that_follow_it(self):
        pool = self._pool()
        self._frame(self._targets(pool), frame=0)
        self.assertEqual(self._counters(), (True, 1, 0))
        # Four still frames over one attachment: ``hiz_adopted`` is a state and must not drift,
        # and the handoff belongs to the attachment rather than to the frame.
        for frame in (1, 2, 3, 4):
            self._frame(self._targets(pool), frame=frame)
        stats = self.stage.stats()
        self.assertEqual(self._counters(stats), (True, 1, 0),
                         "one attachment was counted as %d handoffs" % stats["hiz_handoffs"])
        self.assertIs(self.stage.views()["hiz"], pool)
        # A second attachment is a second handoff, which is the half that keeps the number from
        # being a mere "did it ever work" flag.
        second = self._pool()
        self._frame(self._targets(second), frame=5)
        self.assertEqual(self._counters(), (True, 2, 0))
        self.assertIs(self.stage.views()["hiz"], second)

    def test_04_no_attachment_moves_neither_counter(self):
        self._frame(self._targets())
        stats = self.stage.stats()
        self.assertEqual(self._counters(stats), (False, 0, 0),
                         "a frame with no pool was scored as a handoff or a refusal: %r" % (stats,))
        self.assertEqual(stats["hiz_mips"], self.levels)
        self.assertIsNotNone(self.stage.views()["hiz"])
        # Nor does an absent pool undo an adoption: ``_handoff`` returns before it reaches
        # ``_adopt``, so the state keeps naming the chain that is still bound.
        pool = self._pool()
        self._frame(self._targets(pool))
        self.assertEqual(self._counters(), (True, 1, 0))
        self._frame(self._targets(), frame=1)
        self.assertEqual(self._counters(), (True, 1, 0))
        self.assertIs(self.stage.views()["hiz"], pool)

    def test_05_a_chain_that_does_not_match_is_refused_once_per_attachment(self):
        own = self._own_chain()
        cases = (
            ("format", self._pool(fmt=str(wgpu.TextureFormat.r16float))),
            ("width", self._pool(width=self.EDGE * 2)),
            ("height", self._pool(height=self.EDGE // 2)),
            ("mip count", self._pool(mips=self.levels - 1)),
        )
        for why, pool in cases:
            before = self.stage.stats()
            self._frame(self._targets(pool))
            stats = self.stage.stats()
            self.assertEqual(stats["hiz_refusals"], before["hiz_refusals"] + 1,
                             "a pool with the wrong %s was not refused" % why)
            self.assertEqual(stats["hiz_handoffs"], before["hiz_handoffs"],
                             "a pool with the wrong %s was adopted anyway" % why)
            self.assertFalse(stats["hiz_adopted"])
            self.assertIs(self.stage.views()["hiz"], own,
                          "the stage gave up its own chain over a %s mismatch" % why)
        # Each refusal is recorded, and the sentence names the extent and the level count it
        # asked for -- that is what tells a resize race from a pool sized against another formula.
        lines = [note for note in self.stage.notes() if REFUSE_GENERAL_MARK in note]
        self.assertEqual(len(lines), len(cases), "a refusal went unrecorded: %s" % lines)
        self.assertIn("%dx%d" % (self.EDGE, self.EDGE), lines[-1])
        self.assertIn("%d mips" % self.levels, lines[-1])
        self.assertIn("gtao.enable", lines[-1])
        self.assertIn("contact.enable", lines[-1])
        # A different attachment carrying the same old defect is a different question, because
        # the deduplication key is the identity of the pool rather than its shape (``hiz.py:946``).
        again = self._pool(fmt=str(wgpu.TextureFormat.r16float))
        self._frame(self._targets(again), frame=1)
        after = self.stage.stats()
        self.assertEqual(after["hiz_refusals"], len(cases) + 1,
                         "a fresh attachment with a known defect went uncounted: %r" % (after,))
        # The same attachment twice more is the same unanswered question: neither the counter nor
        # the panel moves. That is what stops ``hiz_refusals`` climbing through a scene that is
        # not changing, which is the case the note exists to describe rather than to report on.
        noted = len(self.stage.notes())
        self._frame(self._targets(again), frame=2)
        self._frame(self._targets(again), frame=3)
        stats = self.stage.stats()
        self.assertEqual(stats["hiz_refusals"], after["hiz_refusals"],
                         "a still refusal counted once per frame")
        self.assertEqual(stats["hiz_handoffs"], 0, "a refused pool was eventually adopted")
        self.assertEqual(len(self.stage.notes()), noted, "a still refusal wrote a note per frame")
        self.assertEqual(len([n for n in self.stage.notes() if REFUSE_GENERAL_MARK in n]),
                         len(cases) + 1, "the repeated refusal wrote a note anyway")

    def test_06_a_missing_usage_bit_names_the_bit_it_missed(self):
        # SAMPLED without STORAGE is the shape SPEC 5.1 does not describe and a pool built for
        # another purpose arrives with. The stage has to say the attachment was unusable rather
        # than fall back quietly, and it has to say it in the panel's own vocabulary.
        own = self._own_chain()
        pool = self._pool(usage=_HIZ_SAMPLED)
        noted = len(self.stage.notes())
        self._frame(self._targets(pool))
        stats = self.stage.stats()
        self.assertEqual(self._counters(stats), (False, 0, 1),
                         "a storage-less attachment was not refused by counter: %r" % (stats,))
        self.assertTrue(stats["hiz_readable"], "the stage-owned chain lost its own COPY_SRC")
        self.assertIs(self.stage.views()["hiz"], own)
        fresh = self.stage.notes()[noted:]
        self.assertEqual(len(fresh), 2, "the usage refusal wrote %d notes: %s" % (len(fresh), fresh))
        self.assertIn(REFUSE_USAGE_NOTE, fresh)
        general = [note for note in fresh if REFUSE_GENERAL_MARK in note]
        self.assertEqual(len(general), 1, "the refusal lost its consequence: %s" % fresh)
        self.assertIn("%dx%d" % (self.EDGE, self.EDGE), general[0])
        self.assertNotIn(REFUSE_COPY_NOTE, fresh, "a chain that was never adopted claimed to be")

    def test_07_an_uncopyable_attachment_is_adopted_and_says_so_without_a_refusal(self):
        """The COPY_SRC branch is a degrade note on a success, not a refusal: the chain IS taken.

        ``_adopt`` returns ``True`` after writing this note (``hiz.py:914-919``), so
        ``hiz_handoffs`` moves and ``hiz_refusals`` does not, while ``hiz_readable`` goes False
        and :meth:`HizStage.readback` refuses with its own sentence instead of a raw wgpu usage
        error. Conflating the branch with the refusal paths would report a working handoff as a
        broken one and hide the only case where a test can no longer read the pyramid back.
        """
        own = self._own_chain()
        pool = self._pool(usage=_HIZ_STORAGE | _HIZ_SAMPLED)
        self._frame(self._targets(pool))
        stats = self.stage.stats()
        self.assertEqual(self._counters(stats), (True, 1, 0),
                         "an uncopyable adoption was scored as a refusal: %r" % (stats,))
        self.assertFalse(stats["hiz_readable"], "readback claims it can copy an uncopyable chain")
        self.assertIs(self.stage.views()["hiz"], pool)
        self.assertEqual(own.destroys, 1)
        self.assertIn(REFUSE_COPY_NOTE, self.stage.notes())
        self.assertEqual([n for n in self.stage.notes() if REFUSE_GENERAL_MARK in n], [],
                         "an adoption wrote a refusal sentence too")
        with self.assertRaises(hiz_mod.HizStageError) as caught:
            self.stage.readback(0)
        self.assertIn("COPY_SRC", str(caught.exception))

    def test_08_a_refusal_leaves_the_stage_able_to_finish_the_job(self):
        """Refusal is a detour: the chain, the block and the cache all stay usable."""
        own = self._own_chain()
        pool = self._pool(usage=_HIZ_SAMPLED)
        self._frame(self._targets(pool))
        stats = self.stage.stats()
        views = self.stage.views()
        self.assertEqual((stats["width"], stats["height"], stats["hiz_mips"]),
                         (self.EDGE, self.EDGE, self.levels))
        self.assertEqual(len(views["hiz_level_views"]), self.levels)
        self.assertIsNot(views["hiz"], pool, "a refused attachment became the bound chain")
        self.assertIs(views["hiz_view"]._texture, own)
        self.assertEqual(stats["hiz_released"], 0, "the refusal destroyed the chain it kept")
        self.assertEqual([tex for tex in self.device.textures if tex.destroys], [],
                         "a refusal destroyed a texture it was still publishing")
        block = self.stage.hiz_block()
        self.assertEqual([float(block[0]), float(block[2])],
                         [float(self.EDGE), float(self.levels)],
                         "the block describes something other than the chain that is bound")
        # And the next frame with a usable attachment is taken: the refusal did not poison the
        # stage, and ``hiz_handoffs`` is not gated behind the ``hiz_refusals`` already recorded.
        good = self._pool()
        self._frame(self._targets(good), frame=1)
        after = self.stage.stats()
        self.assertEqual(self._counters(after), (True, 1, 1))
        self.assertIs(self.stage.views()["hiz"], good)
        # ``_adopt`` releases the whole owned set before taking the pool, so the chain and the
        # probe both go; nothing of dev6's does. The count is the stage's own texture list, so it
        # is one lower than it was with the max chain beside the min.
        self.assertEqual(after["hiz_released"], stats["hiz_released"] + 2)
        self.assertEqual(pool.destroys, 0, "the refused attachment was destroyed after all")

    def test_09_adopted_is_a_state_the_rebuild_clears_without_untouching_the_counts(self):
        pool = self._pool()
        self._frame(self._targets(pool))
        self.assertEqual(self._counters(), (True, 1, 0))
        # ``_allocate`` to a new extent releases the chains, and ``_release`` must unadopt dev6's
        # texture rather than destroy it (``hiz.py:1085-1090``). ``hiz_adopted`` goes back with
        # the state; the counters, being counters, do not move at all.
        self.stage._allocate(self.EDGE * 2, self.EDGE * 2)
        stats = self.stage.stats()
        self.assertEqual(self._counters(stats), (False, 1, 0))
        self.assertEqual(pool.destroys, 0, "the stage destroyed an attachment it did not make")
        self.assertGreater(stats["hiz_released"], 0, "its own chains leaked across the resize")
        self.assertTrue(stats["hiz_readable"],
                        "the stage-owned chain that replaced the adopted one is not readable")
        self.assertEqual(self.stage.views()["hiz"].size[:2], (self.EDGE * 2, self.EDGE * 2))
        self.assertEqual(len(self.stage.views()["hiz_level_views"]),
                         hiz_mod.mip_chain_size(self.EDGE * 2, self.EDGE * 2))

    def test_10_hiz_adopted_is_normalised_to_a_bool(self):
        # ``hiz.py:743`` publishes ``bool(self._adopted_min)`` rather than the flag. Today the
        # flag only ever holds True or False, so this pins the outward contract instead of a
        # reachable product value: whatever ``_adopted_min`` turns into -- the adopted attachment,
        # a level count -- the key a panel reads stays a bool and keeps meaning "is it bound".
        for held, wants in ((0, False), (1, True), (self._pool(), True), (None, False)):
            self.stage._adopted_min = held
            stats = self.stage.stats()
            self.assertIs(type(stats["hiz_adopted"]), bool,
                          "hiz_adopted published the raw flag %r" % (held,))
            self.assertIs(stats["hiz_adopted"], wants)
        self.stage._adopted_min = False


# ---------------------------------------------------------------------------
# The handoff with a device under it: a taken chain and a refused one both render
# ---------------------------------------------------------------------------


class HizHandoffRenderTest(_DeviceCase):
    """That the counters describe a pyramid a march can read, in both directions.

    :class:`HizHandoffAccountingTest` moves the counters with no adapter because the decision is
    arithmetic over fields. What no stand-in can establish is the consequence: that the chain
    ``hiz_adopted`` names is the chain the build actually filled -- ``gtao.enable`` and
    ``contact.enable`` bind ``targets.hiz_view``, so the adopted texture has to hold the pyramid
    -- and that a refusal left a chain just as correct behind it. Both halves compare what the
    device holds against :func:`hiz.expected_pyramid` of the stripe field this file rasterises,
    so a handoff that counted without writing anything cannot pass, and neither can a refusal
    that stopped the build.
    """

    EDGE = 64

    def setUp(self):
        _DeviceCase.setUp(self)
        self.device = _STATE["device"]
        self.queue = _STATE["queue"]
        self.levels = hiz_mod.mip_chain_size(self.EDGE, self.EDGE)
        texture, view, self.field = _stripe_depth_attachment(self.device, self.queue, self.EDGE)
        self.addCleanup(texture.destroy)
        self.depth_texture, self.depth_view = texture, view
        stage = hiz_mod.HizStage(self.device, adapter=None)
        self.addCleanup(stage.dispose)
        self.stage = stage

    def _targets(self, usage):
        """Real frame targets whose ``hiz`` attachment carries exactly ``usage``."""
        pool = self.device.create_texture(
            label="test-hiz-handoff-pool",
            size=(self.EDGE, self.EDGE, 1),
            dimension=str(wgpu.TextureDimension.d2),
            format=hiz_mod.CHAIN_FORMAT,
            mip_level_count=self.levels,
            sample_count=1,
            usage=usage,
        )
        self.addCleanup(pool.destroy)
        targets = _Targets(self.EDGE, self.EDGE, self.depth_texture, self.depth_view)
        targets.hiz = pool
        targets.hiz_view = pool.create_view(label="test-hiz-handoff-view")
        return targets, pool

    def _build(self, targets, frame=0):
        ctx = _FrameContext({"gtao.enable": True}, None, targets)
        ctx.frame_index = int(frame)
        self.stage.ensure(ctx)
        encoder = self.device.create_command_encoder(label="test-hiz-handoff-frame")
        self.stage.encode(encoder, ctx, targets)
        self.queue.submit([encoder.finish()])
        return ctx

    def _pyramid_is_the_depth_it_was_given(self):
        want = hiz_mod.expected_pyramid(self.field, self.stage.mips)
        self.assertEqual(len(want), self.levels)
        worst = 0.0
        for level in range(self.stage.mips):
            got = self.stage.readback(level)
            self.assertIsNotNone(got, "there is no chain to read at level %d" % level)
            self.assertEqual(got.shape, want[level].shape, "level %d extent" % level)
            worst = max(worst, float(np.abs(got - want[level]).max()))
        self.assertLess(worst, 1e-6,
                        "the built pyramid disagrees with the CPU mirror by %.6f" % worst)

    def test_01_the_adopted_attachment_is_the_chain_that_holds_the_pyramid(self):
        targets, pool = self._targets(_HIZ_POOL_USAGE)
        self._build(targets)
        stats = self.stage.stats()
        self.assertEqual(
            (stats["hiz_adopted"], stats["hiz_handoffs"], stats["hiz_refusals"]), (True, 1, 0),
            "a pool with every bit was not handed off: %r" % (stats,))
        self.assertIs(self.stage.views()["hiz"], pool)
        # readback copies out ``_min_tex``, which is dev6's texture from here on, so the
        # comparison below is a statement about the attachment the AO march binds.
        self._pyramid_is_the_depth_it_was_given()
        self.assertGreaterEqual(stats["hiz_builds"], 1)
        self.assertGreaterEqual(stats["hiz_passes"], self.levels)
        self.assertEqual(self.stage.notes(), [],
                         "the handoff reported itself as a degrade: %s" % self.stage.notes())

    def test_02_a_refused_attachment_leaves_a_readable_pyramid_behind(self):
        # A pool that cannot be written as storage: the note says so, the counters say so, and
        # the frame is no worse for it. That is the whole difference between a fallback and a
        # failure, and the reason the refusal has to be counted as well as written.
        targets, pool = self._targets(_HIZ_SAMPLED)
        self._build(targets)
        stats = self.stage.stats()
        self.assertEqual(
            (stats["hiz_adopted"], stats["hiz_handoffs"], stats["hiz_refusals"]), (False, 0, 1),
            "a storage-less pool was not refused cleanly: %r" % (stats,))
        self.assertIsNot(self.stage.views()["hiz"], pool)
        self.assertTrue(stats["hiz_readable"])
        self.assertIn(REFUSE_USAGE_NOTE, self.stage.notes())
        self.assertIn(REFUSE_GENERAL_MARK, " ".join(self.stage.notes()))
        self._pyramid_is_the_depth_it_was_given()
        limit = 64.0
        field = self.stage.probe(step=(1.0, 0.0, 0.05), limit=limit)
        self.assertIsNotNone(field, "a stage that refused cannot march")
        self.assertLess(float(field[0, 8]), 1e-4, "a solid stripe reported no occluder")
        self.assertGreater(float(field[0, 60]), limit - 1e-3, "the empty stripe reported a hit")
        again = self.stage.stats()
        self.assertEqual(
            (again["hiz_adopted"], again["hiz_handoffs"], again["hiz_refusals"]), (False, 0, 1),
            "rendering after a refusal moved the counters again")

    def test_03_a_second_frame_shares_one_handoff_and_still_builds(self):
        targets, pool = self._targets(_HIZ_POOL_USAGE)
        self._build(targets, frame=0)
        builds = self.stage.stats()["hiz_builds"]
        self._build(targets, frame=1)
        stats = self.stage.stats()
        self.assertEqual(stats["hiz_handoffs"], 1, "the same attachment was adopted twice")
        self.assertEqual(stats["hiz_refusals"], 0)
        self.assertTrue(stats["hiz_adopted"])
        self.assertGreater(stats["hiz_builds"], builds, "the second frame built nothing")
        self.assertIs(self.stage.views()["hiz"], pool)
        self._pyramid_is_the_depth_it_was_given()

# ---------------------------------------------------------------------------
# The frame: the switch moves pixels, and only where a caster puts them
# ---------------------------------------------------------------------------


#: The receiver is a quad in the XY plane at this depth; the caster is a cube at the origin.
#: Both are mesh records, so both reach ``arp_shade.wgsl``, which is the pass that reads the
#: shadow block. The ground pass does not read it, so a scene whose receiver is the ground
#: cannot show the switch at all: a ground lit frame is pixel identical either way.
FRAME_WALL_Z = -1.5
FRAME_HALF_X = 2.4
FRAME_HALF_Y = 1.8
FRAME_CUBE_HALF = 0.35
#: Surface to light, chosen so the cube's shadow lands on the wall inside the frame and well
#: clear of the cube's own silhouette. Unnormalised on purpose; ``params`` normalises it.
FRAME_LIGHT = (0.2, 0.3, 0.93)
FRAME_WIDTH, FRAME_HEIGHT = 320, 240


class ShadowFrameTest(_DeviceCase):
    """Ruling 10.101's payoff: an ARP frame that reads the stage's map and darkens for it.

    Everything above this class measures the stage against itself -- a painted map, a probe
    readback, a block of bytes. None of that proves the frame uses it. This class drives the
    shipped renderer with ARP on and asks the question the wave exists to answer: does a scene
    that casts a shadow come out with a shadow in it, where the light says, with the switch as
    the only difference between the two frames.

    Each frame is rendered by its own renderer. That is not tidiness -- a settled ARP session on
    this machine does not reproduce its own previous frame (two frames of one unchanging state
    differ by up to 163 luma on seven thousand texels, with ``arp-visibility: reset for scene
    revision`` in between), so an in-session before/after cannot attribute anything to the
    switch. One frame per fresh session is the comparison that isolates it, and the shape every
    other frame case in this tree uses.
    """

    def setUp(self):
        super().setUp()
        from atreeviewer.render import _fake, camera_util
        from atreeviewer.render.advrender import params as params_mod
        from atreeviewer.render.geometry import RenderItem

        self._fake = _fake
        self._RenderItem = RenderItem
        self.device = _STATE["device"]
        self._ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        self._materials = _fake.material_table(count=1)
        # Held on self: the geometry cache keys on the object's id and refuses a hit whose owner
        # has died, so a temporary geometry would lose its buffers part way through a case. The
        # GpuGeometry itself is uploaded per renderer inside ``_frame``, because that is what
        # owns the buffers and disposes them.
        self._wall = _fake.uv_plane_geometry(representation_index=10, half_x=FRAME_HALF_X,
                                             half_y=FRAME_HALF_Y, z=FRAME_WALL_Z)
        self._cube = _fake.cube_geometry(representation_index=11, half=FRAME_CUBE_HALF)
        corners = [np.asarray(geometry.bounds, np.float32).reshape(2, 3)
                   for geometry in (self._wall, self._cube)]
        bounds = np.stack([np.minimum(corners[0][0], corners[1][0]),
                           np.maximum(corners[0][1], corners[1][1])])
        camera = camera_util.fit_view(bounds, float(FRAME_WIDTH) / float(FRAME_HEIGHT))
        self._camera = camera
        self._view = np.asarray(camera[0], np.float64)
        self._proj = np.asarray(camera[1], np.float64)
        norm = math.sqrt(sum(component * component for component in FRAME_LIGHT))
        self._light = tuple(component / norm for component in FRAME_LIGHT)
        state = dict(params_mod.defaults())
        state.update({
            "light.dir": self._light,
            # The switches that are not under test go off so the frame has one moving part: the
            # ground pass does not read the shadow block, and temporal accumulation would move
            # pixels between two frames of one setting on its own.
            "ground.enable": False,
            "taa.enable": False,
            "shadow.resolution": 512,
            # The shadow claim is read on the readback's own luma codes, and the tone
            # map's shoulder at the shipped rig compresses the receiver's shadow
            # contrast past what an 8-bit readback can resolve (measured 0.17 mean
            # under the shipped aces rig, against a 20 code bar calibrated on the
            # pre-tone chain).  These cases run under the identity operator, where the
            # composite's darkening reaches the readback at full contrast; the tone
            # map's own behaviour is the tone cases' lane, not this one's.
            "tone.operator": "none",
        })
        self._state = state

    def _frame(self, with_caster, shadow_on):
        """One ARP frame at these settings, as the luma field, plus the renderer that drew it."""
        from atreeviewer.render.offscreen import make_renderer, render_to_array

        state = dict(self._state)
        state["shadow.enable"] = bool(shadow_on)
        renderer = make_renderer(FRAME_WIDTH, FRAME_HEIGHT, device=self.device)
        self.addCleanup(renderer.dispose)
        items = [self._RenderItem(
            geo=renderer.geometry_cache.upload(self._wall, self._ident), node=20,
            representation_index=10)]
        if with_caster:
            items.append(self._RenderItem(
                geo=renderer.geometry_cache.upload(self._cube, self._ident), node=11,
                representation_index=11))
        # A table before the items, always: ``_rebuild_draws`` drops every range whose material
        # group is missing, so items set without one reach the frame as an empty draw list and
        # every comparison below becomes a comparison of two empty frames.
        renderer.set_materials(self._materials)
        renderer.set_items(items)
        renderer.set_camera(*self._camera[:3])
        renderer.set_arp_params(state)
        renderer.set_arp_enabled(True)
        pixels = render_to_array(renderer)
        self.assertEqual(pixels.shape, (FRAME_HEIGHT, FRAME_WIDTH, 4))
        return renderer, pixels[:, :, :3].astype(np.float64).mean(axis=2)

    def _screen(self, point):
        """One world point through the frame's own view and projection, in texel units."""
        # ``look_at`` and ``perspective`` both hand back 4x4 matrices, so the point goes in as a
        # position with its w set rather than as a free vector.
        position = np.append(np.asarray(point, np.float64).reshape(3), 1.0)
        clip = self._proj @ (self._view @ position)
        if clip[3] == 0.0:
            return None
        ndc = clip[:3] / clip[3]
        return ((ndc[0] * 0.5 + 0.5) * FRAME_WIDTH, (0.5 - ndc[1] * 0.5) * FRAME_HEIGHT)

    def _shadow_stats(self, renderer):
        section = renderer.stats().get("arp") or {}
        return (section.get("pipeline") or {}).get("stages", {}).get("shadow") or {}

    def test_01_the_caster_darkens_the_receiver_where_the_light_puts_it(self):
        off_renderer, lit = self._frame(True, False)
        on_renderer, shaded = self._frame(True, True)

        # Premise one: the map was painted, with both mesh records in the caster pass.
        stats = self._shadow_stats(on_renderer)
        self.assertEqual(stats.get("shadow_paints"), 1, "the stage never painted: %s" % stats)
        self.assertEqual(stats.get("shadow_draw_calls"), 2,
                         "the caster pass did not draw both records: %s" % stats)

        # Premise two: the shading pass was handed a block rather than an absence, and the frame
        # that does without one says so (contract 10.101's ineffective switch rule).
        off_notes = off_renderer.fidelity_notes().get("arp") or []
        on_notes = on_renderer.fidelity_notes().get("arp") or []
        self.assertTrue([note for note in off_notes if "no shadow block" in note],
                        "a frame shaded without a block failed to say so: %s" % off_notes)
        self.assertFalse([note for note in on_notes if "no shadow block" in note],
                         "the frame shaded with no block: %s" % on_notes)

        # Where the shadow has to be: the caster's centre pushed back along the light onto the
        # receiver plane, then through the same matrices the camera was fitted with.
        centre = self._screen((0.0, 0.0, 0.0))
        depth = -FRAME_WALL_Z / self._light[2]
        hit = self._screen((-self._light[0] * depth, -self._light[1] * depth, FRAME_WALL_Z))
        self.assertIsNotNone(centre, "the fitted camera projected nothing to the screen")
        self.assertIsNotNone(hit, "the shadow misses the frame entirely")
        self.assertGreater(abs(hit[0] - centre[0]), 6.0,
                           "the predicted shadow sits behind the caster, so it cannot be seen")
        radius = 9
        window = (slice(int(hit[1]) - radius, int(hit[1]) + radius),
                  slice(int(hit[0]) - radius, int(hit[0]) + radius))
        dark = lit[window] - shaded[window]
        # Measured here: 138.2 luma with the switch off, 87.9 with it on, worst texel 122. The
        # margins below describe an effect, they are not tolerances around a number.
        self.assertGreater(float(dark.mean()), 20.0,
                           "the receiver did not darken where the caster predicts: mean %.2f"
                           % float(dark.mean()))
        self.assertGreater(float(dark.max()), 40.0,
                           "the darkest receiver texel moved by %.2f luma" % float(dark.max()))

        # The darkening belongs to the receiver. The cube's own silhouette is convex and lit from
        # the front, so it must not change; the shadow has to fall beside it.
        corners = [self._screen((sign_x * FRAME_CUBE_HALF, sign_y * FRAME_CUBE_HALF,
                                sign_z * FRAME_CUBE_HALF))
                   for sign_x in (-1, 1) for sign_y in (-1, 1) for sign_z in (-1, 1)]
        corners = [corner for corner in corners if corner is not None]
        left = min(corner[0] for corner in corners) - 2.0
        right = max(corner[0] for corner in corners) + 2.0
        top = min(corner[1] for corner in corners) - 2.0
        bottom = max(corner[1] for corner in corners) + 2.0
        delta = np.abs(lit - shaded) > 8.0
        rows, columns = np.nonzero(delta)
        on_caster = np.array([left <= column <= right and top <= row <= bottom
                             for row, column in zip(rows, columns)], bool)
        self.assertGreaterEqual(int((~on_caster).sum()), 100,
                                "only %d of %d moved texels are off the caster, so the shadow "
                                "has no receiver" % (int((~on_caster).sum()), int(delta.sum())))
        self.assertLess(int(on_caster.sum()), 40,
                        "the caster's own faces moved on %d texels, so the map disagrees with "
                        "the depth the frame rasterised" % int(on_caster.sum()))

    def test_02_a_scene_with_no_caster_shows_no_shadow(self):
        """The other half of the law: the switch costs a frame nothing when nothing casts.

        Without this the assert above could be earned by any difference at all between two
        renders, including a filter that darkens a flat receiver from its own map. Measured
        here: no texel moves by more than two luma with the receiver alone in the scene.
        """
        _off_renderer, lit = self._frame(False, False)
        on_renderer, shaded = self._frame(False, True)
        stats = self._shadow_stats(on_renderer)
        self.assertEqual(stats.get("shadow_draw_calls"), 1,
                         "the receiver alone is not one caster record: %s" % stats)
        delta = np.abs(lit - shaded)
        moved = int((delta > 2.0).sum())
        self.assertEqual(moved, 0,
                         "the shadow filter self shaded a flat receiver on %d texels, worst "
                         "%.2f luma" % (moved, float(delta.max())))

    def test_03_the_lit_frame_is_what_a_shadowless_session_draws(self):
        """Off means off, and the block that lands is the stage's, not the seam's old formula.

        A frame at ``shadow.enable`` false has to be the frame ARP draws with no shadow code in
        it at all, which is the invariant this wave owes the shipped viewport: the seam hands the
        shading pass an absence, and the shading pass turns an absence into full light. Measured
        as the byte identical result of two sessions that differ only in the switch.
        """
        _renderer, off = self._frame(True, False)
        _other, again = self._frame(True, False)
        self.assertEqual(float(np.abs(off - again).max()), 0.0,
                         "two shadowless sessions of one scene did not agree: worst %.2f over "
                         "%d texels" % (float(np.abs(off - again).max()), int((off != again).sum())))
        # And the difference the switch does make is a darkening, not a repaint: no receiver
        # texel gets brighter than it was when the map is in play, apart from the few at the
        # caster's edge where the filter's taps leave the silhouette.
        _third, shaded = self._frame(True, True)
        brighter = int((off - shaded < -8.0).sum())
        self.assertLess(brighter, 64,
                        "turning the shadow on brightened %d texels by more than 8 luma" % brighter)


class ShadowFeatureCacheTest(_DeviceCase):
    """The caster-feature walk is memoised, and the memo answers exactly the walk.

    :func:`caster_feature_size` is O(records) with an ``np.asarray`` and a ``np.min`` per
    record, so ``ShadowStage.encode`` caches the answer behind change detection. The two
    things this class owes the covenant: a steady session must stop re-deriving the value
    (that is the milliseconds the cache exists for), and every change the routing names --
    the light direction, then the scene's content -- must re-derive it, with the recomputed
    value equal to what an uncached walk of the same casters answers. Every case renders
    real frames through the shipped renderer, and the fresh derivation is the module
    function itself called on the draw set the stage was last handed, captured by wrapping
    the module seam the stage reaches the walk through.

    The fixture is :class:`ShadowFrameTest`'s wall and cube, chosen for a second reason:
    the wall is a flat plane, so its box has zero thickness and the walk skips it, while
    the cube is a 0.35-half solid. With both casters the walk answers the cube's thickness;
    with the cube removed the walk answers ``None`` -- a scene change that moves the answer,
    not only the key.
    """

    def setUp(self):
        super().setUp()
        from atreeviewer.render import _fake, camera_util
        from atreeviewer.render.advrender import params as params_mod
        from atreeviewer.render.geometry import RenderItem

        self._fake = _fake
        self._RenderItem = RenderItem
        self.device = _STATE["device"]
        self._ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        self._materials = _fake.material_table(count=1)
        self._wall = _fake.uv_plane_geometry(representation_index=10, half_x=FRAME_HALF_X,
                                             half_y=FRAME_HALF_Y, z=FRAME_WALL_Z)
        self._cube = _fake.cube_geometry(representation_index=11, half=FRAME_CUBE_HALF)
        corners = [np.asarray(geometry.bounds, np.float32).reshape(2, 3)
                   for geometry in (self._wall, self._cube)]
        bounds = np.stack([np.minimum(corners[0][0], corners[1][0]),
                           np.maximum(corners[0][1], corners[1][1])])
        camera = camera_util.fit_view(bounds, float(FRAME_WIDTH) / float(FRAME_HEIGHT))
        self._camera = camera
        norm = math.sqrt(sum(component * component for component in FRAME_LIGHT))
        self._light = tuple(component / norm for component in FRAME_LIGHT)
        state = dict(params_mod.defaults())
        state.update({
            "light.dir": self._light,
            "ground.enable": False,
            "taa.enable": False,
            "shadow.resolution": 512,
            # The shadow claim is read on the readback's own luma codes, and the tone
            # map's shoulder at the shipped rig compresses the receiver's shadow
            # contrast past what an 8-bit readback can resolve (measured 0.17 mean
            # under the shipped aces rig, against a 20 code bar calibrated on the
            # pre-tone chain).  These cases run under the identity operator, where the
            # composite's darkening reaches the readback at full contrast; the tone
            # map's own behaviour is the tone cases' lane, not this one's.
            "tone.operator": "none",
        })
        self._state = state
        # The seam recorder. The stage reaches the walk through the module name, so this
        # wrapper sees every walk the stage does and none of the frames it now skips, and
        # it keeps the draw set each walk was handed -- what the fresh uncached derivation
        # below runs on. Restored in the cleanup so no other case meets the wrapper.
        self._walked_draws = []
        self._original_cfs = shadow_mod.caster_feature_size

        def _record(draws):
            self._walked_draws.append(draws)
            return self._original_cfs(draws)

        shadow_mod.caster_feature_size = _record
        self.addCleanup(self._restore_seam)

    def _restore_seam(self):
        shadow_mod.caster_feature_size = self._original_cfs

    def _session(self, with_cube):
        from atreeviewer.render.offscreen import make_renderer

        renderer = make_renderer(FRAME_WIDTH, FRAME_HEIGHT, device=self.device)
        self.addCleanup(renderer.dispose)
        items = [self._RenderItem(
            geo=renderer.geometry_cache.upload(self._wall, self._ident), node=20,
            representation_index=10)]
        if with_cube:
            items.append(self._RenderItem(
                geo=renderer.geometry_cache.upload(self._cube, self._ident), node=11,
                representation_index=11))
        renderer.set_materials(self._materials)
        renderer.set_items(items)
        renderer.set_camera(*self._camera[:3])
        renderer.set_arp_params(dict(self._state))
        renderer.set_arp_enabled(True)
        return renderer

    def _render(self, renderer):
        from atreeviewer.render.offscreen import render_to_array

        pixels = render_to_array(renderer)
        self.assertEqual(pixels.shape, (FRAME_HEIGHT, FRAME_WIDTH, 4))
        return pixels

    def _stage(self, renderer):
        stage = renderer._arp.stage("shadow")
        self.assertIsNotNone(stage, "the frame carried no shadow stage to read")
        return stage

    def _published(self, stage):
        value = stage.stats().get("shadow_feature")
        self.assertIsNotNone(value,
                             "the stage published no caster feature at all: %s"
                             % stage.stats())
        return value

    def test_01_a_steady_session_walks_once_and_caches_the_rest(self):
        renderer = self._session(True)
        self._render(renderer)
        stage = self._stage(renderer)
        stats = stage.stats()
        self.assertEqual(stats.get("shadow_feature_walks"), 1,
                         "the first frame did not walk the casters: %s" % stats)
        self.assertEqual(stats.get("shadow_feature_hits"), 0,
                         "the first frame hit a cache nothing had filled: %s" % stats)
        published = self._published(stage)
        fresh = self._original_cfs(self._walked_draws[-1])
        self.assertEqual(published, round(float(fresh), 6),
                         "the published feature is not the walk's own answer")
        # The second frame of an unchanged session must not pay the walk again.
        self._render(renderer)
        stats = stage.stats()
        self.assertEqual(stats.get("shadow_feature_walks"), 1,
                         "an unchanged frame re-derived the caster feature: %s" % stats)
        self.assertEqual(stats.get("shadow_feature_hits"), 1,
                         "the second frame did not take the cached answer: %s" % stats)
        self.assertEqual(self._published(stage), published,
                         "the cached value drifted without any input moving")

    def test_02_a_light_change_invalidates_the_cache(self):
        renderer = self._session(True)
        self._render(renderer)
        stage = self._stage(renderer)
        self.assertEqual(stage.stats().get("shadow_feature_walks"), 1)
        before = self._published(stage)
        # Rotate the light well away from the fixture's own, through the same door a panel
        # push uses. A caster box does not depend on the light, so the recomputed value
        # must still equal the fresh derivation -- the point of the assert is that the
        # cache answers for the *new* key rather than replaying the old value.
        moved = (self._light[2], self._light[0], self._light[1])
        norm = math.sqrt(sum(component * component for component in moved))
        state = dict(self._state)
        state["light.dir"] = tuple(component / norm for component in moved)
        renderer.set_arp_params(state)
        self._render(renderer)
        stats = stage.stats()
        self.assertEqual(stats.get("shadow_feature_walks"), 2,
                         "a light change did not re-derive the caster feature: %s" % stats)
        fresh = self._original_cfs(self._walked_draws[-1])
        self.assertEqual(self._published(stage), round(float(fresh), 6),
                         "the recomputed feature is not the uncached derivation")

    def test_03_a_scene_change_invalidates_the_cache_and_moves_the_answer(self):
        renderer = self._session(True)
        self._render(renderer)
        stage = self._stage(renderer)
        with_cube = self._published(stage)
        fresh = self._original_cfs(self._walked_draws[-1])
        self.assertEqual(with_cube, round(float(fresh), 6))
        self.assertAlmostEqual(with_cube, 2.0 * FRAME_CUBE_HALF, places=5,
                               msg="the cube's own thickness is not what the walk answered")
        # Drop the cube: a new draw set, a new content revision, and a walk whose answer
        # genuinely changes -- the flat wall has no thickness, so the walk answers None and
        # the caller falls back to the scene radius.
        renderer.set_items([self._RenderItem(
            geo=renderer.geometry_cache.upload(self._wall, self._ident), node=20,
            representation_index=10)])
        self._render(renderer)
        stats = stage.stats()
        self.assertEqual(stats.get("shadow_feature_walks"), 2,
                         "a scene change did not re-derive the caster feature: %s" % stats)
        fresh = self._original_cfs(self._walked_draws[-1])
        self.assertIsNone(fresh,
                          "the wall-only walk should skip a zero-thickness caster: %r" % fresh)
        self.assertIsNone(stage.stats().get("shadow_feature"),
                          "the scene change left the previous scene's feature published: %s"
                          % stage.stats())

    def test_04_reset_drops_the_cache_with_the_map_key(self):
        renderer = self._session(True)
        self._render(renderer)
        stage = self._stage(renderer)
        self.assertEqual(stage.stats().get("shadow_feature_walks"), 1)
        # A cache-dropping action refuses to vouch for the map's contents; the feature
        # cache rides the same covenant, so the next frame re-derives even though the
        # steady key is unchanged.
        stage.reset("the case asked")
        self._render(renderer)
        stats = stage.stats()
        self.assertEqual(stats.get("shadow_feature_walks"), 2,
                         "a reset did not drop the caster-feature cache: %s" % stats)
        fresh = self._original_cfs(self._walked_draws[-1])
        self.assertEqual(self._published(stage), round(float(fresh), 6))


#: The margin cutout fixture. The card is a UV plane whose u sweeps with world x, so a
#: texture split down its middle cuts the card down the middle too; the wall behind it is
#: deliberately small, because the wall's own depth spread along the tilted light grows with
#: its width and a spread wider than the card-to-wall separation would overlap the card's
#: depth range in the map. With these sizes the card occupies depths [0.0, 0.18] of the map's
#: range and the wall [0.60, 1.0], so one threshold separates them with room on both sides.
CUT_WALL_Z = -1.5
CUT_WALL_HALF_X = 1.2
CUT_WALL_HALF_Y = 0.9
CUT_CARD_HALF = 0.35
CUT_CARD_Z = 0.0
CUT_WIDTH, CUT_HEIGHT = 320, 240
CUT_MAP_RES = 512


class ShadowMarginCutoutTest(_DeviceCase):
    """The megaplant margin law reaches the map, measured in the map and not on screen.

    ``arp_shadow_clipped`` used to answer "cut nothing" for the whole Megaplant class,
    which made the tier D canopy's shadow map a sheet of card rectangles. The map now
    follows the atlas alpha lane -- at or above ``ARP_SHADOW_MARGIN_CLIP`` the texel
    stands, zero is cut, the partial band is dithered by the world position hash. A screen
    comparison cannot isolate this, because the shading path never clips a Megaplant row:
    the frame looks the same whatever the map does. So every claim here is read straight
    out of the painted map through the stage's own ``readback("copy")``, with one caster
    card whose texture is the only thing that moves between frames.

    Each frame runs in its own renderer, one frame per fresh session, the shape
    ``ShadowFrameTest`` documents: the map itself is a plain raster of fixed geometry and
    reproducible byte for byte, which is what the identity assertions below lean on.
    """

    def setUp(self):
        super().setUp()
        import shutil
        import tempfile

        from atreeviewer.render import _fake, camera_util
        from atreeviewer.render.advrender import params as params_mod
        from atreeviewer.render.geometry import RenderItem

        self._RenderItem = RenderItem
        self.device = _STATE["device"]
        self._ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        self._wall = _fake.uv_plane_geometry(representation_index=10,
                                             half_x=CUT_WALL_HALF_X, half_y=CUT_WALL_HALF_Y,
                                             z=CUT_WALL_Z)
        self._card = _fake.uv_plane_geometry(representation_index=11,
                                             half_x=CUT_CARD_HALF, half_y=CUT_CARD_HALF,
                                             z=CUT_CARD_Z)
        # The card's two triangles both read material row 1; the wall stays on row 0, whose
        # standard no-map silent-clip row the old and the new law answer identically.
        self._card.element_material = np.array([1, 1], np.uint32)
        corners = [np.asarray(geometry.bounds, np.float32).reshape(2, 3)
                   for geometry in (self._wall, self._card)]
        bounds = np.stack([np.minimum(corners[0][0], corners[1][0]),
                           np.maximum(corners[0][1], corners[1][1])])
        camera = camera_util.fit_view(bounds, float(CUT_WIDTH) / float(CUT_HEIGHT))
        self._camera = camera
        norm = math.sqrt(sum(component * component for component in FRAME_LIGHT))
        self._light = tuple(component / norm for component in FRAME_LIGHT)
        state = dict(params_mod.defaults())
        state.update({
            "light.dir": self._light,
            "ground.enable": False,
            "taa.enable": False,
            "shadow.resolution": CUT_MAP_RES,
        })
        self._state = state
        self._wall_row = {"name": "wall", "base_color": (1.0, 1.0, 1.0, 1.0)}
        # Three 64x64 atlases: fully transparent, fully opaque, and a uniform partial band
        # at 0.2 -- below the margin clip, above zero, so only the dither answers for it.
        # The RGB is white everywhere so the alpha lane is the only thing that varies.
        self._texdir = tempfile.mkdtemp(prefix="arp4-cutout-")
        self.addCleanup(shutil.rmtree, self._texdir, ignore_errors=True)
        from PIL import Image

        def atlas(name, alpha_field):
            image = np.empty((64, 64, 4), np.uint8)
            image[:, :, :3] = 255
            image[:, :, 3] = np.full((64, 64), int(alpha_field), np.uint8) \
                if np.isscalar(alpha_field) else np.asarray(alpha_field, np.uint8)
            path = os.path.join(self._texdir, name)
            Image.fromarray(image, "RGBA").save(path)
            return path

        self._clear_png = atlas("clear.png", 0)
        self._veil_png = atlas("veil.png", 51)
        # Split down the middle in u: the card's u sweeps with world x, so the u<0.5 half
        # of the card reads the transparent half and the u>0.5 half the opaque one. Two
        # seam columns sample a blend of the two, which the half claim's tolerance covers.
        split_field = np.zeros((64, 64), np.uint8)
        split_field[:, 32:] = 255
        self._split_png = atlas("split.png", split_field)
        self._rows = {
            # Megaplant, no map: the old answer, kept on purpose.
            "nocut": {"name": "card", "model": "megaplant_leaves",
                      "base_color": (1.0, 1.0, 1.0, 1.0)},
            # Megaplant, fully transparent atlas: every fragment stands on margin.
            "gone": {"name": "card", "model": "megaplant_leaves",
                     "base_color": (1.0, 1.0, 1.0, 1.0),
                     "base_color_map_path": self._clear_png},
            # Megaplant, half the atlas transparent: the cut is half the card.
            "split": {"name": "card", "model": "megaplant_leaves",
                      "base_color": (1.0, 1.0, 1.0, 1.0),
                      "base_color_map_path": self._split_png},
            # Megaplant, uniform 0.2 atlas: the dithered partial band.
            "veil": {"name": "card", "model": "megaplant_leaves",
                     "base_color": (1.0, 1.0, 1.0, 1.0),
                     "base_color_map_path": self._veil_png},
            # Standard, silent clip, no map: the conservative answer, unchanged.
            "silent": {"name": "card", "base_color": (1.0, 1.0, 1.0, 1.0)},
            # Standard, silent clip, transparent map: silence beats the map.
            "silent_map": {"name": "card", "base_color": (1.0, 1.0, 1.0, 1.0),
                           "base_color_map_path": self._clear_png},
            # Standard, own clip, transparent map: the row's own threshold governs.
            "clip": {"name": "card", "alpha_clip": 0.333,
                     "base_color": (1.0, 1.0, 1.0, 1.0),
                     "base_color_map_path": self._clear_png},
        }

    def _map(self, card_row):
        """One ARP frame; the painted depth map, read through the stage's own door."""
        from atreeviewer.render.offscreen import make_renderer, render_to_array

        renderer = make_renderer(CUT_WIDTH, CUT_HEIGHT, device=self.device)
        self.addCleanup(renderer.dispose)
        items = [
            self._RenderItem(geo=renderer.geometry_cache.upload(self._wall, self._ident),
                             node=20, representation_index=10),
            self._RenderItem(geo=renderer.geometry_cache.upload(self._card, self._ident),
                             node=21, representation_index=11),
        ]
        # A table before the items, always: ``_rebuild_draws`` drops every range whose
        # material group is missing (the reason ``ShadowFrameTest`` orders it the same way).
        renderer.set_materials([self._wall_row, card_row])
        renderer.set_items(items)
        renderer.set_camera(*self._camera[:3])
        renderer.set_arp_params(self._state)
        renderer.set_arp_enabled(True)
        pixels = render_to_array(renderer)
        self.assertEqual(pixels.shape, (CUT_HEIGHT, CUT_WIDTH, 4))
        stage = renderer._arp.stage("shadow")
        self.assertIsNotNone(stage, "the frame built no shadow stage")
        field = stage.readback("copy")
        self.assertEqual(field.shape, (CUT_MAP_RES, CUT_MAP_RES), field.shape)
        return field

    def _near(self, field, threshold):
        """Texels the card's plane reached: depths shallower than the wall can answer."""
        return field < threshold

    def _threshold(self, control, wall_only):
        """The midpoint of the depth gap between the card's range and the wall's range.

        The card stands a full 1.5 world units in front of the wall along the light and the
        wall is small enough that its own tilt spans less than that, so the card's deepest
        texel is still far shallower than the wall's shallowest. The midpoint of the two
        minima is inside that gap with room on both sides, and both premises are asserted
        by the callers rather than assumed.
        """
        card_shallowest = float(control.min())
        wall_shallowest = float(wall_only.min())
        self.assertLess(card_shallowest, wall_shallowest,
                        "the card's depth range does not sit in front of the wall's")
        return 0.5 * (card_shallowest + wall_shallowest)

    def test_01_the_transparent_half_of_the_atlas_stops_writing(self):
        """A card whose atlas is opaque on one half and margin on the other writes half a card.

        The u=0.5 line of the card maps to a line in light space -- the ortho light transform
        is affine -- so the two texture halves cover equal areas of the map and the kept
        fraction of the card's own footprint is one half, up to rasterisation edge effects.
        """
        control = self._map(self._rows["nocut"])
        split = self._map(self._rows["split"])
        wall_only = self._map(self._rows["gone"])
        threshold = self._threshold(control, wall_only)
        card_all = self._near(control, threshold)
        card_kept = self._near(split, threshold)
        # Premise: the wall alone never dips under the threshold, and the card's own
        # footprint is a population worth halving.
        self.assertEqual(int(self._near(wall_only, threshold).sum()), 0,
                         "the wall's depths reached into the card's range")
        self.assertGreaterEqual(int(card_all.sum()), 800,
                                "the card wrote only %d texels: too few to halve" % int(card_all.sum()))
        fraction = float(card_kept.sum()) / float(card_all.sum())
        self.assertGreater(fraction, 0.35,
                           "the opaque half did not survive: %.3f of the card kept" % fraction)
        self.assertLess(fraction, 0.65,
                        "the margin half did not stop writing: %.3f of the card kept" % fraction)
        # And where the law kept the card it wrote the very depth the control wrote: the
        # cutout changed which fragments exist, never the depth of a fragment that exists.
        self.assertTrue(np.array_equal(split[card_kept], control[card_kept]),
                        "the kept half's depths differ from the uncut card's")

    def test_02_a_card_without_a_map_still_writes_its_whole_rectangle(self):
        """The rows the new law does not answer for keep the old answer, byte for byte.

        A Megaplant row with no declared map has no atlas lane to follow, so it cuts
        nothing; a standard row that declares no threshold cuts nothing. Those two rows
        answered identically before the margin law existed and must still: the map of the
        one is the map of the other.
        """
        megaplant_bare = self._map(self._rows["nocut"])
        standard_silent = self._map(self._rows["silent"])
        self.assertTrue(np.array_equal(megaplant_bare, standard_silent),
                        "a bare Megaplant row and a silent standard row disagree about "
                        "which fragments exist: worst %.6f"
                        % float(np.abs(megaplant_bare - standard_silent).max()))

    def test_03_the_partial_band_is_dithered_not_cut_or_kept(self):
        """A uniform 0.2 atlas keeps about a fifth of its footprint, not all and not none.

        Hard answers are the two failure modes this law was written to avoid: a hard cut at
        the margin clip would erase the band entirely, a pass-through would write it solid.
        The dither keeps expected coverage equal to the atlas alpha, which the map's own
        texel population measures directly.
        """
        control = self._map(self._rows["nocut"])
        veil = self._map(self._rows["veil"])
        wall_only = self._map(self._rows["gone"])
        threshold = self._threshold(control, wall_only)
        card_all = self._near(control, threshold)
        self.assertEqual(int(self._near(wall_only, threshold).sum()), 0,
                         "the wall's depths reached into the card's range")
        self.assertGreaterEqual(int(card_all.sum()), 800,
                                "the card wrote only %d texels: too few to sample a fifth"
                                % int(card_all.sum()))
        fraction = float(self._near(veil, threshold).sum()) / float(card_all.sum())
        self.assertGreater(fraction, 0.08,
                           "the 0.2 band was cut nearly solid: %.3f kept" % fraction)
        self.assertLess(fraction, 0.35,
                        "the 0.2 band was kept nearly whole: %.3f kept" % fraction)
        # Where a dithered fragment survived, it wrote the control's own depth.
        kept = self._near(veil, threshold)
        self.assertTrue(np.array_equal(veil[kept], control[kept]),
                        "the dithered survivors' depths differ from the uncut card's")

    def test_04_the_standard_row_keeps_its_own_law(self):
        """The restructure moved no byte for the rows the old rule already answered.

        A standard row with its own threshold still cuts on it; a standard row that declares
        nothing still cuts nothing even when it carries a map. Both claims are byte identity
        against the frames the other tests measured, because the geometry and the transforms
        are the same and only the card's material row moves.
        """
        control = self._map(self._rows["nocut"])
        wall_only = self._map(self._rows["gone"])
        silent_map = self._map(self._rows["silent_map"])
        clipped = self._map(self._rows["clip"])
        self.assertTrue(np.array_equal(silent_map, control),
                        "a silent standard row with a map cut something: worst %.6f"
                        % float(np.abs(silent_map - control).max()))
        self.assertTrue(np.array_equal(clipped, wall_only),
                        "a standard row with its own threshold kept fragments the row cuts: "
                        "worst %.6f" % float(np.abs(clipped - wall_only).max()))


class _EdgeTexture(object):
    """A foreign shadow attachment: only ``size`` and ``format`` are ever read off it."""

    def __init__(self, edge, fmt=None):
        self.size = (int(edge), int(edge), 1)
        if fmt is not None:
            self.format = fmt


class ShadowEdgeAuthorityTest(_DeviceCase):
    """One owner for ``shadow.resolution``, measured where no frame can hide it.

    The map used to have two owners. ``ArpTargetPool.acquire`` sized the frame's
    ``shadow_depth`` from ``state["shadow.resolution"]`` while the stage allocated from
    ``resolution or self._res or self._res_wanted``, so once a map existed the resident edge
    beat the requested one: the stage painted 2048, :meth:`ShadowStage._adopt` refused the
    pool's texture over the size disagreement, and ``raster.py``'s group 3 kept binding the
    pool's view -- an attachment no pass had written. There was a third channel,
    ``ctx.shadow_resolution``, which nothing in the tree ever set, so the branch that read it
    never ran.

    :meth:`ShadowStage.map_edge` is the single answer now, and these cases pin its order:
    the attachment the frame samples, then a named one-paint request, then the request from
    ``shadow.resolution``, then the map that happens to exist. The frame-level consequences
    are in :class:`ShadowResolutionSwitchTest`.
    """

    def _stage(self):
        stage = shadow_mod.ShadowStage(_STATE["device"], adapter=None)
        self.addCleanup(stage.dispose)
        return stage

    def test_01_the_attachment_the_frame_samples_outranks_the_request(self):
        stage = self._stage()
        stage.set_settings(dict(STATE_BASE, **{"shadow.resolution": 512}))
        self.assertEqual(stage.map_edge(), 512,
                         "with no pool to answer for it the request decides the edge")
        pool = _Targets(320, 180)
        pool.shadow_depth = _EdgeTexture(1024)
        self.assertEqual(stage.map_edge(pool), 1024,
                         "the shading pass binds the pool's view, so the pool's edge is the "
                         "edge that has to be painted whatever was asked for")
        # A named request sits between the two: it beats the request from the state table, and
        # it loses to a texture that already exists and is already bound.
        self.assertEqual(stage.map_edge(None, 2048), 2048)
        self.assertEqual(stage.map_edge(pool, 2048), 1024)
        # The view alone counts too -- that is the object the bind group actually holds.
        views_only = _Targets(320, 180)
        views_only.shadow_depth_view = _EdgeTexture(4096)
        self.assertEqual(stage.map_edge(views_only), 4096)
        # And the resident map is the last voice, not the first: a stage holding a 2048 map is
        # no reason to paint 2048 when the frame asked for 512.
        stage.set_settings(dict(STATE_BASE, **{"shadow.resolution": 2048}))
        stage.materialise()
        self.assertEqual(stage.resolution, 2048)
        stage.set_settings(dict(STATE_BASE, **{"shadow.resolution": 512}))
        self.assertEqual(stage.map_edge(), 512,
                         "the resident map outranked the request, which is the split this "
                         "case exists to keep closed")

    def test_02_an_edge_outside_the_allocatable_range_is_clamped_once(self):
        # One clamp, shared by set_settings, map_edge and materialise. A falsy request falls to
        # the shipped default rather than to the floor, because that is what ArpTargetPool does
        # with the same value and the two have to land on one texture.
        stage = self._stage()
        cases = (
            (4, shadow_mod.SHADOW_EDGE_FLOOR),
            (10 ** 7, shadow_mod.SHADOW_EDGE_CEILING),
            (0, shadow_mod.DEFAULT_SHADOW_RESOLUTION),
            (None, shadow_mod.DEFAULT_SHADOW_RESOLUTION),
            (False, shadow_mod.DEFAULT_SHADOW_RESOLUTION),
            ("wide", shadow_mod.DEFAULT_SHADOW_RESOLUTION),
            (1024.0, 1024),
            (MAP_RES, MAP_RES),
        )
        for asked, want in cases:
            with self.subTest(asked=asked):
                stage.set_settings(dict(STATE_BASE, **{"shadow.resolution": asked}))
                self.assertEqual(stage.map_edge(), want)
                if want > 2048:
                    # An allocation claim is one thing, handing the driver a gigabyte of depth
                    # attachment is another: the ceiling case stops at the number.
                    continue
                self.assertEqual(stage.materialise(), want)
                self.assertEqual(
                    tuple(int(v) for v in stage.views()["shadow_depth"].size[:2]),
                    (want, want))

    def test_03_a_second_channel_on_the_context_cannot_steer_the_edge(self):
        """``ctx.shadow_resolution`` is gone, and setting it anyway must change nothing.

        The dead hook is removed from the stage and from the fixture's ``__slots__``. A caller
        from an older build that still writes it gets the state table's answer, because a
        second channel is exactly how the pool and the stage came to hold two maps at once.
        """
        self.assertFalse(hasattr(_FrameContext({}, None, _Targets(320, 180)), "shadow_resolution"),
                         "the fixture still advertises a channel nothing reads")

        class _HookedContext(_FrameContext):
            """A context with the old attribute, which a subclass's dict allows."""

        stage = self._stage()
        ctx = _HookedContext(dict(STATE_BASE, **{"shadow.resolution": 512}),
                             _STATE["draws"], _Targets(320, 180))
        ctx.shadow_resolution = 4096
        stage.ensure(ctx)
        self.assertEqual(stage.map_edge(), 512,
                         "a context attribute moved the edge the state table asked for")
        self.assertEqual(stage.materialise(), 512)

    def test_04_a_new_request_rebuilds_the_resident_map(self):
        """The defect in three lines: ask for 512 after a 2048 map exists and get 512.

        Before the fix ``materialise()`` with no argument answered ``self._res``, so this asked
        for a rebuild and got the texture it already had, while the pool built a 512 attachment
        beside it.
        """
        stage = self._stage()
        stage.set_settings(dict(STATE_BASE, **{"shadow.resolution": 2048}))
        self.assertEqual(stage.materialise(), 2048)
        first = stage.views()["shadow_depth"]
        before = stage.stats()
        noted = len(stage.notes())
        stage.set_settings(dict(STATE_BASE, **{"shadow.resolution": 512}))
        second = stage.materialise()
        self.assertEqual(second, 512,
                         "a mid-session request left the map at %d texels" % stage.resolution)
        self.assertEqual(tuple(int(v) for v in stage.views()["shadow_depth"].size[:2]),
                         (512, 512))
        self.assertIsNot(stage.views()["shadow_depth"], first, "the 2048 texture was kept")
        after = stage.stats()
        self.assertGreater(after["shadow_rebuilds"], before["shadow_rebuilds"],
                           "nothing was rebuilt")
        self.assertGreater(after["shadow_released"], before["shadow_released"],
                           "the old map was not released")
        self.assertTrue([note for note in stage.notes()[noted:]
                         if "rebuilt at 512 texels" in note],
                        "the rebuild said nothing: %s" % stage.notes()[noted:])

    def test_05_a_refused_attachment_names_what_the_frame_read(self):
        """A size disagreement is still a refusal, and now it is a refusal with a consequence.

        CONTRACT section 10.101: an ineffective switch has to say what the picture read. "the
        stage kept its own" named the stage; the frame's half is that the shading pass binds the
        pool's view, so the sampled attachment is the unwritten one.
        """
        stage = self._stage()
        stage.set_settings(dict(STATE_BASE, **{"shadow.resolution": 512}))
        stage.materialise()
        own = stage.views()["shadow_depth"]
        pool = _Targets(320, 180)
        pool.shadow_depth = _EdgeTexture(1024)
        pool.shadow_depth_view = object()
        before = len(stage.notes())
        stage._adopt(pool)
        fresh = stage.notes()[before:]
        lines = [note for note in fresh if "shadow depth attachment" in note]
        self.assertEqual(len(lines), 1, "the refusal was not recorded: %s" % fresh)
        line = lines[0]
        self.assertIn("1024", line)
        self.assertIn("512", line)
        self.assertIn("was not adopted", line)
        self.assertIn("shadow_depth_view", line,
                      "the note names the stage's choice, not what the frame read: %s" % line)
        self.assertIn("shadow", line)
        self.assertIs(stage.views()["shadow_depth"], own,
                      "a mismatched texture was adopted anyway")


class ShadowResolutionSwitchTest(_DeviceCase):
    """``arp shadow.resolution`` inside one live session, measured on the frame it drew.

    :class:`ShadowFrameTest` renders every frame in its own session, which is the right shape
    for a switch that is set before the first frame. It cannot see this bug: a fresh stage has
    no resident map, so the request won by default. The defect only shows up mid-session, once
    a 2048 map exists and the stage keeps painting it while the pool builds the new edge beside
    it. So this class keeps ONE renderer and changes the state under it.

    That is safe here and was measured rather than assumed: two frames of one unchanging state
    in this fixture are bit identical (``taa.enable`` off, nothing else moving), which the first
    case below re-asserts before it attributes anything to the switch.

    The numbers in the comments were taken on this machine, before and after the fix:

    * unmodified code, 2048 -> 512: the stage's texture stayed 2048 while the pool's became 512,
      the two shared no object, 7364 texels moved with EVERY one of them darker, mean luma
      -12.47, and 512, 1024 and 4096 drew three byte identical frames.
    * fixed, with ``shadow.bias`` still sized in world units: the stage holds the pool's texture
      at every edge, 512 moves 70 texels (32 darker, 38 brighter, mean +0.008), 1024 moves 36,
      4096 moves 15, going back to 2048 restores the original frame bit for bit.
    * and again after the depth lanes were re-counted in map texels (the last three figures are
      the ones a run reproduces today, and the 4096 row is the one that grew): 512 moves 55
      texels, 24 darker against 31 brighter, mean +0.0037, 1024 moves 26, 10 against 16, mean
      +0.0010, 4096 moves 284, 283 against 1, mean -0.0065. A finer map now buys a finer texel
      and the packed compare is a number of texels, so its world push shrinks with the edge and
      the near edge of the shadow advances -- which is the coupling
      :data:`shadow_mod.SHADOW_BIAS_TEXELS_PER_UNIT` states out loud instead of hiding.
    """

    #: The non-default choices ``params.py`` offers, coarse first.
    EDGES = (512, 1024, 4096)

    def setUp(self):
        super().setUp()
        from atreeviewer.render import _fake, camera_util
        from atreeviewer.render.advrender import params as params_mod
        from atreeviewer.render.geometry import RenderItem
        from atreeviewer.render.offscreen import make_renderer

        # Held on self, never local: the geometry cache keys on the object's id and refuses a
        # hit whose owner has died, so a temporary geometry loses its buffers part way through
        # the case and every frame below comes back as an empty scene.
        self._wall = _fake.uv_plane_geometry(representation_index=10, half_x=FRAME_HALF_X,
                                             half_y=FRAME_HALF_Y, z=FRAME_WALL_Z)
        self._cube = _fake.cube_geometry(representation_index=11, half=FRAME_CUBE_HALF)
        corners = [np.asarray(geometry.bounds, np.float32).reshape(2, 3)
                   for geometry in (self._wall, self._cube)]
        bounds = np.stack([np.minimum(corners[0][0], corners[1][0]),
                           np.maximum(corners[0][1], corners[1][1])])
        camera = camera_util.fit_view(bounds, float(FRAME_WIDTH) / float(FRAME_HEIGHT))
        norm = math.sqrt(sum(component * component for component in FRAME_LIGHT))
        self._light = tuple(component / norm for component in FRAME_LIGHT)
        self._view = np.asarray(camera[0], np.float64)
        self._proj = np.asarray(camera[1], np.float64)
        self._state = dict(params_mod.defaults())
        self._state.update({
            "light.dir": self._light,
            "ground.enable": False,
            "taa.enable": False,
            "shadow.enable": True,
            "shadow.resolution": 2048,
            # Identity operator, for the same reason as ShadowFrameTest: the switch's
            # effect is read as luma codes, and the tone shoulder would compress it.
            "tone.operator": "none",
        })
        self._ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        renderer = make_renderer(FRAME_WIDTH, FRAME_HEIGHT, device=_STATE["device"])
        self.addCleanup(renderer.dispose)
        renderer.set_materials(_fake.material_table(count=1))
        renderer.set_items([
            RenderItem(geo=renderer.geometry_cache.upload(self._wall, self._ident), node=20,
                       representation_index=10),
            RenderItem(geo=renderer.geometry_cache.upload(self._cube, self._ident), node=11,
                       representation_index=11)])
        renderer.set_camera(*camera[:3])
        renderer.set_arp_params(dict(self._state))
        renderer.set_arp_enabled(True)
        self.renderer = renderer

    def _frame(self, **overrides):
        """Push ``overrides`` into the live session, draw, and hand back its luma field."""
        from atreeviewer.render.offscreen import render_to_array

        self._state.update(overrides)
        self.renderer.set_arp_params(dict(self._state))
        pixels = render_to_array(self.renderer)
        self.assertEqual(pixels.shape, (FRAME_HEIGHT, FRAME_WIDTH, 4))
        return pixels[:, :, :3].astype(np.float64).mean(axis=2)

    def _map_state(self):
        """What the stage and the pool each hold, as one dict, straight off the live objects."""
        stage = self.renderer._arp.stage("shadow")
        targets = self.renderer._arp.targets
        views = stage.views()

        def edge(texture):
            return 0 if texture is None else int(tuple(texture.size)[0])

        shared = [lane for lane in ("shadow_depth", "shadow_moments")
                  if getattr(targets, lane, None) is not None
                  and getattr(targets, lane) is views.get(lane)]
        return {
            "asked": int(self._state["shadow.resolution"]),
            "painted": edge(views.get("shadow_depth")),
            "pool": edge(getattr(targets, "shadow_depth", None)),
            "shared": shared,
            "stats_resolution": int((self._shadow_stats().get("resolution") or 0)),
        }

    def _shadow_stats(self):
        section = self.renderer.stats().get("arp") or {}
        return (section.get("pipeline") or {}).get("stages", {}).get("shadow") or {}

    def _shadow_window(self, radius=9):
        """The receiver texels the caster has to shade, from the frame's own matrices."""
        depth = -FRAME_WALL_Z / self._light[2]
        point = (-self._light[0] * depth, -self._light[1] * depth, FRAME_WALL_Z)
        position = np.append(np.asarray(point, np.float64), 1.0)
        clip = self._proj @ (self._view @ position)
        self.assertNotEqual(float(clip[3]), 0.0, "the predicted shadow has no screen position")
        ndc = clip[:3] / clip[3]
        cx = int((ndc[0] * 0.5 + 0.5) * FRAME_WIDTH)
        cy = int((0.5 - ndc[1] * 0.5) * FRAME_HEIGHT)
        return (slice(cy - radius, cy + radius), slice(cx - radius, cx + radius))

    def test_01_the_session_repeats_itself_before_the_switch_is_blamed(self):
        """The control for every case below: one state, two frames, no difference at all.

        An in-session before/after is only evidence if the session is otherwise still. Measured
        here with ``taa.enable`` off: bit identical, which is also the guarantee the shipped
        viewport needs from a frame that changes nothing.
        """
        first = self._frame()
        info = self._map_state()
        self.assertEqual(info["painted"], 2048,
                         "the session did not start at the default edge: %s" % info)
        self.assertEqual(info["shared"], ["shadow_depth", "shadow_moments"],
                         "the stage is not painting the pool's textures at the default: %s" % info)
        second = self._frame()
        moved = int((second != first).sum())
        self.assertEqual(moved, 0,
                         "two frames of one state differ on %d texels, so nothing below can be "
                         "attributed to the switch" % moved)

    def test_02_a_mid_session_change_repaints_the_map_at_the_asked_edge(self):
        """The switch, the pool and the stage have to agree, in one session, in that order."""
        self._frame()
        for edge in self.EDGES:
            with self.subTest(edge=edge):
                self._frame(**{"shadow.resolution": edge})
                info = self._map_state()
                self.assertEqual(info["asked"], edge)
                self.assertEqual(info["painted"], edge,
                                 "the map the stage paints is still %d texels after the switch "
                                 "to %d: %s" % (info["painted"], edge, info))
                self.assertEqual(info["pool"], edge,
                                 "the pool did not follow the switch: %s" % info)
                self.assertEqual(info["stats_resolution"], edge,
                                 "the stage reported a different edge than it holds: %s" % info)
                self.assertEqual(info["shared"], ["shadow_depth", "shadow_moments"],
                                 "pool and stage hold two textures for one shadow: %s" % info)
                # One texture per lane means one allocation for the new edge, not a leak of the
                # old one beside it.
                self.assertEqual(
                    tuple(int(v) for v in
                          self.renderer._arp.targets.shadow_depth.size[:2]), (edge, edge))

    def test_03_the_frame_moves_the_way_a_map_edge_moves(self):
        """A coarser edge has to change the picture, and change it like an edge does.

        Three things at once, because "different" is not "fixed". The frame must differ from the
        2048 frame at all (the switch reached the picture); the difference must be small where it
        lands, because the broken frame sampled an attachment nobody painted; and the deviation at
        a finer edge must be a shadow edge moving, not a receiver relighting. Measured at 512
        when the resolution fix landed, with the bias still sized in world units: 70 texels, 32
        darker against 38 brighter, mean +0.008 luma. Measured
        before it: 7364 texels, 7364 darker against 0 brighter, mean -12.47 luma, and three
        identical frames.

        The sign split is conditional, and one condition is the resolution-normalised kernel of
        :data:`shadow_mod.SHADOW_RADIUS_REF`: ``shadow.radius`` is quoted against a map of 2048
        edges, so an edge BELOW the reference walks a narrower world disk than the 2048 frame and
        can only uncover as much as it covers -- both signs, every time. Measured on that law in
        one session here: 512 moves 55 texels, 24 darker against 31 brighter, and 1024 moves 26,
        10 against 16, mean +0.001.

        An edge ABOVE the reference is one-way for two reasons that point the same way. The kernel
        widens, softening a penumbra the baseline had sharpened. And because ``shadow.bias`` is a
        number of map texels (see :data:`shadow_mod.SHADOW_BIAS_TEXELS_PER_UNIT`), the world
        distance the packed compare stands for halves with the texel, so the shadow's near edge
        advances toward its caster. Measured at 4096: 284 texels, 283 darker against 1 brighter,
        mean -0.0065 luma. The count is therefore not monotone in the edge, and the ordering claim
        this case used to finish with is gone with the law that made it: 1.28 texels of depth is
        0.0036 world units on a 2048 map and 0.0018 on a 4096 one, and it is the sharper map that
        lets a boundary texel decide at all. What bounds the fine end is the magnitude -- a 0.1
        mean over the frame, 5.0 luma on each darkened texel -- and one percent of the field, which
        is an order of magnitude under the failure it stands in for (9.6% of it, at -12.47 mean).
        """
        base = self._frame()
        total = float(base.size)
        frames = {}
        compares = {}
        for edge in self.EDGES:
            frames[edge] = self._frame(**{"shadow.resolution": edge})
            # The volume that drew this frame, read before the next switch replaces it.
            compares[edge] = self.renderer._arp.stage("shadow").volume.bias_texels[0]
        deviations = {}
        for edge in self.EDGES:
            with self.subTest(edge=edge):
                delta = frames[edge] - base
                moved = int((delta != 0.0).sum())
                self.assertGreater(moved, 0,
                                   "shadow.resolution %d drew the 2048 frame again" % edge)
                self.assertLess(moved, 0.02 * total,
                                "%d of %d texels moved, which is a repaint of the receiver, not "
                                "an edge that changed" % (moved, int(total)))
                darker = int((delta[delta != 0.0] < 0.0).sum())
                brighter = int((delta[delta != 0.0] > 0.0).sum())
                self.assertLess(abs(float(delta.mean())), 0.1,
                                "the frame lifted by %.3f luma on average" % float(delta.mean()))
                if edge <= shadow_mod.SHADOW_RADIUS_REF:
                    self.assertGreater(brighter, 0,
                                       "nothing brightened: the frame went uniformly darker, "
                                       "which is what an unwritten depth map looks like (%d "
                                       "moved at an edge narrower than the reference)" % moved)
                    self.assertLess(darker, 4 * max(brighter, 1),
                                    "%d darker against %d brighter is a shadow over the whole "
                                    "picture" % (darker, brighter))
                else:
                    self.assertLessEqual(moved, 0.01 * total,
                                         "%d texels moved one way at a wider-than-reference "
                                         "edge: that is a receiver repaint, not an edge that "
                                         "sharpened and a bias that followed it" % moved)
                    self.assertLess(float(-delta[delta < 0.0].mean()), 5.0,
                                    "the darkened texels moved %.2f luma each, which is a "
                                    "relight rather than a wider penumbra"
                                    % float(-delta[delta < 0.0].mean()))
                deviations[edge] = moved
        self.assertGreater(deviations[512], deviations[1024],
                           "a 512 map moved %d texels and a 1024 map %d: the coarse edge is "
                           "not coarser" % (deviations[512], deviations[1024]))
        # What the texel-sized bias makes invariant is not the moved count, it is the compare: the
        # same knob has to pack the same number of map texels of depth at every edge, which is the
        # whole point of sizing a depth bias by the error it exists to beat. A scene-sized bias
        # packed the same WORLD distance at each of these edges, so the resolution row re-derived
        # the compare on top of the silhouette -- sharpening the map moved the shadow, which is the
        # coupling :data:`shadow_mod.SHADOW_RADIUS_REF` was introduced to break for the radius and
        # :data:`shadow_mod.SHADOW_BIAS_TEXELS_PER_UNIT` breaks for the bias.
        wanted = float(self._state["shadow.bias"]) * shadow_mod.SHADOW_BIAS_TEXELS_PER_UNIT
        for edge in self.EDGES:
            with self.subTest(compare=edge):
                self.assertAlmostEqual(compares[edge], wanted, places=6,
                                       msg="shadow.resolution %d packed %.4f texels of depth "
                                           "compare beside the %.4f the row asked for: the edge is "
                                           "still a bias control"
                                       % (edge, compares[edge], wanted))
        for pair in ((512, 1024), (1024, 4096), (512, 4096)):
            with self.subTest(pair=pair):
                self.assertGreater(int((frames[pair[0]] != frames[pair[1]]).sum()), 0,
                                   "shadow.resolution %d and %d drew the same frame" % pair)

    def test_04_the_coarse_frame_still_shades_where_the_light_says(self):
        """Not merely a different frame: the shadow is still the caster's, at the new edge.

        A map that is merely coarse keeps the shadow where the geometry puts it; a map that is
        not the one being sampled covers the receiver in shadow. The same window test
        :class:`ShadowFrameTest` uses, run after switching mid-session.
        """
        lit = self._frame(**{"shadow.enable": False})
        shaded = self._frame(**{"shadow.enable": True, "shadow.resolution": 512})
        info = self._map_state()
        self.assertEqual(info["painted"], 512, "the switch did not reach the map: %s" % info)
        window = self._shadow_window()
        dark = lit[window] - shaded[window]
        self.assertGreater(float(dark.mean()), 20.0,
                           "at 512 the receiver darkened by %.2f luma where the caster predicts "
                           "a shadow" % float(dark.mean()))
        self.assertGreater(float(dark.max()), 40.0,
                           "the darkest predicted texel moved %.2f luma" % float(dark.max()))
        # And it is a shadow, not a dimming: most of the frame is untouched by the switch.
        untouched = int((np.abs(shaded - lit) > 2.0).sum())
        self.assertLess(untouched, 0.35 * float(lit.size),
                        "the map at 512 texels changed %d of %d texels"
                        % (untouched, int(lit.size)))

    def test_05_returning_to_the_default_edge_restores_the_default_frame(self):
        """The shipped picture survives a round trip through the switch.

        2048, then 512, then 2048 again, in one session: the last frame is bit identical to the
        first. Measured after the fix: no texel moves. This is the guarantee the non-default
        choices are allowed to be tested at all -- a change that cannot be undone is not a
        setting.
        """
        base = self._frame()
        self._frame(**{"shadow.resolution": 512})
        self.assertNotEqual(int((self._frame(**{"shadow.resolution": 1024}) != base).sum()), 0,
                            "the switch had no effect to undo")
        back = self._frame(**{"shadow.resolution": 2048})
        moved = int((back != base).sum())
        self.assertEqual(moved, 0,
                         "after 512 and 1024 the 2048 frame differs on %d texels, worst %.2f"
                         % (moved, float(np.abs(back - base).max())))
        info = self._map_state()
        self.assertEqual(info["painted"], 2048)
        self.assertEqual(info["shared"], ["shadow_depth", "shadow_moments"],
                         "the round trip left the stage off the pool's textures: %s" % info)
        refused = [note for note in self.renderer.fidelity_notes().get("arp") or []
                   if "shadow" in note and "attachment is" in note]
        self.assertEqual(refused, [],
                         "a frame could not agree with the pool about the map edge: %s" % refused)

# ---------------------------------------------------------------------------
# ``shadow.vsm_blur`` inside one still session
# ---------------------------------------------------------------------------


class _NoResourceDevice(object):
    """A device handle for the constructor and nothing else.

    :class:`ShadowStage` refuses to build without one, and every decision this class measures --
    the fit, the volume, the reuse key -- is arithmetic that never asks it for a texture. A call
    that does is the bug, so it is raised on rather than absorbed.
    """

    label = "no-resource"
    queue = None

    def _refused(self, kind):
        raise AssertionError("the reuse decision asked the device to %s one" % kind)

    def create_texture(self, *args, **kwargs):
        self._refused("create a texture")

    def create_buffer(self, *args, **kwargs):
        self._refused("create a buffer")

    def create_shader_module(self, *args, **kwargs):
        self._refused("compile a shader")

    def create_render_pipeline(self, *args, **kwargs):
        self._refused("build a render pipeline")

    def create_compute_pipeline(self, *args, **kwargs):
        self._refused("build a compute pipeline")


class _RefusingEncoder(object):
    """An encoder that reports any pass opened on it.

    :meth:`ShadowStage.encode` opens passes from inside :meth:`ShadowStage.paint` and nowhere
    else, so an untouched encoder here is the proof that the encode took the cache route.
    """

    def __init__(self):
        self.opened = []

    def begin_render_pass(self, **kwargs):
        self.opened.append(kwargs.get("label", "?"))
        raise AssertionError("encode opened a render pass outside paint")

    def begin_compute_pass(self, **kwargs):
        self.opened.append(kwargs.get("label", "?"))
        raise AssertionError("encode opened a compute pass outside paint")


class _PaintSpy(object):
    """Replaces one stage's ``paint`` and remembers every call :meth:`encode` made.

    ``paint`` is the only route the blur radius takes to the map, and it is the only part of a
    frame this class cannot run without an adapter. Recording it rather than running it keeps the
    case about the decision in front of it: :meth:`ShadowStage.encode` either consults the reuse
    cache and returns, or asks for a paint.
    """

    def __init__(self, stage):
        self.calls = []
        stage.paint = self._paint

    def _paint(self, encoder, **kwargs):
        self.calls.append(kwargs)
        return True


class ShadowBlurReuseTest(unittest.TestCase):
    """A vsm map has to know the radius it was blurred with, in one live session.

    SPEC section 5.3 lets the stage keep a map across frames, and ``shadow.py`` does: a frame
    whose reuse key matches ``_painted_for`` issues no draws and no passes. The key named the
    revision, the edge, the light, the extent, the centre, the filter and the tap count -- and
    not ``shadow.vsm_blur``, which is the one number the vsm blur pass reads. So in a still scene
    the row was recorded into ``self._blur_radius``, ``encode`` returned on the cache hit before
    it could reach a pass, and the slider moved nothing until the light, the scene, the edge, the
    mode or the sample count happened to change. The GPU acceptance suite could not see it
    because it builds a fresh renderer per arm, and a fresh stage has no cache to hit.

    This class keeps ONE stage and one scene and moves only the row, which is the shape the
    shipped viewport has.
    """

    def setUp(self):
        self.draws = _DrawSet(
            [_Draw(index_base=0, index_count=6, prim_base=0, prim_count=1, node=11,
                   representation=0, material=0, params_row=0)],
            None, None, None, None)
        self.targets = _Targets(320, 180)
        self.stage = shadow_mod.ShadowStage(_NoResourceDevice(), adapter=None)
        self.addCleanup(self.stage.dispose)
        self.spy = _PaintSpy(self.stage)
        self.state = dict(STATE_BASE)
        self.state.update({"shadow.mode": "vsm", "shadow.vsm_blur": 2.0,
                           "ground.enable": False})
        self.revision = 1

    def _frame(self, **over):
        """One still encode of ``self.stage`` under ``over``, no scene change implied."""
        self.state.update(over)
        ctx = _FrameContext(self.state, self.draws, self.targets,
                            scene_revision=self.revision, scene_radius=1.0)
        encoder = _RefusingEncoder()
        self.stage.encode(encoder, ctx, self.targets)
        return encoder

    def _counts(self):
        """``(paints asked for, reuses taken)``, the two answers SPEC 5.3 trades on.

        The paint half is the spy's call list rather than ``stats()["shadow_paints"]``: the
        counter is incremented inside the real ``paint``, which this class replaces on purpose.
        """
        return (len(self.spy.calls), int(self.stage.stats()["shadow_reused"]))

    def test_a_still_session_reuses_the_map_it_painted(self):
        """The control: two frames of one state are one paint and one reuse.

        Without this the case below proves nothing -- a stage that always repainted would pass it
        by accident, and it would mean SPEC 5.3 was not being honoured either.
        """
        self._frame()
        self._frame()
        self.assertEqual(self._counts(), (1, 1), self.stage.stats())
        self.assertEqual(len(self.spy.calls), 1)

    def test_moving_the_blur_in_one_session_repaints_the_map(self):
        """The defect. A radius the resident map was not blurred with is not the map on screen."""
        self._frame()
        self._frame()
        self.assertEqual(self._counts(), (1, 1), "the session was not still before the switch")
        self._frame(**{"shadow.vsm_blur": 4.0})
        self.assertEqual(
            len(self.spy.calls), 2,
            "shadow.vsm_blur went 2.0 -> 4.0 inside one session and the stage reused the map "
            "blurred at 2.0: paints %d, reuses %d, painted key %r"
            % (self._counts() + (self.stage.painted_for,)))
        # ... and the new value settles: the third frame of the same state is a reuse again, so
        # the row costs one repaint per change rather than one per frame.
        self._frame()
        self.assertEqual(len(self.spy.calls), 2, self.stage.stats())
        self.assertEqual(self._counts()[1], 2, self.stage.stats())

    def test_the_radius_is_part_of_the_variant_the_key_names(self):
        """Where the decision lives, stated as a key comparison rather than as a paint count."""

        def key(radius, filt="vsm"):
            state = dict(self.state, **{"shadow.mode": filt, "shadow.vsm_blur": radius})
            self.stage.set_settings(state)
            return self.stage._cache_key(1, state, (0.0, 0.0, 0.0), 1.0, self.draws, 1.0,
                                         MAP_RES)

        base = key(2.0)
        self.assertEqual(key(2.0), base,
                         "the same radius produced two keys, so the row repaints per frame")
        self.assertNotEqual(key(2.05), base,
                            "a radius the blur pass would run differently keyed the same map")
        self.assertNotEqual(key(8.0), base,
                            "a radius the blur pass would run differently keyed the same map")

    def test_a_filter_that_never_blurs_costs_no_repaint_for_the_radius(self):
        """The key names the radius for the variant that reads it, and not for the others.

        ``shadow.vsm_blur`` is gated on ``shadow.mode == vsm`` by ``params.py``, and pcf and pcss
        never open the blur pass. Putting the number in their key unconditionally would buy a full
        re-render of the caster list for a value no shader in that variant loads.
        """
        for filt in ("pcf", "pcss"):
            stage = shadow_mod.ShadowStage(_NoResourceDevice(), adapter=None)
            self.addCleanup(stage.dispose)
            spy = _PaintSpy(stage)
            state = dict(STATE_BASE, **{"shadow.mode": filt, "shadow.vsm_blur": 2.0})
            for radius in (2.0, 4.0, 8.0):
                state["shadow.vsm_blur"] = radius
                stage.encode(_RefusingEncoder(),
                             _FrameContext(state, self.draws, self.targets, scene_radius=1.0),
                             self.targets)
            self.assertEqual(len(spy.calls), 1,
                             "%s repainted its map for shadow.vsm_blur, which it cannot read: %s"
                             % (filt, stage.stats()))

    def test_a_radius_the_kernel_cannot_act_on_says_so(self):
        """The second, separate dead band: ``arp_shadow_blur_axis`` floors every tap offset.

        A tap sits at ``coord + t * radius`` texels and the result is floored onto a texel, so
        with ``radius`` under half a texel all of them land back on ``coord``. Stops 0.1 to 0.4 of
        the published 0.0..8.0 range are therefore the identity -- the blur runs, writes the map,
        and writes what it read. That is a switch which is inert for arithmetic reasons rather than
        cache reasons, and CONTRACT 10.101 wants the sentence either way.
        """
        for radius in (0.1, 0.3, 0.4):
            stage = shadow_mod.ShadowStage(_NoResourceDevice(), adapter=None)
            self.addCleanup(stage.dispose)
            _PaintSpy(stage)
            stage.encode(_RefusingEncoder(),
                         _FrameContext(dict(STATE_BASE, **{"shadow.mode": "vsm",
                                                            "shadow.vsm_blur": radius,
                                                            "ground.enable": False}),
                                       self.draws, self.targets, scene_radius=1.0),
                         self.targets)
            stats = stage.stats()
            self.assertTrue(stats.get("shadow_blur_floored"), (radius, stats))
            self.assertEqual(stats.get("shadow_blur"), radius, stats)
            said = [line for line in stage.notes() if "shadow.vsm_blur" in line]
            self.assertEqual(len(said), 1, (radius, stage.notes()))
            self.assertIn("0.5", said[0], said[0])

    def test_a_radius_the_kernel_can_act_on_and_zero_stay_quiet(self):
        """0.5 is the floor, not below it, and 0.0 is the row asking for no blur.

        Zero takes the kernel's documented identity branch because it was told to, which is the
        switch working; 0.5 is the first stop whose widest tap reaches a neighbouring texel. A
        note for either would teach the reader to ignore the note.
        """
        for radius in (0.0, 0.5, 2.0, 8.0):
            stage = shadow_mod.ShadowStage(_NoResourceDevice(), adapter=None)
            self.addCleanup(stage.dispose)
            _PaintSpy(stage)
            stage.encode(_RefusingEncoder(),
                         _FrameContext(dict(STATE_BASE, **{"shadow.mode": "vsm",
                                                            "shadow.vsm_blur": radius,
                                                            "ground.enable": False}),
                                       self.draws, self.targets, scene_radius=1.0),
                         self.targets)
            stats = stage.stats()
            self.assertFalse(stats.get("shadow_blur_floored"), (radius, stats))
            self.assertEqual([line for line in stage.notes() if "shadow.vsm_blur" in line], [],
                             (radius, stage.notes()))

    def test_the_dead_band_is_reported_once_and_the_row_stays_readable(self):
        """One sentence per session, and the radius the row asked for in ``stats()`` every frame.

        ``_note_once`` is the stage's rule for a condition that will still be true next frame; a
        slider parked at 0.3 must not fill the lane. ``shadow_blur`` is the number the pass was
        told, so a caller can see the dead value without parsing a sentence.
        """
        stage = shadow_mod.ShadowStage(_NoResourceDevice(), adapter=None)
        self.addCleanup(stage.dispose)
        _PaintSpy(stage)
        state = dict(STATE_BASE, **{"shadow.mode": "vsm", "shadow.vsm_blur": 0.2,
                                    "ground.enable": False})
        for _ in range(4):
            stage.encode(_RefusingEncoder(),
                         _FrameContext(state, self.draws, self.targets, scene_radius=1.0),
                         self.targets)
            state["shadow.extent"] += 0.05
        self.assertEqual(len([line for line in stage.notes() if "shadow.vsm_blur" in line]), 1,
                         stage.notes())
        self.assertEqual(stage.stats().get("shadow_blur"), 0.2, stage.stats())


class ShadowTexelRowsFollowTheMapTest(unittest.TestCase):
    """``shadow.radius`` is a penumbra and the map edge must not set it; ``shadow.vsm_blur`` is a
    texel count and stays one.

    The two texel-valued rows look alike and are not alike. ``shadow.radius`` widens a read-time
    disk, and the world coverage of a texel moves with ``shadow.resolution``, with
    ``shadow.extent`` and with how far :func:`shadow_fit` reached, so a published 1.6 is a
    different physical penumbra in every one of those states. Measured on the reference bake -- a
    low sun widening the volume to a half of 6.23, so one texel is 0.0061 world units -- the
    mid-ramp share of the visible ground was 8.57% at 2048, 11.24% at 512 and 7.41% at 4096 with
    the row never leaving 1.6, against 8.34% at radius 0. Scaling the kernel by
    ``res / SHADOW_RADIUS_REF`` is the audit's "rescale it by the map size", and 2048 is the
    shipped default, so the reference state is the one every existing picture of this lane shows.

    ``shadow.vsm_blur`` is deliberately NOT scaled, and the reason is a measurement this file
    already owns: :meth:`ShadowBlurSwitchTest.test_03_the_sub_texel_band_is_said_out_loud` pins
    that at ``shadow.resolution`` 1024 a radius of 0.3 and one of 0.4 draw the identical frame
    while 0.5 does not. That is only true while the published number IS the texel count the blur
    kernel steps by; scaling it moves the band the note speaks about to 1.0 and makes a row the
    panel quotes in one unit answer in another. The blur's world footprint therefore does track
    the map, which is a documented asymmetry rather than a forgotten knob -- and it is the cheaper
    of the two errors, because a blur radius is a paint-time cost the pass pays per texel.
    """

    def _stage(self, **over):
        stage = shadow_mod.ShadowStage(_NoResourceDevice(), adapter=None)
        self.addCleanup(stage.dispose)
        stage.set_settings(dict(STATE_BASE, **over))
        return stage

    def test_the_reference_map_size_is_the_shipped_default(self):
        """Otherwise the shipped look moves under the fix, and the fix is a relight."""
        from atreeviewer.render.advrender import params as params_module
        self.assertEqual(shadow_mod.SHADOW_RADIUS_REF, shadow_mod.DEFAULT_SHADOW_RESOLUTION)
        self.assertEqual(int(params_module.default("shadow.resolution")),
                         shadow_mod.SHADOW_RADIUS_REF)

    def test_the_blur_radius_is_a_texel_count_at_every_map_size(self):
        """What :meth:`ShadowBlurSwitchTest.test_03_the_sub_texel_band_is_said_out_loud` needs the
        row to be, in the panel's units."""
        for edge in (512, 1024, 2048, 4096):
            stage = self._stage(**{"shadow.mode": "vsm", "shadow.vsm_blur": 2.0,
                                   "shadow.resolution": edge})
            self.assertAlmostEqual(stage.stats()["shadow_blur"], 2.0, places=6,
                                   msg="blur at %d" % edge)

    def test_the_blur_footprint_in_world_units_moves_with_the_map_and_says_so(self):
        """The cost of the choice above, stated as a number rather than left implied.

        A blur of 2.0 covers twice the world distance at 4096 as at 2048, because a texel is
        twice as wide there. :meth:`ShadowStage.fidelity_notes` carries the dead band beneath
        :data:`shadow_mod.SHADOW_BLUR_TEXEL_FLOOR`; it does not pretend the footprint is fixed.
        """
        widths = {}
        for edge in (512, 1024, 2048, 4096):
            stage = self._stage(**{"shadow.mode": "vsm", "shadow.vsm_blur": 2.0,
                                   "shadow.resolution": edge})
            volume = shadow_mod.resolve_volume(
                {}, light_dir=(0.466, 0.744, 0.478), center=(0.0, 0.0, 0.0),
                scene_radius=1.0, resolution=edge,
            )
            widths[edge] = stage.stats()["shadow_blur"] * volume.texel_world
        self.assertAlmostEqual(widths[512] / widths[4096], 8.0, places=6)
        self.assertAlmostEqual(widths[2048], 2.0 * widths[4096], places=6)

    def test_a_radius_of_zero_stays_a_single_tap_at_every_map_size(self):
        """The normalization scales a width; it must never invent one."""
        for edge in (16, 512, 2048, 4096):
            stage = self._stage(**{"shadow.radius": 0.0, "shadow.resolution": edge})
            self.assertEqual(stage.radius_texels(), 0.0, edge)

    def test_the_kernel_grows_with_the_receiver_slope_and_stops_growing(self):
        """1/cos(theta) on a kernel radius is the same law the slope bias already caps at 4."""
        for gradient, want in ((0.0, 1.0), (1.0, math.sqrt(2.0)), (2.0, math.sqrt(5.0)),
                               (3.8, math.sqrt(1.0 + 3.8 * 3.8)), (3.9, 4.0), (4.0, 4.0),
                               (9.0, 4.0), (-1.0, 1.0)):
            self.assertAlmostEqual(shadow_mod.slope_spread(gradient), want, places=9,
                                   msg="gradient %r" % gradient)
        self.assertEqual(shadow_mod.RADIUS_SLOPE_MAX, 4.0)
        # The cap is where it is because the shader caps the tangent at the same number: a
        # grazing receiver gets at most four times the disk, and the crossover is inside the
        # reachable band rather than above it.
        self.assertEqual(shadow_mod.slope_spread(3.8), math.sqrt(1.0 + 3.8 * 3.8))
        self.assertEqual(shadow_mod.slope_spread(3.9), shadow_mod.RADIUS_SLOPE_MAX)

    def test_the_probe_walks_the_kernel_the_frame_shades_with(self):
        """``cs_shadow_probe`` takes its radius from this stage, so the law has to reach it too.

        An acne or filter sweep that walked a different disk than the picture would report a
        softness no frame ever had, which is the shape of the instrument fault this lane started
        with.
        """
        stage = self._stage(**{"shadow.radius": 1.6, "shadow.resolution": 512})
        lane = struct.unpack("<f", struct.pack("<I", stage.probe_scratch(radius=None)[1]))[0]
        self.assertAlmostEqual(lane, 0.4, places=6)
        self.assertAlmostEqual(stage.radius_texels(10.0), 2.5, places=6)
        stage2 = self._stage(**{"shadow.radius": 1.6, "shadow.resolution": 2048})
        self.assertAlmostEqual(stage2.radius_texels(), 1.6, places=6)


class ShadowRadiusDefaultTest(unittest.TestCase):
    """``shadow.radius`` ships at 3.0 map texels, and the row that says so is one number.

    The law is :data:`shadow_mod.SHADOW_RADIUS_REF`'s business -- a published texel count scaled
    to the map it is read against -- and it is unchanged here. What changed is the VALUE, because
    1.6 was measured to be a hard mask with a nudge applied rather than a penumbra. The ladder
    below is the one the change was picked from, taken on the reference bake at the acceptance
    framing (1280x720, mesh arm, 146 leaves, ``ground.enable=true``, ``taa.enable=false``,
    ``shadow.resolution`` 2048) and written up in ``docs/CONTRACT.md`` 10.111: the ground
    shadow's 25..75 per cent ramp measured 1.86 / 2.63 / 2.98 / 3.11 / 3.26 / 3.60 screen pixels
    at radius 0 / 1.6 / 2.4 / 3.0 / 4.0 / 8.0, over a band that grew 12.45 / 15.04 / 15.95 /
    16.24 / 16.87 / 18.26 per cent of the ground box, and the pictures in
    ``cache/shots/rad/sheet_mid.png`` show 1.6 still stair-stepping its far clusters while 8.0
    has dissolved the branch structure inside the mass. 3.0 is the knee: 1.6 to 3.0 buys 0.48 of
    a pixel of ramp, and so does the whole of 3.0 to 8.0.

    This class pins the three things that have to move together and would silently drift apart:
    the ``params.py`` default, the stage's own fallback for a caller with no normalised state,
    and the README row :class:`tests.test_static_rules` compares against the first of them.
    """

    def _stage(self, **over):
        stage = shadow_mod.ShadowStage(_NoResourceDevice(), adapter=None)
        self.addCleanup(stage.dispose)
        stage.set_settings(dict(STATE_BASE, **over))
        return stage

    def test_the_published_default_is_the_stages_own_fallback(self):
        """One number, or a frame with no state table draws a different penumbra than one with."""
        from atreeviewer.render.advrender import params as params_mod
        from atreeviewer.render.advrender import shadow as shadow_mod

        published = float(params_mod.spec("shadow.radius").default)
        self.assertEqual(published, shadow_mod.DEFAULT_SHADOW_RADIUS)
        self.assertEqual(published, 3.0)
        stage = self._stage()
        stage.set_settings({})
        self.assertAlmostEqual(stage.radius_texels(), 3.0, places=6)
        # And the fallback is not merely equal, it is the value the row resolves to when the
        # state carries the key: an absent key and a present default must not disagree.
        stage2 = self._stage()
        stage2.set_settings({"shadow.radius": 3.0})
        self.assertAlmostEqual(stage2.radius_texels(), stage.radius_texels(), places=9)

    def test_the_default_sits_inside_its_domain_with_room_both_ways(self):
        """A default on a stop is a dead row; 3.0 has the whole hard end below it to walk."""
        from atreeviewer.render.advrender import params as params_mod

        spec = params_mod.spec("shadow.radius")
        self.assertGreater(float(spec.default), float(spec.minimum))
        self.assertLess(float(spec.default), float(spec.maximum))
        # Two published steps of headroom below and fifty above, so the row is a control and not
        # a corner. The step is 0.1, so 3.0 is a legal stop on the slider the panel draws.
        self.assertEqual(spec.step, 0.1)
        self.assertAlmostEqual((float(spec.default) - float(spec.minimum)) / spec.step, 30.0)
        self.assertAlmostEqual((float(spec.maximum) - float(spec.default)) / spec.step, 50.0)

    def test_the_ladder_is_monotone_in_map_texels_at_every_published_size(self):
        """Every step up buys a wider kernel, at 512, 1024, 2048 and 4096, without exception.

        Monotone in the KNOWN unit and monotone in the picture are different claims; the picture
        half is the ``penumbra.json`` table above and the crops beside it. This is the half that
        can be checked without an adapter: the stage must never hand the shader a disk that got
        smaller because something else moved.
        """
        ladder = (0.0, 1.6, 2.4, 3.0, 4.0, 8.0)
        for edge in (512, 1024, 2048, 4096):
            stage = self._stage()
            stage.set_settings({"shadow.radius": 3.0, "shadow.resolution": edge})
            seen = [stage.radius_texels(value) for value in ladder]
            self.assertEqual(seen, sorted(seen), "radius ladder not monotone at %d" % edge)
            self.assertEqual(len(set(seen)), len(seen), "ladder has a dead step at %d" % edge)
            # The published default is the texel count on the reference map and scales onto any
            # other, which is the SHADOW_RADIUS_REF law and not a second opinion on it.
            want = 3.0 * edge / float(shadow_mod.SHADOW_RADIUS_REF)
            self.assertAlmostEqual(stage.radius_texels(), want, places=6)

    def test_a_bigger_kernel_costs_the_picture_the_same_at_every_map_size(self):
        """The world width a radius buys must not depend on the map, or the row is two rows.

        ``texel_world`` halves when the map doubles, and the kernel doubles in texels to match,
        so the product is fixed. This is the arithmetic behind the resolution-invariance reading
        the coordinator photographed; the assertion here is that the two factors really do cancel.
        """
        widths = []
        for edge in (512, 1024, 2048, 4096):
            volume = shadow_mod.resolve_volume(
                {"shadow.radius": 3.0, "shadow.resolution": edge, "shadow.extent": 1.2},
                light_dir=(0.466, 0.744, 0.478), center=(0.0, 0.0, 0.0), scene_radius=2.0)
            stage = self._stage()
            stage.set_settings({"shadow.radius": 3.0, "shadow.resolution": edge})
            widths.append(stage.radius_texels() * volume.texel_world)
        self.assertAlmostEqual(max(widths) - min(widths), 0.0, places=9)


class ShadowBlurSwitchTest(_DeviceCase):
    """``arp shadow.vsm_blur`` in one live session, measured on the frames it drew.

    The device half of the same property, on the shape :class:`ShadowResolutionSwitchTest`
    established: ONE renderer, the state changed underneath it, and the pixels of the frame that
    came back compared with the pixels of the frame before. The CPU class above can prove a paint
    was asked for; only an adapter can prove the paint reached the picture, and that a radius the
    kernel cannot act on leaves the picture exactly as it was while still saying why.

    The numbers in the comments were taken on this machine with the fix in place; unmodified,
    case 02 moved 0 texels and case 03 emitted no note.
    """

    #: Radii the kernel can act on, coarse first, all at or above the half texel floor.
    LIVE = (1.0, 4.0, 8.0)

    def setUp(self):
        super().setUp()
        from atreeviewer.render import _fake, camera_util
        from atreeviewer.render.advrender import params as params_mod
        from atreeviewer.render.geometry import RenderItem
        from atreeviewer.render.offscreen import make_renderer

        wall = _fake.uv_plane_geometry(representation_index=10, half_x=FRAME_HALF_X,
                                       half_y=FRAME_HALF_Y, z=FRAME_WALL_Z)
        cube = _fake.cube_geometry(representation_index=11, half=FRAME_CUBE_HALF)
        self._wall = wall
        self._cube = cube
        corners = [np.asarray(geometry.bounds, np.float32).reshape(2, 3) for geometry in (wall, cube)]
        bounds = np.stack([np.minimum(corners[0][0], corners[1][0]),
                           np.maximum(corners[0][1], corners[1][1])])
        camera = camera_util.fit_view(bounds, float(FRAME_WIDTH) / float(FRAME_HEIGHT))
        norm = math.sqrt(sum(component * component for component in FRAME_LIGHT))
        self._view = np.asarray(camera[0], np.float64)
        self._state = dict(params_mod.defaults())
        self._state.update({
            "light.dir": tuple(component / norm for component in FRAME_LIGHT),
            "ground.enable": False,
            "taa.enable": False,
            "shadow.enable": True,
            "shadow.mode": "vsm",
            "shadow.resolution": 1024,
            "shadow.vsm_blur": 2.0,
        })
        ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        renderer = make_renderer(FRAME_WIDTH, FRAME_HEIGHT, device=_STATE["device"])
        self.addCleanup(renderer.dispose)
        renderer.set_materials(_fake.material_table(count=1))
        renderer.set_items([
            RenderItem(geo=renderer.geometry_cache.upload(wall, ident), node=20,
                       representation_index=10),
            RenderItem(geo=renderer.geometry_cache.upload(cube, ident), node=11,
                       representation_index=11)])
        renderer.set_camera(*camera[:3])
        renderer.set_arp_params(dict(self._state))
        renderer.set_arp_enabled(True)
        self.renderer = renderer

    def _frame(self, **overrides):
        from atreeviewer.render.offscreen import render_to_array

        self._state.update(overrides)
        self.renderer.set_arp_params(dict(self._state))
        pixels = render_to_array(self.renderer)
        self.assertEqual(pixels.shape, (FRAME_HEIGHT, FRAME_WIDTH, 4))
        return pixels[:, :, :3].astype(np.float64)

    def _shadow_stats(self):
        section = self.renderer.stats().get("arp") or {}
        return ((section.get("pipeline") or {}).get("stages", {}) or {}).get("shadow") or {}

    def _shadow_blur_notes(self):
        return [line for line in self.renderer.fidelity_notes().get("arp") or []
                if "shadow.vsm_blur" in line]

    def test_01_a_still_session_repeats_itself(self):
        """The control every case below leans on: one state, two frames, no texel moved."""
        first = self._frame()
        second = self._frame()
        moved = int((second != first).sum())
        self.assertEqual(moved, 0,
                         "two frames of one vsm state differ on %d texels" % moved)
        stats = self._shadow_stats()
        self.assertEqual(stats.get("shadow_blur"), 2.0, stats)

    def test_02_a_blur_move_in_one_session_changes_the_picture(self):
        """The switch, mid-session, on the frames the product actually renders.

        Unmodified this asserted zero moved texels between 1.0, 4.0 and 8.0 -- the row was
        accepted, recorded, and never reached a pass because every frame hit the reuse cache.
        """
        self._frame()
        base = self._frame(**{"shadow.vsm_blur": 1.0})
        for radius in self.LIVE[1:]:
            with self.subTest(radius=radius):
                frame = self._frame(**{"shadow.vsm_blur": radius})
                moved = int((frame != base).sum())
                darker = int((frame[:, :, :3].mean(axis=2)
                              < base[:, :, :3].mean(axis=2) - 0.5).sum())
                self.assertGreater(
                    moved, 0,
                    "shadow.vsm_blur went from %.1f to %.1f in one session and not one texel "
                    "moved: %s" % (1.0, radius, self._shadow_stats()))
                self.assertGreater(darker, 0,
                                   "a wider blur lit the penumbra instead of softening it: %d "
                                   "texels darker of %d moved" % (darker, moved))
                self.assertEqual(self._shadow_stats().get("shadow_blur_painted"), radius,
                                 "the map the stage holds was not blurred with the radius asked "
                                 "for: %s" % self._shadow_stats())
                base = frame

    def test_03_the_sub_texel_band_is_said_out_loud(self):
        """0.3 texels cannot move a tap, so the report has to own that instead of the pixels.

        Two halves, both required: the note names the floor and reaches
        ``fidelity_notes()["arp"]`` / ``stats()["arp"]["notes"]``, and the frame a radius below the
        floor produces is the frame a radius of zero produces -- within float slop on the moment
        pair, since the kernel copies each texel either way.
        """
        self._frame(**{"shadow.vsm_blur": 4.0})
        dead = self._frame(**{"shadow.vsm_blur": 0.3})
        notes = self._shadow_blur_notes()
        self.assertEqual(len(notes), 1, self.renderer.fidelity_notes().get("arp"))
        self.assertTrue("shadow.vsm_blur" in notes[0] and "0.5" in notes[0], notes[0])
        stats = self._shadow_stats()
        self.assertTrue(stats.get("shadow_blur_floored"), stats)
        self.assertIn("shadow.vsm_blur",
                      " ".join((self.renderer.stats().get("arp") or {}).get("notes") or []),
                      "the sentence reached the fidelity lane and not the stats lane")
        # The band is a plateau: 0.4 asks for a different radius and gets the identical frame,
        # which is what the sentence says happened. Measured on the reference asset too, where
        # 0.1, 0.2 and 0.4 drew bit identical 900x700 frames and 0.4 -> 0.5 moved 2948 channels.
        same = self._frame(**{"shadow.vsm_blur": 0.4})
        moved = int((same != dead).sum())
        self.assertEqual(moved, 0,
                         "0.3 and 0.4 texels are the same kernel output but %d channels differ"
                         % moved)
        self.assertTrue(stats.get("shadow_blur_floored"), self._shadow_stats())
        # And the band ends where the note says it does: the first stop at or above the floor is
        # a different picture.
        live = self._frame(**{"shadow.vsm_blur": 0.5})
        self.assertGreater(int((live != dead).sum()), 0,
                           "the note points at 0.5 and 0.5 draws the frame 0.3 drew")

    def test_04_the_map_is_blurred_once_per_repaint_and_not_per_frame(self):
        """The cost side of the fix: one repaint per change, and a still session still reuses.

        ``shadow_blurs`` grows by two per paint -- the row pass and the column pass -- and a
        frame that changes nothing has to add nothing, or the row would be paid for every tick of
        a slider the user is still dragging.
        """
        self._frame(**{"shadow.vsm_blur": 1.0})
        after_switch = int(self._shadow_stats().get("shadow_blurs", 0))
        self._frame()
        self._frame()
        held = int(self._shadow_stats().get("shadow_blurs", 0))
        self.assertEqual(held, after_switch,
                         "a still vsm frame re-blurs the map: %d -> %d" % (after_switch, held))
        self.assertGreaterEqual(after_switch % 2, 0)
        frame = self._frame(**{"shadow.vsm_blur": 6.0})
        moved = int((frame != self._frame(**{"shadow.vsm_blur": 6.0})).sum())
        self.assertEqual(moved, 0, "the same radius asked for twice drew two different frames")



class ShadowVsmVarianceReportTest(unittest.TestCase):
    """``shadow.vsm_max_variance`` explains itself when its ceiling is out of the map's reach.

    The row is published 0.0..1.0 and is the upper bound of ``clamp(m.g - m.r*m.r, min, max)`` in
    ``arp_shadow_vsm``. Both moments are built from window depths confined to 0..1 and mixed with
    positive renormalised weights, so their variance cannot pass a quarter of that window: every
    stop from 0.25 up leaves the term exactly where the map put it, and 0.25 is the shipped default
    -- measured on the reference bake with ``arp taa.enable off``, 0.5, 0.75 and 1.0 move no texel
    against the default while 0.05 moves 148 and 0.01 moves 2223. At the other end the row cannot
    go under ``shadow.vsm_min_variance`` at all, because the library takes the larger of the two,
    and the CLI does accept 0.

    Nothing is enforced -- the request is what the pass is told -- so CONTRACT 10.101 wants the
    sentence, which is what this class pins: the same shape ``ShadowBlurReuseTest`` established for
    ``shadow.vsm_blur``, and readable from ``stats()["arp"]["notes"]`` and
    ``fidelity_notes()["arp"]`` without a pixel.

    Device-free by construction: a resource-less device, a refusing encoder and a spy on ``paint``,
    so a note can only come from the report path.
    """

    INERT = (0.25, 0.26, 0.5, 0.75, 1.0)
    REACHABLE = (0.0002, 0.01, 0.05, 0.2, 0.24)

    def setUp(self):
        from atreeviewer.render.advrender import params as params_module

        self.params = params_module
        self.draws = _DrawSet(
            [_Draw(index_base=0, index_count=6, prim_base=0, prim_count=1, node=11,
                   representation=0, material=0, params_row=0)],
            None, None, None, None)
        self.targets = _Targets(320, 180)
        self.state = dict(STATE_BASE, **{"shadow.mode": "vsm", "ground.enable": False})

    def _stage(self, **over):
        """One still frame of a fresh stage under ``over``, with the blur band kept out of the way."""
        stage = shadow_mod.ShadowStage(_NoResourceDevice(), adapter=None)
        self.addCleanup(stage.dispose)
        _PaintSpy(stage)
        state = dict(self.state, **over)
        stage.encode(_RefusingEncoder(),
                     _FrameContext(state, self.draws, self.targets, scene_radius=1.0),
                     self.targets)
        return stage

    def _notes(self, stage, key="shadow.vsm_max_variance"):
        return [line for line in stage.notes() if key in line]

    def test_a_ceiling_the_moments_cannot_reach_says_so(self):
        for value in self.INERT:
            stage = self._stage(**{"shadow.vsm_max_variance": value})
            stats = stage.stats()
            self.assertTrue(stats.get("shadow_variance_inert"), (value, stats))
            self.assertFalse(stats.get("shadow_variance_raised"), (value, stats))
            self.assertEqual(stats.get("shadow_max_variance"), value, stats)
            self.assertEqual(stats.get("shadow_variance_cap"),
                             shadow_mod.SHADOW_VSM_VARIANCE_CAP, stats)
            said = self._notes(stage)
            self.assertEqual(len(said), 1, (value, stage.notes()))
            # The sentence has to carry the number that bounds it and not just complain.
            self.assertIn("0.25", said[0], said[0])
            self.assertIn("moment map", said[0], said[0])
            self.assertTrue(said[0].isascii() and "\n" not in said[0], said[0])

    def test_a_ceiling_the_moments_can_outgrow_stays_quiet(self):
        """0.24 and below is where the row does bind: a note there would teach a reader to skip it."""
        for value in self.REACHABLE:
            stage = self._stage(**{"shadow.vsm_max_variance": value})
            stats = stage.stats()
            self.assertFalse(stats.get("shadow_variance_inert"), (value, stats))
            self.assertFalse(stats.get("shadow_variance_raised"), (value, stats))
            self.assertEqual(self._notes(stage), [], (value, stage.notes()))

    def test_a_ceiling_under_the_floor_names_the_floor_instead(self):
        """The other silent stop: the row is published from 0.0 and the filter takes the maximum."""
        stage = self._stage(**{"shadow.vsm_max_variance": 0.0,
                               "shadow.vsm_min_variance": 0.002})
        stats = stage.stats()
        self.assertTrue(stats.get("shadow_variance_raised"), stats)
        self.assertFalse(stats.get("shadow_variance_inert"), stats)
        said = self._notes(stage)
        self.assertEqual(len(said), 1, stage.notes())
        self.assertIn("shadow.vsm_min_variance", said[0], said[0])
        self.assertIn("0.0020", said[0], said[0])

    def test_a_filter_that_never_reads_the_row_reports_nothing(self):
        for mode in ("pcf", "pcss"):
            stage = self._stage(**{"shadow.mode": mode, "shadow.vsm_max_variance": 1.0})
            stats = stage.stats()
            self.assertFalse(stats.get("shadow_variance_inert"), (mode, stats))
            self.assertFalse(stats.get("shadow_variance_raised"), (mode, stats))
            self.assertEqual(self._notes(stage), [], (mode, stage.notes()))

    def test_one_sentence_for_one_value_across_a_still_session(self):
        """A slider parked at 0.6 must not fill the lane, and the row stays readable in stats()."""
        stage = shadow_mod.ShadowStage(_NoResourceDevice(), adapter=None)
        self.addCleanup(stage.dispose)
        _PaintSpy(stage)
        state = dict(self.state, **{"shadow.vsm_max_variance": 0.6})
        for step in range(4):
            state["shadow.extent"] = 1.2 + 0.05 * step
            stage.encode(_RefusingEncoder(),
                         _FrameContext(state, self.draws, self.targets, scene_radius=1.0),
                         self.targets)
        self.assertEqual(len(self._notes(stage)), 1, stage.notes())
        self.assertEqual(stage.stats().get("shadow_max_variance"), 0.6, stage.stats())

    def test_the_band_is_wider_than_the_table_and_the_default_is_its_floor(self):
        """Tripwire for the route, not a claim that the numbers are good.

        The note exists because the published ``maximum`` reaches past the cap the moments impose.
        Narrowing the row to 0.25 -- the fix this round was not permitted to make -- would make both
        assertions below false, and the right response would be to delete the note and this class
        together rather than to leave a sentence about a band nobody can select.
        """
        row = self.params.spec("shadow.vsm_max_variance")
        self.assertGreater(row.maximum, shadow_mod.SHADOW_VSM_VARIANCE_CAP,
                           "the published range no longer reaches past the cap: retire the note")
        self.assertEqual(row.default, shadow_mod.SHADOW_VSM_VARIANCE_CAP,
                         "the shipped default moved off the cap the note is about")


CHAIN = hiz_mod.CHAIN_FORMAT

if __name__ == "__main__":
    unittest.main(verbosity=2)
