"""The ARP merged draw set: ``render/advrender/sources.py`` (owner dev2, SPEC section 6.5).

Runnable three ways, no pytest:

    python tests/test_advrender_sources.py
    python tests/test_advrender_sources.py -v
    python -m unittest tests.test_advrender_sources -v

What this file is
-----------------

``sources.py`` turns the renderer's resolved draw list into the four buffers ARP rasterises
and shades from: one merged attribute stream, one merged index stream, the renderer's own
``DrawParams`` records copied byte for byte, and the ``array<ArpDraw>`` table. Every claim that
can be settled by arithmetic is settled here with **no device at all**, because the layout is
where a shader-relevant bug hides: a ``vertex_base`` off by one range, a ``prim_base`` that no
longer equals ``index_base / 3``, a table row that names a params record the buffer does not
hold. Those are cpu facts, and a machine whose driver is missing still has to catch them.

The five groups:

``AbiMirrorTest``
    ``arp_abi.wgsl`` is the authority for ``ArpDraw`` and for the ``ARP_FLAG_*`` bits, so this
    group reads the file and compares it to :data:`sources.DRAW_FIELDS` and the flag constants.
    The WGSL comments carry lane *ranges* rather than lane numbers, which is why the comparison
    is by name order (SPEC section 4). The texel arithmetic is mirrored the same way: an
    expected rect comes from a line-for-line python copy of ``arp_texel``, not from the module
    under test.
``PlanTableTest``
    :func:`sources.plan` on stand-in ``_Draw`` records: the table length, both representations
    entering with the right flags, dedup, the index invariants, the params copy, the ground row,
    the world box, and every drop counted and noted rather than silent.
``ScreenRectTest``
    the scissor contract: a positive rect, a zero area rect, ``None``, and no exception on any
    of them, including a context that names no camera at all.
``CacheAndDisposeTest``
    the revision gate and the buffer lifecycle, against a recording fake device. "The second
    build uploaded nothing" is a counter, not a feeling: ``stats()["reuses"]`` moves while
    ``cpu_writes`` and the recorded copies do not.
``ArpSourceGpuTest``
    the same builds on a live device, for the three things a fake cannot prove: that wgpu
    accepts the staging we ask for (a device copy from a buffer with ``COPY_SRC``, a plain
    upload from one without, which is the shipped shape), that the merged streams read back with
    the source bytes, and that the table buffer holds the words we wrote.

Why some helpers live here
--------------------------

``advrender/abi.py`` and ``advrender/loader.py`` are dev1's and are not merged into this branch,
so the two reads this suite needs from the shader are inlined: :func:`_shader_draw_fields` and
:func:`_shader_flags`. ``sources.pack_draw_table`` is likewise the local stand-in for dev1's
``abi.pack_draw_table``; the order it must produce is pinned here from the WGSL, so whichever
file ends up owning that loop, the pinned order cannot drift.

GPU cases skip with a reason when no device exists (the ``test_render_msaa`` idiom, with the
``setUp`` guard that actually runs after ``setUpModule``), and every other case in the file runs
anywhere ``wgpu`` imports.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import wgpu  # noqa: E402

from tests import harness  # noqa: E402
from atreeviewer.render import _fake  # noqa: E402
from atreeviewer.render import camera_util  # noqa: E402
from atreeviewer.render import device as device_util  # noqa: E402
from atreeviewer.render import geometry  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402
from atreeviewer.render.advrender import sources  # noqa: E402

#: The frozen layout, read from the modules so a retyped constant here cannot disagree with the
#: implementation it is meant to constrain.
VERTEX_STRIDE = geometry.VERTEX_STRIDE
DRAW_PARAMS_SIZE = geometry.DRAW_PARAMS_SIZE
DRAW_BYTES = sources.DRAW_BYTES
DRAW_WORDS = sources.DRAW_WORDS
INDICES_PER_PRIMITIVE = sources.INDICES_PER_PRIMITIVE

SHADER_PATH = os.path.join(_ROOT, "atreeviewer", "render", "shaders", "arp_abi.wgsl")

#: The stand-ins default to one cube's worth of data: 24 attribute records and 36 indices, so
#: 12 triangles, which divides by :data:`INDICES_PER_PRIMITIVE` without a remainder. The happy
#: path therefore satisfies the index invariants before any case deliberately breaks one.
CUBE_VERTICES = 24
CUBE_INDICES = 36

_STATE = {}


def setUpModule():
    """One device for the whole module, or the reason there is none."""
    try:
        _adapter, device, _queue = device_util.get_device()
    except Exception as exc:  # pragma: no cover - environment dependent
        _STATE["skip"] = " ".join(str(exc).split())[:180] or "no device"
        return
    _STATE["skip"] = None
    _STATE["device"] = device


def tearDownModule():
    _STATE.clear()


def _gpu(case):
    """Skip a whole GPU test class with a reason when there is no device."""

    @unittest.skipIf(bool(_STATE.get("skip")), "no wgpu device: %s" % _STATE.get("skip"))
    class _Test(case):
        pass

    _Test.__name__ = case.__name__
    _Test.__qualname__ = case.__qualname__
    return _Test


# ---------------------------------------------------------------------------
# reading the shader, which is the authority
# ---------------------------------------------------------------------------


def _shader_text():
    with open(SHADER_PATH, "rb") as handle:
        return handle.read().decode("ascii")


def _shader_draw_fields():
    """The ``struct ArpDraw`` member ``(name, type)`` pairs, in file order."""
    match = re.search(r"struct\s+ArpDraw\s*\{(.*?)\}\s*;", _shader_text(), re.S)
    if match is None:
        raise AssertionError("arp_abi.wgsl declares no struct ArpDraw")
    fields = []
    for line in match.group(1).splitlines():
        line = line.split("//", 1)[0].strip()
        item = re.match(r"^([a-z_][a-z0-9_]*)\s*:\s*(u32|i32|f32)\s*,?$", line)
        if item is not None:
            fields.append((item.group(1), item.group(2)))
    return fields


def _shader_flags():
    """``{name: value}`` for every ``const ARP_FLAG_*`` in the file."""
    found = {}
    for name, value in re.findall(
            r"const\s+(ARP_FLAG_[A-Z_]+)\s*:\s*u32\s*=\s*(\d+)u?\s*;", _shader_text()):
        found[name] = int(value)
    return found


def _wgsl_texel(matrix, world, width, height):
    """``arp_texel`` transcribed: clip = view_proj * vec4(world, 1), then the 0.5 mapping.

    Kept separate from the module so the scissor cases compare ``sources`` against the shader
    rather than against itself. ``select(1.0, 1.0 / clip.w, abs(clip.w) > 1.0e-6)`` is the WGSL
    divide guard and is copied because a point near the eye plane must not land on a different
    pixel depending on which side of the guard each implementation chose.
    """
    column = np.asarray(matrix, np.float64) @ np.asarray(
        (float(world[0]), float(world[1]), float(world[2]), 1.0), np.float64)
    weight = 1.0 / float(column[3]) if abs(float(column[3])) > 1.0e-6 else 1.0
    x = (float(column[0]) * weight * 0.5 + 0.5) * float(width)
    y = (0.5 - float(column[1]) * weight * 0.5) * float(height)
    return (x, y)


def _corner_points(box):
    """The eight corners of a ``(2, 3)`` box, the same enumeration ``sources`` uses."""
    xs = (float(box[0][0]), float(box[1][0]))
    ys = (float(box[0][1]), float(box[1][1]))
    zs = (float(box[0][2]), float(box[1][2]))
    return [np.array([x, y, z], np.float64) for x in xs for y in ys for z in zs]


def _vertex_pattern(count, seed=0):
    """Distinct bytes per attribute record, so any offset error shows as a mismatch."""
    lanes = int(count) * (VERTEX_STRIDE // 4)
    return np.arange(int(seed), int(seed) + lanes, dtype=np.uint32).tobytes()


def _index_pattern(count, seed=0):
    return np.arange(int(seed), int(seed) + int(count), dtype=np.uint32).tobytes()


# ---------------------------------------------------------------------------
# device stand-ins
# ---------------------------------------------------------------------------


class _Buffer(object):
    """A wgpu buffer as far as ``sources`` touches one: size, usage, bytes, destroy."""

    def __init__(self, label, size, usage, content=None):
        self.label = str(label)
        self.size = int(size)
        self.usage = int(usage)
        self.destroyed = False
        self.bytes = bytearray(self.size)
        if content is not None:
            self.write(0, content)

    def write(self, offset, data):
        blob = bytes(data)
        end = int(offset) + len(blob)
        if end > self.size:
            raise AssertionError("the fake buffer %s holds %d bytes and a write reached %d"
                                 % (self.label, self.size, end))
        self.bytes[int(offset):end] = blob

    def destroy(self):
        self.destroyed = True

    def words(self, count):
        return np.frombuffer(bytes(self.bytes[:int(count) * 4]), dtype=np.uint32)


class _Encoder(object):
    """Records copies and applies them at ``submit``, which is when wgpu would."""

    def __init__(self, device):
        self.device = device
        self.copies = []
        self.finished = False

    def copy_buffer_to_buffer(self, source, source_offset, destination, destination_offset,
                              size):
        if getattr(source, "destroyed", False) or getattr(destination, "destroyed", False):
            raise AssertionError("a copy named a destroyed buffer, which on a real device is "
                                 "the uncatchable submit panic")
        self.copies.append((source, int(source_offset), destination, int(destination_offset),
                            int(size)))

    def finish(self):
        self.finished = True
        return self


class _Queue(object):
    def __init__(self, device):
        self.device = device
        self.writes = 0
        self.write_bytes = 0
        self.submits = 0

    def write_buffer(self, buffer, offset, data):
        if getattr(buffer, "destroyed", False):
            raise AssertionError("an upload named a destroyed buffer")
        self.writes += 1
        self.write_bytes += len(bytes(data))
        buffer.write(offset, data)

    def submit(self, bundles):
        self.submits += 1
        for command in bundles or ():
            for (source, soffset, target, toffset, size) in getattr(command, "copies", ()):
                target.write(toffset, bytes(source.bytes[soffset:soffset + size]))


class _Device(object):
    """The three calls ``sources`` makes on a device, with a memory."""

    def __init__(self):
        self.buffers = []
        self.encoders = []
        self.queue = _Queue(self)

    def create_buffer(self, label=None, size=0, usage=0, mapped_at_creation=False):
        buffer = _Buffer(label, size, usage)
        self.buffers.append(buffer)
        return buffer

    def create_command_encoder(self, label=None):
        encoder = _Encoder(self)
        self.encoders.append(encoder)
        return encoder

    def buffer_named(self, label):
        for buffer in self.buffers:
            if buffer.label == label:
                return buffer
        return None


class _Geo(object):
    """``geometry.GpuGeometry`` stand-in, carrying the fields ``plan`` reads."""

    def __init__(self, representation_index=0, kind="mesh", vertex_count=CUBE_VERTICES,
                 index_count=CUBE_INDICES, has_tangent=True, has_color=False, unit=None,
                 bounds=None, source=None, copy_src=True, vertex_content=None,
                 index_content=None, seed=0):
        self.representation_index = int(representation_index)
        self.kind = str(kind)
        self.space = "local"
        self.lod_error = 0.0
        self.vertex_count = int(vertex_count)
        self.index_count = int(index_count)
        self.has_tangent = bool(has_tangent)
        self.has_color = bool(has_color)
        self.unit = str(unit if unit is not None else ("voxel" if kind == "voxel" else "mesh"))
        self.bounds = (np.asarray(bounds, np.float32).reshape(2, 3) if bounds is not None
                       else np.array([[-1.0, -1.0, -1.0], [1.0, 1.0, 1.0]], np.float32))
        self.box_bounds = None
        self.voxel_buffer = None
        self.voxel_count = 0
        self.voxel_size = 0.0
        self.ranges = []
        self.notes = []
        self.owner = (lambda: source) if source is not None else None
        self.vertex_usage = int(wgpu.BufferUsage.VERTEX) | int(wgpu.BufferUsage.COPY_DST)
        self.index_usage = int(wgpu.BufferUsage.INDEX) | int(wgpu.BufferUsage.COPY_DST)
        if copy_src:
            self.vertex_usage |= int(wgpu.BufferUsage.COPY_SRC)
            self.index_usage |= int(wgpu.BufferUsage.COPY_SRC)
        self.vertex_buffer = _Buffer(
            "geo-vertices", self.vertex_count * VERTEX_STRIDE, self.vertex_usage,
            content=(vertex_content if vertex_content is not None
                     else _vertex_pattern(self.vertex_count, seed)))
        self.index_buffer = _Buffer(
            "geo-indices", max(4, self.index_count * 4), self.index_usage,
            content=(index_content if index_content is not None
                     else _index_pattern(self.index_count, seed)))
        self.released = False

    def release(self, keep_references=False):
        """What ``GpuGeometry.release`` does: destroy, and normally drop the attributes too.

        ``keep_references`` leaves the destroyed buffers named, which is the shape that reaches
        ``buffer_unusable`` rather than the missing-buffer check, so both halves of the guard get
        a case.
        """
        for name in ("vertex_buffer", "index_buffer"):
            buffer = getattr(self, name)
            if buffer is not None:
                buffer.destroy()
            if not keep_references:
                setattr(self, name, None)
        self.released = True


class _Draw(object):
    """``renderer._Draw`` stand-in: the field list SPEC section 6.5 names, plus the buffers."""

    def __init__(self, geo, node=1, representation_index=None, material_index=0,
                 index_count=None, first_index=0, params="auto", voxel=None, two_sided=False,
                 bounds=None, box_bounds=None, model=None, voxel_size=0.0, color_a_data=0):
        self.geo = geo
        self.node = int(node)
        self.representation_index = int(
            representation_index if representation_index is not None
            else getattr(geo, "representation_index", 0))
        self.material_index = int(material_index)
        self.index_count = int(index_count if index_count is not None
                               else getattr(geo, "index_count", 0))
        self.first_index = int(first_index)
        self.voxel = bool(getattr(geo, "kind", "mesh") == "voxel") if voxel is None else bool(voxel)
        self.two_sided = bool(two_sided)
        self.bounds = getattr(geo, "bounds", None) if bounds is None else bounds
        self.box_bounds = box_bounds
        self.model = model
        self.voxel_size = float(voxel_size)
        self.voxel_unit = getattr(geo, "unit", "voxel")
        self.voxel_job = None
        self.voxel_fallback = False
        self.params_group = object()
        self.material_group = object()
        self.material_row = None
        self.params_row = None
        if isinstance(params, str) and params == "auto":
            self.params_row = np.ascontiguousarray(geometry.pack_draw_params(
                np.eye(4, dtype=np.float32),
                two_sided=1 if self.two_sided else 0,
                material_index=self.material_index,
                has_tangent=1 if getattr(geo, "has_tangent", False) else 0,
                has_color=1 if getattr(geo, "has_color", False) else 0,
                vertex_count=getattr(geo, "vertex_count", 0),
                index_count=self.index_count,
                node=self.node,
                representation_index=self.representation_index,
                axis_normal=1 if self.voxel else 0,
                color_a_data=int(color_a_data),
            ), np.float32)
        elif params is not None:
            self.params_row = params

    # Read *through* geo, exactly as ``renderer.py:282-299`` does, so a record cannot outlive the
    # buffers it names by holding its own reference.

    @property
    def vertex_buffer(self):
        return None if self.geo is None else getattr(self.geo, "vertex_buffer", None)

    @property
    def index_buffer(self):
        return None if self.geo is None else getattr(self.geo, "index_buffer", None)


class _Ctx(object):
    """The frame context a shading pass hands :meth:`sources.ArpDrawSet.screen_rect`."""

    def __init__(self, camera=None, width=640, height=480, revision=None):
        self.camera = camera
        self.width = int(width)
        self.height = int(height)
        if revision is not None:
            self.camera_revision = int(revision)


def _camera(eye=(0.0, 0.0, 6.0), fov_y=50.0, aspect=1.0, near=0.1, far=100.0):
    """A ``renderer._camera`` shaped dict: ``view`` and ``proj``, the way ``set_camera`` stores."""
    view = camera_util.look_at(eye, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0))
    proj = camera_util.perspective(fov_y, aspect, near, far)
    return {"view": view, "proj": proj, "eye": np.asarray(eye, np.float32)}


def _view_proj(camera):
    return np.asarray(camera["proj"], np.float64) @ np.asarray(camera["view"], np.float64)


def _box(half=1.0, center=(0.0, 0.0, 0.0)):
    return np.array([[center[0] - half, center[1] - half, center[2] - half],
                     [center[0] + half, center[1] + half, center[2] + half]], np.float32)


def _merged_bytes(buffer, offset, size):
    return bytes(buffer.bytes[int(offset):int(offset) + int(size)])


# ---------------------------------------------------------------------------
# the ABI mirror
# ---------------------------------------------------------------------------


class AbiMirrorTest(unittest.TestCase):
    """``sources`` writes the table ``arp_abi.wgsl`` reads, field for field."""

    def test_field_order_is_the_structs(self):
        members = _shader_draw_fields()
        self.assertEqual([name for (name, _kind) in members], list(sources.DRAW_FIELDS),
                         "the python field order drifted from struct ArpDraw, so a shading pass "
                         "would read another lane than the one it names")
        self.assertEqual(len(members), DRAW_WORDS, "ArpDraw is not %d lanes" % DRAW_WORDS)
        for name, kind in members:
            if kind != "u32":
                self.assertIn(name, ("node", "representation", "material"),
                              "a new signed lane arrived in the struct and sources.py has no "
                              "reading rule for it: %s" % name)

    def test_record_is_sixty_four_bytes(self):
        self.assertEqual(DRAW_BYTES, 64, "one ArpDraw record has to stay 64 bytes, because "
                                         "arp_draw_word assumes that stride")
        self.assertEqual(DRAW_WORDS * 4, DRAW_BYTES)
        record = sources.ArpDrawRecord(vertex_base=7, index_base=11, index_count=36, flags=17,
                                       params_row=3)
        self.assertEqual(len(record.as_words()), DRAW_WORDS)
        blob = sources.pack_draw_table([sources.ArpDrawRecord(
            vertex_base=0x12345678)]).tobytes()
        self.assertEqual(len(blob), DRAW_BYTES)
        self.assertEqual(blob[:4], b"\x78\x56\x34\x12", "the table is not little endian u32")
        self.assertEqual(sources.pack_draw_table([]).size, DRAW_WORDS,
                         "an empty table packed to nothing, which is not a bindable buffer")

    def test_flag_bits_are_the_shaders(self):
        flags = _shader_flags()
        self.assertTrue(flags, "no ARP_FLAG_* constants found in arp_abi.wgsl")
        for bit, name in sources.FLAG_BITS:
            key = "ARP_FLAG_%s" % name.upper()
            self.assertIn(key, flags, "sources names a flag bit the shader does not declare: "
                                      "%s" % key)
            self.assertEqual(flags[key], bit, "%s is %d in the shader and %d here"
                             % (key, flags[key], bit))
        self.assertEqual(len(flags), len(sources.FLAG_BITS),
                         "a flag bit exists in one half of the mirror and not in the other")
        record = sources.ArpDrawRecord(flags=sources.ARP_FLAG_VOXEL
                                       | sources.ARP_FLAG_AXIS_NORMAL)
        self.assertEqual(record.flag_names(), ("voxel", "axis_normal"))

    def test_ground_id_is_the_sentinel_the_passes_expect(self):
        match = re.search(r"const\s+ARP_GROUND_ID\s*:\s*u32\s*=\s*(\d+)u?\s*;", _shader_text())
        self.assertIsNotNone(match, "arp_abi.wgsl declares no ARP_GROUND_ID")
        self.assertEqual(int(match.group(1)), arp_params.GROUND_PLANE_ID,
                         "the shader and params.py disagree about the ground id, so a ground "
                         "texel would resolve to no draw at all")
        self.assertEqual(arp_params.GROUND_PLANE_ID, 4294967295)

    def test_signed_lanes_survive_the_round_trip(self):
        record = sources.ArpDrawRecord(node=-3, material=-1, representation=2,
                                       color_a_data=0xFFFFFFFF)
        words = record.as_words()
        self.assertEqual(words[sources.DRAW_FIELDS.index("node")], 0xFFFFFFFD)
        again = sources.ArpDrawRecord.from_words(words)
        self.assertEqual(again.node, -3, "a negative node came back as its unsigned magnitude")
        self.assertEqual(again.material, -1)
        self.assertEqual(again.representation, 2)
        self.assertEqual(again.color_a_data, 0xFFFFFFFF)
        with self.assertRaises(sources.ArpSourceError) as caught:
            sources.ArpDrawRecord.from_words(words[:8])
        text = str(caught.exception)
        self.assertTrue(text.isascii(), "an ABI error escaped as non ASCII: %r" % (text,))
        self.assertNotIn("\n", text, "an error message spanned lines: %r" % (text,))

    def test_analytic_row_is_the_only_row_without_params(self):
        ground = sources.ArpDrawRecord(world_box=None, source_position=-1)
        self.assertTrue(ground.analytic, "the default row reads as geometry it does not have")
        self.assertEqual(ground.params_row, sources.NO_PARAMS)
        self.assertFalse(sources.ArpDrawRecord(index_count=12, params_row=0).analytic)
        self.assertFalse(sources.ArpDrawRecord(index_count=0, params_row=0).analytic,
                         "a zero length range with a real params row is not the ground plane")


# ---------------------------------------------------------------------------
# the table
# ---------------------------------------------------------------------------


class PlanTableTest(unittest.TestCase):
    """Everything :func:`sources.plan` decides, with no device anywhere."""

    def test_table_covers_the_visible_set(self):
        geos = [_Geo(representation_index=index) for index in range(3)]
        draws = [_Draw(geo, node=index + 1) for index, geo in enumerate(geos)]
        merged = sources.plan(draws)
        self.assertEqual(len(merged.records), 3, "one visible draw did not reach the table")
        self.assertEqual(merged.counts["draws"], 3)
        self.assertEqual(merged.counts["dropped"], 0, merged.notes)
        self.assertEqual(merged.counts["geoms"], 3)
        self.assertEqual([record.source_position for record in merged.records], [0, 1, 2],
                         "the table reordered the draw list, so a draw id from the visibility "
                         "buffer would name the wrong row")
        self.assertEqual([record.node for record in merged.records], [1, 2, 3])

    def test_both_representations_enter_with_their_flags(self):
        """The rule under test: the node's representation picks the geometry, and both rasterise."""
        mesh = _Geo(representation_index=0, kind="mesh", vertex_count=24, index_count=36)
        voxel = _Geo(representation_index=1, kind="voxel", unit="voxel",
                     vertex_count=8 * 5, index_count=36 * 5)
        merged = sources.plan([_Draw(mesh), _Draw(voxel)])
        self.assertEqual(len(merged.records), 2, "a voxel representation was left out of the "
                                                 "visibility raster")
        first, second = merged.records
        self.assertEqual(first.flags & sources.ARP_FLAG_VOXEL, 0,
                         "a mesh row carries ARP_FLAG_VOXEL, so the shading pass would take the "
                         "box normal path for a triangle mesh")
        self.assertEqual(second.flags & sources.ARP_FLAG_VOXEL, sources.ARP_FLAG_VOXEL)
        self.assertEqual(second.flags & sources.ARP_FLAG_AXIS_NORMAL,
                         sources.ARP_FLAG_AXIS_NORMAL,
                         "ARP_FLAG_AXIS_NORMAL is what tells the pass to read the axis normal "
                         "instead of a tangent frame")
        self.assertEqual(merged.counts["mesh"], 1)
        self.assertEqual(merged.counts["voxel"], 1)
        self.assertEqual([record.vertex_base for record in merged.records], [0, 24])
        self.assertEqual(merged.counts["vertices"], 24 + 40)

    def test_flags_come_from_the_params_row_when_it_exists(self):
        geo = _Geo(has_tangent=True, has_color=True)
        row = np.ascontiguousarray(geometry.pack_draw_params(
            np.eye(4, dtype=np.float32), two_sided=1, material_index=4, has_tangent=0,
            has_color=0, node=9, representation_index=2, axis_normal=0, color_a_data=17),
            np.float32)
        merged = sources.plan([_Draw(geo, params=row, two_sided=True, material_index=4)])
        record = merged.records[0]
        self.assertTrue(record.flags & sources.ARP_FLAG_TWO_SIDED)
        self.assertFalse(record.flags & sources.ARP_FLAG_HAS_TANGENT,
                         "the row says no tangent stream and the table said yes, so the pass "
                         "would read a lane that is not there")
        self.assertFalse(record.flags & sources.ARP_FLAG_HAS_COLOR)
        self.assertEqual(record.material, 4)
        self.assertEqual(record.node, 9)
        self.assertEqual(record.representation, 2)
        self.assertEqual(record.color_a_data, 17, "the A_DATA lane is copied rather than "
                                                  "re-derived so the two pipelines agree")

    def test_repeated_geometry_shares_one_vertex_base(self):
        """Two material ranges of one representation, which is the whole point of the dedup."""
        geo = _Geo(vertex_count=24, index_count=36)
        low = _Draw(geo, material_index=0, index_count=12, first_index=0)
        high = _Draw(geo, material_index=1, index_count=24, first_index=12)
        merged = sources.plan([low, high])
        self.assertEqual(len(merged.records), 2)
        self.assertEqual(merged.counts["geoms"], 1, "one geometry was placed twice in the "
                                                    "attribute stream")
        self.assertEqual(merged.counts["vertices"], 24)
        first, second = merged.records
        self.assertEqual(first.vertex_base, second.vertex_base)
        self.assertEqual([stage.record_count for stage in merged.vertices], [24])
        self.assertEqual(first.first_index, 0)
        self.assertEqual(second.first_index, 12, "the range start inside the source buffer was "
                                                 "lost, so the copy would read the wrong run")
        self.assertEqual(second.index_base, 12, "the second range landed on top of the first")

    def test_index_invariants_hold_for_every_row(self):
        """A partial range is malformed input; the padding keeps the *later* rows exact."""
        geos = [_Geo(vertex_count=24), _Geo(vertex_count=40)]
        draws = [_Draw(geos[0], index_count=36), _Draw(geos[1], index_count=31),
                 _Draw(geos[0], index_count=9, first_index=9, material_index=1)]
        merged = sources.plan(draws)
        self.assertEqual(len(merged.records), 3)
        cursor = 0
        for position, record in enumerate(merged.records):
            self.assertEqual(record.prim_base * INDICES_PER_PRIMITIVE, record.index_base,
                             "prim_base has to be index_base / 3u exactly, which is what lets a "
                             "pass find a primitive without a second lane")
            self.assertLessEqual(record.prim_count * INDICES_PER_PRIMITIVE, record.index_count,
                                 "row %d promises a primitive it has no indices for" % position)
            self.assertEqual(record.index_base, cursor, "the ranges overlap or left a gap")
            self.assertEqual(record.index_base % INDICES_PER_PRIMITIVE, 0,
                             "an earlier range's tail moved this row off a whole primitive")
            cursor += record.index_count + ((-record.index_count) % INDICES_PER_PRIMITIVE)
            self.assertLessEqual(record.index_base + record.index_count,
                                 merged.counts["indices"])
        self.assertEqual(cursor, merged.counts["indices"])
        self.assertEqual(merged.counts["index_pad"], 2,
                         "a range of 31 indices needs two lanes of padding so that every later "
                         "prim_base stays a whole primitive")
        self.assertEqual(merged.records[1].prim_count, 10,
                         "prim_count is the shader's integer division, so a partial triangle "
                         "counts as no primitive rather than as one")
        self.assertEqual(merged.records[2].index_base, 69)

    def test_params_rows_are_copied_verbatim(self):
        draws = [_Draw(_Geo(representation_index=0), node=3),
                 _Draw(_Geo(representation_index=1), node=4)]
        merged = sources.plan(draws)
        blob = b"".join(np.ascontiguousarray(row, np.float32).tobytes() for row in merged.rows)
        self.assertEqual(blob, b"".join(row.params_row.tobytes() for row in draws),
                         "arp_draw_params is not the renderer's own records byte for byte, so a "
                         "colour or a two_sided bit could drift between the two pipelines")
        self.assertEqual([record.params_row for record in merged.records], [0, 1])
        self.assertEqual(merged.counts["params_rows"], 2)
        self.assertEqual(len(blob), 2 * DRAW_PARAMS_SIZE)

    def test_a_row_held_as_raw_bytes_is_the_same_record(self):
        packed = np.ascontiguousarray(geometry.pack_draw_params(
            np.eye(4, dtype=np.float32), node=6, material_index=2), np.float32)
        merged = sources.plan([_Draw(_Geo(), params=packed.tobytes())])
        record = merged.records[0]
        self.assertEqual(record.params_row, 0)
        self.assertEqual(record.node, 6, "the lanes were read from a different byte order")
        self.assertEqual(record.material, 2)
        self.assertEqual(len(merged.rows[0]), DRAW_PARAMS_SIZE // 4)
        self.assertEqual(np.ascontiguousarray(merged.rows[0], np.float32).tobytes(),
                         packed.tobytes())

    def test_missing_params_row_is_counted_not_guessed(self):
        merged = sources.plan([_Draw(_Geo(), params=None, two_sided=True)])
        record = merged.records[0]
        self.assertEqual(record.params_row, sources.NO_PARAMS)
        self.assertEqual(merged.counts["params_missing"], 1)
        self.assertEqual(merged.counts["params_rows"], 0)
        self.assertTrue(record.flags & sources.ARP_FLAG_TWO_SIDED,
                        "with no row the draw's own attribute is the only answer, and it still "
                        "has to reach the table")
        self.assertTrue(any("no DrawParams record" in note for note in merged.notes),
                        merged.notes)
        self.assertLessEqual(len(merged.notes), sources.NOTE_LIMIT)

    def test_released_geometry_leaves_the_table_with_a_note(self):
        """The panic guard: a destroyed buffer may never be named in a submitted command."""
        nulled = _Geo(representation_index=0)
        flagged = _Geo(representation_index=1)
        flagged.release(keep_references=True)
        alive = _Geo(representation_index=2)
        nulled.release()
        merged = sources.plan([_Draw(nulled), _Draw(flagged), _Draw(alive)])
        self.assertEqual(len(merged.records), 1)
        self.assertEqual(merged.counts["dropped"], 2)
        self.assertEqual(merged.counts["dropped_released"], 2)
        self.assertEqual(merged.records[0].representation, 2)
        self.assertTrue(any("no buffers" in note for note in merged.notes), merged.notes)
        self.assertEqual(merged.vertices[0].geo, alive)

    def test_a_record_without_geometry_is_dropped_loudly(self):
        bare = type("Bare", (), {"geo": None})()
        merged = sources.plan([_Draw(_Geo()), bare])
        self.assertEqual(len(merged.records), 1)
        self.assertEqual(merged.counts["dropped_no_geometry"], 1)
        self.assertTrue(any("names no geometry" in note for note in merged.notes), merged.notes)

    def test_empty_and_out_of_range_ranges_are_dropped(self):
        geo = _Geo(vertex_count=24, index_count=36)
        merged = sources.plan([
            _Draw(geo, index_count=0, first_index=0, material_index=0),
            _Draw(geo, index_count=-4, first_index=0, material_index=1),
            _Draw(geo, index_count=40, first_index=0, material_index=2),
        ])
        self.assertEqual(merged.counts["dropped_empty"], 2)
        self.assertEqual(merged.counts["dropped_unstageable"], 1)
        self.assertEqual(merged.counts["dropped"], 3)
        self.assertEqual(len(merged.records), 0)
        self.assertTrue(any("runs past" in note for note in merged.notes), merged.notes)
        self.assertTrue(any("no index range" in note for note in merged.notes), merged.notes)

    def test_cpu_fallback_stages_the_same_bytes_the_upload_did(self):
        """A stand-in without the bit is re-packed, and the re-pack lands the upload's bytes.

        The shipped upload does carry ``COPY_SRC`` now, so this is the borrowed-table shape:
        ``_Geo(copy_src=False)`` is what ``sources._copyable`` refuses, and the note the build
        emits for it is a frozen string whose line anchors predate the flag (contract 10.90).
        """
        source = _fake.cube_geometry(representation_index=0)
        block, indices, meta = geometry.build_vertex_block(source, "mesh", None)
        geo = _Geo(
            kind="mesh", unit="mesh", vertex_count=int(block.shape[0]),
            index_count=int(indices.size), has_tangent=bool(meta["has_tangent"]),
            has_color=bool(meta["has_color"]), source=source, copy_src=False,
            vertex_content=np.ascontiguousarray(block).tobytes(),
            index_content=np.ascontiguousarray(indices, np.uint32).tobytes())
        merged = sources.plan([_Draw(geo)])
        self.assertEqual(merged.counts["cpu_staged"], 1,
                         "a geometry whose buffers cannot be copy sources was not re-packed")
        self.assertEqual(merged.counts["dropped"], 0, merged.notes)
        stage = merged.vertices[0]
        self.assertFalse(stage.copyable)
        self.assertEqual(stage.vertex_bytes, np.ascontiguousarray(block).tobytes())
        self.assertEqual(bytes(stage.index_array),
                         bytes(np.ascontiguousarray(indices, np.uint32).reshape(-1)))
        self.assertEqual(merged.records[0].index_count, int(indices.size))
        self.assertTrue(any("geometry.py:1389" in note for note in merged.notes),
                        "the fallback has to name where the missing COPY_SRC lives: %s"
                        % (merged.notes,))

    def test_a_geometry_with_no_source_and_no_copy_src_is_dropped(self):
        merged = sources.plan([_Draw(_Geo(copy_src=False, source=None))])
        self.assertEqual(merged.counts["dropped_unstageable"], 1)
        self.assertEqual(len(merged.records), 0)
        self.assertTrue(any("cannot be merged into the arp streams" in note
                            for note in merged.notes), merged.notes)

    def test_vertex_stream_too_short_for_its_count_is_dropped(self):
        geo = _Geo(vertex_count=24)
        geo.vertex_buffer = _Buffer("short", 24 * VERTEX_STRIDE - 4, geo.vertex_usage,
                                    content=_vertex_pattern(23))
        merged = sources.plan([_Draw(geo)])
        self.assertEqual(merged.counts["dropped_unstageable"], 1,
                         "a truncated stream would be read past its end by the shading pass")
        self.assertTrue(any("holds" in note for note in merged.notes), merged.notes)

    def test_ground_row_follows_the_switch(self):
        draws = [_Draw(_Geo())]
        off = sources.plan(draws, {"ground.enable": False})
        self.assertEqual(off.counts["ground"], 0)
        self.assertEqual(off.ground_index, -1)
        self.assertEqual(len(off.records), 1, "the ground plane entered the table while the "
                                              "switch was off")
        on = sources.plan(draws, {"ground.enable": True})
        self.assertEqual(on.counts["ground"], 1)
        self.assertEqual(on.counts["draws"], 2,
                         "counts['draws'] has to be the table length, which is what the shading "
                         "pass loops over")
        self.assertEqual(on.ground_index, 1)
        self.assertIs(on.records[on.ground_index], on.records[-1])
        ground = on.records[on.ground_index]
        self.assertTrue(ground.analytic)
        self.assertIsNone(ground.world_box, "the analytic plane has no box to project")
        self.assertEqual(on.records[0].vertex_base, 0, "the ground row took a place in the "
                                                       "attribute stream")

    def test_no_state_at_all_lands_on_the_shipped_default(self):
        expected = 1 if arp_params.default("ground.enable") else 0
        draws = [_Draw(_Geo())]
        self.assertEqual(sources.plan(draws).counts["ground"], expected)
        self.assertEqual(sources.plan(draws, None).counts["ground"], expected)
        self.assertEqual(sources.plan(draws, "not a mapping").counts["ground"], expected)

    def test_the_material_group_travels_from_the_draw_to_the_record(self):
        """The shading pass binds group 2 per row, and the draw is the only owner of it.

        ``arp_shade.wgsl`` reads ``record.material_group`` (SPEC 6.5). A record that loses it
        is skipped, and a frame in which every record is skipped still reports eight encoded
        passes while painting nothing -- so the pointer is pinned here, and pinned as the same
        object rather than an equal-looking one. The ground row owns no material: it is the
        analytic plane, and the shading pass binds its neutral group for it.
        """
        draws = [_Draw(_Geo()), _Draw(_Geo(representation_index=1), material_index=1)]
        merged = sources.plan(draws)
        self.assertEqual(len(merged.records), len(draws))
        for position, record in enumerate(merged.records):
            self.assertIs(record.material_group, draws[position].material_group,
                          "row %d lost the material its draw was built with" % position)
        self.assertEqual(len(record.as_words()), DRAW_WORDS,
                         "a GPU handle entered the table buffer")
        ground = sources.plan(draws, {"ground.enable": True})
        self.assertIsNone(ground.records[-1].material_group,
                          "the analytic ground plane claimed a material")

    def test_world_box_prefers_the_hull_and_applies_the_model(self):
        """``box_bounds`` is what a brick draw actually paints; ``model`` moves it to world."""
        geo = _Geo()
        merged = sources.plan([_Draw(geo)])
        self.assertTrue(np.allclose(merged.records[0].world_box, geo.bounds),
                        "a mesh draw with no hull fell back to something other than its bounds")

        hull = _box(2.0)
        with_hull = sources.plan([_Draw(geo, box_bounds=hull,
                                        bounds=np.zeros((2, 3), np.float32))])
        self.assertTrue(np.allclose(with_hull.records[0].world_box, hull),
                        "the stored box won over the hull a brick reaches past")

        moved = sources.plan([_Draw(geo, model=camera_util.translate((4.0, 0.0, 0.0)))])
        box = moved.records[0].world_box
        self.assertAlmostEqual(float(box[0][0]), 3.0, places=4)
        self.assertAlmostEqual(float(box[1][0]), 5.0, places=4)

        flat = sources.plan([_Draw(_Geo(), bounds=np.zeros((2, 3), np.float32))])
        self.assertIsNone(flat.records[0].world_box,
                          "an all zero box is what the decoder writes for no box at all, so it "
                          "must not place a representation at the origin")

        broken = sources.plan([_Draw(geo, model=np.full((2, 2), np.nan, np.float32))])
        self.assertIsNone(broken.records[0].world_box,
                          "a malformed model has to answer None rather than raise")

        scaled = sources.plan([_Draw(_Geo(kind="voxel", unit="voxel", vertex_count=8,
                                          index_count=3),
                                     bounds=np.array([[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]],
                                                     np.float32),
                                     voxel_size=2.0)])
        box = scaled.records[0].world_box
        self.assertAlmostEqual(float(box[0][0]), -1.0, places=4,
                               msg="a cell draw's box is half a cell wider than its stored "
                                   "bounds on each side, which is what keeps a scissor from "
                                   "clipping it")
        self.assertAlmostEqual(float(box[1][0]), 2.0, places=4)

    def test_signature_moves_with_the_things_that_change_the_table(self):
        geo = _Geo()
        draws = [_Draw(geo)]
        base = sources.draw_signature(draws)
        self.assertEqual(base, sources.draw_signature(list(draws)),
                         "one more read of an unchanged list changed the key")
        self.assertNotEqual(base, sources.draw_signature([_Draw(_Geo())]),
                            "a different geometry produced the same key")
        self.assertNotEqual(sources.draw_signature(draws),
                            sources.draw_signature(draws, {"ground.enable": True}),
                            "ground.enable changes the table and has to change the key")
        edited = [_Draw(geo, params=np.ascontiguousarray(geometry.pack_draw_params(
            np.eye(4, dtype=np.float32), node=77), np.float32))]
        self.assertNotEqual(base, sources.draw_signature(edited),
                            "a material edit re-packs rows and has to restage them")
        doomed = _Geo()
        held = [_Draw(doomed)]
        before = sources.draw_signature(held)
        doomed.release()
        self.assertNotEqual(before, sources.draw_signature(held),
                            "a released geometry left the key alone, so the cache would keep "
                            "handing out a table that names destroyed buffers")
        self.assertEqual(sources.draw_signature(None)[0], 0)
        self.assertEqual(sources.draw_signature([]), sources.draw_signature(None))

    def test_records_are_pinned_against_id_recycling(self):
        """``id(geo)`` is only a key while the geometry lives, so the set has to hold it."""
        geo = _Geo()
        merged = sources.plan([_Draw(geo)])
        self.assertIn(geo, list(merged.pinned), "the plan keyed on an id it did not keep alive")


# ---------------------------------------------------------------------------
# the DFAO box fill
# ---------------------------------------------------------------------------


class _Source(object):
    """``core.model.Geometry`` stand-in with only the lanes :func:`sources._hull_fill` reads.

    A decoded voxel representation carries centres and a pitch and *no* index buffer
    (:class:`atreeviewer.core.model.Geometry`: "``indices`` is populated for mesh
    representations only"), which is why the mesh measurement cannot run on it and why a voxel
    row has to be measured a different way.
    """

    def __init__(self, positions=None, indices=None, kind="mesh", voxel_size=0.0,
                 lod_error=0.0):
        if positions is not None:
            self.positions = np.asarray(positions, np.float32)
        if indices is not None:
            self.indices = np.asarray(indices, np.uint32)
        self.kind = str(kind)
        self.voxel_size = float(voxel_size)
        self.lod_error = float(lod_error)


def _voxel_draw(cells, pitch=1.0, hull=((0.0, 0.0, 0.0), (3.0, 3.0, 3.0)), offset=None,
                size=None, kind="voxel", unit="voxel"):
    """A voxel row: ``cells`` lattice coordinates at ``pitch``, inside the local ``hull``.

    Answers ``(draw, geo)`` as :func:`sources._hull_fill` wants them. ``size`` overrides the
    pitch the row reports, which is how a row with no usable pitch gets its case.
    """
    lattice = np.asarray(cells, np.float64).reshape(-1, 3)
    base = np.zeros(3) if offset is None else np.asarray(offset, np.float64)
    positions = (lattice * float(pitch) + base + float(pitch) * 0.5).astype(np.float32)
    source = _Source(positions=positions, kind="voxel", voxel_size=pitch)
    geo = _Geo(kind=kind, unit=unit, source=source)
    geo.source = source
    geo.voxel_size = float(pitch) if size is None else float(size)
    draw = _Draw(geo, box_bounds=np.asarray(hull, np.float32),
                 voxel_size=float(pitch) if size is None else float(size))
    return draw, geo


def _mesh_draw(triangles, hull):
    """A mesh row drawn from ``triangles`` (a flat list of vertex triples) inside ``hull``."""
    flat = np.asarray(triangles, np.float32).reshape(-1, 3)
    source = _Source(positions=flat, indices=np.arange(flat.shape[0], dtype=np.uint32),
                     kind="mesh")
    geo = _Geo(kind="mesh", source=source, vertex_count=int(flat.shape[0]),
               index_count=int(flat.shape[0]), unit="mesh")
    geo.source = source
    draw = _Draw(geo, box_bounds=np.asarray(hull, np.float32), index_count=int(flat.shape[0]))
    return draw, geo


def _lattice_box(*shape):
    """Every lattice coordinate of a ``shape`` box, lowest corner at the origin."""
    return [(x, y, z) for x in range(shape[0]) for y in range(shape[1])
            for z in range(shape[2])]


def _cube_faces():
    """A unit cube as twelve triangles: six faces, each split along one of its diagonals."""
    corners = [(i, j, k) for i in (0.0, 1.0) for j in (0.0, 1.0) for k in (0.0, 1.0)]
    out = []
    for axis in range(3):
        for side in (0, 1):
            face = [c for c in corners if int(c[axis]) == side]
            out.extend([face[0], face[1], face[2], face[0], face[2], face[3]])
    return out


class VoxelHullFillTest(unittest.TestCase):
    """:func:`sources._hull_fill` on a voxel row: measured, an area ratio, and 1.0 only truly.

    The row's ``fill`` is the weight ``cs_dfao_sample`` multiplies a hit by, so a voxel row that
    answers 1.0 claims to be a closed box. ``box_bounds`` is the *extent* of the occupied cells,
    not the cells: the shipped cherry's leaf instance voxelises to 25 762 cells of 1.7 mm spread
    through a 0.28 x 0.65 x 0.17 hull that they fill under one half per cent of, and 146 of those
    hulls overlap -- which is what read as one coarse solid and crushed the canopy.

    So the measure is the surface of the union of the drawn cells over the shell of the box that
    hulls them: the same quotient of areas the mesh branch takes off triangles, so both arms feed
    the shader a number of one kind and one range. A box the cells fill solid still scores exactly
    1.0, so the closed-box law the rest of this path is written against survives the change.
    """

    def _fill(self, *args, **kwargs):
        draw, geo = _voxel_draw(*args, **kwargs)
        return sources._hull_fill(draw, geo)

    def test_a_voxel_row_is_measured_and_not_asserted(self):
        """One cell in a 3x3x3 hull is one face of a 54 face box, not a closed box.

        This is the defect: the shipped row answered 1.0 for every voxel row whatever its cells,
        so the field read 146 sparse blossom hulls as 146 solid ones.
        """
        fill = self._fill([(1, 1, 1)], pitch=1.0, hull=((0, 0, 0), (3, 3, 3)))
        self.assertLess(fill, 0.5, "a single cell in a 27 cell hull scored as a closed box")
        self.assertAlmostEqual(fill, 6.0 / 54.0, places=6)

    def test_the_number_is_the_cells_surface_over_the_box_shell(self):
        """Pinned against the analytic answer, so the formula cannot drift silently.

        A 4x4x1 sheet inside a 4x4x4 hull: 16 cells, 96 faces, 24 shared interfaces hiding 48 of
        them, so 48 unit faces against a shell of 96. Three other readings of "how full is this
        box" give three other numbers -- a per-cell sum that ignores adjacency gives 96/96 = 1.0,
        a volume fraction gives 16/64 = 0.25, the asserted shipped value gives 1.0 -- so this case
        is what keeps the contract an area ratio.
        """
        fill = self._fill(_lattice_box(4, 4, 1), pitch=1.0, hull=((0, 0, 0), (4, 4, 4)))
        self.assertAlmostEqual(fill, 48.0 / 96.0, places=6)

    def test_adjacent_cells_cancel_the_face_they_share(self):
        """Two touching cells are a dumbbell, not two boxes: twelve faces minus the two hidden."""
        touching = self._fill([(0, 0, 0), (1, 0, 0)], hull=((0, 0, 0), (2, 2, 2)))
        apart = self._fill([(0, 0, 0), (2, 1, 1)], hull=((0, 0, 0), (2, 2, 2)))
        self.assertAlmostEqual(touching, 10.0 / 24.0, places=6)
        self.assertAlmostEqual(apart, 12.0 / 24.0, places=6)
        self.assertLess(touching, apart,
                        "shared faces were counted twice, so a solid mass scores past 1.0")

    def test_a_box_the_cells_fill_solid_still_scores_the_closed_box(self):
        """1.0 survives as the *measured* answer for a row that really is solid.

        Each shape below is its own hull, so its union surface equals the shell. This is the law
        that makes the change safe: no fixture, brick column or trunk voxelisation that fills its
        box moves when an assertion is replaced by a measurement.
        """
        for shape in ((2, 2, 2), (1, 1, 3), (3, 1, 2)):
            fill = self._fill(_lattice_box(*shape),
                              hull=((0, 0, 0), (shape[0], shape[1], shape[2])))
            self.assertAlmostEqual(fill, 1.0, places=6,
                                   msg="a solid %s block is its own box" % (shape,))

    def test_the_fill_is_scale_free_like_the_mesh_branch(self):
        """A uniform scale cancels: numerator and denominator carry the same units."""
        coarse = self._fill(_lattice_box(4, 4, 1), pitch=1.0, hull=((0, 0, 0), (4, 4, 4)))
        fine = self._fill(_lattice_box(4, 4, 1), pitch=0.017,
                          hull=((0, 0, 0), (0.068, 0.068, 0.068)))
        self.assertAlmostEqual(coarse, fine, places=5)

    def test_a_voxel_row_and_a_mesh_row_of_one_shape_are_the_same_kind_of_number(self):
        """The trap: an area ratio and a volume ratio cannot share one shader lane.

        One unit sheet at the bottom of a 1x2x1 hull, drawn as two triangles and as a 4x1x4 cell
        layer. Both arms land inside (0, 1) and within a small factor of each other, so the
        march's single ``fill`` lane means one thing to both. A volume fraction would have put the
        voxel row at 0.0625 against the mesh row's 0.1: different quantities, and one float per
        box cannot tell them apart.
        """
        quad = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 0.0, 1.0), (0.0, 0.0, 1.0)]
        mesh_draw, mesh_geo = _mesh_draw([quad[0], quad[1], quad[2],
                                          quad[0], quad[2], quad[3]],
                                         ((0, 0, 0), (1, 2, 1)))
        mesh_fill = sources._hull_fill(mesh_draw, mesh_geo)
        vox = self._fill([(x, 0, z) for x in range(4) for z in range(4)], pitch=0.25,
                         hull=((0, 0, 0), (1, 2, 1)))
        self.assertAlmostEqual(mesh_fill, 0.1, places=5)
        self.assertGreater(vox, 0.0)
        self.assertLessEqual(vox, 1.0)
        self.assertLess(vox, 4.0 * mesh_fill,
                        "the voxel row is a different order of magnitude from the mesh row")

    def test_the_closed_box_law_agrees_between_the_two_arms(self):
        """A cube of triangles and a single cell in a unit box both answer 1.0."""
        mesh_draw, mesh_geo = _mesh_draw(_cube_faces(), ((0, 0, 0), (1, 1, 1)))
        self.assertAlmostEqual(sources._hull_fill(mesh_draw, mesh_geo), 1.0, places=5)
        self.assertAlmostEqual(self._fill([(0, 0, 0)], hull=((0, 0, 0), (1, 1, 1))), 1.0,
                               places=6)

    def test_a_row_that_cannot_be_measured_answers_the_shipped_closed_box(self):
        """Every failure path lands on 1.0, so a broken measurement cannot darken a frame.

        No source, no positions, no cells, no pitch, an off-lattice scatter, a degenerate hull, a
        pitch that is not a number: each is "I could not measure", which is the value the shipped
        field used for every row.
        """
        cases = []
        draw, geo = _voxel_draw([(0, 0, 0)], hull=((0, 0, 0), (1, 1, 1)))
        geo.owner = lambda: None
        cases.append(("no source at all", draw, geo))
        draw, geo = _voxel_draw([(0, 0, 0)], hull=((0, 0, 0), (1, 1, 1)))
        geo.owner = lambda: _Source(kind="voxel")
        cases.append(("no positions", draw, geo))
        draw, geo = _voxel_draw([(0, 0, 0)], hull=((0, 0, 0), (1, 1, 1)))
        draw.geo.source.positions = np.zeros((0, 3), np.float32)
        cases.append(("no cells", draw, geo))
        draw, geo = _voxel_draw([(0, 0, 0)], hull=((0, 0, 0), (3, 3, 3)), size=0.0)
        geo.voxel_size = 0.0
        draw.voxel_size = 0.0
        geo.source.voxel_size = 0.0
        cases.append(("no pitch anywhere", draw, geo))
        draw, geo = _voxel_draw([(0.0, 0.0, 0.0), (0.5, 0.5, 0.5), (1.3, 0.2, 0.7)],
                                pitch=1.0, hull=((0, 0, 0), (3, 3, 3)))
        cases.append(("cells off every lattice", draw, geo))
        draw, geo = _voxel_draw([(0, 0, 0)], hull=((0, 0, 0), (1, 1, 1)))
        draw.geo.source.positions[0, 0] = np.float32("nan")
        cases.append(("a non-finite centre", draw, geo))
        draw, geo = _voxel_draw([(0, 0, 0)], hull=((0, 0, 0), (1, 0, 0)))
        cases.append(("a hull with no shell", draw, geo))
        draw, geo = _voxel_draw([(0, 0, 0)], hull=((0, 0, 0), (1, 1, 1)))
        geo.voxel_size = float("inf")
        draw.voxel_size = float("inf")
        geo.source.voxel_size = float("inf")
        cases.append(("a pitch that is not a finite number", draw, geo))
        for label, draw, geo in cases:
            self.assertAlmostEqual(sources._hull_fill(draw, geo), 1.0, places=6,
                                   msg="%s: the row has to answer the shipped value" % label)

    def test_the_measurement_never_raises_however_wrong_the_record_is(self):
        """Advisory, quietly: junk that is not a draw, not a geometry, not a number."""
        junk = [
            (object(), object()),
            (None, None),
            (_Draw(_Geo()), _Geo()),
            (_voxel_draw([(0, 0, 0)])[0], "not a geometry"),
        ]
        for draw, geo in junk:
            value = sources._hull_fill(draw, geo)
            self.assertIsInstance(value, float)
            self.assertTrue(0.0 <= value <= 1.0, (draw, geo, value))

    def test_the_fill_of_a_voxel_record_reaches_the_draw_set(self):
        """``plan`` carries the measurement and ``ao._box_records`` reads it back.

        The weight is useless if it dies on the stage: it has to ride the record into the box
        table, because the march scores a hit with the fill of the box that occluded.
        """
        draw, _geo = _voxel_draw([(1, 1, 1)], hull=((0, 0, 0), (3, 3, 3)))
        merged = sources.plan([draw])
        self.assertEqual(len(merged.records), 1, merged.notes)
        self.assertAlmostEqual(merged.records[0].box_fill, 6.0 / 54.0, places=6)
        from atreeviewer.render.advrender import ao as arp_ao
        boxes, _census, _owners = arp_ao._box_records(merged)
        self.assertEqual(len(boxes), 1)
        self.assertAlmostEqual(float(boxes[0][2]), 6.0 / 54.0, places=6)

    def test_the_fill_survives_the_placements_that_share_a_payload(self):
        """146 placements of one payload take one measurement and carry one weight each.

        The merge shares the vertex slice, so it shares the box weight with it: a second
        placement has to read the first one's number rather than re-measure it (that is the cost
        :func:`_payload_key` exists to avoid) or default it (that is the defect).
        """
        cells = np.asarray(_lattice_box(4, 4, 1), np.float32) * np.float32(0.5) + np.float32(0.25)
        source = _Source(positions=cells, kind="voxel", voxel_size=0.5)
        entries = []
        for _step in range(3):
            geo = _Geo(kind="voxel", unit="voxel", source=source)
            geo.voxel_size = 0.5
            entries.append(geo)
        hull = np.asarray([[0.0, 0.0, 0.0], [2.0, 2.0, 2.0]], np.float32)
        draws = [_Draw(entry, box_bounds=hull, voxel_size=0.5) for entry in entries]
        merged = sources.plan(draws)
        self.assertEqual(merged.counts["geoms"], 1, "the three placements did not share")
        fills = {round(float(record.box_fill), 6) for record in merged.records}
        self.assertEqual(len(fills), 1, fills)
        self.assertAlmostEqual(fills.pop(), 48.0 * 0.25 / 24.0, places=6)

