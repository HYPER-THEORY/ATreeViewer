"""ARP visibility and shading tests (owner: dev3).

Runnable three ways, no pytest::

    python tests/test_advrender_visibility.py
    python tests/test_advrender_visibility.py -v
    python -m unittest tests.test_advrender_visibility

What this file covers is dev3's half of the ARP raster: ``shaders/arp_mesh.wgsl`` (the
visibility id pass), ``shaders/arp_ground.wgsl`` (the analytic floor), the deferred
shading pass in ``shaders/arp_shade.wgsl`` and ``render/advrender/raster.py``, the Python
side of all three. SPEC 5's order is what the device cases encode: visibility raster,
ground, shading.

Two of the inputs the stages want do not exist in this worktree yet, so this file supplies
them and says so at every stand-in:

* dev1's ``render/advrender/loader.py`` -- stood in by ``_StandInLoader``, which follows
  SPEC 14's contract exactly (``arp_abi`` first, then the caller's includes, then the body,
  duplicate includes refused, modules cached on ``(name, includes)``). The include chain
  this test proves therefore proves the chain, not a convenience.
* dev4's ``shaders/arp_lib_shadow.wgsl`` -- stood in by ``SHADOW_LIB_STAND_IN``, which is
  the one function ``arp_shade.wgsl`` names, with the signature pinned in that file's
  header comment. The stand-in implements a hard depth compare and nothing else; it exists
  so the shading pass links and so the signature mismatch shows up here rather than at a
  merge.

The scene is analytically computable on purpose: one axis aligned grid of quads in the XY
plane at z = 0, a camera that is a pure translation, so the ray through a texel reaches the
plane at a world point this file can write down without a rasterizer. That is what makes
the centre pixel assertion a prediction instead of a recorded value: the expected
``(draw id, primitive id)`` comes from the grid indexing arithmetic in ``_primitive_at``,
and the measured one from ``read_texture``.

The text and ABI cases need no device, which keeps the shader sources, the include chains
and the uniform layout pinned on a machine where wgpu cannot create anything.
"""

from __future__ import annotations

import math
import os
import re
import struct
import sys
import types
import unittest

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import wgpu  # noqa: E402

from atreeviewer.render import _fake  # noqa: E402
from atreeviewer.render import camera_util  # noqa: E402
from atreeviewer.render import device as device_util  # noqa: E402
from atreeviewer.render import geometry as geometry_module  # noqa: E402
from atreeviewer.render import materials_gpu  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402
from atreeviewer.render.advrender import raster as raster_module  # noqa: E402

SHADER_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(raster_module.__file__))), "shaders")

#: The offscreen extent. Small on purpose: the whole point is a texel whose id can be
#: predicted by hand, and 64x48 makes one grid cell about ten texels wide.
WIDTH = 64
HEIGHT = 48
#: The grid: ``CELLS * CELLS`` quads over ``[-HALF, HALF]`` in x and y, at z = 0.
CELLS = 2
HALF = 1.0
#: A translation only camera. ``EYE[2]`` is also the quad's distance, because the plane it
#: looks at is z = 0 and the view matrix just shifts.
EYE = (0.5, 0.25, 3.0)
NEAR = 1.0
FAR = 20.0
FOV_Y_DEG = 60.0
#: The node id the single draw carries, which is what the visibility z lane must report.
NODE = 7

#: ``arp_abi.wgsl``'s ``ArpDraw`` field order, written down once here and compared against
#: the struct text. ``raster.py`` does not need it (it uploads dev2's table), but a test
#: that packs a table has to name the lanes in order, and that order is the ABI.
DRAW_FIELDS = (
    "vertex_base", "index_base", "index_count", "flags", "node", "representation",
    "material", "prim_base", "prim_count", "first_index", "params_row", "color_a_data",
    "spare_0", "spare_1", "spare_2", "spare_3",
)

#: The shipped shaders ARP is not allowed to touch. The byte identity gate in SPEC 0 means
#: an ARP pass may reach them only by ``include``, never by edit.
SHIPPED_SHADERS = (
    "background.wgsl", "common.wgsl", "debug.wgsl", "highlight.wgsl", "mesh.wgsl",
    "voxel.wgsl", "voxel_compute.wgsl", "voxel_resolve.wgsl",
)
ARP_SHADERS = ("arp_abi.wgsl", "arp_ground.wgsl", "arp_mesh.wgsl", "arp_shade.wgsl")

_STATE = {}


# ---------------------------------------------------------------------------
# Stand-ins for the two files dev3 does not own
# ---------------------------------------------------------------------------

#: The one function ``arp_shade.wgsl`` names from dev4 (see that file's header comment for
#: the contract), implemented as a hard depth compare. It reads the moments texture not at
#: all, which is legal and is also the reason the stand-in cannot catch a VSM regression --
#: dev4's own test file is where that belongs.
SHADOW_LIB_STAND_IN = """// arp_lib_shadow.wgsl -- dev3's TEST STAND-IN, not dev4's file.
// usage: bound by the caller as @group(0) @binding(2) plus @group(3) @binding(2) and (3).
// Zero bindings and zero entry points here, per SPEC 14: the maps arrive as parameters.
fn arp_shadow_visibility(
    shadow: ArpShadow,
    params: ArpParams,
    depth_map: texture_depth_2d,
    moments: texture_2d<f32>,
    map_sampler: sampler,
    world: vec3<f32>,
    normal: vec3<f32>) -> f32 {
    if (params.shadow_enable == 0u) {
        return 1.0;
    }
    let size = i32(shadow.texel.z);
    let clip = shadow.light_view_proj * vec4<f32>(world, 1.0);
    if (clip.w <= 1.0e-6) {
        return 1.0;
    }
    let ndc = clip.xyz / clip.w;
    let texel = vec2i(floor(vec2<f32>(ndc.x * 0.5 + 0.5, 0.5 - ndc.y * 0.5) * f32(size)));
    if (texel.x < 0 || texel.y < 0 || texel.x >= size || texel.y >= size) {
        return 1.0;
    }
    let stored = textureLoad(depth_map, texel, 0);
    if (stored <= 0.0) {
        return 1.0;
    }
    let window = clamp(ndc.z, 0.0, 1.0) - shadow.bias.x;
    if (window <= stored) {
        return 1.0;
    }
    return 0.25;
}
"""


def _shader_text(name):
    # type: (str) -> str
    """One ARP source, with the stand-in shadow library substituted."""
    if name == "arp_lib_shadow":
        return SHADOW_LIB_STAND_IN
    path = os.path.join(SHADER_DIR, name + ".wgsl")
    if not os.path.exists(path):
        raise raster_module.ArpRasterError("shader %s is not in this worktree" % name)
    with open(path, "rb") as handle:
        return handle.read().decode("ascii")


