"""ARP visibility and shading tests (owner: dev3).

Runnable three ways, no pytest::

    python tests/test_advrender_visibility.py
    python tests/test_advrender_visibility.py -v
    python -m unittest tests.test_advrender_visibility

What this file covers is dev3's half of the ARP raster: ``shaders/arp_mesh.wgsl`` and
``shaders/arp_mesh_indexed.wgsl`` (the visibility id pass, in its shipped non-indexed form
and its indexed one), ``shaders/arp_ground.wgsl`` (the analytic floor), the deferred shading
pass in ``shaders/arp_shade.wgsl`` and ``render/advrender/raster.py``, the Python side of all
of them. ``ARP_SHADERS`` below names all five ARP sources this file reads, the
``arp_abi.wgsl`` library along with the four files that carry entry points. SPEC 5's order is
what the device cases encode: visibility raster, ground, shading.

Two of the inputs the stages wanted were not in the tree when this file was written. Both
have landed since -- ``render/advrender/loader.py`` exists, ``shaders/arp_lib_shadow.wgsl``
exists, and ``ArpShadeStage.INCLUDES`` in ``raster.py`` names the shadow library in the
product's own shade chain -- and this file still substitutes both, so the text cases keep
running with no device and no assembly step. Note that ``setUpModule`` installs the loader
stand-in before the module's GPU cases too, so nothing here exercises the real loader even
though it could. The stand-ins and what each one leaves out:

* dev1's ``render/advrender/loader.py`` -- stood in by ``_StandInLoader``, which follows the
  include *order* of SPEC 14 (``arp_abi`` first, then the caller's includes, then the body,
  duplicate includes refused, modules cached on ``(name, includes)``) but not the rest of
  that contract. The live ``loader.read_arp_source`` additionally refuses an include that
  declares a bind slot or an entry point (``loader.check_library_text``), refuses an assembly
  that is not pure ASCII, and ``loader.module_for`` labels its module ``atree-arp-*`` where
  the stand-in writes ``arp-*``. So the include ORDER this file proves is the shipped one and
  nothing more: a chain the real loader would reject can still pass here.
* dev4's ``shaders/arp_lib_shadow.wgsl`` -- stood in by ``SHADOW_LIB_STAND_IN``, which is
  the one function ``arp_shade.wgsl`` names, with the signature pinned in that file's
  header comment. That library has landed since, with the signature this stand-in already
  copied, and ``tests/test_advrender_shadowlib.py`` is the file that pins the real one;
  the stand-in stays only so that no case here has to read dev4's text to link. It
  implements a hard depth compare and nothing else, so a shadow number asserted here is a
  simple one: dev4's real function adds a normal offset, a window bias and a moments read on
  top of the compare, and none of those belong in an expectation this file computes.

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
from atreeviewer.render import renderer as renderer_module  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402
from atreeviewer.render.advrender import raster as raster_module  # noqa: E402
from atreeviewer.render.advrender import sources as sources_module  # noqa: E402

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
ARP_SHADERS = ("arp_abi.wgsl", "arp_ground.wgsl", "arp_mesh.wgsl",
               "arp_mesh_indexed.wgsl", "arp_shade.wgsl")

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
#: The module the stand-in displaced, captured before the clobber so it can be handed back.
_LOADER_UNDERNEATH = None


def _install_loader_stand_in():
    # type: () -> _StandInLoader
    """Publish the stand-in as ``atreeviewer.render.advrender.loader``.

    Both the ``sys.modules`` entry and the parent package attribute are needed:
    ``raster._loader`` reaches for the name with ``from . import loader``, and an entry that
    only exists in ``sys.modules`` leaves the attribute unset, which turns the import into
    an ImportError rather than a reuse.

    The publication is process wide, so it has to be temporary: see ``_restore_loader_stand_in``.
    """
    global _STAND_IN_LOADER, _LOADER_UNDERNEATH
    if _STAND_IN_LOADER is not None:
        return _STAND_IN_LOADER
    package = __import__("atreeviewer.render.advrender", fromlist=["params"])
    # Read the real module first. Once ``sys.modules`` names the stand-in, an import of that
    # name returns the stand-in and the true module is unrecoverable in this process.
    _LOADER_UNDERNEATH = sys.modules.get("atreeviewer.render.advrender.loader")
    if _LOADER_UNDERNEATH is None:
        import importlib  # noqa: WPS433 - lazy for the same reason as the clobber

        _LOADER_UNDERNEATH = importlib.import_module(
            "atreeviewer.render.advrender.loader")
    elif isinstance(_LOADER_UNDERNEATH, _StandInLoader):
        # A previous run was interrupted before its teardown, so the true module is not
        # reachable under that name any more. Nothing to hand back; the pop is the best offer.
        _LOADER_UNDERNEATH = None
    _STAND_IN_LOADER = _StandInLoader()
    sys.modules[_StandInLoader.__name__] = _STAND_IN_LOADER
    setattr(package, "loader", _STAND_IN_LOADER)
    return _STAND_IN_LOADER


def _restore_loader_stand_in():
    # type: () -> None
    """Hand ``render.advrender.loader`` back to its real module.

    This module substitutes a stand-in shadow library so its pipelines link without dev4's
    file. That substitution is global and the tests that read ``arp_lib_shadow.wgsl`` as text
    -- ``tests/test_advrender_shadow.py`` pins the bias clamp in it, and its picture cases
    need the real depth compare to make a shadow switch move a texel -- cannot tell a stand-in
    from the file they asked for. Before the hand-back, a run that loaded this module before
    that one reported two errors and six failures that no code change caused; module order was
    the only variable.
    """
    global _STAND_IN_LOADER, _LOADER_UNDERNEATH
    if _STAND_IN_LOADER is None:
        return
    package = sys.modules.get("atreeviewer.render.advrender")
    name = _StandInLoader.__name__
    if _LOADER_UNDERNEATH is not None:
        sys.modules[name] = _LOADER_UNDERNEATH
        if package is not None:
            setattr(package, "loader", _LOADER_UNDERNEATH)
    else:
        sys.modules.pop(name, None)
        if package is not None and getattr(package, "loader", None) is _STAND_IN_LOADER:
            del package.loader
    _STAND_IN_LOADER.clear_cache()
    _STAND_IN_LOADER = None
    _LOADER_UNDERNEATH = None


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
    """The fields of ``sources.ArpDrawRecord`` that ``raster.py`` reads (SPEC 6.5).

    The representation kind and the material's sidedness are keyword sugar for two bits of
    ``flags`` and nothing else. ``ArpDrawRecord`` is the sixteen ``ArpDraw`` lanes plus the
    cpu side facts ``screen_rect`` needs; it declares no ``voxel`` attribute and no
    ``two_sided`` one. Bare attributes here are what let a draw loop that read
    ``getattr(record, "voxel", False)`` pass every case in this file while binding
    ``vs_mesh`` for all 292 voxel rows of the reference asset's LOD0 arm, so they stay out.
    """

    def __init__(self, **kwargs):
        # type: (** object) -> None
        voxel = bool(kwargs.pop("voxel", False))
        two_sided = bool(kwargs.pop("two_sided", False))
        self.index_count = 0
        self.flags = ((raster_module.ARP_FLAG_VOXEL if voxel else 0)
                      | (raster_module.ARP_FLAG_TWO_SIDED if two_sided else 0))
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
        # dev2's mask, read from its table rather than restated here. The fixture used to
        # hand all four streams STORAGE|COPY_DST because the shading pass only ever reads
        # them as storage arrays; the indexed raster binds the vertex and index pair as real
        # buffers, so a fixture that kept the old mask validates a draw the device refuses.
        vertex_usage = _role_usage(sources_module.ROLE_VERTEX)
        index_usage = _role_usage(sources_module.ROLE_INDEX)
        params_usage = _role_usage(sources_module.ROLE_PARAMS)
        table_usage = _role_usage(sources_module.ROLE_TABLE)
        normals = np.zeros((len(positions), 3), np.float32)
        normals[:, 2] = 1.0
        tangents = np.zeros((len(positions), 4), np.float32)
        tangents[:, 0] = 1.0
        tangents[:, 3] = 1.0
        colors = np.ones((len(positions), 4), np.float32)
        block = geometry_module.pack_vertices(
            positions, normals, tangents, colors, [uvs, uvs, uvs, uvs])
        self.vertex_buffer = _buffer(device, "arp-test-vertices", block.tobytes(),
                                     vertex_usage)
        self.index_buffer = _buffer(device, "arp-test-indices",
                                    indices.astype(np.uint32).tobytes(), index_usage)
        self.params_buffer = _buffer(device, "arp-test-params",
                                    np.asarray(params_rows, np.float32).tobytes(),
                                    params_usage)
        self.table_buffer = _buffer(device, "arp-test-table", table_rows, table_usage)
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


def _role_usage(role):
    # type: (str) -> int
    """The usage mask ``sources.py`` gives one merged stream, from ``BUFFER_USAGES``.

    The one place the product turns dev2's role names into ``wgpu`` flags is
    ``ArpSourceStore._ensure``; repeating the mask here would let the fixture keep passing
    after production narrowed it, which is the opposite of what a stand-in is for.
    """
    usage = 0
    for name in sources_module.BUFFER_USAGES[role]:
        usage |= int(getattr(wgpu.BufferUsage, name))
    return usage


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
        _restore_loader_stand_in()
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


def _code(name):
    # type: (str) -> str
    """One ARP source with its ``//`` prose dropped.

    These headers quote the driver refusals they exist because of, so a gate on what a
    module *compiles* has to look past them: "arp_mesh.wgsl must not name primitive_index"
    would otherwise fail on the sentence that explains why the compiled form must not.
    """
    return "\n".join(line.split("//", 1)[0] for line in _source(name).splitlines())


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
        blocks = len(re.findall(r'"count":\s*1', text))
        self.assertEqual(blocks, text.count("multisample="),
                         "a descriptor in raster.py carries a multisample block that does "
                         "not pin count 1")
        self.assertEqual(blocks, 5,
                         "three stages, and the visibility stage builds each descriptor "
                         "twice: the non indexed one every device gets and the indexed one "
                         "a primitive-index device asks for, plus the one indirect cell "
                         "draw the sub texel cull feeds")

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

    def test_the_loader_stand_in_is_handed_back(self):
        # type: () -> None
        """A substitute that outlives this module reads as the file it replaced.

        ``tests/test_advrender_shadow.py`` greps ``arp_lib_shadow.wgsl`` for the bias clamp, and
        its picture cases need the real depth compare before a shadow switch can move a texel.
        Both read whatever is published under ``render.advrender.loader``, so a stand-in left in
        place makes that module report two errors and six failures with no code behind them.
        """
        package = sys.modules["atreeviewer.render.advrender"]
        _install_loader_stand_in()
        self.assertIsInstance(getattr(package, "loader", None), _StandInLoader)
        _restore_loader_stand_in()
        handed_back = sys.modules["atreeviewer.render.advrender.loader"]
        self.assertNotIsInstance(handed_back, _StandInLoader)
        self.assertIs(package.loader, handed_back)
        self.assertTrue(hasattr(handed_back, "module_for"))
        lib = handed_back.read_arp_source("arp_lib_shadow").replace("\r\n", "\n")
        cap = re.search(
            r"const\s+ARP_SHADOW_BIAS_MAX\s*:\s*f32\s*=\s*([-0-9.eE+]+)\s*;", lib)
        self.assertIsNotNone(
            cap, "the handed-back loader cannot read the real shadow library")
        self.assertGreater(float(cap.group(1)), 0.0)
        _install_loader_stand_in()  # the rest of the module still wants the substitute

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
                         "SPEC 6.2: a stage on the shared device has no timestamp query")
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
# Pipeline variants: no device, the descriptors exactly as they were handed over
# ---------------------------------------------------------------------------

#: The shipped cull rule, read off ``ViewerRenderer`` without building one.
#: ``_cull_mode`` (``renderer.py:1180``) touches nothing but its two arguments and
#: ``self._voxel_cull_back``, so a shim carrying that one attribute answers for the
#: whole class. This is the rule ARP is being held to, not a restatement of it here.
class _ShippedCullRule(object):
    _voxel_cull_back = True
    _cull_mode = renderer_module.ViewerRenderer._cull_mode


class _CpuStub(object):
    """A device object that is only asked to be identifiable and releasable."""

    def __init__(self, kind):
        # type: (str) -> None
        self.kind = kind

    def _release(self):
        # type: () -> None
        pass

    def destroy(self):
        # type: () -> None
        pass


class _CpuBuffer(_CpuStub):
    """Enough of a buffer for ``_block_buffer``'s reuse test: a size and a usage."""

    def __init__(self, size, usage):
        # type: (object, object) -> None
        _CpuStub.__init__(self, "buffer")
        self.size = int(size or 0)
        self.usage = int(usage or 0)