# ---------------------------------------------------------------------------
# scissor boxes
# ---------------------------------------------------------------------------


class ScreenRectTest(unittest.TestCase):
    """:meth:`sources.ArpDrawSet.screen_rect`: the three answers, and never a fourth."""

    def _set(self, records):
        return sources.ArpDrawSet(None, records)

    def test_a_visible_box_gets_a_rect_that_contains_the_projection(self):
        camera = _camera()
        box = _box(0.8, (0.4, -0.3, 0.0))
        draw_set = self._set([sources.ArpDrawRecord(world_box=box)])
        rect = draw_set.screen_rect(0, _Ctx(camera, width=640, height=480))
        self.assertIsNotNone(rect, draw_set.notes)
        left, top, width, height = rect
        self.assertGreater(width, 0)
        self.assertGreater(height, 0)
        self.assertGreaterEqual(left, 0)
        self.assertGreaterEqual(top, 0)
        self.assertLessEqual(left + width, 640)
        self.assertLessEqual(top + height, 480)
        matrix = _view_proj(camera)
        points = [_wgsl_texel(matrix, corner, 640, 480) for corner in _corner_points(box)]
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        self.assertTrue(all(value >= 0.0 for value in xs + ys),
                        "the test box left the viewport, so the containment below proves "
                        "nothing about the clamp")
        self.assertLessEqual(left, min(xs), "the scissor cut the box's own left edge off")
        self.assertGreaterEqual(left + width, max(xs), "the scissor cut the right edge off")
        self.assertLessEqual(top, min(ys), "the scissor cut the top edge off")
        self.assertGreaterEqual(top + height, max(ys), "the scissor cut the bottom edge off")

    def test_the_rect_runs_the_way_the_shader_counts_rows(self):
        """A box above the centre must land at a *small* y: texel rows run top down."""
        camera = _camera()
        high = self._set([sources.ArpDrawRecord(world_box=_box(0.2, (0.0, 1.2, 0.0)))])
        low = self._set([sources.ArpDrawRecord(world_box=_box(0.2, (0.0, -1.2, 0.0)))])
        ctx = _Ctx(camera, width=400, height=400)
        self.assertLess(high.screen_rect(0, ctx)[1], low.screen_rect(0, ctx)[1],
                        "the cpu rect and arp_texel disagree about which way y runs, so the "
                        "scissor would shade the sky")

    def test_an_off_screen_box_is_a_zero_area_rect_not_an_error(self):
        camera = _camera()
        side = self._set([sources.ArpDrawRecord(world_box=_box(0.5, (40.0, 0.0, 0.0)))])
        rect = side.screen_rect(0, _Ctx(camera, width=640, height=480))
        self.assertIsNotNone(rect, "an off screen draw has a place, it is only outside the "
                                   "viewport: %s" % (side.notes,))
        self.assertTrue(rect[2] <= 0 or rect[3] <= 0,
                        "a clamped off screen box must cover nothing, got %r" % (rect,))
        self.assertEqual(side.rect_stats["empty"], 1)
        self.assertEqual(side.rect_stats["none"], 0)

    def test_a_box_behind_the_camera_answers_none(self):
        camera = _camera()
        behind = self._set([sources.ArpDrawRecord(world_box=_box(0.5, (0.0, 0.0, 20.0)))])
        self.assertIsNone(behind.screen_rect(0, _Ctx(camera, width=640, height=480,
                                                     revision=1)))
        self.assertEqual(behind.rect_stats["none"], 1)
        self.assertEqual(behind.rect_stats["asked"], 1)

    def test_a_box_across_the_eye_plane_widens_to_the_viewport(self):
        camera = _camera()
        straddle = self._set([sources.ArpDrawRecord(world_box=_box(6.0, (0.0, 0.0, 2.0)))])
        rect = straddle.screen_rect(0, _Ctx(camera, width=320, height=240))
        self.assertEqual(rect, (0, 0, 320, 240),
                         "the projection of a box that crosses the eye plane is not a rectangle, "
                         "and a scissor too narrow costs pixels")
        self.assertEqual(straddle.rect_stats["expanded"], 1)

    def test_no_camera_and_no_size_answer_none_with_a_note(self):
        nowhere = self._set([sources.ArpDrawRecord(world_box=_box())])
        self.assertIsNone(nowhere.screen_rect(0, _Ctx(None, 640, 480)))
        self.assertTrue(any("no scissor box" in note for note in nowhere.notes),
                        nowhere.notes)
        # The predicate itself distinguishes "no camera named" from "a camera nobody can read",
        # which is the difference between a frame before the first set_camera and a stand-in ctx.
        self.assertIn("no camera", sources._camera_view_proj(None)[1])
        self.assertIsNone(sources._camera_view_proj(_camera())[1],
                          "the dict the renderer stores is the shape screen_rect has to read")

        bare = self._set([sources.ArpDrawRecord(world_box=_box())])
        self.assertIsNone(bare.screen_rect(0, type("Bare", (), {})()))
        self.assertTrue(any("no scissor box" in note for note in bare.notes), bare.notes)

        # A camera nobody can measure is the other refusal and must name the extent,
        # not the matrix it was able to read.
        class NoExtent(object):
            def __init__(self, cam):
                self.camera = cam

        nose = self._set([sources.ArpDrawRecord(world_box=_box())])
        self.assertIsNone(nose.screen_rect(0, NoExtent(_camera())))
        self.assertTrue(any("viewport size" in note for note in nose.notes), nose.notes)

        junk = self._set([sources.ArpDrawRecord(world_box=_box())])
        self.assertIsNone(junk.screen_rect(0, _Ctx("not a camera", 640, 480)))
        self.assertEqual(junk.rect_stats["none"], 1)
        self.assertEqual(junk.rect_stats["asked"], 1)

    def test_a_zero_viewport_shades_nothing_rather_than_failing(self):
        draw_set = self._set([sources.ArpDrawRecord(world_box=_box())])
        rect = draw_set.screen_rect(0, _Ctx(_camera(), width=0, height=0))
        self.assertEqual(rect, (0, 0, 0, 0))
        self.assertEqual(draw_set.rect_stats["empty"], 1)
        self.assertEqual(draw_set.rect_stats["none"], 0)

    def test_a_record_without_a_box_is_refused_and_counted(self):
        draw_set = self._set([sources.ArpDrawRecord(world_box=None),
                              sources.ArpDrawRecord(world_box=_box())])
        ctx = _Ctx(_camera(), 640, 480, revision=4)
        self.assertIsNone(draw_set.screen_rect(0, ctx))
        self.assertIsNotNone(draw_set.screen_rect(1, ctx))
        self.assertEqual(draw_set.rect_stats["none"], 1)
        self.assertEqual(draw_set.rect_stats["asked"], 2)
        rects = draw_set.screen_rects(ctx)
        self.assertEqual(len(rects), 2)
        self.assertIsNone(rects[0])

    def test_the_table_door_does_not_count_its_reads_only_the_fallback_asks(self):
        """``screen_rect_table`` hands the memo back without moving ``asked``.

        The task-arp6b re-land's resolution promises the new semantics: the shading
        pass reads the whole table once per encode, so a named row read off the
        handed-back dict costs nothing against the per row door's counters, and the
        ``asked`` counter keeps meaning "asks the per row door answered". The three
        kinds of row that still re-ask that door -- a row the table cannot name (no
        usable world box, the analytic ground plane among them), a zero area row
        (off screen), and a viewport straddler -- each move ``asked`` into its own
        bucket, exactly as a row by row walk produced.
        """
        records = [
            sources.ArpDrawRecord(world_box=_box(0.5, (0.0, 0.0, 0.0))),
            sources.ArpDrawRecord(world_box=_box(0.5, (40.0, 0.0, 0.0))),
            sources.ArpDrawRecord(world_box=_box(6.0, (0.0, 0.0, 2.0))),
            sources.ArpDrawRecord(world_box=None),
        ]
        draw_set = self._set(records)
        ctx = _Ctx(_camera(), 320, 240, revision=3)
        table = draw_set.screen_rect_table(ctx)
        self.assertEqual(len(table), 3, sorted(table))
        self.assertEqual(draw_set.rect_stats["asked"], 0,
                         "filling the table counted as per row asks; the table door is "
                         "not the per row door")
        # Reading the named rows off the handed-back dict is the shading pass's per
        # row work now, and none of it may move the per row door's counters.
        for index in (0, 1, 2):
            self.assertIsNotNone(table[index])
        self.assertEqual(draw_set.rect_stats["asked"], 0)
        self.assertEqual(draw_set.rect_stats["empty"], 0)
        self.assertEqual(draw_set.rect_stats["expanded"], 0)
        self.assertEqual(draw_set.rect_stats["none"], 0)
        # The table cannot name the boxless row: its fallback ask is the per row
        # door's, refusal note and bucket and all.
        self.assertIsNone(draw_set.screen_rect(3, ctx))
        self.assertEqual(draw_set.rect_stats["asked"], 1)
        self.assertEqual(draw_set.rect_stats["none"], 1)
        # A zero area row re-asked at the per row door keeps the door's own bucket.
        rect = draw_set.screen_rect(1, ctx)
        self.assertTrue(rect[2] <= 0 or rect[3] <= 0)
        self.assertEqual(draw_set.rect_stats["asked"], 2)
        self.assertEqual(draw_set.rect_stats["empty"], 1)
        # A viewport straddler re-asks too and keeps its expanded counter.
        self.assertEqual(draw_set.screen_rect(2, ctx), (0, 0, 320, 240))
        self.assertEqual(draw_set.rect_stats["asked"], 3)
        self.assertEqual(draw_set.rect_stats["expanded"], 1)

    def test_the_scissor_follows_the_solid_and_not_the_wrap_around_it(self):
        """A rotated row scissors to the eight corners of its own box, not to their AABB.

        ``world_box`` is a wrap: axis aligned in a world the model has turned away from the
        geometry, which is what an occlusion anchor wants and not what a scissor does. The
        rect still has to hold every texel the row paints, and that is the claim checked here
        with ``arp_texel``'s own arithmetic rather than with the module's.
        """
        # A rod tipped into the depth axis: its world AABB can then combine the far end of
        # one axis with the near end of another, which is a corner the rod does not have.
        slab = np.array([[-1.2, -0.06, -0.06], [1.2, 0.06, 0.06]], np.float32)
        cube = np.asarray(_cube_faces(), np.float32)
        verts = (cube - 0.5) * (slab[1] - slab[0]) + (slab[0] + slab[1]) * 0.5
        draw, _geo = _mesh_draw(verts, slab)
        yaw = camera_util.rotate_z(20.0)
        pitch = np.eye(4, dtype=np.float32)
        cosine, sine = float(np.cos(np.deg2rad(55.0))), float(np.sin(np.deg2rad(55.0)))
        pitch[0, 0] = cosine
        pitch[0, 2] = -sine
        pitch[2, 0] = sine
        pitch[2, 2] = cosine
        draw.model = np.asarray(yaw @ pitch, np.float32)
        record = sources.plan([draw]).records[0]

        self.assertIsNotNone(record.shade_corners,
                             "plan stopped handing the scissor its corners")
        self.assertEqual(tuple(record.shade_corners.shape), (8, 4),
                         "the corners are not the eight homogeneous points the batch projects")
        corners = np.asarray(record.shade_corners, np.float64)
        self.assertTrue(bool(np.all(np.isfinite(corners))))
        self.assertTrue(np.allclose(np.stack([corners[:, :3].min(0), corners[:, :3].max(0)]),
                                     record.world_box, atol=1e-5),
                        "world_box stopped being the wrap of the points the scissor uses, so "
                        "the corners and the box describe different draws")
        words = record.as_words()
        record.shade_corners = np.zeros((8, 4), np.float64)
        self.assertEqual(record.as_words(), words,
                         "a cpu side fact reached the table buffer")
        record.shade_corners = corners

        camera = _camera(eye=(0.0, 0.0, 4.0))
        matrix = _view_proj(camera)
        rect = sources.ArpDrawSet(None, [record]).screen_rect(0, _Ctx(camera, 640, 480))
        self.assertIsNotNone(rect)
        model = np.asarray(draw.model, np.float64).reshape(4, 4)
        placed = [tuple(np.asarray(model @ np.array([p[0], p[1], p[2], 1.0], np.float64))[:3])
                  for p in verts]
        painted = [_wgsl_texel(matrix, point, 640, 480) for point in placed]
        xs = [point[0] for point in painted]
        ys = [point[1] for point in painted]
        self.assertLessEqual(rect[0], min(xs), "the scissor cut the row's own geometry off")
        self.assertGreaterEqual(rect[0] + rect[2], max(xs))
        self.assertLessEqual(rect[1], min(ys), "the scissor cut the row's own geometry off")
        self.assertGreaterEqual(rect[1] + rect[3], max(ys))

        wrap = [_wgsl_texel(matrix, point, 640, 480)
                for point in _corner_points(record.world_box)]
        wxs = [point[0] for point in wrap]
        wys = [point[1] for point in wrap]
        wrap_rect = (max(0, int(np.floor(min(wxs)))), max(0, int(np.floor(min(wys)))),
                     min(640, int(np.ceil(max(wxs)))) - max(0, int(np.floor(min(wxs)))),
                     min(480, int(np.ceil(max(wys)))) - max(0, int(np.floor(min(wys)))))
        self.assertGreater(wrap_rect[2] * wrap_rect[3], rect[2] * rect[3],
                           "a rod tipped 55 degrees into the depth axis and its world AABB "
                           "still cost the same texels, so nothing was tightened")
        self.assertTrue(wrap_rect[0] <= rect[0] and wrap_rect[1] <= rect[1]
                        and wrap_rect[0] + wrap_rect[2] >= rect[0] + rect[2]
                        and wrap_rect[1] + wrap_rect[3] >= rect[1] + rect[3],
                        "the corners gave a rect outside the wrap, which is the case the "
                        "containment argument says cannot happen")

    def test_a_record_with_only_a_box_still_scissors_to_the_box(self):
        """The corners are an extra, never a requirement.

        A record built by hand, by a caller that knows a box and not a transform, and by every
        test in this file keeps the rect it always had: :func:`sources._scissor_points` falls
        back to the wrap, and the wrap is a superset of the corners.
        """
        camera = _camera()
        ctx = _Ctx(camera, 640, 480)
        box = _box(0.6, (0.3, -0.2, 0.0))
        plain = sources.ArpDrawSet(None, [sources.ArpDrawRecord(world_box=box)])
        rect = plain.screen_rect(0, ctx)
        matrix = _view_proj(camera)
        points = [_wgsl_texel(matrix, corner, 640, 480) for corner in _corner_points(box)]
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        self.assertLessEqual(rect[0], min(xs))
        self.assertGreaterEqual(rect[0] + rect[2], max(xs))
        self.assertLessEqual(rect[1], min(ys))
        self.assertGreaterEqual(rect[1] + rect[3], max(ys))

        widened = sources.ArpDrawSet(None, [sources.ArpDrawRecord(
            world_box=box, shade_corners=sources._box_corners(_box(0.2, (0.3, -0.2, 0.0))))])
        tight = widened.screen_rect(0, ctx)
        self.assertTrue(tight[0] >= rect[0] and tight[1] >= rect[1]
                        and tight[0] + tight[2] <= rect[0] + rect[2]
                        and tight[1] + tight[3] <= rect[1] + rect[3],
                        "handing a record corners inside its own wrap widened the scissor")

    def test_results_are_memoised_until_the_camera_moves(self):
        draw_set = self._set([sources.ArpDrawRecord(world_box=_box()) for _ in range(4)])
        original = sources._corner_texels
        original_batch = sources._corner_texels_batch
        calls = []

        def counting(box, matrix, width, height):
            calls.append(1)
            return original(box, matrix, width, height)

        def counting_batch(boxes, matrix, width, height):
            # The batch projects a whole table in one pass, so the honest unit of
            # re-projection work is a box and not a call: four boxes counted here are four
            # boxes re-projected, which is exactly what four single calls counted before
            # the streams were merged. The assertions below are unchanged.
            calls.extend([1] * len(boxes))
            return original_batch(boxes, matrix, width, height)

        sources._corner_texels = counting
        sources._corner_texels_batch = counting_batch
        try:
            ctx = _Ctx(_camera(), 640, 480, revision=9)
            for _ in range(3):
                draw_set.screen_rects(ctx)
            self.assertEqual(len(calls), 4, "the second and third pass re-projected a box the "
                                            "same camera revision had already placed")
            ctx.camera_revision = 10
            draw_set.screen_rects(ctx)
            self.assertEqual(len(calls), 8, "the camera moved and the old scissor boxes were "
                                            "reused")
            ctx.width = 800
            ctx.camera_revision = 10
            draw_set.screen_rects(ctx)
            self.assertEqual(len(calls), 12, "the viewport moved under a still camera and the "
                                             "clamped rects were reused")
            nomove = _Ctx(_camera(), 800, 600)
            before = len(calls)
            draw_set.screen_rects(nomove)
            self.assertEqual(len(calls), before + 4,
                             "a context that names no revision was memoised anyway")
            self.assertEqual(draw_set.rect_stats["asked"], 24)
            # One ``view_proj`` build per camera token, not per ask: three memoised passes of
            # four rows each built the matrix once apiece, and the context that names no
            # revision still cannot trust a memo, so it builds on all four of its asks. The
            # shading pass walks the whole table once per encode, so the asks outnumber the
            # tokens by design and a per ask build is the cost this memo exists to remove.
            self.assertEqual(draw_set.rect_stats["matrix_builds"], 7,
                             "a memoised scissor ask still rebuilt the camera matrix")
        finally:
            sources._corner_texels = original

    def test_the_table_door_counts_only_what_it_hands_to_the_per_row_door(self):
        """REQUIRED pin (task-arp6b re-land): the bulk fill moves no counter.

        The shading pass reads every row from ``screen_rect_table`` and walks back
        through ``screen_rect`` only for the rows the table could not serve: a row
        it does not name (no usable world box -- the analytic ground among them),
        a zero area rect (the fill clamped an off screen box to nothing), and a
        viewport straddler. Those are the asks ``rect_stats["asked"]`` counts --
        the number the host ledger reads to check the bulk door is doing the work
        -- and nothing else: the fill answers hundreds of rows a frame and must
        stay silent about it, or the counter would report the whole table as per
        row work again and no reading could tell the two doors apart. The walk
        below is the decision table Shade's loop runs, driven here against the
        door alone.
        """
        records = [
            sources.ArpDrawRecord(world_box=_box(0.5, (0.0, 0.0, 0.0))),
            sources.ArpDrawRecord(world_box=_box(0.5, (40.0, 0.0, 0.0))),
            sources.ArpDrawRecord(world_box=_box(6.0, (0.0, 0.0, 2.0))),
            sources.ArpDrawRecord(),
        ]
        draw_set = self._set(records)
        ctx = _Ctx(_camera(), 320, 240, revision=1)
        table = draw_set.screen_rect_table(ctx)
        self.assertEqual(0, draw_set.rect_stats["asked"],
                         "the bulk fill answered %d rows and counted them as asks"
                         % len(table))
        self.assertEqual(3, len(table),
                         "a row with no usable world box is absent so a caller falls "
                         "back, not silently shaded: %r" % (table,))
        # The table read is silent, and repeating it answers nothing new.
        self.assertIs(table, draw_set.screen_rect_table(ctx))
        self.assertEqual(0, draw_set.rect_stats["asked"])
        # Shade's walk: rows the table names with a positive rect are read from it;
        # the three classes it cannot serve go back through the per row door.
        re_asks = 0
        for index in range(len(records)):
            entry = table.get(index)
            if entry is None or entry[0] is None or entry[0][2] <= 0 \
                    or entry[0][3] <= 0 or entry[1]:
                re_asks += 1
                draw_set.screen_rect(index, ctx)
        self.assertEqual(3, re_asks)
        self.assertEqual(3, draw_set.rect_stats["asked"],
                         "asked moved for a row the bulk door answered, or failed to "
                         "move for one it handed back: %s" % (draw_set.rect_stats,))
        self.assertEqual(1, draw_set.rect_stats["empty"],
                         "the off screen row's refusal is the per row door's to count")
        self.assertEqual(1, draw_set.rect_stats["expanded"],
                         "the straddler's widening is the per row door's to count")
        self.assertEqual(1, draw_set.rect_stats["none"],
                         "the boxless row's refusal is the per row door's to count")
        # Both doors fill through one counted matrix build per token: the bulk
        # door reached the new token first and the three re-asks reused it.
        self.assertEqual(1, draw_set.rect_stats["matrix_builds"],
                         "a per row re-ask rebuilt the camera matrix the table built")
        # A frame that names no revision gets an empty table: the per row door
        # refuses to memoise such a frame, so a bulk answer would be stale. It
        # answers without asking anything, so the counter holds where it was.
        self.assertEqual({}, draw_set.screen_rect_table(_Ctx(_camera(), 320, 240)))
        self.assertEqual(3, draw_set.rect_stats["asked"])

    def test_a_bad_index_is_a_plain_error_message(self):
        draw_set = self._set([sources.ArpDrawRecord(world_box=_box())])
        ctx = _Ctx(_camera(), 640, 480, revision=1)
        for index in (5, -5, "row", None):
            with self.assertRaises(sources.ArpSourceError) as caught:
                draw_set.screen_rect(index, ctx)
            text = str(caught.exception)
            self.assertTrue(text.isascii(), text)
            self.assertNotIn("\n", text, text)
            self.assertNotIn("assert", text.lower(),
                             "an index miss has to read as a contract failure: %r" % (text,))
        self.assertEqual(draw_set.rect_stats["asked"], 0)

    def test_a_record_object_is_its_own_index(self):
        first = sources.ArpDrawRecord(world_box=_box(1.0, (0.0, 0.0, 0.0)))
        second = sources.ArpDrawRecord(world_box=_box(1.0, (0.0, 0.0, 0.0)))
        draw_set = self._set([first, second])
        self.assertEqual(draw_set.position_of(second), 1,
                         "two identical records answered with the first of them")
        self.assertIs(draw_set.record_at(0), first)
        self.assertEqual(draw_set.screen_rect(second, _Ctx(_camera(), 640, 480)),
                         draw_set.screen_rect(1, _Ctx(_camera(), 640, 480)))
        with self.assertRaises(sources.ArpSourceError):
            draw_set.position_of(sources.ArpDrawRecord())

    def test_a_camera_dict_like_the_renderers_own_lands_inside_the_viewport(self):
        """The ctx shape ``renderer.set_camera`` stores, at a size the canvas would report."""
        draw_set = self._set([sources.ArpDrawRecord(world_box=_box(1.0))])
        ctx = _Ctx(_camera(eye=(0.0, 0.0, 5.0)), width=800, height=600, revision=1)
        rect = draw_set.screen_rect(0, ctx)
        self.assertIsNotNone(rect, draw_set.notes)
        left, top, width, height = rect
        self.assertGreater(width, 8, "a unit cube five units away should cover some pixels")
        self.assertLessEqual(left + width, 800)
        self.assertLessEqual(top + height, 600)
        far = draw_set.screen_rect(0, _Ctx(_camera(eye=(0.0, 0.0, 300.0)), width=800,
                                           height=600, revision=2))
        self.assertTrue(far is None or far[2] * far[3] < width * height,
                        "moving the camera away did not shrink the scissor box")

    def test_a_bare_matrix_or_a_view_proj_object_both_read(self):
        box = _box(1.0)
        camera = _camera()
        matrix = _view_proj(camera)
        direct = self._set([sources.ArpDrawRecord(world_box=box)])
        as_array = direct.screen_rect(0, _Ctx(matrix, 640, 480))
        class Holder(object):
            view_proj = matrix

        holder = self._set([sources.ArpDrawRecord(world_box=box)])
        as_object = holder.screen_rect(0, _Ctx(Holder(), 640, 480))
        self.assertEqual(as_array, as_object)
        self.assertIsNotNone(as_array)

    def test_the_context_may_be_the_camera_itself(self):
        camera = _camera()
        draw_set = self._set([sources.ArpDrawRecord(world_box=_box(1.0))])

        class Frame(object):
            width = 640
            height = 480

        frame = Frame()
        frame.view = camera["view"]
        frame.proj = camera["proj"]
        self.assertIsNotNone(draw_set.screen_rect(0, frame), draw_set.notes)