class _StandInLoader(types.ModuleType):
    """dev1's ``loader.py`` interface (SPEC 14), implemented here so the stages link.

    ``read_arp_source`` concatenates in the order SPEC fixes -- ``arp_abi``, then each
    include in the caller's order, then the body -- and refuses a name twice, which is what
    stops ``common.wgsl`` from arriving as ``arp_abi + common`` and again as an include.
    """

    def __init__(self):
        # type: () -> None
        types.ModuleType.__init__(self, "atreeviewer.render.advrender.loader")
        self.ARP_SHADER_DIR = SHADER_DIR
        self.cache = {}

    def read_arp_source(self, name, includes=()):
        # type: (str, tuple) -> str
        parts = [_shader_text("arp_abi")]
        seen = ["arp_abi"]
        for item in tuple(includes):
            if item in seen:
                raise raster_module.ArpRasterError(
                    "include %s is already in the chain for %s" % (item, name))
            seen.append(item)
            parts.append(_shader_text(item))
        if name in seen:
            raise raster_module.ArpRasterError(
                "body %s is already in the chain for %s" % (name, name))
        parts.append(_shader_text(name))
        return "\n".join(parts) + "\n"

    def module_for(self, device, name, includes=()):
        # type: (object, str, tuple) -> object
        key = (name, tuple(includes))
        module = self.cache.get(key)
        if module is None:
            module = device.create_shader_module(
                label="arp-%s" % name, code=self.read_arp_source(name, includes))
            self.cache[key] = module
        return module

    def clear_cache(self):
        # type: () -> None
        self.cache.clear()


_STAND_IN_LOADER = None


def _install_loader_stand_in():
    # type: () -> _StandInLoader
    """Publish the stand-in as ``atreeviewer.render.advrender.loader``.

    Both the ``sys.modules`` entry and the parent package attribute are needed:
    ``raster._loader`` reaches for the name with ``from . import loader``, and an entry that
    only exists in ``sys.modules`` leaves the attribute unset, which turns the import into
    an ImportError rather than a reuse.
    """
    global _STAND_IN_LOADER
    if _STAND_IN_LOADER is not None:
        return _STAND_IN_LOADER
    package = __import__("atreeviewer.render.advrender", fromlist=["params"])
    _STAND_IN_LOADER = _StandInLoader()
    sys.modules[_StandInLoader.__name__] = _STAND_IN_LOADER
    setattr(package, "loader", _STAND_IN_LOADER)
    return _STAND_IN_LOADER


# ---------------------------------------------------------------------------
# Matrices, the analytic model, and the scene
# ---------------------------------------------------------------------------

def _view_proj():
    # type: () -> tuple
    """``(view, proj, view_proj)`` for the test camera, as float32 ``(4,4)``.

    The projection comes from ``camera_util.perspective`` rather than a local formula, so
    the 0..1 window depth the shaders unproject with is the shipped one.
    """
    view = np.eye(4, dtype=np.float32)
    view[0, 3] = -EYE[0]
    view[1, 3] = -EYE[1]
    view[2, 3] = -EYE[2]
    proj = camera_util.perspective(FOV_Y_DEG, float(WIDTH) / float(HEIGHT), NEAR, FAR)
    return view, proj, (np.asarray(proj, np.float32) @ np.asarray(view, np.float32))


def _camera_block():
    # type: () -> np.ndarray
    """``ArpCamera`` as ``(96,)`` float32, in ``arp_abi.wgsl``'s lane order."""
    view, proj, view_proj = _view_proj()
    inverse = np.linalg.inv(view_proj).astype(np.float32)
    block = np.zeros(96, np.float32)
    for lane, matrix in ((0, view), (16, proj), (32, view_proj), (48, inverse),
                         (64, view_proj)):
        # A WGSL ``mat4x4`` reads its columns from consecutive lanes, and
        # ``geometry.pack_draw_params`` uses the same ``matrix.T.reshape(-1)`` trick; a
        # different spelling here would put the camera on its side.
        block[lane:lane + 16] = np.asarray(matrix, np.float32).T.reshape(-1)
    radius = float(np.linalg.norm(np.array([2.0 * HALF, 2.0 * HALF, 0.0], np.float32))) * 0.5
    texel_world = 2.0 * HALF * (float(EYE[2]) / float(HEIGHT)) / float(HEIGHT)
    block[80:84] = (EYE[0], EYE[1], EYE[2], radius)
    block[84:88] = (float(WIDTH), float(HEIGHT), 1.0 / WIDTH, 1.0 / HEIGHT)
    block[88:92] = (0.0, 0.0, 0.0, 0.0)
    block[92:96] = (NEAR, FAR, texel_world, float(WIDTH) / float(HEIGHT))
    return block