class _CpuRenderPass(object):
    """The render pass: keeps the pipeline of every draw, in the order it was bound.

    Three ledgers. ``bound`` is appended on ``draw`` with whatever is in effect, not on
    ``set_pipeline``, because the draw loop binds a pipeline once and draws several rows with
    it -- a skipped rebind must not shorten a row-aligned history. ``binds`` is appended on
    ``set_pipeline``, which is the count that memo exists to reduce. ``ops`` records the
    calls that are not a pipeline bind: which draw method a row turned into, and what
    buffers went under the vertex and index slots. ``draw`` and ``draw_indexed`` take the
    same ``index_count`` as their first argument and mean completely different things by it,
    so the cull cases alone can ignore it, and ``draw_indirect`` takes neither -- its count is
    a lane of a buffer these stubs never hold.
    """

    def __init__(self, bound, binds=None, ops=None):
        # type: (list, object, object) -> None
        self.bound = bound
        self.binds = binds
        self.ops = [] if ops is None else ops
        self.current = None

    def set_viewport(self, *args, **kwargs):
        # type: (*object, **object) -> None
        pass

    def set_scissor_rect(self, *args, **kwargs):
        # type: (*object, **object) -> None
        pass

    def set_bind_group(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("set_bind_group", args))

    def set_pipeline(self, pipeline):
        # type: (object) -> None
        self.current = pipeline
        if self.binds is not None:
            self.binds.append(pipeline)

    def set_vertex_buffer(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("set_vertex_buffer", args))

    def set_index_buffer(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("set_index_buffer", args))

    def draw(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.bound.append(self.current)
        self.ops.append(("draw", args))

    def draw_indexed(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("draw_indexed", args))

    def draw_indirect(self, *args, **kwargs):
        # type: (*object, **object) -> None
        """One call whose instance count the cull wrote on the GPU, so the count is not here.

        ``bound`` still gets the pipeline: the cell form draws several table rows with it, and
        a list that skipped the call could not say what those rows drew with. The arguments are
        ``(buffer, offset)`` -- the argument block itself, not a count -- which is the whole
        difference from the two draws above, and why the cell cases read the buffer rather than
        the call.
        """
        self.bound.append(self.current)
        self.ops.append(("draw_indirect", args))

    def end(self):
        # type: () -> None
        pass


class _CpuComputePass(object):
    """The cull dispatch: the pipeline it was told, and the grid it was asked for.

    The three render-pass ledgers are row aligned and mean nothing to a compute pass, so this
    one keeps its own two facts and shares the encoder's ``ops`` list. ``set_bind_group`` is
    where the cell cases look: which buffers a dispatch was handed is the question the row
    table and the instance list raise, and a bind group stub cannot answer it -- hence the
    entries recorded against the pipeline.
    """

    def __init__(self, label, ops, binds):
        # type: (object, list, list) -> None
        self.label = label
        self.ops = ops
        self.binds = binds
        self.pipeline = None

    def set_pipeline(self, pipeline):
        # type: (object) -> None
        self.pipeline = pipeline
        self.ops.append(("set_compute_pipeline", (pipeline,)))

    def set_bind_group(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.binds.append(args)

    def dispatch_workgroups(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("dispatch_workgroups", args))

    def end(self):
        # type: () -> None
        self.ops.append(("end_compute_pass", (self.label,)))


class _CpuEncoder(object):
    def __init__(self, bound, binds=None, ops=None):
        # type: (list, object, object) -> None
        self.bound = bound
        self.binds = binds
        self.ops = [] if ops is None else ops

    def begin_render_pass(self, **kwargs):
        # type: (**object) -> _CpuRenderPass
        return _CpuRenderPass(self.bound, self.binds, self.ops)

    def begin_compute_pass(self, **kwargs):
        # type: (**object) -> _CpuComputePass
        self.compute = getattr(self, "compute", None) or []
        passed = _CpuComputePass(kwargs.get("label"), self.ops, [])
        self.compute.append(passed)
        return passed

    def clear_buffer(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("clear_buffer", args))


class _CpuTexture(_CpuStub):
    """Enough of a texture for ``_neutral_group``: one view, the stub it came from."""

    def create_view(self, **kwargs):
        # type: (**object) -> _CpuStub
        return _CpuStub("texture_view")


class _CullDevice(object):
    """A device that creates nothing and keeps every pipeline descriptor it was handed.

    ``ArpVisibilityStage`` cannot report what it built: a render pipeline is the one object
    in a frame whose descriptor wgpu lets nobody read back afterwards. This is the recorder
    ``tests/test_advrender_parity._OpsDevice`` runs against a real device, pointed at a
    device that does not exist, so the cull table of the visibility variants is pinned on a
    machine where wgpu cannot create anything.

    The stage never learns the difference: it validates nothing it does not hand to
    ``create_render_pipeline`` or ``create_compute_pipeline``, which are the calls this object
    is here to read.
    """

    def __init__(self):
        # type: () -> None
        self.pipelines = []
        self.compute_pipelines = []
        self.bind_groups = []
        self.bound = []
        self.binds = []
        self.writes = []
        self.queue = self

    def create_shader_module(self, **kwargs):
        # type: (**object) -> _CpuStub
        return _CpuStub("shader_module")

    def create_buffer(self, **kwargs):
        # type: (**object) -> _CpuBuffer
        return _CpuBuffer(kwargs.get("size"), kwargs.get("usage"))

    def write_buffer(self, *args, **kwargs):
        # type: (*object, **object) -> None
        """Recorded, because "how many times did the host write that block" is a question.

        The cell form's per frame race argument is a claim about write COUNT, not about bytes, so
        the stub has to be able to say how often a buffer was handed a payload.
        """
        self.writes.append((args[0], args[1], bytes(args[2])))

    def create_bind_group_layout(self, **kwargs):
        # type: (**object) -> _CpuStub
        return _CpuStub("bind_group_layout")

    def create_pipeline_layout(self, **kwargs):
        # type: (**object) -> _CpuStub
        return _CpuStub("pipeline_layout")

    def create_bind_group(self, **kwargs):
        # type: (**object) -> _CpuStub
        """The entries ledger, because an offset is a data-flow fact a stub can hold.

        This recorder used to hand back an anonymous stub and keep nothing, which is how the
        first cut of the cell form could bind its instance list at byte 0 of a buffer whose
        byte 0 is the ``draw_indirect`` argument block -- ``arp_cells[0]`` aliasing the args,
        every counter saying the boxes were submitted, 1,297 texels of the reference frame
        gone -- and no test here could see it. A bind group is the one place the whole
        buffer-or-slice answer is written down, so it is recorded whole: the entries list is
        on the stub as ``descriptor``, and the cell cases pin the list offset against it.
        """
        group = _CpuStub("bind_group")
        group.descriptor = kwargs
        self.bind_groups.append(group)
        return group

    def create_texture(self, **kwargs):
        # type: (**object) -> _CpuTexture
        return _CpuTexture("texture")

    def write_texture(self, *args, **kwargs):
        # type: (*object, **object) -> None
        pass

    def create_sampler(self, **kwargs):
        # type: (**object) -> _CpuStub
        return _CpuStub("sampler")

    def create_render_pipeline(self, **kwargs):
        # type: (**object) -> _CpuStub
        pipeline = _CpuStub("render_pipeline")
        pipeline.descriptor = kwargs
        self.pipelines.append(pipeline)
        return pipeline

    def create_compute_pipeline(self, **kwargs):
        # type: (**object) -> _CpuStub
        """The cull dispatch's descriptor, in a ledger of its own.

        ``pipelines`` is the render list the shipped and indexed cases count, and a compute
        pipeline is not in it: ``stats()["pipelines"]`` is ``len(self._pipelines)``, which is
        the shipped table, and the cell form lives in ``_cell_pipelines``. Mixing the two in one
        list would make every "the shipped three, and nothing else" pin lie about the shape it
        is protecting.

        The shape is checked rather than recorded blind. wgpu-py takes the entry point as a
        ``compute`` mapping -- ``create_compute_pipeline(module=..., entry_point=...)`` is a
        ``TypeError`` on a real device, and a recorder that accepted either spelling would let a
        call that cannot compile through here while the card refuses it.
        """
        if "module" in kwargs or "entry_point" in kwargs:
            raise TypeError("GPUDevice.create_compute_pipeline() got an unexpected keyword "
                            "argument 'module'")
        stage = kwargs.get("compute")
        if not isinstance(stage, dict) or "module" not in stage:
            raise TypeError("create_compute_pipeline needs a compute stage mapping")
        pipeline = _CpuStub("compute_pipeline")
        pipeline.descriptor = kwargs
        self.compute_pipelines.append(pipeline)
        return pipeline

    def create_command_encoder(self, **kwargs):
        # type: (**object) -> _CpuEncoder
        return _CpuEncoder(self.bound, self.binds)


class _FeatureDevice(_CullDevice):
    """The same recorder, on a device that advertises one feature.

    ``wgpu`` exposes ``device.features`` as a set of enum-like strings, and
    ``ArpVisibilityStage`` asks it once and caches the answer. That is the whole gate for
    the indexed raster. The shipped ``render/device.py`` now asks for ``primitive-index``,
    but as a *preferred* feature: ``device_util.PREFERRED_FEATURES`` reaches wgpu through
    ``preconfigure_default_device``, which intersects the wish with ``adapter.features``, so
    a device either carries it and the ``draw_indexed`` variants get built or it does not
    and they are never compiled. A call that names its own backend or its own
    ``required_features`` bypasses that door and stays feature-minimal, which is why this
    stand-in is the only way both halves get exercised without a second adapter.
    """

    def __init__(self, features=("primitive-index",), indexed_refusal=None):
        # type: (object, object) -> None
        _CullDevice.__init__(self)
        self.features = set(features or ())
        self._indexed_refusal = indexed_refusal

    def create_render_pipeline(self, **kwargs):
        # type: (**object) -> _CpuStub
        label = str(kwargs.get("label") or "")
        if self._indexed_refusal is not None and "indexed" in label:
            raise self._indexed_refusal("refusing the indexed descriptor in a test")
        return _CullDevice.create_render_pipeline(self, **kwargs)


class _CullDrawSet(object):
    """A draw set whose only content is the two flags the visibility pass selects on."""

    def __init__(self, flags):
        # type: (tuple) -> None
        self.records = tuple(
            _Record(index_count=6, voxel=voxel, two_sided=two_sided)
            for voxel, two_sided in flags)
        shared = _CpuBuffer(4096, 0)
        self.table_buffer = shared
        self.params_buffer = shared
        self.index_buffer = shared
        self.vertex_buffer = shared


class _CullTargets(object):
    def __init__(self):
        # type: () -> None
        self.width = 4
        self.height = 4
        self.visibility_view = _CpuStub("visibility_view")
        self.depth_view = _CpuStub("depth_view")


def _cull_context(flags):
    # type: (tuple) -> _Context
    """``_context`` with a device-free draw set, so no GPU is needed to read a variant."""
    state = _state()
    targets = _CullTargets()
    return _Context(
        camera=_camera_block(),
        params=_params_block(state),
        shadow=_shadow_block(),
        state=state,
        draws=_CullDrawSet(flags),
        scene_aabb=((-HALF, -HALF, 0.0), (HALF, HALF, 0.0)),
        scene_radius=1.4142135,
        frame_group=_CpuStub("frame_group"),
        targets=targets,
    )


class ArpVisibilityCullTest(unittest.TestCase):
    """Which faces the visibility raster may skip, per representation kind and per flag.

    ``two_sided`` is the source material's answer, and it means "this surface has a back
    worth drawing". For a mesh it does: a leaf card is a sheet. For a voxel it does not,
    because the row carries the CPU expanded box the shipped triangle path draws -- twelve
    triangles wound counter clockwise seen from outside (``voxel._BOX_TRIANGLES``), read
    straight out of the same vertex and index buffers by ``arp_mesh.wgsl``'s ``vs_voxel``,
    which is byte for byte ``vs_mesh``. A closed box seen from anywhere outside shows at
    most three of its six faces, and the other three are behind them, so they lose the
    depth test this pass runs with ``compare: less`` before they can write an id. Keeping
    them is half the rasterised triangles of every two sided voxel row for no pixel.

    ``ViewerRenderer._cull_mode`` already makes that cut and ARP was the only path that did
    not. These cases pin the cut in one place, and pin mesh rows to the material's own
    answer, which for a sheet is still the whole answer.
    """

    #: (voxel, two_sided) for four rows, in the order the draw loop binds them.
    FLAGS = ((False, False), (False, True), (True, False), (True, True))

    def setUp(self):
        # type: () -> None
        _install_loader_stand_in().clear_cache()

    def tearDown(self):
        # type: () -> None
        # The stand-in caches a compiled module per (name, includes) with no device in the
        # key, so a stub left behind here would be handed to the GPU cases as their shader.
        _install_loader_stand_in().clear_cache()

    def _variants(self):
        # type: () -> tuple
        """(built, pipeline in effect per record, pipelines actually bound, stats, notes).

        The second list is row aligned on purpose: it says what each of the four rows drew
        with, which is the cull question. The third says how many times the pass was told,
        which is the memo question, and it is the shorter one by exactly the rows that
        repeated the variant before them.
        """
        device = _CullDevice()
        ctx = _cull_context(self.FLAGS)
        stage = raster_module.ArpVisibilityStage(device)
        try:
            stage.ensure(ctx)
            built = list(device.pipelines)
            stage.encode(device.create_command_encoder(label="arp-cpu"), ctx, ctx.targets)
            return (built, list(device.bound), list(device.binds),
                    stage.stats(), stage.notes())
        finally:
            stage.dispose()

    @staticmethod
    def _describe(voxel, two_sided):
        # type: (bool, bool) -> str
        return "%s, %s sided" % ("voxel" if voxel else "mesh",
                                 "double" if two_sided else "single")

    def test_the_pass_encodes_every_row_it_was_handed(self):
        # type: () -> None
        """The scaffold: four rows, four draws, no stage failure note, one variant per row.

        Without this the cull assertions below could be graded against a frame that drew
        nothing -- a stage that latched itself down hands back an empty ``bound`` list and
        an empty comparison, which is a green test that proves nothing.
        """
        built, bound, binds, stats, notes = self._variants()
        self.assertEqual(notes, [], "the stage noted a failure: %s" % (notes,))
        self.assertTrue(stats["active"], stats)
        self.assertEqual(len(bound), 4, "the draw loop drew %d of 4 rows" % len(bound))
        self.assertEqual(stats["draws"], 4, stats)
        self.assertEqual([p.descriptor["vertex"]["entry_point"] for p in bound],
                         ["vs_mesh", "vs_mesh", "vs_voxel", "vs_voxel"],
                         "the row kind does not select the entry point")

    def test_the_alpha_margin_inputs_are_bound(self):
        # type: () -> None
        """dev8d, merged with the grouped draw: the frame once, the material per group.

        The indexed loop binds group 2 once per placement group with the group's own
        ``Material`` row -- the placement key puts every row of a group under one material
        identity, so one bind is exact for the whole call. A record without a material
        group keeps the neutral group -- zeroed ``Material``, model 0, no base colour map
        -- whose rule outcome is "keep": coverage is what it was before the rule existed,
        and the id buffer still names a surface for every texel a record covers. The shade
        pass skips such a record instead, which is right there: an unshaded texel must not
        lose its visibility owner. The non-indexed loop this recorder device exercises
        reads no material, so it draws with the pass's own neutral default and never
        rebinds; every pipeline of the pass declares the real material layout at the slot,
        so the default must be a group built against that layout, not an empty one.
        """
        device = _CullDevice()
        ctx = _cull_context(self.FLAGS)
        stage = raster_module.ArpVisibilityStage(device)
        try:
            stage.ensure(ctx)
            encoder = device.create_command_encoder(label="arp-cpu")
            stage.encode(encoder, ctx, ctx.targets)
            ops = list(encoder.ops)
            neutral = stage._neutral_group()
        finally:
            stage.dispose()
        frame_binds = [args for name, args in ops
                       if name == "set_bind_group" and args[0] == 1]
        self.assertEqual(len(frame_binds), 1, ops)
        self.assertIs(frame_binds[0][1], ctx.frame_group,
                      "group 1 is not the frame context's own FrameUniform group")
        row_binds = [args for name, args in ops
                     if name == "set_bind_group" and args[0] == 2]
        self.assertEqual(len(row_binds), 1, ops)
        self.assertIs(row_binds[0][1], neutral,
                      "the pass's default group 2 bind is not the neutral Material row")

    def test_a_repeated_variant_is_not_rebound(self):
        """``set_pipeline`` is a state write, so a row may inherit the row before it.

        The pass was told 292 times per frame at 7192dcf for 292 rows, one per draw, and the
        only thing each of those calls could do was name a pipeline the pass already had: all
        four variants share the one pipeline layout, so a rebind unsets no bind group, moves
        no viewport and changes no texel. The memo keeps the row-aligned truth (``bound`` is
        still four entries, and every row still draws with the variant its flags select) and
        drops the redundant tells -- here one, because the two voxel rows are one pipeline.
        ``stats()["pipeline_binds"]`` is the stage's own count of the same thing, and it has
        to agree with what the device saw or the counter is decoration.
        """
        built, bound, binds, stats, notes = self._variants()
        self.assertEqual(len(bound), 4, "the guard lost a row: %d draws" % len(bound))
        self.assertEqual(len(binds), 3,
                         "4 rows over 3 variants bound %d pipelines: the guard does not hold"
                         % len(binds))
        self.assertEqual([id(p) for p in binds], [id(bound[0]), id(bound[1]), id(bound[2])],
                         "the binds that survived are not the first of each run")
        self.assertIs(bound[2], bound[3], "the two voxel rows drew with different pipelines")
        self.assertEqual(len(binds), stats.get("pipeline_binds"),
                         "the stage counted %r against %d real binds" % (
                             stats.get("pipeline_binds"), len(binds)))

    def test_a_voxel_row_culls_backfaces_even_when_the_material_is_two_sided(self):
        # type: () -> None
        """The defect: ``two_sided`` was taken as the answer for a box as well as a sheet."""
        built, bound, binds, stats, notes = self._variants()
        culled = [p.descriptor["primitive"]["cull_mode"] for p in bound]
        for (voxel, two_sided), mode in zip(self.FLAGS, culled):
            want = wgpu.CullMode.back if voxel else (
                wgpu.CullMode.none if two_sided else wgpu.CullMode.back)
            self.assertEqual(
                str(mode), str(want),
                "%s row bound cull_mode %r, want %r" % (
                    self._describe(voxel, two_sided), str(mode), str(want)))

    def test_the_table_matches_the_shipped_renderer_row_for_row(self):
        # type: () -> None
        """The rule lives once, in ``ViewerRenderer._cull_mode``; ARP reads it, not a copy.

        Asserted against the shipped callable rather than a second local table so that a
        future change to either side has to move both, which is the whole reason the voxel
        arm of ARP drifted away from the forward path in the first place.
        """
        built, bound, binds, stats, notes = self._variants()
        rule = _ShippedCullRule()
        for (voxel, two_sided), pipeline in zip(self.FLAGS, bound):
            want = rule._cull_mode("voxel" if voxel else "mesh", two_sided)
            got = pipeline.descriptor["primitive"]["cull_mode"]
            self.assertEqual(str(got), str(want),
                             "ARP diverged from the shipped cull for %s: %r vs %r" % (
                                 self._describe(voxel, two_sided), str(got), str(want)))

    def test_the_variant_comes_from_the_flag_lane_the_table_actually_carries(self):
        # type: () -> None
        """Kind and sidedness live in ``ArpDraw.flags``, which is where this must read them.

        The companion defect, and the reason the cull one stayed invisible for as long as it
        did. ``ArpDrawRecord`` carries neither a ``voxel`` nor a ``two_sided`` attribute:
        ``sources.py`` folds both into the ``flags`` lane on the way in, as
        ``ARP_FLAG_VOXEL`` and ``ARP_FLAG_TWO_SIDED``, and ``arp_abi.wgsl`` reads the same two
        bits back. A draw loop that read the attribute names instead answered ``(mesh,
        single)`` for every row of every shipped frame, so the voxel entry point was dead, no
        material's ``two_sided`` answer ever reached the raster, and the three variants that
        would have differed were built and never bound. Measured on asset D: 292 rows of the
        voxel arm all carry ``ARP_FLAG_VOXEL`` and 146 rows of the mesh arm carry
        ``ARP_FLAG_TWO_SIDED``, and the old code bound one single sided mesh pipeline for all
        of both.
        """
        built, bound, binds, stats, notes = self._variants()
        for record in _cull_context(self.FLAGS).draws.records:
            self.assertFalse(hasattr(record, "voxel"),
                             "the stand-in grew an attribute the real record lacks")
            self.assertFalse(hasattr(record, "two_sided"),
                             "the stand-in grew an attribute the real record lacks")
        for (voxel, two_sided), pipeline in zip(self.FLAGS, bound):
            descriptor = pipeline.descriptor
            self.assertEqual(
                descriptor["vertex"]["entry_point"], "vs_voxel" if voxel else "vs_mesh",
                "flags %d of a %s row selected %s" % (
                    int(bool(two_sided)) * raster_module.ARP_FLAG_TWO_SIDED
                    + int(voxel) * raster_module.ARP_FLAG_VOXEL,
                    self._describe(voxel, two_sided), descriptor["vertex"]["entry_point"]))
            self.assertEqual(
                descriptor["label"].rsplit("-", 1)[1], str(descriptor["primitive"]["cull_mode"]),
                "the pipeline label names a cull the descriptor does not carry: %s" % (
                    descriptor["label"],))

    def test_only_the_variants_a_record_can_name_are_built(self):
        # type: () -> None
        """The variant key names what exists, so no pipeline is built that nothing binds.

        A voxel descriptor does not depend on ``two_sided`` any more, so the two voxel rows
        are one pipeline and the cache holds three: mesh single, mesh double, voxel. The
        bound list is the honest census -- a variant no row of ``self.FLAGS`` reaches is a
        variant the encode path could not have asked for, and one it asks for and did not
        build would raise ``KeyError`` inside ``_encode`` and take the ARP frame down.
        """
        built, bound, binds, stats, notes = self._variants()
        distinct = set(id(p) for p in bound)
        self.assertEqual(len(built), len(distinct),
                         "%d variants built, %d of them ever bound" % (len(built), len(distinct)))
        self.assertEqual(stats["pipelines"], len(built),
                         "stats counts %r against %d built" % (
                             stats["pipelines"], len(built)))
        self.assertEqual(str(bound[2].descriptor["primitive"]["cull_mode"]),
                         str(bound[3].descriptor["primitive"]["cull_mode"]),
                         "the two voxel rows disagree on cull, so the count below is not "
                         "a dead variant but a real distinction")
        self.assertEqual(len(built), 3,
                         "mesh single, mesh double and one voxel variant: a voxel's "
                         "two_sided flag changes nothing in its descriptor")
        self.assertIs(bound[2], bound[3], "the two voxel rows bind different objects")


# ---------------------------------------------------------------------------
# The indexed raster: what a device that asked for primitive-index builds
# ---------------------------------------------------------------------------

class ArpVisibilityIndexedTest(unittest.TestCase):
    """The ``draw_indexed`` variants, and the one gate that lets them exist at all.

    ``arp_mesh.wgsl`` expands every box into 36 non indexed vertices because the primitive
    id has to come from ``vertex_index / 3u``, and that only counts primitives while the
    draw is non indexed. Measured on wgpu-py 0.33 / wgpu-native, Vulkan, NVIDIA GeForce
    RTX 4070 SUPER, the builtin the indexed form needs -- ``@builtin(primitive_index)`` --
    is refused at the VERTEX stage and accepted at the FRAGMENT stage, and a module that
    mentions it at all is refused unless it carries ``enable primitive_index;`` AND the
    device requested ``primitive-index``. So the fast form cannot live in the shipped file:
    the shipped module would stop compiling on every device that has not asked. The shared
    device does ask now -- ``primitive-index`` sits in ``device.PREFERRED_FEATURES`` and this
    machine grants it -- but the ask is a wish, so a session that forced its own door and any
    adapter without the feature still get a device that did not ask, and the shipped trio
    stays the only thing they can draw. These cases hold that split in place from both sides,
    not just the absent one: the builtin appears in exactly one file, the shipped descriptors
    do not move when the feature is absent, a device that does ask builds the shipped three
    alongside the indexed three, and when it is present the draw call carries the merged
    offsets.
    """

    def setUp(self):
        # type: () -> None
        _install_loader_stand_in().clear_cache()

    def tearDown(self):
        # type: () -> None
        _install_loader_stand_in().clear_cache()

    @staticmethod
    def _stage(device, records, cells=False):
        # type: (object, tuple, bool) -> tuple
        """(pipelines bound, ops, stats, notes) for ``records`` on ``device``.

        ``cells`` is ``vis.cells``: these cases are about the two rasters that reach a box
        through a whole row, and the cell form takes exactly those rows away from them. The
        form's own cases are in ``ArpVisibilityCellTest``, and they run the same scaffold with
        the switch on.
        """
        draws = _CullDrawSet(())
        draws.records = tuple(records)
        draws.vertex_buffer = _CpuBuffer(1 << 16, 0)
        draws.index_buffer = _CpuBuffer(1 << 16, 0)
        state = _state(**{"vis.cells": cells})
        ctx = _Context(
            camera=_camera_block(), params=_params_block(state), shadow=_shadow_block(),
            state=state, draws=draws,
            scene_aabb=((-HALF, -HALF, 0.0), (HALF, HALF, 0.0)),
            scene_radius=1.4142135, frame_group=_CpuStub("frame_group"),
            targets=_CullTargets())
        stage = raster_module.ArpVisibilityStage(device)
        try:
            stage.ensure(ctx)
            built = list(device.pipelines)
            encoder = device.create_command_encoder(label="arp-cpu")
            stage.encode(encoder, ctx, ctx.targets)
            return built, list(encoder.ops), stage.stats(), stage.notes()
        finally:
            stage.dispose()

    # ------------------------------------------------------------------ the split
    def test_the_builtin_appears_in_one_file_and_the_feature_gate_in_the_other(self):
        # type: () -> None
        """The shipped module may not mention the builtin; the indexed one must."""
        stage = raster_module.ArpVisibilityStage
        shipped = _code("arp_mesh.wgsl")
        self.assertNotIn("primitive_index", shipped,
                         "arp_mesh.wgsl carries the builtin, so a device that has not "
                         "asked for primitive-index cannot compile the shipped raster")
        self.assertNotIn("enable ", shipped)
        indexed = _install_loader_stand_in().read_arp_source(
            stage.INDEXED_SHADER, stage.INDEXED_INCLUDES)
        self.assertIn("@builtin(primitive_index)", indexed)
        self.assertIn("@fragment", indexed)
        # The vertex stage refuses the builtin on this backend, so taking it there and
        # passing it down is not a form this file may regress into.
        for chunk in re.findall(r"@vertex\s*\n\s*fn[^{]*\{", _code("arp_mesh_indexed.wgsl")):
            self.assertNotIn("primitive_index", chunk, chunk)
        # The enable directive has to precede every item of the ASSEMBLED module, and the
        # loader puts arp_abi.wgsl in front, so the stage prepends it to the text.
        probe = types.SimpleNamespace(SHADER=stage.SHADER,
                                      INDEXED_SHADER=stage.INDEXED_SHADER,
                                      INDEXED_INCLUDES=stage.INDEXED_INCLUDES)
        source = raster_module.ArpVisibilityStage._indexed_source(probe)
        self.assertTrue(source.startswith(raster_module.PRIMITIVE_INDEX_ENABLE),
                        source.splitlines()[:2])

    def test_the_shared_position_block_is_a_verbatim_copy(self):
        # type: () -> None
        """The two rasters reach a corner through the same three lines, or these fail.

        ``arp_mesh_indexed.wgsl`` cannot include ``arp_mesh.wgsl`` -- SPEC 14 treats a file
        that declares bindings as an entry file and the loader refuses it -- so the binding
        lines, the DrawParams stride and ``arp_row_transform`` are copied. Copied text drifts
        unless something pins it, and a drifted transform is a tree drawn in two places.
        """
        shipped = _source("arp_mesh.wgsl")
        indexed = _source("arp_mesh_indexed.wgsl")
        for line in ("@group(0) @binding(0) var<uniform> arp_camera: ArpCamera;",
                     "@group(0) @binding(4) var<storage, read> arp_draws: array<ArpDraw>;",
                     "@group(0) @binding(5) var<uniform> arp_scratch: vec4<u32>;",
                     "@group(3) @binding(0) var<storage, read> arp_draw_params: "
                     "array<vec4<f32>>;",
                     "const ARP_PARAM_VEC4S: u32 = 8u;"):
            self.assertIn(line, shipped, "%s is not in arp_mesh.wgsl any more" % line)
            self.assertIn(line, indexed, "%s is not copied into the indexed file" % line)
        pattern = re.compile(r"fn arp_row_transform\(params_row: u32\)[\s\S]*?\n\}")
        head = pattern.search(shipped)
        tail = pattern.search(indexed)
        self.assertIsNotNone(head)
        self.assertIsNotNone(tail, "the indexed file has no arp_row_transform to pin")
        self.assertEqual(head.group(0), tail.group(0),
                         "the two arp_row_transform definitions have drifted apart")

    def test_the_indexed_header_records_what_the_driver_answered(self):
        # type: () -> None
        """The probe result lives with the code that needs it, not only in a report."""
        # The findings are quoted in the header, and a header comment wraps: fold
        # the ``//`` markers away and the line breaks with them before comparing.
        text = " ".join(re.sub(r"//+", " ",
                             _source("arp_mesh_indexed.wgsl")).split())
        for finding in ("the `primitive_index` enable extension is not enabled",
                        "the `primitive_index` extension is not supported in the current "
                        "environment",
                        "Built-in PrimitiveIndex is not available at this stage",
                        "it is an entry file and cannot be included"):
            self.assertIn(finding, text, "the header no longer records: %s" % finding)

    def test_the_alpha_margin_rule_lives_in_the_indexed_raster(self):
        # type: () -> None
        """dev8d: the visibility raster runs the shipped clip test on the map alpha.

        The census this rule answers: 94 pure-black texels that survived with every
        occlusion term off, each one a sub-pixel sliver of a cutout leaf quad that won
        the single-sample raster at the texel centre and whose uv landed in the atlas's
        fully transparent margin (GPU probes: base colour (0,0,0), alpha 0.00, 94 of 94).
        The rule discards such a fragment so the surface behind owns the texel, and it
        must read the SAME Material words and clip threshold the shade pass reads --
        one dialect, not two. The voxel gate keeps the box soup out of it: a voxel's
        color.a is NDF data, and its records carry no map.
        """
        stage = raster_module.ArpVisibilityStage
        self.assertEqual(stage.INDEXED_INCLUDES, ("common",),
                         "the rule reads common.wgsl's Material struct and mat_* helpers")
        indexed = _install_loader_stand_in().read_arp_source(
            stage.INDEXED_SHADER, stage.INDEXED_INCLUDES)
        for token in ("@group(1) @binding(0) var<uniform> Frame: FrameUniform;",
                      "@group(2) @binding(0) var MapSampler: sampler;",
                      "@group(2) @binding(3) var<storage, read> Mat: Material;",
                      "ARP_FLAG_VOXEL", "mat_has_base_color_map", "mat_alpha_clip",
                      "Frame.alpha_clip", "Mat.base_color.a", "textureSampleLevel",
                      "discard"):
            self.assertIn(token, indexed,
                          "the assembled indexed module lost %r" % token)
        # The compiled form only: the prose documents the rule, the gate below is on it.
        code = _code("arp_mesh_indexed.wgsl")
        self.assertIn("discard", code)
        self.assertIn("textureSampleLevel", code)
        # The uv the rule samples is a real attribute of the merged record stream, slot 4
        # at offset 64 of the 128 byte record, interpolated by the fixed-function fetch.
        attributes = raster_module.INDEXED_VERTEX_STATE["attributes"]
        self.assertEqual(attributes[0],
                         {"format": "float32x4", "offset": 0, "shader_location": 0})
        self.assertIn({"format": "float32x2", "offset": 64, "shader_location": 1},
                      attributes)
        # And the shipped raster stays as it was: the non indexed form has no rule, and
        # its file must not quietly grow one (its text case below pins the absence).
        shipped = _code("arp_mesh.wgsl")
        self.assertNotIn("textureSampleLevel", shipped)
        self.assertNotIn("discard", shipped)

    # ------------------------------------------------------------- the feature gate
    def test_a_device_that_did_not_ask_builds_exactly_the_shipped_three(self):
        # type: () -> None
        """No feature, no new object: the inertness the byte identity gate depends on."""
        built, ops, stats, notes = self._stage(_CullDevice(), self._ROWS)
        self.assertEqual(notes, [], notes)
        self.assertEqual([p.descriptor["label"] for p in built],
                         ["arp-visibility-mesh-back", "arp-visibility-mesh-none",
                          "arp-visibility-voxel-back"],
                         "a device without primitive-index built something new")
        self.assertEqual([name for name, _ in ops if name in ("draw", "draw_indexed")],
                         ["draw"] * len(self._ROWS), ops)
        self.assertNotIn("index_slots", stats)
        self.assertNotIn("indexed_pipelines", stats)
        self.assertEqual(stats["vertex_slots"],
                         sum(row.index_count for row in self._ROWS), stats)

    def test_a_device_that_asked_still_builds_the_shipped_three(self):
        # type: () -> None
        """The fallback is compiled first, because a driver can change its mind mid build."""
        built, _ops, _stats, notes = self._stage(_FeatureDevice(), self._ROWS)
        self.assertEqual(notes, [], notes)
        labels = [p.descriptor["label"] for p in built]
        for label in ("arp-visibility-mesh-back", "arp-visibility-mesh-none",
                      "arp-visibility-voxel-back"):
            self.assertIn(label, labels, labels)
        self.assertEqual(len([label for label in labels if "indexed" in label]), 3, labels)

    def test_an_indexed_pipeline_binds_the_merged_streams_as_buffers(self):
        # type: () -> None
        """Stride 128, one float32x4 at offset 0, and the same cull table as the shipped one.

        The vertex state is the only thing that differs from the shipped descriptor: the
        merged record reaches the stage as an attribute instead of being read out of a
        storage array, and the merged index list reaches the fetch as an index buffer.
        """
        built, _ops, _stats, notes = self._stage(_FeatureDevice(), self._ROWS)
        self.assertEqual(notes, [], notes)
        indexed = [p.descriptor for p in built if "indexed" in p.descriptor["label"]]
        shipped = [p.descriptor for p in built if "indexed" not in p.descriptor["label"]]
        self.assertEqual(len(indexed), len(shipped),
                         "the indexed table does not cover the variants the rows name")
        for descriptor in indexed:
            self.assertEqual(descriptor["vertex"]["buffers"],
                             [dict(raster_module.INDEXED_VERTEX_STATE)],
                             descriptor["label"])
            self.assertEqual(descriptor["vertex"]["buffers"][0]["array_stride"], 128)
            self.assertEqual(descriptor["fragment"]["entry_point"], "fs_indexed")
            self.assertEqual(descriptor["depth_stencil"]["depth_compare"],
                             wgpu.CompareFunction.less)
            self.assertEqual(descriptor["multisample"]["count"], 1)
            self.assertEqual(descriptor["vertex"]["entry_point"][-len("indexed"):], "indexed")
        # Same rows, same variants, same cull answer, whatever the entry point is called.
        self.assertEqual([d["primitive"]["cull_mode"] for d in indexed],
                         [d["primitive"]["cull_mode"] for d in shipped])

    def test_an_indexed_draw_carries_the_merged_offsets(self):
        # type: () -> None
        """``draw_indexed(count, 1, index_base, vertex_base, 0)``, once per row.

        ``index_base`` is where the row's range sits in the merged list, which is what
        ``ArpDraw.prim_base = index_base / 3`` already says, and ``vertex_base`` turns the
        geometry local index values back into merged record offsets -- the rule
        ``shadow._draw_range`` encodes for these same two buffers. Get either one wrong and
        the id the raster writes names a triangle the shading pass will not rebuild.
        """
        built, ops, stats, notes = self._stage(_FeatureDevice(), self._ROWS)
        self.assertEqual(notes, [], notes)
        binds = [args for name, args in ops if name == "set_vertex_buffer"]
        indices = [args for name, args in ops if name == "set_index_buffer"]
        self.assertEqual(len(binds), 1, "the merged streams are bound per row")
        self.assertEqual(len(indices), 1)
        draws = [args for name, args in ops if name == "draw_indexed"]
        self.assertEqual(len(draws), len(self._ROWS), ops)
        for args, row in zip(draws, self._ROWS):
            self.assertEqual(args, (row.index_count, 1, row.index_base, row.vertex_base, 0),
                             "%r for a row at index_base %d vertex_base %d" % (
                                 args, row.index_base, row.vertex_base))
        self.assertNotIn("draw", [name for name, _ in ops])
        self.assertEqual(stats["index_slots"],
                         sum(row.index_count for row in self._ROWS), stats)
        self.assertEqual(stats["primitives"], stats["index_slots"] // 3, stats)

    def test_a_voxel_row_costs_eight_records_and_not_thirty_six_slots(self):
        # type: () -> None
        """The whole point: one box, 36 index slots, 8 vertex invocations.

        ``voxel._BOX_TRIANGLES`` stages twelve counter clockwise triangles per box out of
        eight corners, so a voxel row's range spans ``index_count / 36 * 8`` records however
        the order goes. The shipped form asks the vertex stage for 36 of them.
        """
        _built, _ops, stats, notes = self._stage(_FeatureDevice(), self._ROWS)
        self.assertEqual(notes, [], notes)
        voxel = raster_module.ARP_FLAG_VOXEL
        want = sum((row.index_count // 36) * 8 if row.flags & voxel else row.index_count
                   for row in self._ROWS)
        self.assertEqual(stats["vertex_records"], want, stats)
        self.assertEqual(stats["index_slots"], 36 + 36 + 108, stats)
        self.assertLess(stats["vertex_records"], stats["index_slots"])
        self.assertNotIn("vertex_slots", stats,
                         "an indexed frame counted both ways: %r" % (stats,))

    def test_a_refused_indexed_descriptor_keeps_the_shipped_draw(self):
        # type: () -> None
        """A driver that changes its mind costs the fast path, not the frame.

        ``_disable_indexed`` is the only place a build failure may land: a stage that latched
        down here would drop the visibility plane and turn every pixel into sky.
        """
        built, ops, stats, notes = self._stage(
            _FeatureDevice(indexed_refusal=RuntimeError), self._ROWS)
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("indexed visibility disabled, non indexed draw kept", notes[0])
        self.assertNotIn("draw_indexed", [name for name, _ in ops])
        self.assertEqual([name for name, _ in ops if name == "draw"],
                         [name for name, _ in ops if name in ("draw", "draw_indexed")])
        self.assertTrue(stats["active"], stats)
        self.assertEqual(stats["vertex_slots"],
                         sum(row.index_count for row in self._ROWS), stats)
        self.assertNotIn("indexed_pipelines", stats)
        self.assertNotIn("primitive_index", stats)
        self.assertEqual([p.descriptor["label"] for p in built],
                         [p.descriptor["label"] for p in built if "indexed" not in
                          p.descriptor["label"]])

    def test_a_frame_without_a_group_to_bind_keeps_the_shipped_draw(self):
        # type: () -> None
        """``_bind_merged`` is a guard, and a guard has to be reachable.

        The shipped path cannot get here -- ``_build_resources`` refuses a draw set with no
        ``vertex_buffer`` long before the pass opens -- so the one way to see the branch is
        to hand a stage whose indexed bind group was never built the pass it would have
        used. Falling back to the non indexed draw is the whole point of returning False
        instead of raising: a frame that loses the fast path must not lose the tree.
        """
        device = _FeatureDevice()
        built, ops, stats, notes = self._stage(device, self._ROWS)
        self.assertEqual(notes, [], notes)
        self.assertIn("draw_indexed", [name for name, _ in ops], ops)
        stage = raster_module.ArpVisibilityStage(device)
        draws = _CullDrawSet(())
        draws.records = tuple(self._ROWS)
        draws.vertex_buffer = _CpuBuffer(1 << 16, 0)
        draws.index_buffer = _CpuBuffer(1 << 16, 0)
        render_pass = _CpuRenderPass(device.bound)
        try:
            stage._ensure_indexed()
            stage._indexed_group0 = None
            self.assertFalse(stage._bind_merged(render_pass, draws))
            self.assertIn("no merged vertex and index buffer to bind",
                          " ".join(stage.notes()), stage.notes())
        finally:
            stage.dispose()

    #: Three rows: two boxes' worth of voxel range and one mesh range, at distinct offsets.
    _ROWS = (
        _Record(index_count=36, voxel=True, index_base=0, vertex_base=0),
        _Record(index_count=36, voxel=True, two_sided=True, index_base=36, vertex_base=8),
        _Record(index_count=108, voxel=False, index_base=72, vertex_base=16),
    )


# ---------------------------------------------------------------------------
# The sub texel cell cull: the rows it takes over, and what it encodes for them
# ---------------------------------------------------------------------------

class ArpVisibilityCellTest(unittest.TestCase):
    """``vis.cells``: the box cull, the one indirect draw, and what the other two give up.

    The span is linear in the index slots SUBMITTED and barely moves with resolution, so the only
    lever on that millisecond is submitting fewer primitives. The primitives worth not submitting
    are the boxes that cannot reach a sample: project a box's eight corners, take their screen
    bounds, and ask whether an integer sample centre of the single sample ``rgba32uint`` target
    lies inside. Measured on the live asset, 1280x720, tier D leaves, the shipped camera fit
    pose, certified 9 sample runs on the build that carries this file: with the switch off the
    voxel arm's visibility pass costs 2.111 ms and the whole frame 3.213 ms; with it on, 1.102 ms
    of cull plus 0.369 ms of raster and 2.597 ms of frame -- OVER the owner's 2.5 ms ARP-on bar.
    The pinned acceptance grid (``tools/gpu_frame_time.py --acceptance --arp on``, 15 frames per
    cell) reads the same cell at 2.429 ms, so the switch-on voxel cell straddles the bar within
    run variance instead of clearing it. The cull keeps 793,806 of the 2,336,559 boxes offered
    across 292 rows -- the GPU's own instance count, read back from the draw arguments by
    ``tools/cell_survivors.py``. The 91.6% survivor share an earlier cut of this docstring quoted
    was never reproduced and did not divide by the slot counts it was quoted beside, so it is
    gone; the 2.0654 ms switch-on frame an intermediate read quoted is not reproducible on this
    build either, and ``cell_boxes`` is what the stage reports.

    What this class does NOT hold is the byte claim. The reference frame with the cull on differs
    from itself at the same camera by 7 to 23 texels, and from the cull off by 16 to 29, while the
    cull off differs from itself by none -- see the ``vis.cells`` description in ``params.py``.
    ``test_frame_is_byte_identical_when_rendered_twice`` below is a three box analytic scene, which
    has no coplanar pair dense enough to show the ordering effect, so passing it is not evidence
    that the form is result preserving on a bake.

    These cases hold the shape of the lever on a machine that compiles nothing: which rows are
    eligible, that an eligible row leaves the other two rasters instead of being drawn twice,
    that the dispatch is ordered ahead of the draw that reads its list, that the only per frame
    write is the one the GPU does, and that a device refusing any part of it goes back to the
    frame that used to render. Whether a dropped box really wrote nothing is a bytes question, and
    it is the two device cases at the end of ``ArpVisibilityGpuTest``.
    """

    #: Three rows: a three box run, a single box, and one mesh range the cull must not touch.
    #: ``first_index`` is 0 on both box rows because that is what a payload copied whole reports.
    _ROWS = (
        _Record(index_count=108, voxel=True, index_base=0, vertex_base=0, first_index=0),
        _Record(index_count=36, voxel=True, two_sided=True, index_base=108,
                vertex_base=24, first_index=0),
        _Record(index_count=108, voxel=False, index_base=36, vertex_base=32),
    )

    def setUp(self):
        # type: () -> None
        _install_loader_stand_in().clear_cache()

    def tearDown(self):
        # type: () -> None
        _install_loader_stand_in().clear_cache()

    def _stage(self, device, records, cells=True, times=1):
        # type: (object, tuple, bool, int) -> tuple
        """(ops, stats, notes, stage) for ``records`` drawn on ``device``, ``times`` frames.

        The stage is handed back alive and disposed by ``addCleanup``, because half of these
        cases are about the buffers it is holding: their sizes, their usage masks and what was
        written into them, which is the part of an indirect draw a host can still vouch for.

        ``times`` is why the per frame write question can be asked at all. Two frames of one
        unchanged draw set must not re-name the argument block from the host -- a CPU write to
        the lane a still in flight frame is incrementing is a race the queue cannot see -- so the
        second frame has to leave the buffers alone.
        """
        draws = _CullDrawSet(())
        draws.records = tuple(records)
        draws.vertex_buffer = _CpuBuffer(1 << 16, 0)
        draws.index_buffer = _CpuBuffer(1 << 16, 0)
        state = _state(**{"vis.cells": cells})
        ctx = _Context(
            camera=_camera_block(), params=_params_block(state), shadow=_shadow_block(),
            state=state, draws=draws,
            scene_aabb=((-HALF, -HALF, 0.0), (HALF, HALF, 0.0)),
            scene_radius=1.4142135, frame_group=_CpuStub("frame_group"),
            targets=_CullTargets())
        stage = raster_module.ArpVisibilityStage(device)
        self.addCleanup(stage.dispose)
        stage.ensure(ctx)
        encoder = device.create_command_encoder(label="arp-cpu")
        for _ in range(times):
            stage.encode(encoder, ctx, ctx.targets)
        return list(encoder.ops), stage.stats(), stage.notes(), stage

    # ------------------------------------------------------------------ eligibility
    def test_only_a_run_of_whole_boxes_is_offered(self):
        # type: () -> None
        """The three structural answers, each one a shape the cull would walk wrong.

        A mesh payload's corner records are shared between its triangles however its builder
        chose, so ``cell * 8`` names nothing for a mesh row and the cull would be deciding
        visibility from geometry it cannot see. A range that does not divide by 36 has a tail
        whose remaining slots belong to the next box's records, and a range that does not START
        on a box would read a neighbour's corners through
        ``vertex_base + (first_box + cell) * 8`` and be culled on a lie about where it is.
        """
        cell_range = raster_module.ArpVisibilityStage._cell_range
        self.assertEqual(cell_range(_Record(index_count=108, voxel=True)), (3, 0))
        self.assertEqual(cell_range(_Record(index_count=36, voxel=True, two_sided=True,
                                           first_index=36)), (1, 1))
        self.assertEqual(cell_range(_Record(index_count=36, voxel=False)), (0, 0),
                         "a mesh row was offered to a cull that reads boxes")
        self.assertEqual(cell_range(_Record(index_count=54, voxel=True)), (0, 0),
                         "a range of 1.5 boxes was offered")
        self.assertEqual(cell_range(_Record(index_count=36, voxel=True, first_index=12)),
                         (0, 0), "a range starting mid box was offered")
        self.assertEqual(cell_range(_Record(index_count=0, voxel=True)), (0, 0))

    def test_the_numbers_the_two_new_files_index_with_are_one_number(self):
        # type: () -> None
        """``raster.py``, both new WGSL files and the box builder agree, or the ids are wrong.

        The raster half computes a primitive id as ``prim_base + cell * ARP_TRIS_PER_BOX +
        slot / 3u`` and reads a corner record at ``vertex_base + (first_cell + cell) *
        ARP_CORNERS_PER_BOX``; the dispatch half walks the same box by the same numbers. If any of
        them drifts from ``voxel.voxel_boxes`` -- the builder this lane may not change -- the
        shading pass rebuilds a triangle the rasteriser never covered.
        """
        from atreeviewer.render import voxel as voxel_module
        cells = _source("arp_vis_cells.wgsl")
        cull = _source("arp_vis_cull.wgsl")
        # The three constants both files declare, and the value each has to carry.
        for name, value in (("ARP_INDICES_PER_BOX", raster_module.CELL_INDICES),
                            ("ARP_PARAM_VEC4S", 8),
                            ("ARP_VERTEX_VEC4S", 8)):
            for text, where in ((cells, "arp_vis_cells.wgsl"), (cull, "arp_vis_cull.wgsl")):
                found = re.search(r"const\s+%s\s*:\s*u32\s*=\s*(\d+)u;" % name, text)
                self.assertIsNotNone(found, "%s declares no %s" % (where, name))
                self.assertEqual(int(found.group(1)), value,
                                 "%s in %s is %s, raster.py says %d"
                                 % (name, where, found.group(1), value))
        # The two that belong to one side of the pair only: the face arithmetic is the raster's,
        # the block width is the dispatch's.
        self.assertEqual(
            int(re.search(r"const\s+ARP_TRIS_PER_BOX\s*:\s*u32\s*=\s*(\d+)u;",
                          cells).group(1)), raster_module.CELL_TRIANGLES)
        self.assertEqual(
            int(re.search(r"const\s+ARP_CULL_BLOCK\s*:\s*u32\s*=\s*(\d+)u;",
                          cull).group(1)), raster_module.CULL_BLOCK)
        self.assertEqual(
            int(re.search(r"const\s+ARP_CORNERS_PER_BOX\s*:\s*u32\s*=\s*(\d+)u;",
                          cull).group(1)), raster_module.CELL_CORNERS)
        # dev5d: the scan dispatch's width is one number in the host and the shader too --
        # 256, the device's maxComputeInvocationsPerWorkgroup, and not the 64 the first cut
        # inherited from CULL_BLOCK.
        self.assertEqual(
            int(re.search(r"const\s+ARP_SCAN_BLOCK\s*:\s*u32\s*=\s*(\d+)u;",
                          cull).group(1)), raster_module.SCAN_BLOCK)
        self.assertEqual(raster_module.SCAN_BLOCK, 256)
        self.assertEqual(raster_module.CELL_INDICES, voxel_module.INDICES_PER_VOXEL)
        self.assertEqual(raster_module.CELL_TRIANGLES * 3, voxel_module.INDICES_PER_VOXEL)
        self.assertEqual(raster_module.CELL_CORNERS, voxel_module.VERTS_PER_VOXEL)
        # The struct lanes, because the host side packing is positional.
        cull_code = _code("arp_vis_cull.wgsl")
        self.assertEqual(_struct_fields(cull_code, "ArpCellRow"),
                         [("row", "u32"), ("cells", "u32"), ("first_cell", "u32"),
                          ("block", "u32")])
        self.assertEqual(raster_module.CELL_ROW_BYTES, 4 * 4)
        self.assertEqual(raster_module.CELL_RECORD_BYTES, 2 * 4)
        self.assertEqual(raster_module.CELL_ARGS_BYTES, 4 * 4)
        # The draw arguments are plain u32 and the count lane is the bases dispatch's output
        # rather than an atomic the scheduler races on: the packed list is a function of the
        # table order alone, which is what makes the form reproducible.
        self.assertIn("args: array<u32, 4>", cull_code)
        self.assertNotIn("atomic", cull_code,
                         "the cull module still holds an atomic, so its output order is not "
                         "a function of the table")
        # The draw arguments and the survivor list are TWO buffers, bound whole: a storage
        # binding with an offset has to respect min_storage_buffer_offset_alignment (measured,
        # 32 bytes on the reference card) and the list would start 16 bytes into a shared one.
        self.assertNotIn("cells: array<vec2<u32>>", cull_code)
        self.assertIn("arp_list: array<vec2<u32>>", cull_code)
        self.assertIn("arp_args: array<u32, 4>", cull_code)
        # The three dispatches are all present and in one module: the corner test, the
        # exclusive prefix that turns its per block counts into bases, and the gather.
        for entry in ("cs_cell_cull", "cs_cell_bases", "cs_cell_compact"):
            self.assertIn("fn %s(" % entry, cull_code,
                          "%s is missing, so the compaction cannot be table ordered" % entry)
        # The instance list the raster reads is the same vec2 the dispatch wrote, at the same
        # binding width, and the draw template is one box of 36 vertex slots.
        self.assertIn("arp_cells: array<vec2<u32>>", _code("arp_vis_cells.wgsl"))

    def test_the_two_new_files_use_builtins_the_compiler_has(self):
        # type: () -> None
        """Every ``@builtin`` in the cell pair is a name naga resolves.

        This is the hole the first cut of the cull fell into and no test caught: WGSL has
        ``workgroup_id`` and ``local_invocation_id``, and ``workgroup_index`` and ``local_index``
        are both draft names that were struck from the spec. naga rejects them at
        ``create_shader_module``, ``_ensure_cells`` latches the refusal off, and the feature
        reports itself as a saving while it never ran -- which every host side ledger in this
        class would happily have kept asserting against a form that was not being drawn.
        """
        known = {"position", "vertex_index", "instance_index", "builtin_vertex_index",
                 "builtin_instance_index", "front_or_back", "sample_index", "sample_id",
                 "frag_depth", "point_size", "primitive_index", "workgroup_id",
                 "local_invocation_id", "local_invocation_index", "global_invocation_id",
                 "num_workgroups"}
        for name in ("arp_vis_cull.wgsl", "arp_vis_cells.wgsl"):
            used = set(re.findall(r"@builtin\((\w+)\)", _code(name)))
            self.assertTrue(used, "%s declares no builtin at all" % name)
            self.assertEqual(used - known, set(),
                             "%s asks the compiler for a builtin it does not have" % name)

    def test_the_shared_lines_are_still_verbatim_copies(self):
        # type: () -> None
        """The cell raster reads the merged streams through the shipped raster's own bindings.

        SPEC 14 makes a file that declares bindings an entry file and the loader refuses to
        include one, so ``arp_vis_cells.wgsl`` copies ``arp_mesh.wgsl``'s group 0 and group 3
        declarations, the two stride constants and ``arp_row_transform``. This is the same pin the
        indexed file is held to, and for the same reason: a drifted transform is a tree drawn in
        two places.
        """
        shipped = _source("arp_mesh.wgsl")
        cells = _source("arp_vis_cells.wgsl")
        for line in ("@group(0) @binding(0) var<uniform> arp_camera: ArpCamera;",
                     "@group(0) @binding(4) var<storage, read> arp_draws: array<ArpDraw>;",
                     "@group(3) @binding(0) var<storage, read> arp_draw_params: "
                     "array<vec4<f32>>;",
                     "@group(3) @binding(1) var<storage, read> arp_indices: array<u32>;",
                     "@group(3) @binding(2) var<storage, read> arp_vertices: array<vec4<f32>>;",
                     "const ARP_PARAM_VEC4S: u32 = 8u;",
                     "const ARP_VERTEX_VEC4S: u32 = 8u;"):
            self.assertIn(line, shipped, "%s is not in arp_mesh.wgsl any more" % line)
            self.assertIn(line, cells, "%s is not copied into arp_vis_cells.wgsl" % line)
        pattern = re.compile(r"fn arp_row_transform\(params_row: u32\)[\s\S]*?\n\}")
        head = pattern.search(shipped)
        tail = pattern.search(cells)
        self.assertIsNotNone(head)
        self.assertIsNotNone(tail, "arp_vis_cells.wgsl has no arp_row_transform to pin")
        self.assertEqual(head.group(0), tail.group(0),
                         "the cell raster's arp_row_transform has drifted from arp_mesh's")
        # The dispatch half projects with its own copy of the same matrix assembly, and the two
        # must still name the same stride.
        cull = _source("arp_vis_cull.wgsl")
        self.assertIn("const ARP_PARAM_VEC4S: u32 = 8u;", cull)
        self.assertIn("arp_cull_params[base + 3u]", cull)

    def test_the_cull_keeps_every_box_it_cannot_reason_about(self):
        # type: () -> None
        """The predicate may only drop what provably writes nothing, so doubt means drawing.

        Four doubts, all resolved towards the raster: a corner on the far side of the eye plane
        (``clip.w`` not above the guard), a box whose projected depth leaves the ``[0, 1]``
        window, a corner that came out non finite, and a corner pair that does not differ
        positively on all three axes -- which is how a payload that laid its eight records out in
        some other order shows up. The last one is the guard against the only geometric assumption
        this form makes, that record ``i * 8 + 0`` and record ``i * 8 + 6`` are the diagonally
        opposite corners of the cube (``voxel._CORNER_SIGNS``).
        """
        cull = _code("arp_vis_cull.wgsl")
        self.assertIn("if (!(clip.w > 1.0e-6)) {", cull)
        self.assertIn("if (ndc.z < -1.0 || ndc.z > 1.0) {", cull)
        self.assertIn("if (!(tx > -1.0e30 && tx < 1.0e30 && ty > -1.0e30 && ty < 1.0e30)) {",
                      cull)
        self.assertIn("if (span.x > 0.0 && span.y > 0.0 && span.z > 0.0) {", cull)
        self.assertIn("var alive: u32 = 1u;", cull)
        # Each of the three keeps returns true, the keep answer, and not false.
        for guard in ("if (!(clip.w > 1.0e-6)) {", "if (ndc.z < -1.0 || ndc.z > 1.0) {",
                      "if (!(tx > -1.0e30 && tx < 1.0e30 && ty > -1.0e30 && ty < 1.0e30)) {"):
            body = cull[cull.index(guard) + len(guard):].splitlines()[1]
            self.assertIn("return true;", body, "%s does not keep the box: %s" % (guard, body))
        # The sample lattice is what makes the test conservative in the right direction: bounds
        # [x0, x1] hold a centre i + 0.5 exactly when ceil(x0 - 0.5) <= floor(x1 - 0.5).
        self.assertIn("ceil(x0 - 0.5)", cull)
        self.assertIn("floor(x1 - 0.5)", cull)

    # ---------------------------------------------------------------- the encoded frame
    def test_the_box_rows_leave_the_other_rasters_and_the_mesh_row_stays(self):
        # type: () -> None
        """One indirect call for both box rows, and the mesh row still drawn by its group.

        A row that is drawn twice is not wrong in the bytes -- the same box, the same depth -- but
        it makes ``draws`` a lie and doubles the cost the form exists to avoid, so the skip is
        asserted against what the pass was actually told. The mesh row has to survive the deal:
        ``vis.cells`` is a box cull, and a frame that lost its mesh rows to it would be the
        picture change the bar forbids.
        """
        device = _FeatureDevice()
        ops, stats, notes, _stage = self._stage(device, self._ROWS, times=1)
        self.assertEqual(notes, [], notes)
        names = [name for name, _ in ops]
        self.assertEqual(names.count("draw_indirect"), 1, ops)
        self.assertEqual(names.count("draw_indexed"), 1, ops)
        self.assertEqual(names.count("draw"), 0, ops)
        self.assertEqual(stats["draws"], 3, stats)
        self.assertEqual(stats["draw_calls"], 2, stats)
        self.assertEqual(stats["cell_rows"], 2, stats)
        self.assertEqual(stats["cell_boxes"], 4, stats)
        self.assertEqual(stats["instances"], 1, stats)
        # The liveness counter the clear-before-encode guard added: three dispatch calls for
        # one cull frame -- cull, bases, gather. A counter that exists so a liveness check can
        # require it to move has to be REQUIRED to move somewhere, or it is a note again, and
        # a note is how the first cut's dead cull stayed green.
        self.assertEqual(stats["cell_dispatches"], 3, stats)

    def test_the_dispatch_counter_moves_with_the_frames_the_cull_ran_in(self):
        # type: () -> None
        """Two cull frames, six dispatch calls -- and the off state pins the counter at absent.

        The dead code this stage shipped once latched itself off and appended a note, which is
        not an assertion, so every ledger stayed green about a raster no device ever drew. The
        counter ``_encode_cull`` adds three to per run exists precisely so a check like this can
        ask whether the cull executed for the state under test; a drop between encode and submit
        still cannot be seen from the host, but a latch-off can: it shows up as the counter not
        moving at all.
        """
        device = _FeatureDevice()
        _ops, stats, notes, _stage = self._stage(device, self._ROWS, times=2)
        self.assertEqual(notes, [], notes)
        self.assertEqual(stats["cell_dispatches"], 6, stats)
        self.assertEqual(stats["cell_calls"], 2, stats)

    def test_the_dispatch_is_ordered_ahead_of_the_draw_that_reads_its_list(self):
        # type: () -> None
        """Pass order in one encoder is the only synchronisation the instance list needs."""
        ops, _stats, notes, stage = self._stage(_FeatureDevice(), self._ROWS, times=1)
        self.assertEqual(notes, [], notes)
        names = [name for name, _ in ops]
        self.assertLess(names.index("clear_buffer"), names.index("dispatch_workgroups"), ops)
        self.assertLess(names.index("dispatch_workgroups"), names.index("end_compute_pass"), ops)
        self.assertLess(names.index("end_compute_pass"), names.index("draw_indirect"), ops)
        dispatch = [args for name, args in ops if name == "dispatch_workgroups"]
        # Three dispatches, the deterministic compaction: the corner test over one workgroup
        # per row per 64 box block (two rows, the longest three boxes), then the single
        # workgroup exclusive prefix over the per block counts, then the same gather grid as
        # the cull packing the staging into the list. All inside ONE pass, before the draw.
        self.assertEqual(dispatch, [(2, 1, 1), (1, 1, 1), (2, 1, 1)], ops)
        # The indirect draw reads the 16 byte argument buffer, byte 0 -- the buffer whose
        # lane 1 the scan dispatch wrote, and not the list buffer the raster binds.
        indirect = [args for name, args in ops if name == "draw_indirect"]
        self.assertEqual(len(indirect), 1, ops)
        self.assertIs(indirect[0][0], stage._cell_args_buffer, ops)
        self.assertEqual(indirect[0][1], 0, ops)

    def test_the_host_touches_the_instance_count_lane_on_the_gpu_and_once(self):
        # type: () -> None
        """Lanes 0, 2 and 3 belong to the draw set; lane 1 belongs to the frame and to the GPU.

        The reset has to be a ``clear_buffer`` inside the encoder and not a host write. A per
        frame 16 byte write would land on the lane a frame still in flight is incrementing, and
        the failure mode is silent: a lost reset leaves the count from last frame in place, the
        draw submits stale boxes, and the picture is wrong rather than slow.
        """
        device = _FeatureDevice()
        ops, _stats, notes, stage = self._stage(device, self._ROWS, times=2)
        self.assertEqual(notes, [], notes)
        args_buf = stage._cell_args_buffer
        rows = stage._cell_rows_buffer
        self.assertIsNotNone(args_buf)
        self.assertIsNotNone(rows)
        clears = [args for name, args in ops if name == "clear_buffer"]
        self.assertEqual(len(clears), 2, "one reset per frame: %s" % (clears,))
        for args in clears:
            self.assertIs(args[0], args_buf)
            # Bytes [4, 8): lane 1 of the argument block, and no other lane.
            self.assertEqual(args[1:], (4, 4), args)
        writes = [entry for entry in device.writes if entry[0] is args_buf]
        self.assertEqual(len(writes), 1, "the argument block was rewritten per frame: %s"
                         % (writes,))
        self.assertEqual(writes[0][2], struct.pack("<4I", raster_module.CELL_INDICES, 0, 0, 0))
        table = [entry for entry in device.writes if entry[0] is rows]
        self.assertEqual(len(table), 1, table)
        # (row, cells, first_cell, block): dev5d's per block table -- one record per block of
        # 64 boxes a row owns, and the fourth lane is WHICH block of its row this record is,
        # 0 for both records here (one block each). The dispatch's ``cell`` is
        # ``block * CULL_BLOCK + lane`` and the 1D grid is the table itself, so the host's
        # record count and the shader's arithmetic are one function again.
        self.assertEqual(table[0][2], struct.pack(
            "<8I", 0, 3, 0, 0, 1, 1, 0, 0), "the ArpCellRow table is not (row, cells, first, "
            "block)")

    def test_the_buffers_are_sized_for_every_box_surviving(self):
        # type: () -> None
        """Worst case capacity, so no dispatch can overrun a list the host cannot count.

        The instance count lives on the GPU and is never read back, so the list has to be long
        enough whatever it decides. ``INDIRECT`` on the arguments buffer is what lets the draw
        read its arguments out of the block the scan dispatch computed, and the arguments and
        the list are two buffers because a storage binding with an offset answers to the
        device's ``min_storage_buffer_offset_alignment`` -- measured, 32 -- and the list would
        start 16 bytes into a shared one. Whole buffers, whole bindings, no alignment trap.
        """
        device = _FeatureDevice()
        _ops, _stats, notes, stage = self._stage(device, self._ROWS)
        self.assertEqual(notes, [], notes)
        args_buf = stage._cell_args_buffer
        list_buf = stage._cell_list_buffer
        rows = stage._cell_rows_buffer
        self.assertEqual(args_buf.size, raster_module.CELL_ARGS_BYTES)
        self.assertEqual(list_buf.size, raster_module.CELL_RECORD_BYTES * 4)
        self.assertEqual(rows.size, raster_module.CELL_ROW_BYTES * 2)
        indirect = int(wgpu.BufferUsage.INDIRECT)
        self.assertEqual(args_buf.usage & indirect, indirect, args_buf.usage)
        self.assertEqual(args_buf.usage & int(wgpu.BufferUsage.STORAGE),
                         int(wgpu.BufferUsage.STORAGE))
        self.assertFalse(list_buf.usage & indirect, "the list is read, never drawn from")
        self.assertFalse(rows.usage & indirect, "the row table is read, never drawn from")
        # The two per block arrays the deterministic compaction needs, sized for the same
        # worst case: one u32 count and one u32 base per block (two rows, one block each,
        # four blocks here), and one staged vec2 per lane of every block.
        blocks = stage._cell_grid[0] * stage._cell_grid[1]
        self.assertEqual(blocks, 2, stage._cell_grid)
        self.assertEqual(stage._cell_counts_buffer.size, 4 * blocks)
        self.assertEqual(stage._cell_bases_buffer.size, 4 * blocks)
        self.assertEqual(stage._cell_scratch_buffer.size,
                         raster_module.CULL_BLOCK * raster_module.CELL_RECORD_BYTES * blocks)

    def test_the_cell_raster_binds_the_list_whole_and_the_args_never_reach_it(self):
        # type: () -> None
        """Binding 7 of the cell raster is the LIST buffer, and the args are another buffer.

        The first cut of this form bound ONE stream buffer with the list at byte 16 behind the
        ``draw_indirect`` argument block -- a bind group the reference card refused outright,
        a storage offset having to respect ``min_storage_buffer_offset_alignment`` (measured,
        32). The cut before that bound the shared buffer WHOLE, which handed the shader the
        argument block as ``arp_cells[0]`` -- row 36 of the table, read as corner records at
        the head of the merged stream -- while the real last survivor fell off the end of what
        is drawn: every index the raster computes is one list slot off. That is the over-cull,
        whole and entire: the reference frame lost 1,297 texels of its leaf material range
        while every counter said all five staged boxes were submitted, and the recorder that
        could not see a bind group entry asserted none of it. The arguments and the list are
        two buffers now and every binding is whole, so neither failure is expressible; the
        recorder now keeps the entries, and this pin is what holds the shape. The cull group
        and the scan group are pinned in the same breath: the cull dispatch takes the per
        block counts and the staging, and the scan and gather dispatches take both plus the
        bases the scan writes, the args block it computes, and the list it fills.
        """
        device = _FeatureDevice()
        _ops, _stats, notes, stage = self._stage(device, self._ROWS)
        self.assertEqual(notes, [], notes)
        by_label = dict((g.descriptor["label"], g) for g in device.bind_groups)
        cells_group = by_label["arp-visibility-g0-cells-group"].descriptor
        entry = [e for e in cells_group["entries"] if e["binding"] == 7][0]
        # A plain buffer object, not a buffer/offset/size mapping: the binding is WHOLE.
        self.assertIs(entry["resource"], stage._cell_list_buffer,
                      "binding 7 is not the whole list buffer: an offset here is the "
                      "alignment trap, byte 0 of a shared buffer is the aliasing trap")
        cull_group = by_label["arp-visibility-cull-group"].descriptor
        bound = dict((e["binding"], e["resource"]) for e in cull_group["entries"])
        self.assertIs(bound[5], stage._cell_counts_buffer)
        self.assertIs(bound[6], stage._cell_scratch_buffer)
        scan_group = by_label["arp-visibility-cell-scan-group"].descriptor
        bound = dict((e["binding"], e["resource"]) for e in scan_group["entries"])
        self.assertIs(bound[0], stage._cell_counts_buffer)
        self.assertIs(bound[1], stage._cell_bases_buffer)
        self.assertIs(bound[2], stage._cell_scratch_buffer)
        self.assertIs(bound[3], stage._cell_args_buffer)
        self.assertIs(bound[4], stage._cell_rows_buffer)
        self.assertIs(bound[5], stage._cell_list_buffer)
        # And the draw reads the arguments buffer, the one whose lane 1 the scan wrote.
        _ops, _stats, notes, stage = self._stage(_FeatureDevice(), self._ROWS)
        self.assertEqual(notes, [], notes)
        self.assertIsNotNone(stage._cell_args_buffer)

    def test_the_cell_pipeline_is_the_id_store_the_other_two_are(self):
        # type: () -> None
        """Same attachment, same depth state, same single sample, one box of 36 vertices.

        The descriptor is the whole argument that this form writes the same bytes as the two it
        replaces: ``vs_cell_box`` + ``fs_cell``, no vertex buffer (the box template is walked by
        ``vertex_index``), back face culling for a closed box, ``less`` with a depth write, and
        ``multisample count 1`` -- which is what makes the cull's one sample centre per texel
        question true of the attachment it culls against.
        """
        device = _FeatureDevice()
        _ops, _stats, notes, _stage = self._stage(device, self._ROWS)
        self.assertEqual(notes, [], notes)
        cell = [p for p in device.pipelines
                if p.descriptor["label"] == "arp-visibility-cells"]
        self.assertEqual(len(cell), 1, [p.descriptor["label"] for p in device.pipelines])
        descriptor = cell[0].descriptor
        self.assertEqual(descriptor["vertex"]["entry_point"], "vs_cell_box")
        self.assertEqual(descriptor["vertex"]["buffers"], [],
                         "the cell form must not need a vertex buffer; the box is a template")
        self.assertEqual(descriptor["fragment"]["entry_point"], "fs_cell")
        self.assertEqual(descriptor["fragment"]["targets"],
                         [{"format": raster_module.VISIBILITY_FORMAT}])
        self.assertEqual(str(descriptor["primitive"]["cull_mode"]),
                         str(wgpu.CullMode.back))
        self.assertEqual(str(descriptor["primitive"]["front_face"]), str(wgpu.FrontFace.ccw))
        self.assertTrue(descriptor["depth_stencil"]["depth_write_enabled"])
        self.assertEqual(str(descriptor["depth_stencil"]["depth_compare"]),
                         str(wgpu.CompareFunction.less))
        self.assertEqual(descriptor["multisample"]["count"], 1)
        compute = device.compute_pipelines[0].descriptor
        # wgpu-py takes the stage as a mapping under ``compute``, not as two top level
        # keywords; a descriptor built the other way is accepted by no real device.
        self.assertEqual(compute["compute"]["entry_point"], "cs_cell_cull")
        self.assertEqual(compute["label"], "arp-visibility-cull-dispatch")
        # The other two dispatches of the deterministic compaction, in creation order: the
        # exclusive prefix and the gather. Three, and no fourth: a stray entry point here is
        # a pass nobody encoded or a pipeline nobody bound.
        self.assertEqual([p.descriptor["label"] for p in device.compute_pipelines],
                         ["arp-visibility-cull-dispatch", "arp-visibility-cull-bases",
                          "arp-visibility-cull-compact"])
        self.assertEqual(device.compute_pipelines[1].descriptor["compute"]["entry_point"],
                         "cs_cell_bases")
        self.assertEqual(device.compute_pipelines[2].descriptor["compute"]["entry_point"],
                         "cs_cell_compact")

    def test_the_flag_off_leaves_the_frame_exactly_as_it_was(self):
        # type: () -> None
        """``vis.cells`` off is the old frame, byte for byte, not a frame that draws less.

        With the switch off nothing is compiled, nothing is encoded, and all three rows go back to
        the indexed loop -- the same six calls in, the same three out. This is the inertness the
        A/B in ``tools/arp_visual_check.py`` depends on: the comparison has to be between the
        picture and the picture, not between the picture and a half built pass.
        """
        device = _FeatureDevice()
        ops, stats, notes, stage = self._stage(device, self._ROWS, cells=False, times=2)
        self.assertEqual(notes, [], notes)
        names = [name for name, _ in ops]
        for name in ("draw_indirect", "dispatch_workgroups", "clear_buffer",
                     "set_compute_pipeline"):
            self.assertNotIn(name, names, ops)
        self.assertEqual(device.compute_pipelines, [])
        self.assertIsNone(stage._cell_list_buffer)
        self.assertEqual(names.count("draw_indexed"), 6, ops)
        for key in ("cell_rows", "cell_boxes", "cell_dispatches", "cell_calls"):
            self.assertNotIn(key, stats, stats)
        self.assertEqual(stats["draws"], 3, stats)
        self.assertEqual(stats["draw_calls"], 3, stats)

    def test_a_refused_cell_descriptor_keeps_the_indexed_draw(self):
        # type: () -> None
        """A driver that says no to the cull gets the frame that used to render, and a note.

        The box cull is a saving and not a requirement: a refusal must not cost a row. The stage
        stays active, the box rows go back to the loop that draws a whole row per call, and what
        is left is one line in the notes.
        """
        device = _FeatureDevice()
        device.create_compute_pipeline = lambda **kwargs: (_ for _ in ()).throw(
            RuntimeError("refusing the cull descriptor in a test"))
        ops, stats, notes, _stage = self._stage(device, self._ROWS)
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("sub texel cell cull disabled", notes[0])
        names = [name for name, _ in ops]
        self.assertNotIn("draw_indirect", names, ops)
        self.assertIn("draw_indexed", names, ops)
        self.assertEqual(names.count("draw_indexed"), 3, ops)
        self.assertTrue(stats["active"], stats)
        self.assertNotIn("cell_rows", stats, stats)

    def test_a_table_of_no_boxes_builds_no_cull(self):
        # type: () -> None
        """A mesh only arm asks for nothing: no module, no pipeline, no note.

        ``vis.cells`` is on by default, so the mesh arm of the reference asset runs with it on and
        must be untouched by it. That is not a claim about a shader branch -- it is the eligibility
        rule meaning there is never a row to build the form for, which is why a device that cannot
        compile a compute pipeline still draws a mesh arm.
        """
        device = _FeatureDevice()
        rows = (_Record(index_count=108, voxel=False, index_base=0, vertex_base=0),)
        ops, stats, notes, stage = self._stage(device, rows)
        self.assertEqual(notes, [], notes)
        self.assertEqual(device.compute_pipelines, [],
                         "a table with no box row compiled the cull")
        self.assertIsNone(stage._cull_pipeline)
        self.assertEqual([name for name, _ in ops].count("draw_indexed"), 1, ops)
        self.assertNotIn("cell_rows", stats, stats)

    def test_a_box_list_too_large_to_stage_is_refused_out_loud(self):
        # type: () -> None
        """Over the capacity ceiling the rows stay where they are and the notes say so.

        Sizing for the worst case is what makes an overrun impossible, so the ceiling has to have
        an answer rather than an assert: 96 MB of instance list is 12.6 million boxes, and a pile
        past that keeps the grouped indexed raster and one line of explanation.
        """
        device = _FeatureDevice()
        boxes = (raster_module.CELL_CAPACITY_BYTES // raster_module.CELL_RECORD_BYTES) + 1
        rows = (_Record(index_count=raster_module.CELL_INDICES * boxes, voxel=True,
                        index_base=0, vertex_base=0),)
        ops, stats, notes, stage = self._stage(device, rows)
        self.assertEqual(stats["cell_capacity_refused"], boxes, stats)
        self.assertIn("over the", " ".join(notes), notes)
        self.assertIsNone(stage._cell_list_buffer)
        self.assertEqual([name for name, _ in ops].count("draw_indirect"), 0, ops)
        self.assertEqual([name for name, _ in ops].count("draw_indexed"), 1, ops)

    def test_the_abi_lane_follows_the_key(self):
        # type: () -> None
        """``vis.cells`` owns lane 17, which was ``reserved_17``.

        The flag lanes are a table both ``params.py`` and ``arp_abi.wgsl`` state, and the lane is
        read by no shader -- the switch is host side, so an off frame encodes no dispatch rather
        than compiling one that branches. What is pinned here is that the lane is not claimed
        twice and that the struct field name is what the key spells.
        """
        self.assertEqual(dict(arp_params.ARPPARAMS_FLAG_LANES)["vis.cells"], 17)
        reserved = [name for name, _lane in arp_params.ARPPARAMS_FLAG_LANES
                    if name.startswith("reserved_")]
        self.assertEqual(len(reserved), 2, reserved)
        lanes = dict((lane, name) for name, lane in arp_params.ARPPARAMS_FLAG_LANES)
        self.assertEqual(lanes[17], "vis.cells", lanes)
        self.assertTrue(all(name.startswith("reserved_")
                            for lane, name in lanes.items() if lane > 17), lanes)
        # The lane numbers live in the prose, which ``_code`` strips, so the ABI side is
        # read raw and parsed: the whole flag block against the table, not one line of it.
        abi_raw = _source("arp_abi.wgsl")
        abi_lanes = dict((field, int(lane)) for field, lane in re.findall(
            r"^    (\w+): u32, +// (\d+)\s*$", abi_raw, re.M))
        self.assertEqual(abi_lanes, dict(
            (arp_params.wgsl_field(name), lane)
            for name, lane in arp_params.ARPPARAMS_FLAG_LANES)), abi_lanes
        self.assertEqual(abi_lanes["vis_cells"], 17)
        self.assertNotIn("reserved_17", abi_raw)
        self.assertEqual(arp_params.wgsl_field("vis.cells"), "vis_cells")
        self.assertIn("vis.cells", arp_params.ARP_PARAM_NAMES)
        self.assertTrue(arp_params.ARP_GATES["vis.cells"],
                        "a switch nothing gates cannot turn the frame off")
        for gate in arp_params.ARP_GATES["vis.cells"]:
            self.assertTrue(gate.holds(_state(**{"vis.cells": True})),
                            "vis.cells is gated off inside an ARP frame that is on")
            self.assertIn(arp_params.MASTER_KEY,
                          gate.unmet(_state(**{"vis.cells": True, "enable": False})),
                          "vis.cells survives an ARP frame that is off")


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
        """A rgba32uint + depth32float pipeline, and the three variants the flags allow."""
        self.stages[0].ensure(_context())
        stats = self.stages[0].stats()
        self.assertEqual(stats["pipelines"], 3,
                         "mesh single sided, mesh double sided, and one voxel variant: "
                         "a box culls its back faces whatever the material claims")
        self.assertTrue(stats["active"])
        self.assertEqual(stats["stage"], "arp-visibility")
        self.stages[2].ensure(_context())
        self.assertEqual(self.stages[2].stats()["pipelines"], 1)
        self.assertTrue(self.stages[2].stats()["active"],
                        "rgba32uint, depth32float and rgba16float have to coexist")

    @gpu
    def test_shade_loop_binds_a_material_once_per_change(self):
        # type: () -> None
        """Rows that share a material do not share a bind call either.

        ``ArpShadeStage._encode`` walks the whole table once per encode, and group 2 is the
        material, which a run of rows repeats. The loop remembers the last group it pushed and
        the last box it scoped, so three rows of one material and one projected box cost one
        bind and one scissor. Group 0 is the table plus a dynamic scratch lane per row, so it
        is pushed every row and is not part of this claim.

        The counters are the point of the test. A bind call is host work on a frame the card
        is too busy to time honestly, so the only checkable version of "this loop stopped
        pushing" is the number of pushes the encode says it made.
        """
        draws = _make_draw_set(_STATE["device"])
        draws.records = tuple(list(draws.records) * 3)
        draws.counts["draws"] = len(draws.records)
        ctx = _context(draws=draws, state=_state(**{"ground.enable": False}))
        _render_frame(self.stages, ctx, _STATE["targets"])
        stats = self.stages[2].stats()
        self.assertEqual(int(stats["draws"]), 3, stats)
        self.assertEqual(int(stats["bind_sets"]), 1,
                         "three rows of one material cost three material binds")
        self.assertEqual(int(stats["bind_reuses"]), 2, stats)
        self.assertEqual(int(stats["scissor_sets"]), 1,
                         "three rows with the same projected box cost three scissors")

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

        A shader module is the one exception, and the exception is about ownership, not
        about the method that made it. A module from the loader cache is shared by every ARP
        stage in the session, so a stage that released it would break its two siblings and
        SPEC 5.2 does not ask it to. The indexed raster's module is not from that cache:
        ``enable primitive_index;`` has to precede ``arp_abi.wgsl``, which the loader puts
        first, so the stage assembles the text and compiles it itself -- which makes the
        module the stage's, and this test has to require its release. Filtering by the name
        ``create_shader_module`` covered the first case by accident and contradicts the
        second, so the objects held by the cache are filtered by identity instead.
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
                    created.append((name, result))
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
        # Ownership, not the method name: a module the loader is holding was handed over,
        # not created here, and SPEC 5.2 does not ask for its release. The indexed module
        # is absent from that cache, so it stays in the count and must be given back.
        held = {id(module) for module in _install_loader_stand_in().cache.values()}
        built = [name for name, obj in created if id(obj) not in held]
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