# ---------------------------------------------------------------------------
# build, cache, teardown
# ---------------------------------------------------------------------------


class CacheAndDisposeTest(unittest.TestCase):
    """The revision gate and the buffer lifecycle, against a recording device."""

    def setUp(self):
        self.device = _Device()

    def _draws(self, count=2):
        out = []
        for index in range(count):
            geo = _Geo(representation_index=index, vertex_count=24 + index,
                       index_count=CUBE_INDICES, seed=index * 1024)
            out.append(_Draw(geo, node=index + 1, index_count=CUBE_INDICES,
                             bounds=np.array([[-1.0 - index, -1.0, -1.0],
                                              [1.0 + index, 1.0, 1.0]], np.float32)))
        return out

    def test_build_creates_exactly_the_four_streams(self):
        draw_set = sources.build(self.device, self._draws(), None, 1)
        labels = [buffer.label for buffer in self.device.buffers]
        self.assertEqual(labels, [sources.ROLE_VERTEX, sources.ROLE_INDEX,
                                  sources.ROLE_PARAMS, sources.ROLE_TABLE],
                         "the build allocated %d buffers instead of four" % len(labels))
        for role, buffer in zip(labels, self.device.buffers):
            self.assertTrue(buffer.usage & int(wgpu.BufferUsage.STORAGE),
                            "%s is not bindable as a storage array" % role)
            self.assertTrue(buffer.usage & int(wgpu.BufferUsage.COPY_DST),
                            "%s cannot be written to" % role)
        self.assertTrue(self.device.buffers[0].usage & int(wgpu.BufferUsage.VERTEX))
        self.assertTrue(self.device.buffers[1].usage & int(wgpu.BufferUsage.INDEX))
        self.assertEqual(draw_set.counts["table_bytes"], len(draw_set.records) * DRAW_BYTES)
        self.assertEqual(draw_set.counts["vertex_bytes"],
                         draw_set.counts["vertices"] * VERTEX_STRIDE)
        for key in ("vertices", "indices", "draws", "geoms", "dropped"):
            self.assertIn(key, draw_set.counts)
        self.assertTrue(draw_set.owned, "a cacheless build does not own what it allocated")
        self.assertEqual(len(draw_set.notes), len(draw_set.notes[:sources.NOTE_LIMIT]))

    def test_merged_streams_hold_the_source_bytes(self):
        geos = [_Geo(representation_index=0, vertex_count=24, index_count=36),
                _Geo(representation_index=1, vertex_count=40, index_count=12, seed=4096)]
        draws = [_Draw(geos[0], index_count=12, first_index=0),
                 _Draw(geos[0], index_count=24, first_index=12, material_index=1),
                 _Draw(geos[1])]
        draw_set = sources.build(self.device, draws, None, 1)
        vertices = draw_set.vertex_buffer
        self.assertEqual(vertices.size, 64 * VERTEX_STRIDE,
                         "the attribute stream is not the deduplicated vertex count")
        self.assertEqual(_merged_bytes(vertices, 0, 24 * VERTEX_STRIDE),
                         bytes(geos[0].vertex_buffer.bytes))
        self.assertEqual(_merged_bytes(vertices, 24 * VERTEX_STRIDE, 40 * VERTEX_STRIDE),
                         bytes(geos[1].vertex_buffer.bytes))
        indices = draw_set.index_buffer
        for record in draw_set.records:
            source = geos[record.representation].index_buffer
            window = bytes(source.bytes[record.first_index * 4:
                                        (record.first_index + record.index_count) * 4])
            self.assertEqual(_merged_bytes(indices, record.index_base * 4,
                                           record.index_count * 4), window,
                             "the merged index run of row %d does not match the source range it "
                             "names" % record.representation)
        self.assertEqual(draw_set.counts["index_bytes"], (36 + 12) * 4)
        self.assertEqual(self.device.queue.submits, 1,
                         "the copies went in more than one submit, or in none at all")
        vertex_copies = [size for (source, _so, target, _to, size)
                         in self.device.encoders[0].copies if target is vertices]
        self.assertEqual(sum(vertex_copies), draw_set.counts["vertex_bytes"],
                         "the copies out of the attribute sources do not add up to the merged "
                         "stream, so a geometry went in twice or not at all")
        self.assertEqual([size % 4 for size in vertex_copies], [0] * len(vertex_copies))

    def test_table_buffer_holds_the_record_words(self):
        draws = self._draws(3)
        draw_set = sources.build(self.device, draws, None, 7)
        self.assertEqual(bytes(draw_set.table_buffer.bytes), draw_set.table_bytes())
        words = draw_set.table_buffer.words(DRAW_WORDS * len(draw_set.records))
        for position, record in enumerate(draw_set.records):
            lane = words[position * DRAW_WORDS:(position + 1) * DRAW_WORDS]
            self.assertEqual([int(value) for value in lane], list(record.as_words()))
        params = draw_set.params_buffer
        for position, record in enumerate(draw_set.records):
            self.assertEqual(_merged_bytes(params, record.params_row * DRAW_PARAMS_SIZE,
                                           DRAW_PARAMS_SIZE),
                             np.ascontiguousarray(draws[position].params_row,
                                                  np.float32).tobytes(),
                             "row %d of arp_draw_params is not the renderer's own record, so a "
                             "colour or a flag could drift between the two pipelines" % position)
        self.assertEqual(params.size, len(draw_set.records) * DRAW_PARAMS_SIZE)

    def test_an_uncached_build_takes_the_cpu_path_without_an_encoder(self):
        """No COPY_SRC on the source is the shipped shape, and it must not be encoded as a copy."""
        source = _fake.cube_geometry(representation_index=0)
        block, indices, meta = geometry.build_vertex_block(source, "mesh", None)
        geo = _Geo(kind="mesh", unit="mesh", vertex_count=int(block.shape[0]),
                   index_count=int(indices.size), has_tangent=bool(meta["has_tangent"]),
                   has_color=bool(meta["has_color"]), source=source, copy_src=False)
        draw_set = sources.build(self.device, [_Draw(geo)], None, 1)
        self.assertEqual(draw_set.counts["cpu_staged"], 1)
        self.assertEqual(self.device.encoders, [],
                         "a copy was encoded from buffers that cannot be copy sources, which "
                         "wgpu refuses inside finish()")
        merged = draw_set.vertex_buffer
        self.assertEqual(bytes(merged.bytes[:len(block.tobytes())]),
                         np.ascontiguousarray(block).tobytes())
        self.assertEqual(merged.size, int(block.shape[0]) * VERTEX_STRIDE)
        self.assertEqual(_merged_bytes(draw_set.index_buffer, 0, int(indices.size) * 4),
                         np.ascontiguousarray(indices, np.uint32).tobytes())

    def test_second_build_at_the_same_revision_uploads_nothing(self):
        cache = sources.ArpSourceCache()
        draws = self._draws(2)
        first = sources.build(self.device, draws, cache, 40)
        writes = self.device.queue.writes
        copies = sum(len(encoder.copies) for encoder in self.device.encoders)
        self.assertGreater(writes, 0, "the first build wrote nothing, so the reuse counter would "
                                      "prove nothing")
        self.assertGreater(copies, 0)
        second = sources.build(self.device, draws, cache, 40)
        self.assertIs(second, first, "an unchanged frame got a new object instead of the cached "
                                     "set")
        self.assertEqual(self.device.queue.writes, writes,
                         "the reuse re-uploaded %d blocks" % (self.device.queue.writes - writes))
        self.assertEqual(sum(len(encoder.copies) for encoder in self.device.encoders), copies)
        self.assertEqual(cache.stats()["reuses"], 1)
        self.assertEqual(cache.stats()["builds"], 1)
        self.assertEqual(len(self.device.buffers), 4, "a reuse still allocated")

    def test_a_scene_revision_move_restages_into_the_same_buffers(self):
        cache = sources.ArpSourceCache()
        draws = self._draws(2)
        first = sources.build(self.device, draws, cache, 1)
        vertex_buffer = first.vertex_buffer
        table_buffer = first.table_buffer
        writes = self.device.queue.writes
        second = sources.build(self.device, draws, cache, 2)
        self.assertIsNot(second, first, "the scene moved and the cache handed back the old set")
        self.assertEqual(cache.stats()["builds"], 2)
        self.assertGreater(self.device.queue.writes, writes, "a rebuild restaged nothing")
        self.assertEqual(len(self.device.buffers), 4,
                         "a rebuild that fits reallocated instead of reusing the pool")
        self.assertIs(second.vertex_buffer, vertex_buffer)
        self.assertIs(second.table_buffer, table_buffer)
        self.assertFalse(any(buffer.destroyed for buffer in self.device.buffers),
                         "a rebuild destroyed a buffer an earlier frame may still name")

    def test_a_bigger_frame_grows_the_pool_without_destroying(self):
        cache = sources.ArpSourceCache()
        sources.build(self.device, self._draws(1), cache, 1)
        self.assertEqual(len(self.device.buffers), 4)
        draw_set = sources.build(self.device, self._draws(12), cache, 2)
        self.assertGreater(len(self.device.buffers), 4,
                           "a stream that outgrew its capacity kept the old allocation")
        self.assertTrue(all(not buffer.destroyed for buffer in self.device.buffers),
                        "growth destroyed in place instead of retiring the reference")
        self.assertEqual(cache.stats()["buffer_growths"], len(self.device.buffers) - 4)
        self.assertGreaterEqual(cache.capacity(sources.ROLE_VERTEX),
                                draw_set.counts["vertex_bytes"])
        self.assertGreaterEqual(draw_set.vertex_buffer.size,
                                draw_set.counts["vertex_bytes"],
                                "the set in hand is backed by a stream smaller than its own "
                                "vertex count")

    def test_a_superseded_set_keeps_its_records_but_loses_the_buffers(self):
        cache = sources.ArpSourceCache()
        first = sources.build(self.device, self._draws(2), cache, 1)
        records = first.records
        self.assertIsNotNone(first.vertex_buffer)
        second = sources.build(self.device, self._draws(3), cache, 2)
        self.assertIsNot(first, second)
        self.assertEqual(first.records, records, "the set a frame is still shading from lost its "
                                                 "table")
        with self.assertRaises(sources.ArpSourceError):
            first.vertex_buffer
        self.assertIsNotNone(second.table_buffer)
        self.assertEqual(second.record_count, 3)

    def test_disposing_a_cached_set_only_releases_the_claim(self):
        cache = sources.ArpSourceCache()
        draws = self._draws(2)
        draw_set = sources.build(self.device, draws, cache, 1)
        self.assertFalse(draw_set.owned)
        capacities = dict((role, cache.capacity(role)) for role in sources.BUFFER_USAGES)
        draw_set.dispose()
        self.assertTrue(draw_set.disposed)
        self.assertFalse(any(buffer.destroyed for buffer in self.device.buffers),
                         "a set the pool owns destroyed the pooled buffers")
        self.assertEqual(dict((role, cache.capacity(role)) for role in sources.BUFFER_USAGES),
                         capacities)
        again = sources.build(self.device, draws, cache, 1)
        self.assertIsNot(again, draw_set, "the cache kept handing out a disposed set")
        self.assertEqual(cache.stats()["buffer_creations"], 4,
                         "a reuse after dispose reallocated the pool")

    def test_dispose_destroys_what_a_cacheless_build_allocated(self):
        draw_set = sources.build(self.device, self._draws(2), None, 1)
        buffers = list(self.device.buffers)
        draw_set.dispose()
        self.assertTrue(all(buffer.destroyed for buffer in buffers),
                        "the caller asked for every gpu resource back and one survived")
        for name in ("vertex_buffer", "index_buffer", "params_buffer", "table_buffer"):
            with self.assertRaises(sources.ArpSourceError) as caught:
                getattr(draw_set, name)
            text = str(caught.exception)
            self.assertTrue(text.isascii() and "\n" not in text, text)
            self.assertIn("disposed", text)
        with self.assertRaises(sources.ArpSourceError) as caught:
            draw_set.screen_rect(0, _Ctx(_camera(), 640, 480))
        self.assertIn("disposed", str(caught.exception))
        self.assertEqual(draw_set.record_count, 2, "dispose threw the table away as well, which "
                                                   "a frame in flight still needs")
        draw_set.dispose()

    def test_the_cache_dispose_destroys_the_pool_once(self):
        cache = sources.ArpSourceCache()
        draw_set = sources.build(self.device, self._draws(2), cache, 1)
        buffers = list(self.device.buffers)
        cache.dispose()
        self.assertTrue(all(buffer.destroyed for buffer in buffers))
        self.assertTrue(draw_set.disposed)
        cache.dispose()
        with self.assertRaises(sources.ArpSourceError) as caught:
            sources.build(self.device, self._draws(1), cache, 2)
        self.assertIn("disposed", str(caught.exception))
        with self.assertRaises(sources.ArpSourceError):
            cache.lookup((), 1)
        with self.assertRaises(sources.ArpSourceError):
            cache.buffer_for(sources.ROLE_TABLE, 64)

    def test_invalidate_forces_a_rebuild_and_keeps_the_buffers(self):
        cache = sources.ArpSourceCache()
        draws = self._draws(2)
        first = sources.build(self.device, draws, cache, 5)
        table_buffer = first.table_buffer
        self.assertIsNotNone(cache.current)
        cache.invalidate("an external note said the geometry changed")
        self.assertIsNone(cache.current)
        self.assertEqual(cache.stats()["invalidations"], 1)
        with self.assertRaises(sources.ArpSourceError):
            first.table_buffer
        second = sources.build(self.device, draws, cache, 5)
        self.assertIsNot(second, first)
        self.assertEqual(len(self.device.buffers), 4)
        self.assertIs(second.table_buffer, table_buffer)

    def test_build_needs_a_device_and_says_so(self):
        with self.assertRaises(sources.ArpSourceError) as caught:
            sources.build(None, self._draws(1), None, 1)
        self.assertIn("device", str(caught.exception))
        empty = sources.build(self.device, None, None, 1)
        self.assertEqual(empty.record_count, 0)
        self.assertEqual(empty.counts["dropped"], 0)
        self.assertEqual([buffer.size for buffer in self.device.buffers],
                         [VERTEX_STRIDE, INDICES_PER_PRIMITIVE * 4, DRAW_PARAMS_SIZE,
                          DRAW_BYTES],
                         "an empty frame allocated nothing a pass could bind")
        self.assertEqual(len(bytes(empty.table_buffer.bytes)), DRAW_BYTES)
        self.assertEqual(empty.records, ())
        empty.dispose()

    def test_a_released_geometry_never_reaches_a_submitted_command(self):
        """The contract this whole guard exists for: no destroyed buffer inside an encoder."""
        doomed = _Geo(representation_index=0)
        keep = _Geo(representation_index=1)
        victim = doomed.vertex_buffer
        draws = [_Draw(doomed), _Draw(keep)]
        first = sources.build(self.device, draws, None, 3)
        self.assertEqual(first.counts["dropped"], 0)
        doomed.release()
        later = sources.build(self.device, draws, None, 4)
        self.assertEqual(len(later.records), 1)
        self.assertEqual(later.counts["dropped_released"], 1)
        self.assertEqual(later.records[0].representation, 1)
        fresh = self.device.encoders[len(self.device.encoders) - 1:]
        named = [source for encoder in fresh for (source, _o, _t, _d, _s) in encoder.copies]
        self.assertFalse(any(buffer is victim for buffer in named),
                         "the rebuild copied from the geometry the caller released")
        self.assertFalse(any(getattr(buffer, "destroyed", False) for buffer in named),
                         "an encoder names a destroyed buffer, which is the submit panic")