def _params_block(state):
    # type: (dict) -> bytes
    """``ArpParams`` as 256 bytes, packed through ``params.lane_map()``.

    Not a local table: the lane numbers are dev1's, and packing from ``lane_map()`` is what
    makes a lane shuffle in either direction show up as a wrong pixel here instead of a
    silently shifted slider in the panel.
    """
    block = np.zeros(arp_params.ARPPARAMS_SIZE // 4, np.float32)
    words = block.view(np.uint32)
    lanes = arp_params.lane_map()
    for name, lane in lanes.items():
        item = arp_params.spec(name)
        value = state[name]
        if item.kind == arp_params.BOOL or item.kind == arp_params.COUNT:
            words[lane] = int(value) & 0xFFFFFFFF
        elif item.kind == arp_params.MODE:
            table = (arp_params.SHADOW_MODE_CODE
                     if name == "shadow.mode" else arp_params.TONE_OPERATOR_CODE)
            words[lane] = int(table[value])
        elif item.kind in (arp_params.COLOR, arp_params.DIRECTION):
            components = [float(part) for part in np.asarray(value, np.float32).reshape(-1)]
            block[lane:lane + len(components)] = components
        else:
            block[lane] = float(value)
    return block.astype(np.float32).tobytes()


def _shadow_block():
    # type: () -> bytes
    """``ArpShadow`` as ``(32,)`` float32: an identity light, a 64 texel map, a small bias.

    The stand-in shadow reads ``light_view_proj``, ``texel.z`` and ``bias.x`` only, which is
    exactly the subset dev3 is allowed to depend on; dev4 owns the rest of the lanes.
    """
    block = np.zeros(32, np.float32)
    block[0:16] = np.eye(4, dtype=np.float32).T.reshape(-1)
    block[16:20] = (1.0 / 64.0, 1.0 / 64.0, 64.0, 0.0)
    block[20:24] = (0.0, 10.0, 0.0, 0.0)
    block[24:28] = (0.004, 0.01, 0.02, 0.02)
    return block


def _grid_attributes(cells=CELLS, half=HALF):
    # type: (int, float) -> tuple
    """``(positions, indices)`` for ``cells * cells`` quads in the XY plane, normals +Z.

    Each quad is split along its own bottom-left to top-right diagonal, so the primitive
    index of a hit is a closed-form question: ``cell * 2 + (v <= u)``.
    """
    verts = cells + 1
    positions = np.zeros((verts * verts, 3), np.float32)
    uvs = np.zeros((verts * verts, 2), np.float32)
    for row in range(verts):
        for column in range(verts):
            index = row * verts + column
            positions[index] = (
                -half + 2.0 * half * column / cells,
                -half + 2.0 * half * row / cells,
                0.0,
            )
            uvs[index] = (column / float(cells), row / float(cells))
    indices = []
    for row in range(cells):
        for column in range(cells):
            a = row * verts + column
            indices.extend((a, a + 1, a + verts + 1, a, a + verts + 1, a + verts))
    return positions, np.array(indices, np.uint32), uvs


def _primitive_at(hit_x, hit_y, cells=CELLS, half=HALF):
    # type: (float, float, int, float) -> int
    """The primitive a world point on the grid belongs to, or ``-1`` when it misses.

    This is the analytic half of the centre pixel assertion. The winding in
    ``_grid_attributes`` makes ``(a, b, c)`` the triangle below the cell diagonal and
    ``(a, c, d)`` the one above it, which is the ``v <= u`` test below.
    """
    step = 2.0 * half / cells
    column = int(math.floor((hit_x + half) / step))
    row = int(math.floor((hit_y + half) / step))
    if not (0 <= column < cells and 0 <= row < cells):
        return -1
    u = (hit_x + half) / step - column
    v = (hit_y + half) / step - row
    inside_lower = u >= v
    return (row * cells + column) * 2 + (0 if inside_lower else 1)


def _ray_to_plane(texel_x, texel_y):
    # type: (int, int) -> tuple
    """Where the ray through a texel crosses z = 0, in world units.

    ``arp_abi.wgsl``'s ``arp_world_from_depth`` is the shader side of this; both read the
    same matrices, so agreeing is a real check of the texel convention
    (``ndc.x = 2 * (x + 0.5) / w - 1``, ``ndc.y = 1 - 2 * (y + 0.5) / h``). The view is a
    translation and the projection is diagonal apart from its w row, which is what keeps
    this three lines instead of a matrix solve.
    """
    _view, proj, _vp = _view_proj()
    ndc_x = 2.0 * (texel_x + 0.5) / WIDTH - 1.0
    ndc_y = 1.0 - 2.0 * (texel_y + 0.5) / HEIGHT
    distance = float(EYE[2])
    return (EYE[0] + ndc_x * distance / float(proj[0, 0]),
            EYE[1] + ndc_y * distance / float(proj[1, 1]), 0.0)


# ---------------------------------------------------------------------------
# Device objects
# ---------------------------------------------------------------------------

class _Record(object):
    """The fields of ``renderer._Draw`` that ``raster.py`` reads (SPEC 6.5)."""

    def __init__(self, **kwargs):
        # type: (** object) -> None
        self.index_count = 0
        self.voxel = False
        self.two_sided = False
        self.material_group = None
        self.params_row = 0
        self.node = NODE
        self.representation_index = 0
        self.material_index = 0
        self.first_index = 0
        self.__dict__.update(kwargs)


_RECT_DEFAULT = object()


class _DrawSet(object):
    """A stand-in ``ArpDrawSet``: merged storage buffers plus a ``screen_rect``.

    The buffers carry the same bytes dev2 produces -- ``geometry.pack_vertices`` for the
    interleaved record, ``geometry.pack_draw_params`` for the row -- because that packing is
    the only place the vertex slot table and the ``DrawParams`` lane table exist.
    """

    def __init__(self, device, positions, indices, uvs, params_rows, table_rows, records,
                 rect=_RECT_DEFAULT, rect_error=None):
        # type: (object, np.ndarray, np.ndarray, np.ndarray, np.ndarray, bytes, list, object, object) -> None
        self.records = tuple(records)
        self.counts = {"vertices": int(len(positions)), "indices": int(len(indices)),
                       "draws": len(records)}
        # ``rect=None`` is a real answer here: it is what dev2 reports for a draw whose
        # projected box is empty, and the shading pass must skip it. The "no opinion"
        # default is therefore a distinct sentinel, not ``None``.
        self._rect = (0, 0, WIDTH, HEIGHT) if rect is _RECT_DEFAULT else rect
        self._rect_error = rect_error
        storage = int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_DST)
        normals = np.zeros((len(positions), 3), np.float32)
        normals[:, 2] = 1.0
        tangents = np.zeros((len(positions), 4), np.float32)
        tangents[:, 0] = 1.0
        tangents[:, 3] = 1.0
        colors = np.ones((len(positions), 4), np.float32)
        block = geometry_module.pack_vertices(
            positions, normals, tangents, colors, [uvs, uvs, uvs, uvs])
        self.vertex_buffer = _buffer(device, "arp-test-vertices", block.tobytes(), storage)
        self.index_buffer = _buffer(device, "arp-test-indices",
                                    indices.astype(np.uint32).tobytes(), storage)
        self.params_buffer = _buffer(device, "arp-test-params",
                                    np.asarray(params_rows, np.float32).tobytes(), storage)
        self.table_buffer = _buffer(device, "arp-test-table", table_rows, storage)
        self.disposed = False

    def screen_rect(self, index, ctx):
        # type: (int, object) -> object
        if self._rect_error is not None:
            raise self._rect_error
        return self._rect

    def dispose(self):
        # type: () -> None
        for name in ("vertex_buffer", "index_buffer", "params_buffer", "table_buffer"):
            getattr(self, name)._release()
        self.disposed = True


def _buffer(device, label, payload, usage):
    # type: (object, str, bytes, int) -> object
    buffer = device.create_buffer(label=label, size=max(len(payload), 4), usage=usage)
    device.queue.write_buffer(buffer, 0, payload)
    return buffer


def _texture(device, label, fmt, width, height, usage):
    # type: (object, str, str, int, int, int) -> object
    return device.create_texture(
        label=label, size=(width, height, 1), dimension=wgpu.TextureDimension.d2,
        format=fmt, sample_count=1, usage=usage, mip_level_count=1)


class _Targets(object):
    """A stand-in ``ArpTargets`` (SPEC 6.1) with the views the three stages bind.

    Every texture is ``sample_count=1`` and none of them is a resolve target: SPEC 5.2 makes
    ARP single sample, and this object is where that is enforced for the frame under test.
    """

    def __init__(self, device, width=WIDTH, height=HEIGHT, shadow_size=64):
        # type: (object, int, int, int) -> None
        self.width = int(width)
        self.height = int(height)
        self._textures = []
        attachment = (int(wgpu.TextureUsage.RENDER_ATTACHMENT)
                      | int(wgpu.TextureUsage.TEXTURE_BINDING))
        self.visibility = self._add(_texture(
            device, "arp-test-visibility", raster_module.VISIBILITY_FORMAT, width, height,
            attachment | int(wgpu.TextureUsage.COPY_SRC)))
        self.visibility_view = self.visibility.create_view()
        self.depth = self._add(_texture(
            device, "arp-test-depth", raster_module.DEPTH_FORMAT, width, height, attachment))
        self.depth_view = self.depth.create_view()
        self.hdr = self._add(_texture(
            device, "arp-test-hdr", raster_module.HDR_FORMAT, width, height,
            attachment | int(wgpu.TextureUsage.COPY_SRC)))
        self.hdr_view = self.hdr.create_view()
        self.shadow_depth = self._add(_texture(
            device, "arp-test-shadow-depth", "depth32float", shadow_size, shadow_size,
            attachment))
        self.shadow_depth_view = self.shadow_depth.create_view()
        self.shadow_moments = self._add(_texture(
            device, "arp-test-shadow-moments", "rg16float", shadow_size, shadow_size,
            attachment))
        self.shadow_moments_view = self.shadow_moments.create_view()

    def _add(self, texture):
        self._textures.append(texture)
        return texture

    def dispose(self):
        # type: () -> None
        for texture in self._textures:
            try:
                texture._release()
            except Exception:
                pass
        del self._textures[:]


class _Context(object):
    """A stand-in ``ArpFrameContext`` (SPEC 6.1), fields read by name."""

    def __init__(self, camera, params, shadow, state, draws, scene_aabb, scene_radius,
                 frame_group, targets=None, **extra):
        # type: (object, bytes, object, dict, object, tuple, float, object, object, object) -> None
        self.camera = camera
        self.params = params
        self.shadow = shadow
        self.state = state
        self.draws = draws
        self.scene_aabb = scene_aabb
        self.scene_radius = scene_radius
        self.frame_group = frame_group
        self.targets = targets
        self.scene_revision = 1
        self.camera_revision = 1
        self.frame_index = 0
        self.jitter = (0.0, 0.0)
        self.srgb_target = 0
        self.target_format = "rgba8unorm"
        for name, value in extra.items():
            setattr(self, name, value)


def read_texture_rows(device, queue, texture, width, height, bytes_per_texel):
    # type: (object, object, object, int, int, int) -> np.ndarray
    """Copy a texture into a mapped buffer and hand back ``(height, width * bpp)`` bytes.

    The stride rounding and the map/unmap discipline follow ``renderer.read_pixels``: wgpu
    wants ``bytes_per_row`` a multiple of 256, and the buffer is unmapped before it is
    destroyed even when the map itself raised.
    """
    stride = ((width * bytes_per_texel + 255) // 256) * 256
    buffer = device.create_buffer(
        label="arp-test-readback", size=stride * height,
        usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ))
    encoder = device.create_command_encoder(label="arp-test-readback-encoder")
    encoder.copy_texture_to_buffer(
        {"texture": texture, "mip_level": 0, "origin": (0, 0, 0)},
        {"buffer": buffer, "offset": 0, "bytes_per_row": stride, "rows_per_image": height},
        (width, height, 1),
    )
    queue.submit([encoder.finish()])
    try:
        buffer.map_sync(wgpu.MapMode.READ)
        raw = bytes(buffer.read_mapped()[:stride * height])
    finally:
        try:
            buffer.unmap()
        except Exception:
            pass
        try:
            buffer.destroy()
        except Exception:
            pass
    return np.frombuffer(raw, np.uint8).reshape(height, stride)[:, :width * bytes_per_texel]


def read_ids(device, queue, texture, width=WIDTH, height=HEIGHT):
    # type: (object, object, object, int, int) -> np.ndarray
    """The visibility buffer as ``(height, width, 4)`` uint32."""
    rows = read_texture_rows(device, queue, texture, width, height, 16)
    return np.ascontiguousarray(
        np.frombuffer(rows.tobytes(), np.uint32).reshape(height, width, 4))


def setUpModule():
    # type: () -> None
    _install_loader_stand_in()
    from tests import harness  # noqa: WPS433 - the harness needs the path above
    ready, info = harness.gpu_adapter_present()
    if not ready:
        _STATE["skip"] = "no gpu adapter: %s" % raster_module._one_line(info)
        return
    try:
        adapter, device, queue = device_util.get_device()
        _STATE["adapter"] = adapter
        _STATE["device"] = device
        _STATE["queue"] = queue
        _STATE["targets"] = _Targets(device)
        _STATE["materials"] = materials_gpu.MaterialLibrary(device)
        entries = _STATE["materials"].sync(
            _fake.material_table(count=1, color=(0.82, 0.34, 0.22, 1.0)))
        _STATE["material_group"] = entries[0].bind_group
        _STATE["material_layout"] = _STATE["materials"].bind_group_layout
        _STATE["frame_group"] = _make_frame_group(device)
        _STATE["draws"] = _make_draw_set(device)
        _STATE["skip"] = None
    except Exception as exc:  # pragma: no cover - environment dependent
        _STATE["skip"] = "no arp test device: %s" % raster_module._one_line(exc)


def tearDownModule():
    # type: () -> None
    draws = _STATE.pop("draws", None)
    if draws is not None:
        draws.dispose()
    targets = _STATE.pop("targets", None)
    if targets is not None:
        targets.dispose()
    materials = _STATE.pop("materials", None)
    if materials is not None:
        materials.dispose()
    if _STAND_IN_LOADER is not None:
        _STAND_IN_LOADER.clear_cache()
    _STATE.clear()


def _make_frame_group(device):
    # type: (object) -> object
    """A ``FrameUniform`` bind group with the light lanes filled from the ARP state."""
    view, proj, _ = _view_proj()
    state = arp_params.normalize({"enable": True})
    block = geometry_module.pack_frame_uniform(
        view, proj, np.array(EYE, np.float32), 0, 0, 0.5,
        light_dir=tuple(state["light.dir"]), light_color=tuple(state["light.color"]),
        ambient=tuple(state["light.ambient"]))
    buffer = device.create_buffer(
        label="arp-test-frame", size=geometry_module.FRAME_UNIFORM_SIZE,
        usage=int(wgpu.BufferUsage.UNIFORM) | int(wgpu.BufferUsage.COPY_DST))
    device.queue.write_buffer(buffer, 0, block.tobytes())
    layout = device.create_bind_group_layout(
        label="arp-test-frame-layout",
        entries=[{
            "binding": 0,
            "visibility": int(wgpu.ShaderStage.VERTEX | wgpu.ShaderStage.FRAGMENT
                              | wgpu.ShaderStage.COMPUTE),
            "buffer": {
                "type": str(wgpu.BufferBindingType.uniform),
                "has_dynamic_offset": False,
                "min_binding_size": geometry_module.FRAME_UNIFORM_SIZE,
            },
        }])
    group = device.create_bind_group(label="arp-test-frame-group", layout=layout,
                                     entries=[{"binding": 0, "resource": buffer}])
    _STATE["frame_buffer"] = buffer
    _STATE["frame_layout"] = layout
    return group


def _make_draw_set(device):
    # type: (object) -> _DrawSet
    positions, indices, uvs = _grid_attributes()
    rows = geometry_module.pack_draw_params(
        np.eye(4, dtype=np.float32), color=(1.0, 1.0, 1.0, 1.0), two_sided=0,
        material_index=0, has_tangent=1, has_color=0, vertex_count=len(positions),
        index_count=len(indices), node=NODE, representation_index=0)
    table = struct.pack("<16I",
                        0,                      # vertex_base
                        0,                      # index_base
                        int(len(indices)),      # index_count
                        0,                      # flags: a mesh draw, single sided
                        NODE & 0xFFFFFFFF,      # node
                        0,                      # representation
                        0,                      # material
                        0,                      # prim_base
                        int(len(indices)) // 3,  # prim_count
                        0,                      # first_index
                        0,                      # params_row
                        0,                      # color_a_data
                        0, 0, 0, 0)
    record = _Record(index_count=len(indices), material_group=_STATE["material_group"],
                     params_row=0, node=NODE)
    return _DrawSet(device, positions, indices, uvs, rows.reshape(1, -1), table, [record])


def _state(**overrides):
    # type: (** object) -> dict
    """A complete ARP state with the pipeline and the floor on, the rest at defaults."""
    base = {"enable": True, "ground.enable": True, "ground.size": 6.0,
            "ground.offset": 0.002, "shadow.enable": False, "gtao.enable": False,
            "contact.enable": False, "dfao.enable": False, "taa.enable": False}
    base.update(overrides)
    return arp_params.normalize(base)