# ---------------------------------------------------------------------------
# the real device
# ---------------------------------------------------------------------------


@_gpu
class ArpSourceGpuTest(unittest.TestCase):
    """wgpu accepts the staging, and the merged streams read back as written."""

    def setUp(self):
        if _STATE.get("device") is None:
            self.skipTest("no wgpu device: %s" % _STATE.get("skip"))
        self.device = _STATE["device"]

    def _read_back(self, buffer, size):
        """``buffer``'s first ``size`` bytes, through the shipped readback idiom."""
        room = max(4, (int(size) + 3) // 4 * 4)
        staging = self.device.create_buffer(
            label="arp-test-readback", size=room,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ))
        encoder = self.device.create_command_encoder(label="arp-test-readback")
        encoder.copy_buffer_to_buffer(buffer, 0, staging, 0, room)
        self.device.queue.submit([encoder.finish()])
        try:
            staging.map_sync(wgpu.MapMode.READ)
            return bytes(staging.read_mapped()[:int(size)])
        finally:
            try:
                staging.unmap()
            except Exception:
                pass
            staging.destroy()

    def _packed_buffers(self, geo_kind):
        """One real representation, uploaded with the flags the merged streams need."""
        source = (_fake.cube_geometry(representation_index=0)
                  if geo_kind == "mesh" else _fake.brick_voxel_geometry(representation_index=1))
        unit = "mesh" if geo_kind == "mesh" else "voxel"
        block, indices, meta = geometry.build_vertex_block(source, unit, None)
        records = int(block.shape[0])
        count = int(indices.size)
        vertices = self.device.create_buffer(
            label="arp-src-vertices", size=max(4, int(block.nbytes)),
            usage=int(wgpu.BufferUsage.VERTEX) | int(wgpu.BufferUsage.COPY_SRC)
            | int(wgpu.BufferUsage.COPY_DST))
        indexes = self.device.create_buffer(
            label="arp-src-indices", size=max(4, int(indices.nbytes)),
            usage=int(wgpu.BufferUsage.INDEX) | int(wgpu.BufferUsage.COPY_SRC)
            | int(wgpu.BufferUsage.COPY_DST))
        self.device.queue.write_buffer(vertices, 0, np.ascontiguousarray(block).tobytes())
        self.device.queue.write_buffer(indexes, 0, np.ascontiguousarray(
            indices, np.uint32).tobytes())
        geo = _Geo(kind=geo_kind, unit=unit, vertex_count=records, index_count=count,
                   has_tangent=bool(meta["has_tangent"]), has_color=bool(meta["has_color"]),
                   source=source)
        geo.vertex_buffer = vertices
        geo.index_buffer = indexes
        return geo, block, indices

    def test_the_device_copy_path_lands_the_source_bytes(self):
        cache = sources.ArpSourceCache()
        geo, block, indices = self._packed_buffers("mesh")
        draws = [_Draw(geo, index_count=12, first_index=0),
                 _Draw(geo, index_count=int(indices.size) - 12, first_index=12,
                       material_index=1)]
        draw_set = sources.build(self.device, draws, cache, 1)
        self.assertEqual(draw_set.counts["cpu_staged"], 0,
                         "a COPY_SRC carrying geometry went through the host anyway")
        self.assertEqual(draw_set.counts["dropped"], 0, draw_set.notes)
        self.assertEqual(draw_set.counts["geoms"], 1)
        self.assertEqual(self._read_back(draw_set.vertex_buffer, block.nbytes),
                         np.ascontiguousarray(block).tobytes())
        self.assertEqual(self._read_back(draw_set.index_buffer, int(indices.size) * 4),
                         np.ascontiguousarray(indices, np.uint32).tobytes())
        self.assertEqual(self._read_back(draw_set.table_buffer,
                                         draw_set.counts["table_bytes"]),
                         draw_set.table_bytes())
        self.assertEqual(self._read_back(draw_set.params_buffer,
                                         draw_set.counts["params_bytes"]),
                         b"".join(np.ascontiguousarray(draw.params_row, np.float32).tobytes()
                                  for draw in draws),
                         "the shading pass would not read the renderer's own DrawParams records")
        cache.dispose()

    def test_the_cpu_fallback_lands_the_same_bytes(self):
        """The shipped upload has no COPY_SRC, so this is the path a real frame takes."""
        cache = sources.ArpSourceCache()
        geo, block, indices = self._packed_buffers("mesh")
        geo.vertex_buffer = self.device.create_buffer(
            label="arp-nocopy-vertices", size=max(4, int(block.nbytes)),
            usage=int(wgpu.BufferUsage.VERTEX) | int(wgpu.BufferUsage.COPY_DST))
        geo.index_buffer = self.device.create_buffer(
            label="arp-nocopy-indices", size=max(4, int(indices.nbytes)),
            usage=int(wgpu.BufferUsage.INDEX) | int(wgpu.BufferUsage.COPY_DST))
        draw_set = sources.build(self.device, [_Draw(geo)], cache, 1)
        self.assertEqual(draw_set.counts["cpu_staged"], 1)
        self.assertEqual(draw_set.counts["dropped"], 0, draw_set.notes)
        self.assertEqual(self._read_back(draw_set.vertex_buffer, block.nbytes),
                         np.ascontiguousarray(block).tobytes(),
                         "the re-pack did not reproduce the uploaded stream")
        self.assertEqual(self._read_back(draw_set.index_buffer, int(indices.size) * 4),
                         np.ascontiguousarray(indices, np.uint32).tobytes())
        cache.dispose()

    def test_a_scene_move_reuses_the_staged_stream_without_repacking(self):
        """A camera push must not re-pack 835 MB of vertices the streams already hold.

        The re-pack is what ``_cpu_payload`` costs a frame, and its only consumer is the write
        that the geometry gate skips, so a second build of the same geometry has to report the
        skip and still read back the same merged bytes.
        """
        cache = sources.ArpSourceCache()
        geo, block, indices = self._packed_buffers("mesh")
        geo.vertex_buffer = self.device.create_buffer(
            label="arp-nocopy-vertices", size=max(4, int(block.nbytes)),
            usage=int(wgpu.BufferUsage.VERTEX) | int(wgpu.BufferUsage.COPY_DST))
        geo.index_buffer = self.device.create_buffer(
            label="arp-nocopy-indices", size=max(4, int(indices.nbytes)),
            usage=int(wgpu.BufferUsage.INDEX) | int(wgpu.BufferUsage.COPY_DST))
        draws = [_Draw(geo)]
        first = sources.build(self.device, draws, cache, 1)
        self.assertEqual(first.counts["cpu_staged"], 1)
        self.assertEqual(first.counts["payload_skips"], 0,
                         "the build that stages a stream has to pack it")
        writes = cache.stats()["cpu_writes"]
        second = sources.build(self.device, draws, cache, 2)
        self.assertEqual(second.counts["payload_skips"], 1,
                         "an unchanged geometry was re-packed on the host for a camera push")
        self.assertEqual(second.counts["cpu_staged"], 1,
                         "the skipped re-pack left the geometry out of the table")
        self.assertEqual(second.counts["dropped"], 0, second.notes)
        self.assertGreater(cache.stats()["cpu_writes"], writes,
                           "a rebuild restaged nothing at all, not even the table")
        self.assertEqual(self._read_back(second.vertex_buffer, block.nbytes),
                         np.ascontiguousarray(block).tobytes(),
                         "the stream a skipped re-pack vouched for no longer holds it")
        self.assertEqual(self._read_back(second.index_buffer, int(indices.size) * 4),
                         np.ascontiguousarray(indices, np.uint32).tobytes())
        cache.dispose()

    def test_a_refused_repack_is_still_refused_when_the_repack_is_skipped(self):
        """The verdict cache carries the drop, and the sentence that explains it.

        A geometry that cannot be re-packed is left out of the table, so a build that skips the
        pack has to reach the same layout for the same reason or the skip would silently put a
        broken geometry back into the draw table.
        """
        cache = sources.ArpSourceCache()
        geo, block, indices = self._packed_buffers("mesh")
        geo.owner = None
        geo.vertex_buffer = self.device.create_buffer(
            label="arp-nocopy-vertices", size=max(4, int(block.nbytes)),
            usage=int(wgpu.BufferUsage.VERTEX) | int(wgpu.BufferUsage.COPY_DST))
        geo.index_buffer = self.device.create_buffer(
            label="arp-nocopy-indices", size=max(4, int(indices.nbytes)),
            usage=int(wgpu.BufferUsage.INDEX) | int(wgpu.BufferUsage.COPY_DST))
        draws = [_Draw(geo)]
        first = sources.build(self.device, draws, cache, 1)
        self.assertEqual(first.counts["geoms"], 0, first.notes)
        self.assertGreaterEqual(first.counts["dropped_unstageable"], 1)
        refused = [line for line in first.notes if "no live source" in line]
        self.assertEqual(len(refused), 1, first.notes)
        second = sources.build(self.device, draws, cache, 2)
        self.assertEqual(second.counts["geoms"], 0,
                         "a skipped re-pack put the refused geometry back in the table")
        self.assertEqual(second.counts["payload_skips"], 1,
                         "the verdict was not consulted, so the geometry was packed again")
        self.assertEqual([line for line in second.notes if "no live source" in line], refused,
                         "the frame that skipped the pack stopped saying why the row is absent")
        cache.dispose()

    def test_a_real_cache_upload_enters_the_table(self):
        """One mesh and one voxel representation through the shipped upload path."""
        uploads = geometry.GeometryCache(self.device, max_bytes=64 * 1024 * 1024)
        draws = []
        entries = []
        pinned = []
        for index, builder in enumerate((_fake.cube_geometry, _fake.brick_voxel_geometry)):
            source = builder(representation_index=index)
            # The shipped cache refuses any other granularity name, and a mesh
            # ignores it: the unit only says what a voxel box stands for.
            entry = uploads.upload(source, np.eye(4, dtype=np.float32), unit="voxel")
            # The upload only reaches the decoded geometry through a weak reference, and
            # the cpu re-pack needs it alive, exactly as a frame needs its own items pinned.
            pinned.append(source)
            entries.append(entry)
            draws.append(_Draw(entry, node=index + 1,
                               representation_index=entry.representation_index,
                               index_count=entry.index_count, first_index=0,
                               voxel=(entry.kind == "voxel")))
        merged = sources.plan(draws)
        self.assertEqual(merged.counts["dropped"], 0, merged.notes)
        self.assertEqual(merged.counts["geoms"], 2)
        self.assertEqual(merged.counts["mesh"], 1)
        self.assertEqual(merged.counts["voxel"], 1)
        self.assertEqual(merged.counts["vertices"],
                         sum(entry.vertex_count for entry in entries))
        self.assertEqual([record.index_count for record in merged.records],
                         [entry.index_count for entry in entries])
        self.assertEqual([bool(record.flags & sources.ARP_FLAG_VOXEL) for record in
                          merged.records], [entry.kind == "voxel" for entry in entries])
        cache = sources.ArpSourceCache()
        draw_set = sources.build(self.device, draws, cache, 3)
        self.assertEqual(draw_set.record_count, 2)
        self.assertEqual(self._read_back(draw_set.table_buffer,
                                         draw_set.counts["table_bytes"]),
                         draw_set.table_bytes())
        draw_set.dispose()
        cache.dispose()
        uploads.clear()



# ---------------------------------------------------------------------------
# payload sharing, and the ceiling a merged stream has to fit under
# ---------------------------------------------------------------------------


class _Limits(object):
    """A device-shaped holder for a ``limits`` mapping."""

    def __init__(self, limits):
        self.limits = dict(limits)


def _placement_entries(placements=4, payloads=3, shared=True, **over):
    """``placements`` uploads of each of ``payloads`` representations, as ``GpuGeometry`` shapes.

    ``GeometryCache`` keys its *entries* on ``(id(geo), transform, unit)`` and its *payloads*
    on ``(id(geo), unit, colors_declared)``: one representation drawn at four instance
    transforms is four entries whose two host streams are the same bytes. That is what
    ``shared=True`` builds -- one ``source`` object per payload, one entry per placement, and
    the content seed taken from the payload so the buffers really do agree.

    ``shared=False`` is the control: the same twelve entries, the same bytes, twelve distinct
    payloads. The two plans differ only in how many slices the merged streams need.
    """
    pool = [object() for _ in range(int(payloads))]
    out = []
    for index in range(int(placements) * int(payloads)):
        slot = index // int(placements)
        out.append(_Geo(representation_index=slot, seed=slot * 1024,
                        source=(pool[slot] if shared else object()), **over))
    return out