def _context(**overrides):
    # type: (** object) -> _Context
    state = overrides.pop("state", None) or _state()
    return _Context(
        camera=_camera_block(),
        params=_params_block(state),
        shadow=overrides.pop("shadow", _shadow_block()),
        state=state,
        draws=overrides.pop("draws", _STATE["draws"]),
        scene_aabb=((-HALF, -HALF, 0.0), (HALF, HALF, 0.0)),
        scene_radius=1.4142135,
        frame_group=_STATE["frame_group"],
        targets=_STATE["targets"],
        **overrides
    )


def _render_frame(stages, ctx, targets):
    # type: (list, _Context, _Targets) -> None
    """Encode every stage in SPEC 5's order into one submission."""
    device = _STATE["device"]
    for stage in stages:
        stage.ensure(ctx)
    encoder = device.create_command_encoder(label="arp-test-frame")
    for stage in stages:
        stage.encode(encoder, ctx, targets)
    device.queue.submit([encoder.finish()])


def gpu(case):
    # type: (object) -> object
    """Skip a device case when the machine has no working adapter."""

    def wrapper(self, *args, **kwargs):
        # type: (object, *object, **object) -> object
        if _STATE.get("skip") is not None:
            self.skipTest(_STATE["skip"])
        return case(self, *args, **kwargs)

    wrapper.__doc__ = case.__doc__
    wrapper.__name__ = case.__name__
    return wrapper


def _source(name):
    # type: (str) -> str
    with open(os.path.join(SHADER_DIR, name), "rb") as handle:
        return handle.read().decode("ascii")


def _struct_fields(text, name):
    # type: (str, str) -> list
    """The ``name: type`` members of one WGSL struct, in declaration order."""
    match = re.search(r"struct\s+%s\s*\{(.*?)\n\};" % re.escape(name), text, re.S)
    if match is None:
        raise AssertionError("arp_abi.wgsl declares no struct %s" % name)
    fields = []
    for line in match.group(1).splitlines():
        line = line.split("//", 1)[0].strip()
        if not line:
            continue
        parts = line.rstrip(",").split(":", 1)
        if len(parts) != 2:
            raise AssertionError("unparsed struct line in %s: %r" % (name, line))
        fields.append((parts[0].strip(), parts[1].strip()))
    return fields


def _lane_count(fields):
    # type: (list) -> int
    """Uniform buffer lanes for one struct's members.

    WGSL rounds a ``vec3`` up to a 16 byte stride in a uniform struct, which is the one
    place where "how many floats" and "how many lanes" part company; the numbers in SPEC 14's
    table (384 / 256 / 128 / 32 / 64 bytes) are lane counts, not value counts.
    """
    lanes = 0
    for _name, kind in fields:
        if kind.startswith("mat4x4"):
            lanes += 16
        elif kind in ("vec4<f32>", "vec4<u32>", "vec4<i32>"):
            lanes += 4
        elif kind in ("vec3<f32>", "vec3<u32>", "vec3<i32>"):
            lanes += 4
        elif kind in ("vec2<f32>", "vec2<u32>", "vec2<i32>"):
            lanes += 2
        elif kind in ("f32", "u32", "i32"):
            lanes += 1
        else:
            raise AssertionError("lane rule for %s is not written down" % kind)
    return lanes


# ---------------------------------------------------------------------------
# Source and ABI cases: no device, no wgpu object
# ---------------------------------------------------------------------------