def _placement_draws(entries):
    """Two material ranges per entry, which is the shipped 146 leaf shape at 292 draws."""
    draws = []
    for index, geo in enumerate(entries):
        draws.append(_Draw(geo, node=index + 1, index_count=12, first_index=0,
                           material_index=0))
        draws.append(_Draw(geo, node=index + 1, index_count=CUBE_INDICES - 12,
                           first_index=12, material_index=1))
    return draws


class PayloadSharingTest(unittest.TestCase):
    """One payload placed at many transforms is one stream slice, and the table says so.

    The defect this group pins is the ARP voxel arm on the shipped cherry tree: 146 leaf
    instances of 3 distinct representations were given 146 slices of ``arp_vertices``, which is
    2 392 636 416 bytes against this device's 2 147 483 644 byte storage binding ceiling. wgpu
    refused both bind groups, the visibility and shading stages died with ``frames: 0`` and the
    frame came out empty while the panel still showed a picture.
    """

    def setUp(self):
        self.device = _Device()

    def test_placements_of_one_payload_get_one_stream_slice_each(self):
        entries = _placement_entries(placements=6, payloads=3)
        merged = sources.plan(_placement_draws(entries))
        self.assertEqual(len(merged.vertices), 3,
                         "the merged attribute stream holds one slice per placement instead of "
                         "one per payload")
        self.assertEqual(merged.counts["geoms"], 3)
        self.assertEqual(merged.counts["geometries"], 18,
                         "the count of distinct geometry objects went missing, so a reader "
                         "cannot tell sharing from a small scene")
        self.assertEqual(merged.counts["payload_shares"], 15)
        self.assertEqual(merged.counts["vertices"], 3 * CUBE_VERTICES)
        self.assertEqual(merged.counts["dropped"], 0, merged.notes)
        self.assertEqual(len(merged.records), 36)

    def test_the_shared_rows_keep_their_own_range_offsets(self):
        """146 rows pointing at 3 bases is the whole claim, so the bases are pinned.

        A row that shares a base must still name its own range inside it: ``first_index`` is
        the offset into the payload, ``index_base`` where that run landed in ``arp_indices``,
        and ``prim_base`` stays ``index_base / 3`` for the merged buffer.
        """
        merged = sources.plan(_placement_draws(_placement_entries(placements=4, payloads=3)))
        bases = sorted({record.vertex_base for record in merged.records})
        self.assertEqual(bases, [0, CUBE_VERTICES, 2 * CUBE_VERTICES],
                         "the rows do not point at the three payload slices")
        index_bases = sorted({record.index_base for record in merged.records})
        self.assertEqual(len(index_bases), 6,
                         "the index stream still holds one run per placement rather than one "
                         "per distinct range of a payload")
        for record in merged.records:
            self.assertEqual(record.prim_base, record.index_base // INDICES_PER_PRIMITIVE,
                             "prim_base stopped being the merged offset divided by three")
            self.assertEqual(record.first_index % 12, 0,
                             "the offset into the source payload was overwritten by the merge")
        by_payload = {}
        for record in merged.records:
            by_payload.setdefault(record.representation, set()).add(record.vertex_base)
        self.assertEqual([len(by_payload[slot]) for slot in sorted(by_payload)], [1, 1, 1],
                         "one payload's ranges landed on more than one attribute slice")

    def test_the_shared_stream_holds_the_bytes_the_per_placement_stream_held(self):
        """The pixel claim, settled on the fake device: same addressed bytes, fewer copies.

        The same twelve entries are planned twice -- once sharing three payloads, once with
        twelve of them -- and both are staged. Every row of the shared table then has to address
        the attribute records and the index run that its row in the unshared table addresses,
        and every other field of the two rows has to agree. That is the statement the shading
        pass acts on: ``arp_vertices[vertex_base + arp_indices[index_base + slot]]`` cannot read
        a different vertex, so the picture cannot move.
        """
        shared = sources.build(self.device, _placement_draws(_placement_entries()), None, 1)
        other = _Device()
        alone = sources.build(other, _placement_draws(_placement_entries(shared=False)), None, 1)
        self.assertEqual(len(shared.records), len(alone.records))
        self.assertEqual(shared.counts["geoms"], 3)
        self.assertEqual(alone.counts["geoms"], 12)
        self.assertLess(shared.counts["vertex_bytes"], alone.counts["vertex_bytes"])
        masked = (0, 1, 7)
        for position, (mine, theirs) in enumerate(zip(shared.records, alone.records)):
            left = mine.as_words()
            right = theirs.as_words()
            self.assertEqual([word for i, word in enumerate(left) if i not in masked],
                             [word for i, word in enumerate(right) if i not in masked],
                             "row %d differs in more than its merged offsets" % position)
            records = CUBE_VERTICES * VERTEX_STRIDE
            left = _merged_bytes(shared.vertex_buffer, mine.vertex_base * VERTEX_STRIDE,
                                 records)
            right = _merged_bytes(alone.vertex_buffer, theirs.vertex_base * VERTEX_STRIDE,
                                  records)
            # Read back the whole window, not whatever the buffer happened to be long enough
            # for: a truncated slice on both sides compares equal and proves nothing.
            self.assertEqual(len(left), records, "row %d reads past the shared stream" % position)
            self.assertEqual(len(right), records, "row %d reads past the per placement stream"
                             % position)
            self.assertEqual(left, right,
                             "row %d reads different attribute records once the payloads are "
                             "shared" % position)
            window = mine.index_count * 4
            left = _merged_bytes(shared.index_buffer, mine.index_base * 4, window)
            right = _merged_bytes(alone.index_buffer, theirs.index_base * 4, window)
            self.assertEqual(len(left), window, "row %d reads past the shared index stream"
                             % position)
            self.assertEqual(len(right), window,
                             "row %d reads past the per placement index stream" % position)
            self.assertEqual(left, right,
                             "row %d reads a different index run once the payloads are shared"
                             % position)
        self.assertEqual(shared.counts["vertices"], 3 * CUBE_VERTICES)
        self.assertEqual(alone.counts["vertices"], 12 * CUBE_VERTICES)

    def test_a_payload_that_differs_is_not_shared(self):
        """Every input the streams are packed from splits a placement when it moves.

        These are the arguments ``build_vertex_block`` reads plus the two gates it reports:
        the drawn unit, the colour and tangent declarations, the kind, and the record count.
        Two entries that differ in any of them hold different bytes, so sharing them would
        shade one representation with another's attributes.
        """
        cases = (
            ("unit", dict(unit="mesh"), dict(unit="voxel")),
            ("has_color", dict(has_color=False), dict(has_color=True)),
            ("has_tangent", dict(has_tangent=True), dict(has_tangent=False)),
            ("kind", dict(kind="mesh"), dict(kind="voxel")),
            ("vertex_count", dict(vertex_count=24), dict(vertex_count=32)),
        )
        for name, left, right in cases:
            source = object()
            entries = [
                _Geo(representation_index=0, seed=0, source=source, **left),
                _Geo(representation_index=0, seed=0, source=source, **right),
            ]
            merged = sources.plan([_Draw(entry, node=index + 1)
                                   for index, entry in enumerate(entries)])
            self.assertEqual(len(merged.vertices), 2,
                             "two entries that differ in their %s were merged into one stream "
                             "slice" % name)
            self.assertEqual([record.vertex_base for record in merged.records], [0, 24],
                             "the second entry was pointed at the first one's records")

    def test_the_same_payload_at_two_units_costs_two_slices(self):
        """A cell draw and a brick draw of one representation are different bytes."""
        source = object()
        entries = [_Geo(representation_index=0, seed=0, source=source, unit="voxel"),
                   _Geo(representation_index=0, seed=0, source=source, unit="voxel_brick")]
        merged = sources.plan([_Draw(entry) for entry in entries])
        self.assertEqual(len(merged.vertices), 2)
        self.assertEqual(merged.counts["payload_shares"], 0)

    def test_an_entry_without_a_live_source_is_still_placed_by_identity(self):
        """No ``owner`` means no proof the bytes agree, so nothing is shared and nothing is lost.

        A stand-in record whose geometry names no source cannot be shown to agree with any
        other entry, so it keeps the old behaviour: one slice per object, and a released or
        sourceless geometry is still dropped with its sentence rather than merged into a
        neighbour it may not resemble.
        """
        entries = [_Geo(representation_index=0, seed=0) for _ in range(3)]
        merged = sources.plan([_Draw(entry) for entry in entries])
        self.assertEqual(len(merged.vertices), 3)
        self.assertEqual(merged.counts["payload_shares"], 0)
        self.assertEqual(merged.counts["dropped"], 0, merged.notes)
        self.assertEqual([record.vertex_base for record in merged.records], [0, 24, 48])

    def test_a_released_placement_still_leaves_its_rows_out(self):
        """The release guard is per draw, so sharing must not rescue a dead geometry.

        Entry 1 of the payload was released by the caller. Its rows leave the table with the
        sentence they always had; the surviving placements keep sharing the one slice that
        entry 0 staged, which is a live buffer.
        """
        entries = _placement_entries(placements=3, payloads=1)
        entries[1].release()
        merged = sources.plan(_placement_draws(entries))
        self.assertEqual(merged.counts["dropped_released"], 2, merged.notes)
        self.assertEqual(len(merged.records), 4)
        self.assertEqual(merged.counts["geoms"], 1)
        self.assertTrue([line for line in merged.notes if "no buffers" in line], merged.notes)

    def test_stream_sizes_are_the_shared_layout_not_the_placement_count(self):
        merged = sources.plan(_placement_draws(_placement_entries(placements=6, payloads=3)))
        sizes = sources._stream_sizes(merged)
        self.assertEqual(sizes[sources.ROLE_VERTEX], 3 * CUBE_VERTICES * VERTEX_STRIDE)
        self.assertEqual(sizes[sources.ROLE_INDEX], merged.counts["indices"] * 4)
        self.assertLess(sizes[sources.ROLE_VERTEX], 18 * CUBE_VERTICES * VERTEX_STRIDE)

    def test_the_geometry_signature_sees_the_shared_payloads(self):
        """The gate that skips a re-pack has to know which layout the streams hold.

        The same twelve ``GpuGeometry`` objects, the same draw order, nodes, ranges and
        counts, keyed twice: once with their sources shared three ways, then with each entry
        re-pointed at a payload of its own. Only the payload identities moved, and that is
        exactly what decides how many slices ``arp_vertices`` needs -- left out of the key, a
        build that skipped the host re-pack would vouch for a layout the streams do not hold.
        """
        def owned_by(source):
            return lambda: source

        entries = _placement_entries(shared=True)
        draws = _placement_draws(entries)
        shared = sources.geometry_signature(draws)
        self.assertEqual(shared, sources.geometry_signature(draws),
                         "the layout key moved for a draw list nobody changed, so a frame "
                         "would restage the whole tree it cannot tell apart from the last")
        self.assertEqual(3, len(sources.plan(draws).vertices))
        for entry in entries:
            entry.owner = owned_by(object())
        alone = sources.geometry_signature(draws)
        self.assertNotEqual(shared, alone,
                            "the staged stream gate cannot tell a shared layout from a per "
                            "placement one: same objects, same ranges, different streams")
        self.assertEqual(len(shared), len(alone))
        self.assertEqual(12, len(sources.plan(draws).vertices))

    def test_binding_problems_names_the_bytes_and_the_limit(self):
        """The guard's sentence is the deliverable: bytes, limit, and what to do about it."""
        sizes = {sources.ROLE_VERTEX: 2392636416, sources.ROLE_INDEX: 336464496,
                 sources.ROLE_PARAMS: 37376, sources.ROLE_TABLE: 18688}
        problems = sources.binding_problems(sizes, 2147483644)
        self.assertEqual(len(problems), 1, problems)
        line = problems[0]
        self.assertTrue(line.isascii(), repr(line))
        self.assertNotIn("\n", line, repr(line))
        self.assertIn(sources.ROLE_VERTEX, line)
        self.assertIn("2392636416", line)
        self.assertIn("2147483644", line)
        self.assertIn("max-storage-buffer-binding-size", line)
        self.assertIn("turn arp off", line, "the sentence has to say what to do")
        self.assertEqual(sources.binding_problems(sizes, None), [],
                         "a device that names no limit was reported as refusing the frame")
        self.assertEqual(sources.binding_problems(
            {sources.ROLE_VERTEX: 4096, sources.ROLE_INDEX: 4096}, 4096), [])

    def test_the_binding_limit_is_read_in_the_devices_own_spelling(self):
        """``device.limits`` is kebab cased on wgpu-py 0.33; a snake cased stand-in also reads."""
        self.assertEqual(sources.binding_limit(_Limits(
            {"max-storage-buffer-binding-size": 2147483644})), 2147483644)
        self.assertEqual(sources.binding_limit(_Limits(
            {"max_storage_buffer_binding_size": 1024})), 1024)
        self.assertIsNone(sources.binding_limit(_Limits({})))
        self.assertIsNone(sources.binding_limit(None))
        self.assertIsNone(sources.binding_limit(_Limits(
            {"max-storage-buffer-binding-size": 0})))

    def test_a_stream_over_the_binding_limit_is_refused_before_it_is_allocated(self):
        """No buffer, no bind group, and one sentence that says what happened.

        The alternative is what the shipped arm did: the streams were allocated, wgpu refused
        the binding, the two stages reported ``frames: 0`` and the frame came out empty. A
        refusal here costs the ARP branch and nothing else -- the renderer falls back to the
        shipped path, which draws the tree.
        """
        self.device.limits = {"max-storage-buffer-binding-size": 4096}
        draws = _placement_draws(_placement_entries(placements=1, payloads=3))
        before = len(self.device.buffers)
        with self.assertRaises(sources.ArpSourceError) as caught:
            sources.build(self.device, draws, None, 1)
        text = str(caught.exception)
        self.assertTrue(text.isascii(), repr(text))
        self.assertNotIn("\n", text, repr(text))
        self.assertIn(sources.ROLE_VERTEX, text)
        self.assertIn(str(3 * CUBE_VERTICES * VERTEX_STRIDE), text)
        self.assertIn("4096", text)
        self.assertIn("turn arp off", text)
        self.assertEqual(len(self.device.buffers), before,
                         "the oversized stream was allocated anyway, so the build bound it")
        self.assertEqual(self.device.encoders, [],
                         "the build staged into a stream the device cannot bind")

    def test_a_stream_under_the_binding_limit_builds_as_before(self):
        """The guard is a ceiling, not a policy: the same plan fits and runs."""
        self.device.limits = {"max-storage-buffer-binding-size":
                              3 * CUBE_VERTICES * VERTEX_STRIDE}
        draws = _placement_draws(_placement_entries(placements=1, payloads=3))
        draw_set = sources.build(self.device, draws, None, 1)
        self.assertEqual(draw_set.counts["geoms"], 3)
        self.assertEqual(len(self.device.buffers), 4)
        self.assertFalse([line for line in draw_set.notes if "exceeds" in line],
                         draw_set.notes)

    def test_the_pool_never_grows_past_the_binding_limit(self):
        """A capacity that overshoots is refused at the bind, exactly like a needed size.

        ``buffer_for`` grows by a factor, so a pool one step under the ceiling can allocate a
        buffer over it. The growth is capped at the limit, a need the limit cannot hold is
        refused rather than served short, and the pool keeps the buffer it already has when
        that is enough.
        """
        cache = sources.ArpSourceCache()
        self.device.limits = {"max-storage-buffer-binding-size": 8192}
        first = cache.buffer_for(sources.ROLE_VERTEX, 7000, self.device)
        self.assertEqual(first.size, 7000)
        second = cache.buffer_for(sources.ROLE_VERTEX, 8000, self.device)
        self.assertEqual(second.size, 8192, "the pool grew past a ceiling it was told about")
        self.assertIsNot(second, first)
        self.assertEqual(cache.capacity(sources.ROLE_VERTEX), 8192)
        with self.assertRaises(sources.ArpSourceError):
            cache.buffer_for(sources.ROLE_VERTEX, 9000, self.device)
        cache.dispose()


@_gpu
class PayloadSharingGpuTest(unittest.TestCase):
    """The shared slices on a live device, through the shipped upload path."""

    def setUp(self):
        if _STATE.get("device") is None:
            self.skipTest("no wgpu device: %s" % _STATE.get("skip"))
        self.device = _STATE["device"]

    def _read_back(self, buffer, size):
        room = max(4, (int(size) + 3) // 4 * 4)
        staging = self.device.create_buffer(
            label="arp-test-readback", size=room,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ))
        encoder = self.device.create_command_encoder(label="arp-test-readback")
        encoder.copy_buffer_to_buffer(buffer, 0, staging, 0, room)
        self.device.queue.submit([encoder.finish()])
        try:
            staging.map_sync(wgpu.MapMode.READ)
            return bytes(staging.read_mapped()[:int(size)])
        finally:
            try:
                staging.unmap()
            except Exception:
                pass
            staging.destroy()

    def test_the_shared_upload_is_a_legal_copy_source_for_the_merge(self):
        """The usage half of the sharing, on the buffers the shipped path really made.

        ``sources._copyable`` is the only thing standing between an ARP table build and a host
        side re-pack of every payload, and it reads one bit. ``geometry._buffer_set_for`` sets
        it on the vertex and index pair so the merge takes a device copy; a regression that
        drops it is silent for the shipped frame and costs ARP a full re-pack per payload, so
        it is pinned here rather than left to the ``cpu_staged`` counter of the case below.
        The voxel record buffer already carried the bit for the compute backend and stays put.
        """
        uploads = geometry.GeometryCache(self.device, max_bytes=64 * 1024 * 1024)
        entry = uploads.upload(_fake.brick_voxel_geometry(representation_index=0),
                               np.eye(4, dtype=np.float32), unit="voxel")
        copy_src = int(wgpu.BufferUsage.COPY_SRC)
        for name in ("vertex_buffer", "index_buffer", "voxel_buffer"):
            buffer = getattr(entry, name, None)
            self.assertIsNotNone(buffer, "%s was never uploaded" % name)
            self.assertTrue(int(buffer.usage) & copy_src,
                            "%s lost the COPY_SRC the arp merge copies through" % name)
            self.assertTrue(int(buffer.usage) & int(wgpu.BufferUsage.COPY_DST),
                            "%s is filled by write_buffer and needs COPY_DST with it" % name)
        uploads.clear()

    def test_uploads_of_one_representation_share_one_slice_on_the_device(self):
        """Four transforms of one voxel representation, staged once, read back whole.

        The shipped ``GeometryCache`` uploads carry ``COPY_SRC``, so this is the device copy path
        a real frame takes: one slice per payload rather than one per placement, and every row
        still addresses the records the upload wrote. The cpu re-pack that used to be the shipped
        shape is pinned by ``test_the_cpu_fallback_lands_the_same_bytes``, which strips the bit.
        """
        uploads = geometry.GeometryCache(self.device, max_bytes=256 * 1024 * 1024)
        source = _fake.brick_voxel_geometry(representation_index=0)
        entries = []
        for step in range(4):
            matrix = np.eye(4, dtype=np.float32)
            matrix[3][0] = float(step)
            entries.append(uploads.upload(source, matrix, unit="voxel"))
        self.assertEqual(4, len({id(entry) for entry in entries}),
                         "the cache served one entry for four transforms, so there is nothing "
                         "to share")
        block, indices, _meta = geometry.build_vertex_block(source, "voxel", None)
        records = int(block.shape[0])
        draws = [_Draw(entry, node=index + 1, index_count=int(indices.size), first_index=0,
                       voxel=True) for index, entry in enumerate(entries)]
        merged = sources.plan(draws)
        self.assertEqual(len(merged.vertices), 1,
                         "four placements of one payload took four attribute slices")
        self.assertEqual(merged.counts["payload_shares"], 3)
        self.assertEqual(merged.counts["vertices"], records)
        self.assertTrue(all(stage.copyable for stage in merged.vertices),
                        "the shipped upload is not a legal copy source, so the merge "
                        "re-packs it on the host")
        self.assertEqual(merged.counts["cpu_staged"], 0,
                         "a copyable payload went through the host anyway")
        draw_set = sources.build(self.device, draws, None, 1)
        self.addCleanup(draw_set.dispose)
        self.assertEqual(draw_set.counts["cpu_staged"], 0,
                         "the merge staged a copyable payload on the cpu instead of on the device")
        self.assertEqual(draw_set.counts["dropped"], 0, draw_set.notes)
        self.assertEqual(self._read_back(draw_set.vertex_buffer, records * VERTEX_STRIDE),
                         np.ascontiguousarray(block).tobytes(),
                         "the shared slice does not hold the uploaded records")
        stream = self._read_back(draw_set.index_buffer,
                                 (max(record.index_base + record.index_count
                                      for record in draw_set.records)) * 4)
        for record in draw_set.records:
            self.assertEqual(record.vertex_base, 0)
            self.assertEqual(stream[record.index_base * 4:
                                     (record.index_base + record.index_count) * 4],
                             np.ascontiguousarray(indices, np.uint32).tobytes()
                             [:record.index_count * 4],
                             "a placement read the wrong run of the shared index stream")
        pinned = entries
        self.assertEqual(len(pinned), 4)
        uploads.clear()