class ArpRasterSourceTest(unittest.TestCase):
    """The three entry files, their chains, and what they are allowed to write."""

    def test_arp_shader_files_are_present_and_ascii(self):
        # type: () -> None
        for name in ARP_SHADERS:
            path = os.path.join(SHADER_DIR, name)
            self.assertTrue(os.path.exists(path), "%s is missing" % name)
            with open(path, "rb") as handle:
                raw = handle.read()
            try:
                raw.decode("ascii")
            except UnicodeDecodeError as exc:
                self.fail("%s is not pure ASCII at byte %d" % (name, exc.start))
            self.assertIn(b"@", raw, "%s declares no bindings" % name)

    def test_uniform_block_sizes_match_arp_abi(self):
        # type: () -> None
        """SPEC 14's byte table against the struct text, and ``raster.py`` against both."""
        text = _source("arp_abi.wgsl")
        expected = {
            "ArpCamera": raster_module.CAMERA_BYTES,
            "ArpParams": raster_module.PARAMS_BYTES,
            "ArpShadow": raster_module.SHADOW_BYTES,
        }
        for name, size in expected.items():
            lanes = _lane_count(_struct_fields(text, name))
            self.assertEqual(lanes * 4, size,
                             "%s is %d lanes, raster.py binds %d bytes" % (name, lanes, size))
        draw = _struct_fields(text, "ArpDraw")
        self.assertEqual([field for field, _kind in draw], list(DRAW_FIELDS),
                         "ArpDraw field order moved, and the test's table packer follows it")
        self.assertEqual(_lane_count(draw), 16)
        self.assertEqual(_lane_count(_struct_fields(text, "ArpHiZ")) * 4, 32)

    def test_ground_id_and_flags_match_arp_abi(self):
        # type: () -> None
        text = _source("arp_abi.wgsl")
        for name, value in (("ARP_GROUND_ID", raster_module.ARP_GROUND_ID),
                            ("ARP_FLAG_VOXEL", raster_module.ARP_FLAG_VOXEL),
                            ("ARP_FLAG_TWO_SIDED", raster_module.ARP_FLAG_TWO_SIDED)):
            match = re.search(r"const %s\s*:\s*u32\s*=\s*(\d+)u;" % name, text)
            self.assertIsNotNone(match, "arp_abi.wgsl does not declare %s" % name)
            self.assertEqual(int(match.group(1)), value, "%s disagrees with raster.py" % name)
        self.assertEqual(raster_module.ARP_GROUND_ID, arp_params.GROUND_PLANE_ID)

    def test_stream_strides_are_words_not_lanes(self):
        """``arp_mesh.wgsl`` steps the merged streams by bytes/16, not by lane count.

        Both strides are the same number today, which is how the mistake survived: a
        stride written as the 32 float lanes of one DrawParams record lands past the end
        of the stream for every row but row 0, and a range whose matrix reads as zeros
        collapses onto the origin and rasterises nothing at all.
        """
        text = _source("arp_mesh.wgsl")
        expected = {
            "ARP_PARAM_VEC4S": geometry_module.DRAW_PARAMS_SIZE // 16,
            "ARP_VERTEX_VEC4S": geometry_module.VERTEX_STRIDE // 16,
        }
        for name, words in expected.items():
            match = re.search(r"const %s\s*:\s*u32\s*=\s*(\d+)u;" % name, text)
            self.assertIsNotNone(match, "arp_mesh.wgsl does not declare %s" % name)
            self.assertEqual(int(match.group(1)), words,
                             "%s steps %d words, but python uploads rows of %d" % (
                                 name, int(match.group(1)), words * 16))

    def test_visibility_pass_writes_only_the_id(self):
        # type: () -> None
        """SPEC 5 step 3: the fragment resolves a surface, it does not shade one."""
        text = _source("arp_mesh.wgsl")
        fragment = text.split("fn fs_main", 1)
        self.assertEqual(len(fragment), 2, "arp_mesh.wgsl has no fragment entry point")
        body = fragment[1]
        self.assertIn("vec4<u32>", body.split("{", 1)[0],
                      "the visibility fragment must return a packed integer id")
        for token in ("material_eval", "shade_fragment", "textureSample", "textureLoad",
                      "arp_shadow", "frag_depth", "srgb_to_linear"):
            self.assertNotIn(token, text,
                             "the visibility pass reaches %s, which is shading work" % token)
        for entry in ("@vertex", "@fragment", "fn vs_mesh", "fn vs_voxel", "ARP_FLAG_VOXEL",
                      "arp_indices", "prim_base"):
            self.assertIn(entry, text, "arp_mesh.wgsl no longer has %s" % entry)

    def test_ground_pass_writes_the_ground_id_and_its_depth(self):
        # type: () -> None
        text = _source("arp_ground.wgsl")
        self.assertIn("ARP_GROUND_ID", text)
        self.assertIn("@builtin(frag_depth)", text,
                      "the plane must carry its own depth, or a later pass unprojects sky")
        self.assertIn("ground_enable", text)
        self.assertIn("ground.offset", text,
                      "the anti z fighting bias belongs to the plane equation, and the"
                      " header has to say which lane carries it")
        self.assertIn("out.depth = window", text,
                      "the plane must supply its own depth, not inherit the sky's")
        # SPEC 5.2: ARP reads the shipped depth convention but never a MSAA attachment.
        self.assertNotIn("textureMultisampled", text)

    def test_shading_pass_has_no_implicit_derivative_sample(self):
        # type: () -> None
        """A full-screen fragment has no gradients: every sample names its LOD."""
        for name in ("arp_shade.wgsl", "arp_ground.wgsl", "arp_mesh.wgsl"):
            text = _source(name)
            bare = re.findall(r"\btextureSample\s*\(", text)
            self.assertEqual(bare, [], "%s calls textureSample without an LOD" % name)
        shade = _source("arp_shade.wgsl")
        self.assertIn("textureSampleLevel", shade)
        self.assertIn("textureLoad", shade)
        self.assertIn("material_eval", shade, "ARP must reuse the shipped material model")
        self.assertIn("shade_fragment", shade)
        self.assertIn("arp_shadow_visibility", shade)

    def test_shading_pass_names_the_shadow_contract_in_one_place(self):
        # type: () -> None
        """The dev4 dependency list has to stay greppable for whoever merges."""
        text = _source("arp_shade.wgsl")
        header, _rest = text.split("struct ArpShadeVarying", 1)
        self.assertIn("What dev3 needs from dev4", header)
        self.assertEqual(len(re.findall(r"fn arp_shadow_visibility\s*\(", header)), 1,
                         "the required signature is stated once, in the header")
        self.assertIn("unfilterable", header.lower(),
                      "the rg16float moments constraint belongs in the contract list")

    def test_include_chains_match_spec_14(self):
        # type: () -> None
        self.assertEqual(tuple(raster_module.ArpVisibilityStage.INCLUDES), ())
        self.assertEqual(tuple(raster_module.ArpGroundStage.INCLUDES), ())
        self.assertEqual(tuple(raster_module.ArpShadeStage.INCLUDES),
                         ("arp_lib_shadow", "common"))
        # ``common.wgsl`` is included, never copied: an ARP file that restates a shipped
        # function is a second definition waiting to drift.
        shade = _source("arp_shade.wgsl")
        self.assertNotIn("fn material_eval", shade)
        self.assertNotIn("fn shade_fragment", shade)
        self.assertNotIn("fn tangent_frame", shade)

    def test_shipped_shaders_stay_arp_blind(self):
        # type: () -> None
        """The byte identity gate: no shipped source may name an ARP symbol."""
        pattern = re.compile(r"\barp_[A-Za-z]|\bArp[A-Z]|\bARP_")
        for name in SHIPPED_SHADERS:
            text = _source(name)
            hits = sorted(set(match.group(0) for match in pattern.finditer(text)))
            self.assertEqual(hits, [], "%s reaches ARP symbols %s" % (name, hits))

    def test_raster_py_keeps_the_layering_rules(self):
        # type: () -> None
        path = os.path.join(os.path.dirname(os.path.abspath(raster_module.__file__)),
                            "raster.py")
        with open(path, "rb") as handle:
            raw = handle.read()
        raw.decode("ascii")
        text = raw.decode("ascii")
        for token in ("atreeviewer.ui", "from ...ui", "from ..ui", "import ui"):
            self.assertNotIn(token, text, "render/advrender/raster.py imports ui")
        for token in ("from ...core", "from atreeviewer.core", "import core"):
            self.assertNotIn(token, text, "render must not depend on core at runtime")
        self.assertNotIn("msaa_sample_count(", text,
                         "SPEC 5.2 allows exactly one MSAA probe, and it is not here")
        self.assertNotIn("read_shader", text,
                         "renderer.read_shader prefixes common.wgsl unconditionally")
        # Every pipeline this module builds is single sample.
        self.assertEqual(len(re.findall(r'"count":\s*1', text)), 3,
                         "each of the three stages declares one multisample block")

    def test_stand_in_loader_refuses_a_duplicate_include(self):
        # type: () -> None
        loader = _install_loader_stand_in()
        with self.assertRaises(raster_module.ArpRasterError):
            loader.read_arp_source("arp_shade", ("common", "common"))
        with self.assertRaises(raster_module.ArpRasterError):
            loader.read_arp_source("arp_abi", ())
        source = loader.read_arp_source("arp_mesh", ())
        self.assertTrue(source.index("struct ArpCamera") < source.index("fn arp_clip"),
                        "arp_abi is not the prefix of the assembled source")

    def test_scratch_stride_satisfies_the_uniform_alignment(self):
        # type: () -> None
        self.assertEqual(raster_module.SCRATCH_STRIDE % 256, 0)
        self.assertGreaterEqual(raster_module.SCRATCH_STRIDE, raster_module.SCRATCH_BYTES)
        rows = raster_module._scratch_rows([(1, 2, 3, 4), (5, 6, 7, 8)])
        self.assertEqual(len(rows), 2 * raster_module.SCRATCH_STRIDE)
        self.assertEqual(struct.unpack("<4I", rows[:16]), (1, 2, 3, 4))
        self.assertEqual(struct.unpack("<4I", rows[raster_module.SCRATCH_STRIDE:][:16]),
                         (5, 6, 7, 8))
        self.assertEqual(set(rows[16:raster_module.SCRATCH_STRIDE]), {0})

    def test_block_validation_names_both_sizes(self):
        # type: () -> None
        with self.assertRaises(raster_module.ArpRasterError) as caught:
            raster_module._block(b"\x00" * 352, raster_module.CAMERA_BYTES, "ArpCamera")
        message = str(caught.exception)
        self.assertIn("352", message)
        self.assertIn("384", message)
        self.assertEqual(len(message.splitlines()), 1)
        self.assertTrue(message.isascii())
        with self.assertRaises(raster_module.ArpRasterError):
            raster_module._block(None, raster_module.PARAMS_BYTES, "ArpParams")
        # A numpy block is what ``abi.pack_camera`` returns.
        self.assertEqual(len(raster_module._block(np.zeros(64, np.float32),
                                                 raster_module.PARAMS_BYTES, "ArpParams")),
                         raster_module.PARAMS_BYTES)

    def test_plane_lanes_fold_the_ground_offset(self):
        # type: () -> None
        stage = raster_module.ArpGroundStage(None)
        ctx = _Context.__new__(_Context)
        ctx.state = _state()
        ctx.scene_aabb = ((-2.0, -4.0, -1.0), (2.0, 0.0, 3.0))
        ctx.scene_radius = 2.5
        height, half, centre_x, centre_z = stage._plane_lanes(ctx)
        offset = float(ctx.state["ground.offset"]) * 2.5
        self.assertAlmostEqual(height, -4.0 + offset, places=5)
        self.assertAlmostEqual(half, float(ctx.state["ground.size"]) * 2.5, places=4)
        self.assertEqual((centre_x, centre_z), (0.0, 1.0))
        payload = raster_module._plane_words((height, half, centre_x, centre_z))
        self.assertEqual(len(payload), raster_module.SCRATCH_BYTES)
        self.assertEqual(struct.unpack("<4f", payload)[0], np.float32(height))


class ArpRasterFailureTest(unittest.TestCase):
    """A stage that cannot work says so once, in one line, and stays out of the frame."""

    def test_missing_draw_set_disables_the_stage(self):
        # type: () -> None
        stage = raster_module.ArpVisibilityStage(object())
        ctx = _Context.__new__(_Context)
        ctx.draws = None
        ctx.state = {}
        with self.assertRaises(raster_module.ArpRasterError) as caught:
            stage.ensure(ctx)
        message = str(caught.exception)
        self.assertEqual(len(message.splitlines()), 1, "the failure message spans lines")
        self.assertTrue(message.isascii(), "the failure message is not ASCII")
        self.assertIn("ArpDrawSet", message)
        self.assertFalse(stage.stats()["active"])
        self.assertEqual(len(stage.notes()), 1)
        # The latch: a dead stage does not retry on every frame.
        stage.ensure(ctx)
        self.assertEqual(len(stage.notes()), 1)
        stage.reset("test")
        self.assertTrue(stage.stats()["active"])

    def test_stats_reports_cpu_time_and_counts(self):
        # type: () -> None
        stage = raster_module.ArpShadeStage(object())
        ctx = _Context.__new__(_Context)
        ctx.draws = None
        ctx.state = {}
        with self.assertRaises(raster_module.ArpRasterError):
            stage.ensure(ctx)
        stats = stage.stats()
        self.assertEqual(stats["timing"], "cpu",
                         "SPEC 6.2: this repository has no timestamp query")
        self.assertEqual(stats["stage"], "arp-shade")
        self.assertEqual(stats["shader"], "arp_shade")
        self.assertEqual(stats["includes"], ["arp_lib_shadow", "common"])
        self.assertFalse(stats["active"])
        self.assertIn("ensure", stats["cpu_ms"], "the failing call is not accounted for")
        self.assertEqual(stats["calls"]["ensure"], 1)
        self.assertNotIn("encode", stats["cpu_ms"], "nothing was encoded in this case")
        self.assertEqual(stats["error"], stage.notes()[-1].split("disabled: ", 1)[-1])
        stage.reset("nothing to reset yet")
        self.assertEqual(stage.stats()["resets"], 1)
        self.assertTrue(stage.stats()["active"])

    def test_one_line_sanitiser(self):
        # type: () -> None
        raw = "shadow pass failed\n\t%s\n" % ("x" * 500)
        line = raster_module._one_line(raw)
        self.assertNotIn("\n", line)
        self.assertNotIn("\t", line)
        self.assertTrue(line.isascii())
        self.assertLessEqual(len(line), 400)
        self.assertEqual(raster_module._one_line("caf\xe9 " + chr(0x4e2d)),
                         "caf\\xe9 \\u4e2d")


# ---------------------------------------------------------------------------
# Device cases
# ---------------------------------------------------------------------------