@unittest.skipUnless(os.environ.get("ATREEVIEWER_FULL", "") == "1",
                     "full tier case: ATREEVIEWER_FULL=1 required")
@_gpu
class VoxelArmFrameTest(unittest.TestCase):
    """A fresh session, LOD0 voxels, ARP on: the arm has to draw something.

    This is the defect as the product reaches it, so it is pinned as the product runs it: the
    headless controller, asset D, every leaf node drawn, the voxel representation chosen for
    each, materials autoloaded, the camera fitted and zoomed, then ``arp enable on`` and a
    frame. Nothing in this session has ever drawn the mesh arm, so no pixel can have survived
    from another arm's pass.

    Four claims. The stages have to report the frames they encoded -- ``visibility`` and
    ``shading`` at ``frames: 0`` is the signature of a bind group wgpu refused -- the bitmap
    has to carry more than one colour, a stream the device cannot bind has to be refused in
    words with the shipped path drawing the frame instead, and every voxel row has to reach the
    march with a fill it was measured rather than the 1.0 the hull was asserted to be. An empty
    ARP frame is a black square the panel still calls a render, which is the worst outcome this
    repository can produce, so the third claim is the one that keeps that outcome from coming
    back quietly.

    One session, because a second full asset D session in the same process is what the driver
    runs out of memory over, not what either claim is about.
    """

    TIER = "D"

    def setUp(self):
        if not harness.has_asset(self.TIER):
            self.skipTest("asset %s is not installed" % self.TIER)

    def _reply(self, session, line):
        """One controller command, as the ``(ok, name, result, elapsed, error)`` it answered."""
        out = session.run_line(line)
        self.assertTrue(out, "the controller answered nothing for %s" % line)
        return out[0]

    def _voxel_arp_session(self, prefix="atree-arp-voxel-"):
        """A fresh session on asset D: every leaf drawn as voxels, materials loaded, arp on.

        The scene the defect was reported on, reached only through the shipped command door,
        so what the assertions read is what the panel would show.
        """
        from atreeviewer.cli import controller as controller_module

        session = controller_module.HeadlessController()
        self.addCleanup(session.dispose)
        ok, _name, _result, _elapsed, err = self._reply(
            session, "load %s" % harness.asset_file(self.TIER).replace("\\", "/"))
        self.assertTrue(ok, err)
        items = self._reply(session, "nodes 400")[2].get("items") or []
        leaves = [item["node"] for item in items if item.get("instance") is not None]
        self.assertTrue(leaves, "asset D handed back no instanced leaf nodes")
        self.assertTrue(self._reply(session, "node draw none")[0])
        for start in range(0, len(leaves), 40):
            self.assertTrue(self._reply(
                session,
                "node draw " + " ".join(str(node) for node in leaves[start:start + 40]))[0])
        for node in leaves:
            for row in session.representations(int(node)):
                if bool(row.get("is_voxel")):
                    session.choose(int(node), {"representation_index":
                                               int(row["representation_index"])})
                    break
        self.assertTrue(self._reply(session, "material autoload")[0])
        self.assertTrue(self._reply(session, "camera fit")[0])
        for _step in range(6):
            self.assertTrue(self._reply(session, "camera zoom 1")[0])
        self.assertTrue(self._reply(session, "arp enable on")[0])
        self._scratch = tempfile.mkdtemp(prefix=prefix)
        return session

    def _render(self, session, name):
        """One frame into this test's scratch directory, as the path it was written to."""
        path = os.path.join(self._scratch, name).replace("\\", "/")
        self.assertTrue(self._reply(session, "render 320 180 %s" % path)[0])
        return path

    def test_a_fresh_voxel_lod0_arp_frame_is_not_empty(self):
        session = self._voxel_arp_session()
        path = self._render(session, "frame.png")

        arp = (session.renderer.stats() or {}).get("arp") or {}
        stages = arp.get("stages") or {}
        for slot in ("visibility", "shading"):
            row = stages.get(slot) or {}
            self.assertTrue(row.get("reported"), "%s never reported a frame: %s"
                            % (slot, row))
            # A slot is a lane of stage objects, not one stage: the visibility slot holds
            # the raster and the ground pass, the shading slot the shader and its variants.
            members = [member for member in (row.get("members") or {slot: row}).values()
                       if isinstance(member, dict)]
            frames = sum(int(member.get("frames") or 0) for member in members)
            self.assertGreater(frames, 0,
                               "arp %s encoded no frame: %s | notes %s"
                               % (slot, str(row.get("reason") or row.get("error"))[:240],
                                  " || ".join(str(note)[:160]
                                              for note in (arp.get("notes") or ()))))
            self.assertTrue(any(member.get("active") for member in members),
                            "arp %s reports frames on a dead stage: %s" % (slot, members))
        for note in arp.get("notes") or ():
            self.assertNotIn("exceeds", str(note), note)
            self.assertNotIn("turn arp off", str(note), note)

        array = harness.load_png(path)
        luma = array[:, :, :3].astype(np.float64).mean(axis=2)
        self.assertGreater(float(luma.mean()), 1.0,
                           "the arp voxel frame is empty: mean luma %.3f" % float(luma.mean()))
        distinct = len(np.unique(array.reshape(-1, array.shape[2]), axis=0))
        self.assertGreater(distinct, 8,
                           "the arp voxel frame carries %d colours" % distinct)

        cache = getattr(session.renderer, "_arp_source_cache", None)
        held = getattr(cache, "current", None) if cache is not None else None
        counts = dict(getattr(held, "counts", None) or {})
        self.assertTrue(counts, "the source cache holds no build to read the streams off")
        limit = int(session.renderer._device.limits["max-storage-buffer-binding-size"])
        self.assertLess(int(counts.get("vertex_bytes", 1 << 62)), limit,
                        "the merged attribute stream is over the binding ceiling again")
        self.assertLess(int(counts.get("index_bytes", 1 << 62)), limit,
                        "the merged index stream is over the binding ceiling again")
        self.assertEqual(int(counts["vertices"]) * VERTEX_STRIDE,
                         int(counts["vertex_bytes"]),
                         "the stream is not the size of the layout the table names")
        self.assertEqual(int(counts["geoms"]),
                         int(counts["geometries"]) - int(counts["payload_shares"]))
        self.assertGreaterEqual(int(counts["payload_shares"]), 100,
                                "the 146 leaf placements of asset D were not collapsed onto "
                                "their distinct payloads")
        self.assertLess(int(counts["geoms"]), int(counts["geometries"]))

        # The fill lane, read off the same build of the same session. This is the reported
        # defect at the door the product uses: 146 leaf placements of a canopy that fills
        # under one per cent of the volume its boxes bound answered the asserted 1.0 for every
        # row, and the march painted the union of those hulls as one solid. Measured, the
        # three payloads of this asset say 0.40 to 0.55, where the mesh arm of the identical
        # scene says 0.27 to 0.38 -- the same kind of number, an area over an area, and close
        # enough that the two arms can be read as one tree.
        records = list(getattr(held, "records", None) or ())
        self.assertTrue(records, "the build left no records to read a fill off")
        fills = sorted({round(float(getattr(rec, "box_fill", 1.0)), 4) for rec in records})
        self.assertEqual(len(fills), int(counts["geoms"]),
                         "the fill is not one value per distinct payload: %s vs geoms %s"
                         % (fills, counts["geoms"]))
        self.assertTrue(all(0.0 < f < 1.0 for f in fills),
                        "a voxel row still claims the asserted closed box: %s" % fills)
        # A volume fraction -- the number a voxel row's own arithmetic offers -- is 0.002 to
        # 0.006 here. Anything that drifts back to it, or to a per-cell 6/6 count, is a
        # different quantity in this slot and this assertion is where it gets caught.
        self.assertTrue(all(f > 0.25 for f in fills),
                        "the voxel fill is not an area ratio any more: %s" % fills)

        # The guard, on the same session: a scene the device cannot bind has to say so and be
        # drawn by the shipped path anyway. The ceiling drops under a session that has already
        # built a working arp frame, and the draw-set change below is what asks the question
        # again -- the cached streams still answer a frame whose content is unchanged, and the
        # build that re-plans is the one that has to refuse. ``device.limits`` is a python side
        # dict handed out by reference, so this puts the real question to ``sources`` without
        # allocating 60 MB to prove a refusal.
        armed = int(arp.get("frames") or 0)
        self.assertGreater(armed, 0, "the session drew no arp frame before the ceiling moved")
        limits = session.renderer._device.limits
        name = "max-storage-buffer-binding-size"
        real = int(limits[name])
        self.addCleanup(limits.__setitem__, name, real)
        self.assertGreater(real, 1 << 30, "the device reports no ceiling to refuse against")
        # The scene is tens of megabytes past a megabyte of merged stream. The question has to be
        # re-asked by something that changes the DRAW SET: the merged streams are cached against a
        # camera-free content signature, so a camera move alone reuses the working set and never
        # reaches ``plan`` at all. The analytic ground plane is a row of that table, so switching
        # it on forces the re-plan that has to say no under the dropped ceiling.
        limits[name] = 1 << 20
        self.assertTrue(self._reply(session, "arp ground.enable on")[0])
        path = self._render(session, "refused.png")

        arp = (session.renderer.stats() or {}).get("arp") or {}
        text = " || ".join([str(note) for note in (arp.get("notes") or ())]
                           + [str(arp.get("reason") or "")])
        self.assertIn("arp is on but unavailable", text, text or arp)
        self.assertIn("max-storage-buffer-binding-size", text)
        self.assertIn("turn arp off", text, "the sentence has to say what to do")
        self.assertIn("1048576", text, "the limit it refused against is not named: %s" % text)
        planned = re.findall(r"would be (\d+) bytes", text)
        self.assertTrue(planned, "the refusal does not name the byte count: %s" % text)
        self.assertTrue(all(int(size) > 1 << 20 for size in planned), planned)
        self.assertIn("arp_vertices", text)
        self.assertEqual(int(arp.get("frames") or 0), armed,
                         "the refused frame was counted as an arp frame: %s over %s"
                         % (arp.get("frames"), armed))

        array = harness.load_png(path)
        luma = array[:, :, :3].astype(np.float64).mean(axis=2)
        self.assertGreater(float(luma.mean()), 1.0,
                           "the refusal left the panel with nothing to show")
        self.assertGreater(len(np.unique(array.reshape(-1, array.shape[2]), axis=0)), 8)
if __name__ == "__main__":
    unittest.main(verbosity=2)