class ArpVisibilityGpuTest(unittest.TestCase):
    """The three passes on one small analytic scene."""

    def setUp(self):
        # type: () -> None
        if _STATE.get("skip") is not None:
            self.skipTest(_STATE["skip"])
        self.stages = [
            raster_module.ArpVisibilityStage(_STATE["device"], _STATE["adapter"]),
            raster_module.ArpGroundStage(_STATE["device"], _STATE["adapter"]),
            raster_module.ArpShadeStage(_STATE["device"], _STATE["adapter"]),
        ]

    def tearDown(self):
        # type: () -> None
        for stage in self.stages:
            stage.dispose()

    def _render(self, ctx=None, targets=None):
        # type: (object, object) -> np.ndarray
        ctx = ctx or _context()
        targets = targets or _STATE["targets"]
        _render_frame(self.stages, ctx, targets)
        return read_ids(_STATE["device"], _STATE["queue"], targets.visibility)

    @gpu
    def test_pipelines_and_targets_build(self):
        # type: () -> None
        """A rgba32uint + depth32float pipeline, and the four variants the flag needs."""
        self.stages[0].ensure(_context())
        stats = self.stages[0].stats()
        self.assertEqual(stats["pipelines"], 4,
                         "mesh and voxel, single and double sided")
        self.assertTrue(stats["active"])
        self.assertEqual(stats["stage"], "arp-visibility")
        self.stages[2].ensure(_context())
        self.assertEqual(self.stages[2].stats()["pipelines"], 1)
        self.assertTrue(self.stages[2].stats()["active"],
                        "rgba32uint, depth32float and rgba16float have to coexist")

    @gpu
    def test_centre_pixel_resolves_to_the_predicted_primitive(self):
        # type: () -> None
        ids = self._render()
        y, x = HEIGHT // 2, WIDTH // 2
        hit_x, hit_y, _z = _ray_to_plane(x, y)
        predicted = _primitive_at(hit_x, hit_y)
        self.assertGreaterEqual(predicted, 0, "the model says the centre ray misses the grid")
        pixel = ids[y, x]
        print("\ncentre texel (%d, %d) -> world (%.5f, %.5f, 0) -> predicted prim %d"
              % (x, y, hit_x, hit_y, predicted))
        print("measured id  draw=%d prim=%d node=%d coverage=%d"
              % (int(pixel[0]), int(pixel[1]), int(pixel[2]), int(pixel[3])))
        self.assertEqual(int(pixel[3]), 1, "a covered texel must report coverage 1")
        self.assertEqual(int(pixel[0]), 0, "the only draw in the set is id 0")
        self.assertEqual(int(pixel[1]), predicted,
                         "the primitive id is not the one the grid indexing predicts")
        self.assertEqual(struct.unpack("<i", struct.pack("<I", int(pixel[2])))[0], NODE,
                         "the node lane must round trip the draw's i32 node id")

    @gpu
    def test_sky_texel_keeps_the_clear_value(self):
        # type: () -> None
        ids = self._render()
        corner = ids[0, 0]
        hit = _ray_to_plane(0, 0)
        print("\nsky texel (0, 0) -> world (%.4f, %.4f) -> %s"
              % (hit[0], hit[1], "miss" if _primitive_at(hit[0], hit[1]) < 0 else "hit"))
        self.assertLess(_primitive_at(hit[0], hit[1]), 0,
                        "the test corner is not sky any more, so the assertion below is vacuous")
        self.assertEqual(tuple(int(value) for value in corner), raster_module.VISIBILITY_CLEAR)
        sky = int((ids[:, :, 3] == 0).sum())
        covered = WIDTH * HEIGHT - sky
        print("sky texels %d of %d, covered %d" % (sky, WIDTH * HEIGHT, covered))
        self.assertGreater(covered, 0)
        self.assertGreater(sky, 0)

    @gpu
    def test_ground_plane_appears_only_when_enabled(self):
        # type: () -> None
        on = self._render(ctx=_context(state=_state(**{"ground.enable": True})))
        off = self._render(ctx=_context(state=_state(**{"ground.enable": False})))
        ground_id = raster_module.ARP_GROUND_ID
        on_count = int((on[:, :, 0] == ground_id).sum())
        off_count = int((off[:, :, 0] == ground_id).sum())
        print("\nground texels: enabled %d, disabled %d of %d"
              % (on_count, off_count, WIDTH * HEIGHT))
        self.assertGreater(on_count, 0, "the floor wrote nothing into the id buffer")
        self.assertEqual(off_count, 0,
                         "a disabled ground still left its id behind, so off is not never-ran")
        # The asset in front of the plane keeps its own texels: the ground pass must not
        # overwrite a nearer surface.
        centre = on[HEIGHT // 2, WIDTH // 2]
        self.assertEqual(int(centre[0]), 0)
        self.assertEqual(int(centre[3]), 1)

    @gpu
    def test_frame_is_byte_identical_when_rendered_twice(self):
        # type: () -> None
        device, queue = _STATE["device"], _STATE["queue"]
        targets = _STATE["targets"]
        ctx = _context()
        first_ids = self._render(ctx, targets)
        first_bytes = read_texture_rows(device, queue, targets.visibility, WIDTH, HEIGHT, 16)
        first_hdr = read_texture_rows(device, queue, targets.hdr, WIDTH, HEIGHT, 8)
        second_ids = self._render(ctx, targets)
        second_bytes = read_texture_rows(device, queue, targets.visibility, WIDTH, HEIGHT, 16)
        second_hdr = read_texture_rows(device, queue, targets.hdr, WIDTH, HEIGHT, 8)
        id_same = bool(np.array_equal(first_bytes, second_bytes))
        hdr_same = bool(np.array_equal(first_hdr, second_hdr))
        differing = int((first_ids != second_ids).sum())
        print("\ndeterminism over two frames of one scene: visibility bytes equal=%s, "
              "hdr bytes equal=%s, differing u32 lanes=%d of %d"
              % (id_same, hdr_same, differing, first_ids.size))
        self.assertTrue(id_same, "the visibility buffer is not reproducible")
        self.assertTrue(hdr_same, "the shading pass is not reproducible")
        self.assertGreater(int((first_ids[:, :, 3] == 1).sum()), 0,
                           "an all clear buffer is trivially deterministic")

    @gpu
    def test_shadow_switch_leaves_the_visibility_buffer_alone(self):
        # type: () -> None
        """SPEC 5.4's rule for a term: off must equal never-ran, and never reach the raster."""
        device, queue = _STATE["device"], _STATE["queue"]
        targets = _STATE["targets"]
        off = self._render(_context(state=_state(**{"shadow.enable": False}), shadow=None))
        off_bytes = read_texture_rows(device, queue, targets.visibility, WIDTH, HEIGHT, 16)
        on = self._render(_context(state=_state(**{"shadow.enable": True})))
        on_bytes = read_texture_rows(device, queue, targets.visibility, WIDTH, HEIGHT, 16)
        self.assertTrue(self.stages[2].stats()["active"],
                        "the shading pass failed with the shadow block bound")
        print("\nshadow off then on: visibility equal=%s, differing lanes=%d"
              % (bool(np.array_equal(off_bytes, on_bytes)), int((off != on).sum())))
        self.assertTrue(np.array_equal(off_bytes, on_bytes),
                        "the shading pass wrote back into the visibility buffer")
        centre = int(off[HEIGHT // 2, WIDTH // 2][1])
        self.assertEqual(centre, int(on[HEIGHT // 2, WIDTH // 2][1]))

    @gpu
    def test_degenerate_screen_rect_skips_and_notes(self):
        # type: () -> None
        """SPEC 6.5: a draw ``screen_rect`` refuses is counted and named, not silent."""
        positions, indices, uvs = _grid_attributes()
        rows = geometry_module.pack_draw_params(np.eye(4, dtype=np.float32),
                                                index_count=len(indices), node=NODE)
        table = struct.pack("<16I", 0, 0, len(indices), 0, NODE & 0xFFFFFFFF, 0, 0, 0,
                            len(indices) // 3, 0, 0, 0, 0, 0, 0, 0)
        draws = _DrawSet(_STATE["device"], positions, indices, uvs, rows.reshape(1, -1),
                         table,
                         [_Record(index_count=len(indices),
                                  material_group=_STATE["material_group"])],
                         rect=None)
        try:
            ids = self._render(_context(draws=draws))
            self.assertEqual(int(ids[HEIGHT // 2, WIDTH // 2][0]), 0,
                             "visibility rasterises the whole frame; only shading skips")
            shade = self.stages[2].stats()
            print("\nscreen_rect None: shaded draws %d, skipped %d, notes %d"
                  % (shade["draws"], shade["draws_skipped"], len(self.stages[2].notes())))
            self.assertEqual(shade["draws"], 1, "only the ground call should have shaded")
            self.assertGreaterEqual(shade["draws_skipped"], 1)
            self.assertTrue(any("screen_rect" in note for note in self.stages[2].notes()),
                            "the skip was not reported: %r" % (self.stages[2].notes(),))
        finally:
            draws.dispose()

    @gpu
    def test_dispose_releases_every_object_the_stage_created(self):
        # type: () -> None
        """SPEC 5.2: ``dispose`` gives back every buffer, pipeline, layout and group.

        The shader module is the one exception and it is deliberate: it belongs to dev1's
        loader cache, which is shared by every ARP stage in the session, so a stage that
        released it would break its two siblings. The count excludes it by name.
        """
        device = _STATE["device"]
        created = []
        released = []

        class _Recorder(object):
            # type: () -> object
            def __init__(self, inner):
                # type: (object) -> None
                self._inner = inner

            def __getattr__(self, name):
                # type: (str) -> object
                value = getattr(self._inner, name)
                if not name.startswith("create_"):
                    return value

                def wrapper(*args, **kwargs):
                    # type: (*object, **object) -> object
                    result = value(*args, **kwargs)
                    created.append(name)
                    original = result._release

                    def _release():
                        # type: () -> object
                        released.append(name)
                        return original()

                    result._release = _release  # type: ignore[attr-defined]
                    return result

                return wrapper

            @property
            def queue(self):
                # type: () -> object
                return self._inner.queue

            @property
            def limits(self):
                # type: () -> object
                return self._inner.limits

            @property
            def features(self):
                # type: () -> object
                return self._inner.features

        recorder = _Recorder(device)
        stage = raster_module.ArpVisibilityStage(recorder, _STATE["adapter"])
        stage.ensure(_context())
        built = [name for name in created if name != "create_shader_module"]
        self.assertGreater(len(built), 0, "the stage created nothing at all")
        print("\nvisibility stage created %d device objects: %s"
              % (len(built), sorted(set(built))))
        stage.dispose()
        self.assertEqual(len(released), len(built),
                         "dispose released %d of %d objects" % (len(released), len(built)))
        self.assertEqual(sorted(released), sorted(built), "dispose released the wrong set")
        released_before_second = len(released)
        stage.dispose()
        self.assertEqual(len(released), released_before_second, "dispose is not twice safe")
        self.assertFalse(stage.stats()["active"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
