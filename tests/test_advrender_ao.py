"""ARP occlusion + post acceptance suite (owner dev5).

Runnable three ways, no pytest::

    py -3.11 -m unittest tests.test_advrender_ao -v
    ATREEVIEWER_FULL=1 py -3.11 -m unittest tests.test_advrender_ao -v

Tiers, per the selftest budget rule in cache/arp/INTEGRATION.md:

* The CPU tier (composite rule arithmetic, the TAA weight schedule and its
  countdown, history-clear detection, DFAO rebuild keying, box extraction)
  needs no device and always runs.
* The GPU tier samples actual pictures. Every case is gated on
  ``ATREEVIEWER_FULL=1`` AND a live device; without either it skips, because
  a full offscreen frame chain does not fit the default 50 s budget.

What is pinned here comes from cache/arp/SPEC.md: the fixed composite rule of
section 5.4 (``min(gtao, dfao) * contact``, absent terms 1, a disabled term
byte-identical to one that never ran), the history-clear timings of 5.2, the
rebuild-only-on-change rule of 5.3, and the colour chain (linear HDR, tone in
linear, exactly one display encode).

dev4's arp_lib_hiz.wgsl and dev1's loader.py are not merged into this worktree.
The suite therefore injects a module provider that concatenates arp_abi, the
inline stand-in below (which implements the exact signatures arp_ao.wgsl
declares), common.wgsl and the file under test -- the same source layout the
merged loader will produce.
"""

from __future__ import annotations

import os
import re
import unittest

import numpy as np
import wgpu

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

from atreeviewer.render.advrender import ao as ao_mod          # noqa: E402
from atreeviewer.render.advrender import sources as src_mod     # noqa: E402
from atreeviewer.render.advrender import params as params_mod  # noqa: E402
from atreeviewer.render.advrender import post as post_mod      # noqa: E402
from atreeviewer.render.advrender.ao import (                  # noqa: E402
    LANE_CONTACT, LANE_DFAO, LANE_GTAO, MAX_BOXES, AoStage,
)
from atreeviewer.render.advrender.post import PostStage, occlusion_value  # noqa: E402

import atreeviewer.render as render_pkg  # noqa: E402  (for shaders dir)

SHADER_DIR = os.path.join(os.path.dirname(os.path.abspath(render_pkg.__file__)),
                          "shaders")

ARP_GROUND_ID = 4294967295

# The analytic scene: an infinite Y-up ground at y=0 plus a floating box.
EYE = (2.2, 1.6, -2.2)
TARGET = (0.0, 0.3, 0.0)
UP = (0.0, 1.0, 0.0)
FOV_DEG = 50.0
NEAR = 0.1
FAR = 25.0
SCENE_RADIUS = 1.0
BOX_LO = np.float32(-0.5), np.float32(0.08), np.float32(-0.5)
BOX_HI = np.float32(0.5), np.float32(1.0), np.float32(0.5)
GROUND_HALF = 20.0

# The WGSL stand-in for dev4's library; the contract is stated in
# arp_ao.wgsl's header (linear eye depth, mip read, empty answers far).
HIZ_STUB = """
// arp_lib_hiz.wgsl stand-in (dev4 not merged): mip reads of a min-max
// eye-depth pyramid. The build side stores the far-plane eye depth for empty
// regions, so the reads themselves need no camera knowledge.
fn arp_hiz_mip_depth(hiz: texture_2d<f32>, hz: ArpHiZ, uv: vec2<f32>,
                     level: u32) -> f32 {
    let w = max(hz.size.x / f32(1u << level), 1.0);
    let h = max(hz.size.y / f32(1u << level), 1.0);
    let c = clamp(vec2i(i32(uv.x * w), i32(uv.y * h)), vec2i(0, 0),
        vec2i(i32(w) - 1, i32(h) - 1));
    return max(textureLoad(hiz, c, i32(level)).r, 0.0);
}

fn arp_hiz_min_depth(hiz: texture_2d<f32>, hz: ArpHiZ, uv: vec2<f32>,
                     level: u32) -> f32 {
    return arp_hiz_mip_depth(hiz, hz, uv, level);
}

fn arp_hiz_max_depth(hiz: texture_2d<f32>, hz: ArpHiZ, uv: vec2<f32>,
                     level: u32) -> f32 {
    return arp_hiz_mip_depth(hiz, hz, uv, level);
}
"""

# Test-owned depth rasteriser: the ARP depth texture cannot be filled with
# write_texture (copying to depth formats is forbidden on this device), so the
# suite draws the analytic scene into it with its own minimal pipeline. This
# shader does NOT include common.wgsl; it exists only to produce depth.
DEPTH_SHADER = """
struct ArpTestVs {@builtin(position) pos: vec4<f32>};
@group(0) @binding(0) var<uniform> arp_test_vp: mat4x4<f32>;
@vertex
fn vs(@location(0) world: vec3<f32>) -> ArpTestVs {
    var o: ArpTestVs;
    o.pos = arp_test_vp * vec4<f32>(world, 1.0);
    return o;
}
@fragment
fn fs() -> @location(0) vec4<f32> {
    return vec4<f32>(0.0, 0.0, 0.0, 1.0);
}
"""

# ---------------------------------------------------------------------------
# CPU scene model (shared by both tiers)
# ---------------------------------------------------------------------------


def look_at(eye, target, up):
    eye = np.asarray(eye, np.float64)
    z = eye - np.asarray(target, np.float64)
    z /= np.linalg.norm(z)
    x = np.cross(np.asarray(up, np.float64), z)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    m = np.eye(4)
    m[0, :3] = x
    m[1, :3] = y
    m[2, :3] = z
    m[:3, 3] = -np.array([x @ eye, y @ eye, z @ eye])
    return m


def perspective(fov_deg, aspect, near, far):
    f = 1.0 / np.tan(np.radians(fov_deg) * 0.5)
    m = np.zeros((4, 4))
    m[0, 0] = f / aspect
    m[1, 1] = f
    m[2, 2] = far / (near - far)
    m[2, 3] = near * far / (near - far)
    m[3, 2] = -1.0
    return m


def mat_flat(m):
    """Column-major 16-float lane block for a WGSL mat4x4<f32>."""
    return np.asarray(m, np.float32).T.ravel()


def eye_depth(window, near=NEAR, far=FAR):
    """The WGSL arp_eye_depth, in numpy."""
    span = max(far - near, 1.0e-6)
    z = np.clip(window, 0.0, 1.0)
    return near * far / np.maximum(far - z * span, 1.0e-6)


def srgb_to_linear_np(v):
    v = np.asarray(v, np.float64)
    return np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)


def linear_to_srgb_np(v):
    v = np.clip(np.asarray(v, np.float64), 0.0, 1.0)
    return np.where(v <= 0.0031308, v * 12.92, 1.055 * np.power(v, 1.0 / 2.4) - 0.055)


def pack_camera(width, height, frame_index, jitter_amp=0.5):
    aspect = width / height
    view = look_at(EYE, TARGET, UP)
    proj = perspective(FOV_DEG, aspect, NEAR, FAR)
    vp = proj @ view
    jx = ((frame_index * 0.6180339887) % 1.0) - 0.5
    jy = ((frame_index * 0.7548776662) % 1.0) - 0.5
    jx *= jitter_amp
    jy *= jitter_amp
    shift = np.eye(4)
    shift[0, 3] = 2.0 * jx / width
    # The vertical offset is NEGATED, which is what ``advrender/abi.py:pack_camera``
    # publishes (``offset_y = -2.0 * jitter[1] / height``) and what
    # ``test_advrender_abi.py`` pins lane for lane: clip y runs opposite to texture v, so
    # a jitter pair in texels means a base point lands on texel ``base + jitter`` on BOTH
    # axes. This harness had ``+``, i.e. a shear that walked the image down while the lane
    # said up. Nothing noticed while ``cs_taa`` reconstructed the ray straight from the
    # sheared matrix, because that path never reads the ``jitter`` lanes; now the temporal
    # pass un-jitters its display slot with them (``arp_post_base_world``), so a lane with
    # the opposite sign to the matrix lands the history read two texels-worth of jitter off
    # its own slot and the accumulated frame oscillates instead of settling.
    shift[1, 3] = -2.0 * jy / height
    vpj = shift @ vp
    inv = np.linalg.inv(vpj)
    dist = float(np.linalg.norm(np.asarray(EYE) - np.asarray(TARGET)))
    cam = np.zeros(96, np.float32)
    cam[0:16] = mat_flat(view)
    cam[16:32] = mat_flat(proj)
    cam[32:48] = mat_flat(vpj)
    cam[48:64] = mat_flat(inv)
    cam[64:80] = mat_flat(vp)          # prev frame unjittered (static camera)
    cam[80:83] = EYE
    cam[83] = SCENE_RADIUS
    cam[84] = width
    cam[85] = height
    cam[86] = 1.0 / width
    cam[87] = 1.0 / height
    cam[88] = jx
    cam[89] = jy
    cam[90] = frame_index
    cam[92] = NEAR
    cam[93] = FAR
    # World metres per texel at the target distance (vertical extent).
    cam[94] = 2.0 * dist / (proj[1, 1] * height)
    cam[95] = aspect
    return cam, jx, jy


U32_LANES = {
    "enable": 0,
    "ground.enable": 1,
    "ground.shadow": 2,
    "ground.ao": 3,
    "shadow.enable": 4,
    "shadow.samples": 5,
    "contact.enable": 6,
    "contact.steps": 7,
    "gtao.enable": 8,
    "gtao.samples": 9,
    "dfao.enable": 10,
    "dfao.resolution": 11,
    "dfao.steps": 12,
    "taa.enable": 13,
    "tone.operator": 14,
    "shadow.mode": 15,
    "shadow.resolution": 16,
    # ``vis.cells`` took lane 17 from ``reserved_17`` when the box cull landed
    # (SPEC 14); the mirror tracks ``ARPPARAMS_FLAG_LANES`` like every other row.
    "vis.cells": 17,
}
# Lanes 20..35: the four vec4 words of ``struct ArpParams``. ``params.py``
# ARPPARAMS_VECTOR_LANES is the source of this order and ``arp_abi.wgsl`` declares
# it, so the four blocks match the struct lane for lane; this harness had no entry
# for any of them, which left lanes 20..35 packed as a hard zero whatever the
# state dict said. x, y, z carry the components and w is unused (kept at zero, as
# ``abi._vector_lane`` does).
VEC_LANES = {
    "ground.color": 20, "light.dir": 24,
    "light.color": 28, "light.ambient": 32,
}
F32_LANES = {
    "ground.size": 36, "ground.offset": 37,
    "light.intensity": 38, "light.ambient_intensity": 39,
    "shadow.radius": 40, "shadow.bias": 41, "shadow.normal_bias": 42,
    "shadow.blocker": 43, "shadow.vsm_min_variance": 44,
    "shadow.vsm_max_variance": 45, "shadow.vsm_blur": 46, "shadow.extent": 47,
    "contact.length": 48, "contact.thickness": 49, "contact.power": 50,
    "contact.min_distance": 51,
    "gtao.radius": 52, "gtao.scale": 53, "gtao.power": 54,
    "dfao.range": 55, "dfao.power": 56,
    "taa.history": 57, "taa.clamp": 58, "taa.jitter": 59,
    "smaa.threshold": 60,
    "tone.exposure": 61, "tone.white": 62, "tone.contrast": 63,
}
TONE_CODE = {"reinhard": 0, "aces": 1, "filmic": 2, "none": 3}


def pack_params(state):
    arr = np.zeros(64, np.float32)
    words = arr.view(np.uint32)
    for key, lane in U32_LANES.items():
        if key in state:
            value = state[key]
            if key == "tone.operator" and isinstance(value, str):
                value = TONE_CODE[value]
            words[lane] = int(bool(value)) if isinstance(value, bool) else int(value)
    for key, lane in VEC_LANES.items():
        if key in state:
            parts = [float(c) for c in state[key]][:3]
            if len(parts) != 3:
                raise ValueError("arp vec4 lane %s wants 3 components" % key)
            # ``light.dir`` is normalised on the way in and a colour is not, which is
            # ``abi._vector_lane``'s rule for the same reason it gives: the shading
            # pass dots the direction without checking, and normalising a display
            # referred albedo would change its meaning.
            if params_mod.spec(key).kind == params_mod.DIRECTION:
                length = float(np.linalg.norm(parts))
                if length <= 0.0:
                    raise ValueError("arp %s is a zero direction" % key)
                parts = [c / length for c in parts]
            arr[lane:lane + 3] = np.asarray(parts, np.float32)
    for key, lane in F32_LANES.items():
        if key in state:
            arr[lane] = float(state[key])
    return arr


# The shipped light rig, taken from ``params.py`` rather than invented here, so an
# ARP state this harness packs is the state ``arp enable true`` actually produces.
# Every value is ``params.default(key)``, i.e. the ``ARP_PARAMS`` declaration in
# ``atreeviewer/render/advrender/params.py`` (the ``_v``/``_f`` entries of
# GROUP_LIGHT plus ``ground.color``). Reading them through the module instead of
# copying the numbers is deliberate: if the shipped trio is recalibrated, this
# harness follows it and stays a lit scene, and ``test_rig_defaults_match_params``
# is what says so out loud if a lane stops carrying them.
#
# Before this, ``base_state`` listed no light key at all and the harness had no vec4
# lanes, so lanes 20..35 and the two intensity lanes 38, 39 were a hard zero in
# every case in this file: an unlit, unoccluded rig packed into a block the AO tests
# hand to the shader.
RIG_KEYS = ("ground.color", "light.dir", "light.color", "light.ambient",
            "light.intensity", "light.ambient_intensity")


def shipped_rig():
    # type: () -> dict
    return dict((key, params_mod.default(key)) for key in RIG_KEYS)


def base_state(**over):
    state = {
        "enable": True,
        **shipped_rig(),
        # A lane this harness hand-packs to zero means "off" to the AO kernels as much as
        # an omitted gtao.scale does, and cs_gtao/cs_contact/cs_dfao_sample exempt the
        # analytic plane from the lane when it is 0 ("Ground Receives AO", flag lane 3), so
        # the ground tests below have to state it rather than inherit a silent zero.
        "ground.ao": True,
        "gtao.enable": True, "gtao.samples": 8, "gtao.radius": 0.12,
        "gtao.scale": 1.0, "gtao.power": 1.0,
        "contact.enable": True, "contact.steps": 16, "contact.length": 0.5,
        "contact.thickness": 0.35, "contact.power": 2.5,
        "contact.min_distance": 0.02,
        "dfao.enable": True, "dfao.resolution": 16, "dfao.steps": 4,
        "dfao.range": 0.35, "dfao.power": 1.0,
        "taa.enable": True, "taa.history": 0.85, "taa.clamp": 1.0,
        "taa.jitter": 0.5,
        "smaa.threshold": 0.02,
        "tone.exposure": 1.0, "tone.operator": "aces", "tone.white": 2.2,
        "tone.contrast": 1.0,
    }
    state.update(over)
    return state


def raster_scene(width, height, cam):
    """CPU raster of the analytic scene: window depth, visibility, faces.

    Returns dict with arrays shaped (h, w): window (float32), vis (uint32, 4
    channels), eye (float32), face (int8: 0 sky, 1 ground, 2..4 box faces).
    """
    inv = cam[48:64].reshape(4, 4).T.astype(np.float64)
    vpj = cam[32:48].reshape(4, 4).T.astype(np.float64)
    xs, ys = np.meshgrid(np.arange(width, dtype=np.float64) + 0.5,
                         np.arange(height, dtype=np.float64) + 0.5)
    nx = 2.0 * xs / width - 1.0
    ny = 1.0 - 2.0 * ys / height
    shape = nx.shape

    def unproject(zval):
        ones = np.ones(shape)
        pts = np.stack([nx, ny, np.full(shape, zval), ones], axis=-1)
        world = pts @ inv.T
        return world[..., :3] / world[..., 3:4]

    nearp = unproject(-1.0)
    farp = unproject(1.0)
    dvec = farp - nearp

    window = np.ones(shape, np.float64)
    face = np.zeros(shape, np.int8)

    def project_window(points):
        pts = np.concatenate([points, np.ones(shape + (1,))], axis=-1)
        clip = pts @ vpj.T
        return clip[..., 2] / clip[..., 3]

    with np.errstate(divide="ignore", invalid="ignore"):
        tg = -nearp[..., 1] / dvec[..., 1]
    hit_g = ((dvec[..., 1] < -1.0e-9) & (tg > 0.0) & (tg < 1.0)
             & np.isfinite(tg))
    pg = nearp + np.where(hit_g, tg, 0.0)[..., None] * dvec
    win_g = np.where(hit_g, project_window(pg), 2.0)

    t0 = np.zeros(shape)
    t1 = np.ones(shape)
    entry_axis = np.zeros(shape, np.int8)
    lo = np.array(BOX_LO, dtype=np.float64)
    hi = np.array(BOX_HI, dtype=np.float64)
    alive = np.ones(shape, bool)
    for axis in range(3):
        d = dvec[..., axis]
        o = nearp[..., axis]
        big = np.abs(d) < 1.0e-12
        with np.errstate(divide="ignore", invalid="ignore"):
            ta = (lo[axis] - o) / d
            tb = (hi[axis] - o) / d
        tmin = np.where(big, -np.inf, np.minimum(ta, tb))
        tmax = np.where(big, np.inf, np.maximum(ta, tb))
        inside = (o >= lo[axis]) & (o <= hi[axis])
        tmin = np.where(big & inside, -np.inf, tmin)
        tmin_new = np.maximum(t0, tmin)
        took = alive & (tmin_new > t0)
        entry_axis = np.where(took, np.int8(axis), entry_axis)
        t0 = tmin_new
        t1 = np.minimum(t1, tmax)
        alive = t1 >= t0
    hit_b = alive & (t0 > 0.0) & (t0 < 1.0) & np.isfinite(t0)
    pb = nearp + np.where(hit_b, t0, 0.0)[..., None] * dvec
    win_b = np.where(hit_b, project_window(pb), 2.0)

    use_box = hit_b & (~hit_g | (win_b < win_g))
    chosen = np.where(use_box, win_b, np.where(hit_g, win_g, 1.0))
    window = np.clip(chosen, 0.0, 1.0).astype(np.float32)
    # Face codes: 0 sky, 1 ground, 2..4 = box entry axis x/y/z.
    face = np.where(use_box, (2 + entry_axis).astype(np.int8),
                    np.where(hit_g, np.int8(1), np.int8(0))).astype(np.int8)

    vis = np.zeros(shape + (4,), np.uint32)
    ground = face == 1
    box = face >= 2
    vis[..., 3] = np.where(hit_g | use_box, 1, 0).astype(np.uint32)
    # Lane x is the draw id, and the raster it stands for writes the record's
    # position in the merged draw table there (arp_mesh.wgsl). This scene has one
    # object, so its surfaces are draw 0 and the fixture cube's own box is the
    # table's first row -- which is the fact cs_dfao_sample reads the lane for, to
    # skip the box its receiver contributed. A sky miss keeps 0 as well; lane w is
    # what says there is nothing there at all.
    vis[..., 0] = np.where(ground, ARP_GROUND_ID, 0).astype(np.uint32)
    vis[..., 1] = np.where(box, entry_axis, 0).astype(np.uint32)
    eye = np.where(hit_g | use_box, eye_depth(window), FAR).astype(np.float32)
    return {"window": window, "vis": vis, "eye": eye, "face": face}


def hiz_mips(eye, width, height):
    """Min-only pyramid; empty texels already hold the far eye depth."""
    max_mips = int(np.floor(np.log2(max(width, height)))) + 1
    levels = [eye.astype(np.float32)]
    w, h = width, height
    while (w > 1 or h > 1) and len(levels) < max_mips:
        prev = levels[-1]
        pw = (w + 1) // 2
        ph = (h + 1) // 2
        pad = np.full((ph * 2, pw * 2), np.float32(FAR), np.float32)
        pad[:h, :w] = prev
        nxt = pad.reshape(ph, 2, pw, 2).min(axis=(1, 3)).astype(np.float32)
        levels.append(nxt)
        w, h = pw, ph
    return levels


# ---------------------------------------------------------------------------
# GPU plumbing helpers
# ---------------------------------------------------------------------------

_STATE = {"device": None, "skip": None}


def _probe_device():
    if _STATE["skip"] is not None:
        return _STATE["device"]
    try:
        from atreeviewer.render import device as device_util
        adapter, device, queue = device_util.get_device()
        _STATE["device"] = device
        _STATE["skip"] = "" if device is not None else "no device"
    except Exception as exc:  # noqa: BLE001
        _STATE["device"] = None
        _STATE["skip"] = "device probe failed: %s" % exc
    return _STATE["device"]


def _module_source(name):
    with open(os.path.join(SHADER_DIR, "arp_abi.wgsl"), "r", encoding="ascii") as h:
        abi = h.read()
    with open(os.path.join(SHADER_DIR, "common.wgsl"), "r", encoding="ascii") as h:
        common = h.read()
    with open(os.path.join(SHADER_DIR, name + ".wgsl"), "r", encoding="ascii") as h:
        body = h.read()
    if name == "arp_ao":
        return abi + "\n" + HIZ_STUB + "\n" + common + "\n" + body
    return abi + "\n" + common + "\n" + body


def make_module_provider():
    cache = {}

    def provider(device, name, includes):
        module = cache.get(name)
        if module is None:
            module = device.create_shader_module(code=_module_source(name),
                                                 label="test_" + name)
            cache[name] = module
        return module
    return provider


def read_texture(device, queue, tex, width, height, bytes_per_texel):
    bpr = ((width * bytes_per_texel + 255) // 256) * 256
    buf = device.create_buffer(size=bpr * height,
                               usage=wgpu.BufferUsage.COPY_DST
                               | wgpu.BufferUsage.MAP_READ)
    enc = device.create_command_encoder()
    enc.copy_texture_to_buffer(
        {"texture": tex, "mip_level": 0, "origin": (0, 0, 0)},
        {"buffer": buf, "bytes_per_row": bpr, "rows_per_image": height},
        (width, height, 1),
    )
    queue.submit([enc.finish()])
    buf.map_sync(wgpu.MapMode.READ)
    raw = buf.read_mapped()
    data = np.frombuffer(raw, np.uint8).reshape(height, bpr)
    buf.unmap()
    buf.destroy()
    return data[:, :width * bytes_per_texel].reshape(height, width,
                                                     bytes_per_texel)


class _Draws:
    def __init__(self, signature=1):
        self.signature = signature
        self.records = [type("Rec", (), {
            "bounds": np.array([BOX_LO, BOX_HI], np.float32)})()]


class _FakeDevice:
    """Enough surface for the device-free half of PostStage/AoStage."""

    def __init__(self):
        self.queue = None


class _TableDevice:
    """A device that keeps nothing and remembers what it was handed.

    Enough of ``create_texture``/``create_buffer``/``queue.write_buffer`` for
    ``AoStage._ensure_field`` to run to the end without a GPU, which is the only way
    to read the bytes a box row actually reaches the shader in.
    """

    def __init__(self):
        self.writes = []
        self.queue = self

    def create_texture(self, **kwargs):
        return self

    def create_view(self, **kwargs):
        return self

    def create_buffer(self, **kwargs):
        return type("B", (), {"size": int(kwargs["size"])})()

    def write_buffer(self, buf, offset, data):
        self.writes.append(bytes(data))

    def destroy(self):
        pass


# ---------------------------------------------------------------------------
# CPU tier
# ---------------------------------------------------------------------------


class TestHarnessLightRig(unittest.TestCase):
    """The harness has to pack a lit rig, in the lanes the struct declares.

    This guards a defect that actually happened here. ``pack_params`` had no entry
    for the four ``vec4`` words of ``struct ArpParams`` (lanes 20..35) and
    ``base_state`` listed no light key at all, so no case in this file could address
    the rig: the block handed to the shader carried a hard zero where ``params.py``
    ships a sun, a sky and both intensity factors.

    What this class does NOT claim, measured rather than assumed: those light lanes
    are read by ``arp_shade.wgsl`` and by nothing else in the AO path. Neither
    ``arp_ao.wgsl`` nor ``arp_post.wgsl`` names one, and this harness writes the HDR
    target from its own palette instead of running the shading pass, so a frame here
    comes out byte-identical with the rig seeded and with it zeroed -- measured gap
    max 0.00000 on the composite AND on all three AO lanes. Seeding the rig is what
    makes the block structurally honest, not what makes an occlusion assertion live:
    "the composite is not the identity" is pinned on its own terms, by the darkening
    check inside ``test_composite_is_min_rule_per_texel``, and it holds either way.

    The checks below are arithmetic on the packed block, deliberately, because two
    consecutive ARP frames at an unchanged configuration were measured to differ in
    about 18 percent of texels on this device.
    """

    def test_harness_lane_tables_mirror_the_abi(self):
        # A parameter lane this harness cannot pack is a lane a case cannot set.
        flags = dict((n, l) for n, l in params_mod.ARPPARAMS_FLAG_LANES
                     if not n.startswith("reserved_"))
        vecs = dict(params_mod.ARPPARAMS_VECTOR_LANES)
        floats = dict(params_mod.ARPPARAMS_FLOAT_LANES)
        self.assertEqual(flags, U32_LANES,
                         "the harness u32 table drifted from ARPPARAMS_FLAG_LANES")
        self.assertEqual(vecs, VEC_LANES,
                         "the harness vec4 table drifted from ARPPARAMS_VECTOR_LANES, "
                         "so a colour or direction lane is unreachable from base_state")
        self.assertEqual(floats, F32_LANES,
                         "the harness f32 table drifted from ARPPARAMS_FLOAT_LANES")
        # The tone codes are the fourth hand mirror here, and the one that actually drifted:
        # ``tone.operator`` gained ``none`` (code 3) and this table went on packing a
        # KeyError, so the arm was unreachable from base_state while the shipped packer
        # accepted it. Lane maps and code maps drift the same way.
        self.assertEqual(dict(params_mod.TONE_OPERATOR_CODE), TONE_CODE,
                         "the harness tone table drifted from TONE_OPERATOR_CODE, so a "
                         "shipped tone operator cannot be selected from this harness")
        self.assertEqual(set(params_mod.spec("tone.operator").choices), set(TONE_CODE),
                         "the tone choices in params.py and the harness codes are not the "
                         "same set")
        # One lane, one owner: a collision silently overwrites whichever loop is last.
        claimed = (list(flags.values()) + [l + c for l in vecs.values() for c in range(4)]
                   + list(floats.values()))
        self.assertEqual(len(claimed), len(set(claimed)),
                         "two harness tables claim the same lane")
        self.assertTrue(all(0 <= lane < 64 for lane in claimed),
                        "a harness lane falls outside the 64 lane ArpParams block")

    def test_packed_block_carries_a_non_zero_ambient_share(self):
        # The loud half of the guard: re-zero the rig and this fails by name.
        arr = pack_params(base_state())
        self.assertTrue(np.all(arr[28:31] > 0.0),
                        "light.color lanes 28..30 are not packed, so the direct term "
                        "this file assumes a lit scene carries is absent")
        self.assertTrue(np.all(arr[32:35] > 0.0),
                        "light.ambient lanes 32..34 are zero: base_state lost its "
                        "ambient share and the rig went dark again")
        self.assertGreater(float(arr[39]), 0.0,
                           "light.ambient_intensity lane 39 is zero, which scales the "
                           "ambient share back to nothing whatever lanes 32..34 hold")
        self.assertGreater(float(arr[38]), 0.0, "light.intensity lane 38 is zero")
        self.assertTrue(np.all(arr[32:35] < arr[28:31]),
                        "the sky term outshines the sun, which is not the shipped rig")

    def test_rig_values_are_the_shipped_defaults_not_invented_numbers(self):
        arr = pack_params(base_state())
        for key, lane in VEC_LANES.items():
            want = np.asarray(params_mod.default(key), np.float32)[:3]
            if params_mod.spec(key).kind == params_mod.DIRECTION:
                want = want / np.linalg.norm(want)
            np.testing.assert_allclose(
                arr[lane:lane + 3], want, rtol=0.0, atol=1e-6,
                err_msg="lane %d does not carry params.py's default for %s" % (lane, key))
        for key in ("light.intensity", "light.ambient_intensity"):
            lane = F32_LANES[key]
            self.assertAlmostEqual(float(arr[lane]),
                                   float(params_mod.default(key)), places=5,
                                   msg="%s lane %d is not the shipped default" % (key, lane))

    def test_vec4_w_lanes_stay_zero_and_direction_is_unit(self):
        arr = pack_params(base_state())
        for key, lane in VEC_LANES.items():
            self.assertEqual(float(arr[lane + 3]), 0.0,
                             "%s wrote its unused w lane %d, which abi keeps at zero"
                             % (key, lane + 3))
        self.assertAlmostEqual(float(np.linalg.norm(arr[24:27])), 1.0, places=6,
                               msg="light.dir reached the shader unnormalised, and the "
                                   "shading pass dots it without checking")
        # A colour is display referred storage: normalising one would change its meaning.
        self.assertAlmostEqual(float(np.linalg.norm(arr[28:31])),
                               float(np.linalg.norm(np.asarray(
                                   params_mod.default("light.color"), np.float32)[:3])),
                               places=6, msg="light.color was normalised when packed")

    def test_pack_refuses_a_zero_direction(self):
        # The harness has to refuse the way abi._vector_lane does, not point somewhere.
        with self.assertRaises(ValueError):
            pack_params(base_state(**{"light.dir": (0.0, 0.0, 0.0)}))


class TestCompositeRuleCPU(unittest.TestCase):
    """SPEC 5.4 arithmetic, without any device (the shader is checked in the
    GPU tier against these same numbers, texel by texel)."""

    def test_min_then_contact(self):
        self.assertAlmostEqual(occlusion_value(0.4, 0.6, 0.5), 0.2)
        self.assertAlmostEqual(occlusion_value(0.7, 0.3, 0.5), 0.15)

    def test_absent_term_is_one(self):
        # Missing/neutral terms collapse the chain exactly like the effect
        # never ran: that is the byte-identity requirement in SPEC 5.4.
        self.assertAlmostEqual(occlusion_value(0.4, 1.0, 1.0), 0.4)
        self.assertAlmostEqual(occlusion_value(0.4, 0.6, 1.0), 0.4)

    def test_disabled_lane_drops_from_chain(self):
        # gtao + dfao on, contact off -> exactly min(gtao, dfao).
        self.assertAlmostEqual(occlusion_value(0.4, 0.6, 0.1, LANE_GTAO | LANE_DFAO),
                               0.4)
        # Only contact on -> exactly contact (min of two absent terms is 1).
        self.assertAlmostEqual(occlusion_value(0.4, 0.6, 0.1, LANE_CONTACT), 0.1)
        # Nothing on -> identity.
        self.assertAlmostEqual(occlusion_value(0.4, 0.6, 0.1, 0), 1.0)

    def test_arrays(self):
        g = np.linspace(0.0, 1.0, 8, dtype=np.float32)
        d = 1.0 - g
        c = np.full(8, 0.5, np.float32)
        out = occlusion_value(g, d, c)
        np.testing.assert_allclose(out, np.minimum(g, d) * c, rtol=1e-6)
        # A disabled lane must equal the separately computed chain.
        only_g = occlusion_value(g, d, c, LANE_GTAO | LANE_CONTACT)
        np.testing.assert_allclose(only_g, g * c, rtol=1e-6)


class TestConvergenceScheduleCPU(unittest.TestCase):
    """The 1 - 1/frames weight schedule and the countdown, no GPU.

    The blend weight saturates at taa.history; the residual share of the
    current frame after k frames is 1/k while the schedule is unsaturated.
    """

    def _stage(self, history=0.85):
        stage = PostStage(_FakeDevice())
        stage._convergence_target = max(8, int(1.0 / max(1.0 - history, 1e-3)) + 1)
        return stage

    def test_countdown_reaches_zero(self):
        stage = self._stage()
        start = stage.frames_to_convergence()
        self.assertGreater(start, 0)
        for k in range(start + 2):
            stage._accum = k + 1
            left = stage.frames_to_convergence()
            self.assertEqual(left, max(0, start - (k + 1)))
        self.assertEqual(stage.frames_to_convergence(), 0)

    def test_weight_residual_monotone(self):
        history = 0.85
        residual = [1.0 - min(history, 1.0 - 1.0 / k) for k in range(1, 17)]
        self.assertTrue(all(b <= a + 1e-12 for a, b in zip(residual, residual[1:])))
        cap = 1.0 - history
        # Saturates at the history weight, and no later than the countdown.
        self.assertAlmostEqual(residual[-1], cap, places=9)
        first_sat = next(k for k in range(1, 17) if residual[k - 1] <= cap + 1e-12)
        target = max(8, int(1.0 / cap) + 1)
        self.assertLessEqual(first_sat, target)
        # Early frames drop fast: frame 1 keeps the full current frame.
        self.assertAlmostEqual(residual[0], 1.0)
        self.assertGreater(residual[0] - residual[4], 0.5)

    def test_clear_restores_countdown(self):
        stage = self._stage()
        stage._accum = stage._convergence_target
        self.assertEqual(stage.frames_to_convergence(), 0)
        stage.reset("test reset")
        self.assertEqual(stage._accum, 0)
        self.assertGreater(stage.frames_to_convergence(), 0)
        notes = stage.notes()
        self.assertTrue(notes and notes[-1].startswith("arp post: history cleared"))
        self.assertTrue(all(len(n.splitlines()) == 1 and n.isascii() for n in notes))

    def test_override_pin(self):
        stage = self._stage()
        stage.convergence_frames = 40
        stage._accum = 2
        self.assertEqual(stage.frames_to_convergence(), 38)


class TestHistoryClearCPU(unittest.TestCase):
    """SPEC 5.2 clear triggers that are pure CPU state."""

    def _stage(self):
        return PostStage(_FakeDevice())

    def test_camera_jump_thresholds(self):
        stage = self._stage()
        cam0, _, _ = pack_camera(96, 64, 1)
        self.assertFalse(stage._camera_jumped(cam0))       # first frame anchors
        small = cam0.copy()
        small[80] += post_mod.JUMP_EYE_FRAC * SCENE_RADIUS * 0.1
        self.assertFalse(stage._camera_jumped(small))      # dolly keeps history
        jump = cam0.copy()
        jump[80] += post_mod.JUMP_EYE_FRAC * SCENE_RADIUS * 10.0
        self.assertTrue(stage._camera_jumped(jump))        # jump clears

    def test_fov_zoom_clears(self):
        stage = self._stage()
        cam0, _, _ = pack_camera(96, 64, 1)
        stage._camera_jumped(cam0)
        zoom = cam0.copy()
        zoom[21] = cam0[21] * 1.5   # proj[1][1] moved past JUMP_FOV_RATIO
        self.assertTrue(stage._camera_jumped(zoom))

    def test_jitter_does_not_count_as_jump(self):
        stage = self._stage()
        cam1, _, _ = pack_camera(96, 64, 1)
        cam2, _, _ = pack_camera(96, 64, 2)
        self.assertFalse(stage._camera_jumped(cam1))
        self.assertFalse(stage._camera_jumped(cam2))


class TestAoCpuHelpers(unittest.TestCase):
    """Box extraction and DFAO rebuild keying (ao.py, device-free parts)."""

    def test_box_record_attribute_chain(self):
        recs = [
            type("R", (), {"arp_aabb": np.array([[0, 0, 0], [1, 1, 1]], np.float32)})(),
            type("R", (), {"bounds": [0, 0, 0, 2, 2, 2]})(),
            type("R", (), {"box_bounds": ((3, 3, 3), (4, 4, 4))})(),
            type("R", (), {})(),
        ]
        draws = type("D", (), {"records": recs, "signature": 7})()
        boxes, _census, _owners = ao_mod._box_records(draws)
        self.assertEqual(len(boxes), 3)
        np.testing.assert_allclose(boxes[1][1], [2, 2, 2])
        lo, hi, fill = boxes[2]
        np.testing.assert_allclose(lo, [3, 3, 3])
        np.testing.assert_allclose(hi, [4, 4, 4])

    def test_a_box_without_a_fill_answer_is_a_closed_box(self):
        """The fill is advisory, so an absent one is the shipped behaviour exactly.

        ``_box_records`` reads ``box_fill`` beside the box chain, and a record that has
        no such attribute -- a bounds-only fixture, a stand-in row, a number that is
        a number that is not a number -- has to land on 1.0 rather than 0.0, because
        the shader reads
        the lane as "how much of this solid reading is real". An absent answer that
        read as 0.0 would switch the whole term off and the picture would go flat
        while every law in this file stayed green.
        """
        recs = [
            type("R", (), {"bounds": [0, 0, 0, 1, 1, 1], "box_fill": 0.25})(),
            type("R", (), {"bounds": [2, 2, 2, 3, 3, 3]})(),
            type("R", (), {"bounds": [4, 4, 4, 5, 5, 5], "box_fill": "x"})(),
            type("R", (), {"bounds": [6, 6, 6, 7, 7, 7], "box_fill": 9.0})(),  # clamps
            type("R", (), {"bounds": [8, 8, 8, 9, 9, 9], "box_fill": -3.0})(),
        ]
        boxes, _census, _owners = ao_mod._box_records(type("D", (), {"records": recs})())
        # A number out of the range is a number, so it is clamped rather than
        # forgiven: 9.0 means "more solid than solid" and -3.0 means "this box is
        # emptier than empty", and both answers have to land inside [0, 1] before the
        # shader sees them. Only a value that is not a number at all falls back.
        self.assertEqual([round(b[2], 3) for b in boxes], [0.25, 1.0, 1.0, 1.0, 0.0])

    def test_the_fill_lane_reaches_the_uploaded_table(self):
        """The fourth slot of a box row is the pad lane ``arp_ao_box_fill`` reads.

        The table is two vec4 per box with the ``.w`` lanes unused, which is what lets
        a per-box weight join without moving an offset, a stride or an ABI test. This
        runs the real uploader and decodes the bytes it handed the queue: slot 0 is the
        scene low corner, slot 1 the scene high corner, and box ``i`` starts at
        ``2 + 2i`` with its fill in lane 3 of the low corner.
        """
        recs = [type("R", (), {"bounds": [0, 0, 0, 1, 1, 1], "box_fill": 0.4})(),
                type("R", (), {"bounds": [2, 2, 2, 3, 3, 3], "box_fill": 0.9})()]
        boxes, _census, _owners = ao_mod._box_records(type("D", (), {"records": recs})())
        device = _TableDevice()
        stage = AoStage(device)
        ctx = type("C", (), {"draws": _Draws(signature=1), "scene_aabb": None,
                             "state": {"dfao.resolution": 4, "dfao.range": 0.3}})()
        stage._ensure_field(ctx, boxes)
        self.assertEqual(len(device.writes), 1)
        table = np.frombuffer(device.writes[0], np.float32).reshape(
            (2 + 4 * len(boxes), 4))
        np.testing.assert_allclose(table[2, :3], [0, 0, 0])
        np.testing.assert_allclose(table[3, :3], [1, 1, 1])
        self.assertAlmostEqual(float(table[2, 3]), 0.4, places=5)
        self.assertAlmostEqual(float(table[4, 3]), 0.9, places=5)
        # The high corner of a row keeps its pad lane clear: arp_ao_box_fill reads the
        # low corner only, and a stray weight there would be a second, silent answer.
        self.assertEqual(float(table[3, 3]), 0.0)

    def test_a_voxel_rows_fill_reaches_the_table_measured(self):
        """A voxel row crosses this boundary with a number it was measured, not asserted.

        The fix lives on the measuring side: ``_box_records`` and ``_ensure_field`` read one
        float beside one box and have no idea which representation painted it. So the whole
        of it has to show up in the uploaded table with nothing on this side changed, and a
        row that was measured as an open sheet of cells has to arrive under 1.0 -- the value
        every voxel row used to claim, and the reason 146 overlapping petal hulls crushed the
        canopy flat.

        The fixture is the shape a decoded voxel record actually has: cell centres, a pitch,
        and no index buffer at all, so the mesh path cannot measure it even to try.
        """
        cells = [(x, y, 0) for x in range(4) for y in range(4)]
        pos = np.asarray([(i + 0.5, j + 0.5, k + 0.5) for i, j, k in cells], np.float32)
        source = type("S", (), {"positions": pos, "kind": "voxel",
                                "voxel_size": 1.0, "lod_error": 0.0})()
        geo = type("G", (), {"kind": "voxel", "unit": "voxel", "voxel_size": 1.0,
                             "source": source})()
        draw = type("D", (), {"geo": geo, "voxel": True, "voxel_size": 1.0,
                              "box_bounds": np.array([[0, 0, 0], [4, 4, 4]], np.float32)})()
        fill = src_mod._hull_fill(draw, geo)
        # A 4x4x1 sheet: 48 exposed faces over a shell of 96.
        self.assertAlmostEqual(fill, 0.5, places=5)
        rec = type("R", (), {"bounds": [0, 0, 0, 4, 4, 4], "box_fill": fill})()
        boxes, _census, _owners = ao_mod._box_records(type("D", (), {"records": [rec]})())
        self.assertEqual(len(boxes), 1)
        self.assertAlmostEqual(float(boxes[0][2]), fill, places=6)
        device = _TableDevice()
        stage = AoStage(device)
        ctx = type("C", (), {"draws": _Draws(signature=1), "scene_aabb": None,
                             "state": {"dfao.resolution": 4, "dfao.range": 0.3}})()
        stage._ensure_field(ctx, boxes)
        table = np.frombuffer(device.writes[0], np.float32).reshape(
            (2 + 4 * len(boxes), 4))
        self.assertTrue(float(table[2, 3]) < 1.0,
                        "an open voxel row reached the march as a closed box")
        self.assertAlmostEqual(float(table[2, 3]), fill, places=5)
        self.assertEqual(float(table[5, 3]), 0.0)
        # A box with no measured answer still uploads a closed box, not zero.
        plain = ao_mod._box_records(type("D", (), {"records": [
            type("R", (), {"bounds": [0, 0, 0, 1, 1, 1]})()]})())[0]
        quiet = _TableDevice()
        AoStage(quiet)._ensure_field(ctx, plain)
        self.assertAlmostEqual(
            float(np.frombuffer(quiet.writes[0], np.float32).reshape(-1, 4)[2, 3]),
            1.0, places=5)

    def test_repeated_boxes_fold_before_the_cap(self):
        """A draw set carries one record per material range, not per body.

        The field is a union over bounding volumes, so handing the same box twice
        changes nothing it can read while spending two of ``MAX_BOXES`` slots. On
        the real foliage asset that is 146 nodes over 340 ranges: the cap was
        reached with 94 repeats in it and the lowest clusters -- the ones whose
        bounds reach the floor, and the ones the black ground rectangles came from
        -- were the tail that never entered the volume at all. Folding repeats
        before the cap is what makes ``MAX_BOXES`` mean distinct volumes.
        """
        recs = []
        for i in range(4):
            for _ in range(3):                     # three material ranges per body
                recs.append(type("R", (), {"world_box": np.array(
                    [[i, i, i], [i + 1, i + 1, i + 1]], np.float32)})())
        boxes, _census, _owners = ao_mod._box_records(type("D", (), {"records": recs})())
        self.assertEqual(len(boxes), 4)
        for i, (lo, hi, _fill) in enumerate(boxes):
            np.testing.assert_allclose(lo, [i, i, i])
            np.testing.assert_allclose(hi, [i + 1, i + 1, i + 1])

    def test_cap_counts_distinct_boxes_not_records(self):
        """Past the cap the table keeps the first ``MAX_BOXES`` *distinct* boxes."""
        recs = []
        for i in range(MAX_BOXES + 8):
            recs.append(type("R", (), {"world_box": [0, 0, 0, 1, 1, 1]})())
            recs.append(type("R", (), {"world_box": [i, i, i, i + 1, i + 1, i + 1]})())
        boxes, _census, _owners = ao_mod._box_records(type("D", (), {"records": recs})())
        self.assertEqual(len(boxes), MAX_BOXES)
        self.assertEqual(boxes[0][1][0], 1.0)      # the repeated shared box is kept once

    def test_reversed_bounds_normalised(self):
        recs = [type("R", (), {"bounds": ((2.0, 2.0, 2.0), (0.0, 0.0, 0.0))})()]
        boxes, _census, _owners = ao_mod._box_records(type("D", (), {"records": recs})())
        np.testing.assert_allclose(boxes[0][0], [0, 0, 0])
        np.testing.assert_allclose(boxes[0][1], [2, 2, 2])

    def test_dfao_signature_moves(self):
        stage = AoStage(_FakeDevice())
        boxes, _census, _owners = ao_mod._box_records(_Draws(signature=1))
        ctx = type("C", (), {"draws": _Draws(signature=1),
                             "state": {"dfao.resolution": 16, "dfao.range": 0.3}})()
        key1 = stage._dfao_signature(ctx, boxes, 16, 0.3)
        key1b = stage._dfao_signature(ctx, boxes, 16, 0.3)
        self.assertEqual(key1, key1b)
        ctx2 = type("C", (), {"draws": _Draws(signature=2),
                              "state": {}})()
        key2 = stage._dfao_signature(ctx2, boxes, 16, 0.3)
        self.assertNotEqual(key1, key2)                       # representation
        key3 = stage._dfao_signature(ctx, boxes, 32, 0.3)
        self.assertNotEqual(key1, key3)                       # resolution
        key4 = stage._dfao_signature(ctx, boxes, 16, 0.4)
        self.assertNotEqual(key1, key4)                       # range

    def test_signature_derived_from_boxes_without_dev2(self):
        stage = AoStage(_FakeDevice())
        boxes_a = [(np.array([0, 0, 0], np.float32), np.array([1, 1, 1], np.float32),
                    1.0)]
        boxes_b = [(np.array([0, 0, 0], np.float32), np.array([1, 2, 1], np.float32),
                    1.0)]
        boxes_c = [(np.array([0, 0, 0], np.float32), np.array([1, 1, 1], np.float32),
                    0.1)]
        ctx = type("C", (), {"draws": type("D", (), {"records": ()})(),
                             "state": {}})()
        ka = stage._dfao_signature(ctx, boxes_a, 16, 0.25)
        kb = stage._dfao_signature(ctx, boxes_b, 16, 0.25)
        kc = stage._dfao_signature(ctx, boxes_a, 16, 0.25)
        kd = stage._dfao_signature(ctx, boxes_c, 16, 0.25)
        self.assertNotEqual(ka, kb)
        self.assertEqual(ka, kc)
        # The same box measured against different geometry is a different field.
        self.assertNotEqual(ka, kd)

    def test_lane_bits_shared_spelling(self):
        self.assertEqual((LANE_GTAO, LANE_DFAO, LANE_CONTACT), (1, 2, 4))

    def test_duplicate_box_rows_fold_before_the_ceiling(self):
        """Two rows with the same bounds are one occluder, and the census says so.

        The shipped canopy's 592 usable rows are 296 distinct boxes (every node
        is reached by two representations of the same world AABB), so without the
        fold a 512-slot table would report no loss while dropping a third of the
        scene.
        """
        def rec(lo, hi):
            return type("R", (), {"bounds": np.array([lo, hi], np.float32)})()
        recs = [rec([-1, 0, -1], [1, 2, 1])] * 4
        recs.append(rec([5, 0, 5], [6, 1, 6]))
        boxes, census, _owners = ao_mod._box_records(type("D", (), {"records": recs})())
        self.assertEqual(2, len(boxes))
        self.assertEqual({"rows": 5, "boxed": 5, "duplicates": 3, "distinct": 2,
                          "kept": 2, "dropped": 0}, census)

    def test_the_ceiling_keeps_the_largest_boxes_and_counts_the_rest(self):
        """Overflow is an eviction with a rule, not a silent ``break``.

        An arm of many small overlapping rows past the ceiling: MAX_BOXES + 40
        distinct boxes, the last 40 of them an order of magnitude smaller than
        the rest. The kept table has to be the big ones, in draw order, and the
        census has to name the 40 that did not fit.
        """
        over = 40
        total = ao_mod.MAX_BOXES + over
        recs = []
        for index in range(total):
            half = 0.5 if index < total - over else 0.05
            x = float(index)
            recs.append(type("R", (), {"bounds": np.array(
                [[x - half, 0.0, 0.0], [x + half, 2.0 * half, 2.0 * half]],
                np.float32)})())
        boxes, census, _owners = ao_mod._box_records(type("D", (), {"records": recs})())
        self.assertEqual(ao_mod.MAX_BOXES, len(boxes))
        self.assertEqual(total, census["distinct"])
        self.assertEqual(over, census["dropped"])
        self.assertEqual(0, census["duplicates"])
        starts = [float(lo[0]) for lo, _hi, _f in boxes]
        self.assertEqual(sorted(starts), starts, "the kept table lost draw order")
        self.assertTrue(all(float(hi[0]) - float(lo[0]) > 0.5
                            for lo, hi, _f in boxes),
                        "an evicted small box took the place of a large one")

    def test_the_box_ceiling_is_the_same_on_both_sides(self):
        """MAX_BOXES and ARP_AO_MAX_BOXES are one number spelled twice."""
        path = os.path.join(SHADER_DIR, "arp_ao.wgsl")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        match = re.search(r"const ARP_AO_MAX_BOXES: u32 = (\d+)u;", text)
        self.assertIsNotNone(match, "arp_ao.wgsl no longer names its box ceiling")
        self.assertEqual(ao_mod.MAX_BOXES, int(match.group(1)))
        self.assertEqual(1, text.count("ARP_AO_MAX_BOXES: u32"),
                         "the shader declares the ceiling more than once")
        # The parameter table quotes the ceiling to the user, so it must not be
        # a stale number after the ceiling moves.
        from atreeviewer.render.advrender import params as params_mod
        blurb = params_mod.description("dfao.enable")
        self.assertIn("holds %d world boxes" % ao_mod.MAX_BOXES, blurb,
                      "dfao.enable still advertises another ceiling")
        self.assertIn("box table", params_mod.description("dfao.resolution"),
                      "the rebuild tooltip no longer says what the table costs")

    def test_the_ceiling_note_names_the_loss_and_survives_a_frame(self):
        """Truncation speaks once in the notes lane, not once per frame, not never.

        ``encode`` clears the frame notes, so a ceiling reported through them
        would flash for one frame out of a session. The ceiling list is
        persistent, deduplicated by its own text, and re-armed by ``reset`` --
        the ShadowStage._note_once shape, for the same reason.
        """
        stage = AoStage(_FakeDevice())
        census = {"rows": 1200, "boxed": 1200, "duplicates": 0,
                  "distinct": ao_mod.MAX_BOXES + 120,
                  "kept": ao_mod.MAX_BOXES, "dropped": 120}
        stage._note_ceiling(census)
        stage._note_ceiling(census)
        self.assertEqual(1, len(stage.notes()),
                         "the same truncation was reported %d times" % len(stage.notes()))
        line = stage.notes()[0]
        for token in ("box table", str(ao_mod.MAX_BOXES), "120", "draw rows"):
            self.assertIn(token, line)
        self.assertNotIn("\n", line)
        self.assertTrue(all(ord(char) < 128 for char in line))
        stage._notes = []                       # what encode() does every frame
        self.assertEqual([line], stage.notes())
        stage.reset("scene revision")
        self.assertEqual([], stage.notes())
        stage._note_ceiling(census)
        self.assertEqual(1, len(stage.notes()))

    def test_no_note_without_a_truncation(self):
        stage = AoStage(_FakeDevice())
        stage._note_ceiling({"rows": 592, "boxed": 592, "duplicates": 296,
                             "distinct": 296, "kept": 296, "dropped": 0})
        self.assertEqual([], stage.notes())

    def test_stats_report_the_table_the_stage_filled(self):
        """Every count of the census is readable in ``stats()``, not just in a note."""
        stage = AoStage(_FakeDevice())
        stage._census = {"rows": 592, "boxed": 592, "duplicates": 296,
                         "distinct": 296, "kept": 296, "dropped": 0}
        out = stage.stats()
        self.assertEqual(ao_mod.MAX_BOXES, out["box_limit"])
        self.assertEqual(592, out["boxes_rows"])
        self.assertEqual(592, out["boxes_boxed"])
        self.assertEqual(296, out["boxes_duplicates"])
        self.assertEqual(296, out["boxes_distinct"])
        self.assertEqual(296, out["boxes_kept"])
        self.assertEqual(0, out["boxes_dropped"])
        empty = AoStage(_FakeDevice()).stats()
        self.assertEqual(0, empty["boxes_rows"])


# ---------------------------------------------------------------------------
# The DFAO tap kernel (CPU tier: the weighting is a device-free fact)
# ---------------------------------------------------------------------------


def shader_tap_weight(t, voxel, range_w, near):
    # type: (float, float, float, float) -> float
    """``arp_ao_tap_weight`` transcribed at float32 in the entry's own order.

    The WGSL is the authority for every number in the class below, and the entry's text is
    pinned line by line by ``test_the_shader_still_scores_a_hit_with_the_kernel_this_file_
    mirrors_it``, so this transcription cannot drift from the shader unnoticed. It stays a
    transcription rather than a call into ``ao.dfao_tap_weight`` on purpose: the two are
    independent readings of one entry, so a change to either side trips a case, where
    grading the mirror against itself would grade nothing. Their agreement is pinned by
    ``test_the_cpu_mirror_now_scores_the_same_weight_as_the_shader``.
    """
    if near >= range_w:
        return 0.0
    k2 = ao_mod._f32(voxel * voxel)
    solid = ao_mod._f32(max(voxel, near))
    reach = max(ao_mod._f32(1.0 - ao_mod._f32(t / range_w)), 0.0)
    num = ao_mod._f32(ao_mod._f32(reach * solid) * solid)
    den = ao_mod._f32(max(ao_mod._f32(k2 + ao_mod._f32(t * t)), 1.0e-9))
    return min(max(ao_mod._f32(num / den), 0.0), 1.0)


class TestGtaoMarchShape(unittest.TestCase):
    """The GTAO slice rejects the query surface's own relief per sample by a margin
    that widens with the march, and stops on a bound that is a bound.

    ``README.md`` and the panel both list ``gtao.enable`` as live; the audit's row 4e
    refused the claim on a whole-frame lever of ~2 LSB and a crop with no crevice in
    it. The lane was never inert -- at a framing where the canopy fills the frame the
    switch moves 5.90 LSB of the picture and 20.6 LSB of the body, and the 2 LSB the
    row quoted is that number divided by a silhouette that covers 0.113 of the default
    field. What it moved was the wrong thing: 97.7 per cent of slices booked a hit and
    the hit came from the surface it stood on, because this canopy is a swarm of
    alpha-clipped petal cards whose depth wobbles by a fraction of a texel from one
    pixel to the next. Every petal was occluding itself, which reads as grime over the
    bright faces rather than shadow in a crevice.

    The first fix skipped a quarter of the radius so the march left that relief behind,
    but a hard skip also throws away the near-field crevice the lane exists to find --
    the two separated boxes of the post fixture put all their structure inside it, and
    a march that starts there cannot report them. The shipped shape keeps only the first
    half-step out (its projection still lands inside the query texel's own footprint) and
    rejects self-relief per sample instead: an occluder must clear a self-occlusion margin
    that grows with its lateral distance, because the normal-error cone the depth read
    carries widens the further the march strays, so a shallow apparent horizon at any real
    distance is the surface's own noise while a crevice wall rising at a genuine angle
    survives. These cases pin that shape, because it is cheap to lose and expensive to
    re-diagnose: an edit that drops the slope term puts the speckle back and every picture
    number in this file with it.
    """

    @staticmethod
    def _gtao_body():
        with open(os.path.join(SHADER_DIR, "arp_ao.wgsl"), encoding="utf-8") as handle:
            text = handle.read()
        body = text[text.index("fn cs_gtao("):]
        return body[:body.index("\n}") + 2], text

    def test_the_slice_starts_a_fraction_of_the_radius_out(self):
        """Step 0 is not at the query texel, and the fraction is named and bounded.

        The start only has to clear the query texel's own footprint now that the slope
        margin below carries the anti-speckle load, so it stays small -- a large skip here
        is the near-field erasure that margin replaced, and the post fixture's boxes have
        all their structure inside it.
        """
        body, text = self._gtao_body()
        match = re.search(r"const ARP_GTAO_MARCH_START: f32 = ([0-9.]+);", text)
        self.assertIsNotNone(match, "cs_gtao no longer names its march start")
        start = float(match.group(1))
        self.assertGreater(start, 0.0,
                           "a march that starts at the query texel reads its own footprint "
                           "as the first occluder it meets")
        self.assertLessEqual(start, 0.15,
                             "ARP_GTAO_MARCH_START %s is a hard near-field skip again; the "
                             "slope margin, not the start, is what drops the speckle" % start)
        self.assertEqual(1, body.count("let march_start = radius * ARP_GTAO_MARCH_START;"))
        self.assertEqual(1, body.count(
            "            let step_world = march_start + (f32(m) + 0.5) / f32(march_steps)"))

    def test_the_self_occlusion_margin_grows_with_the_march_distance(self):
        """A hit must clear a texel base plus a term proportional to its lateral offset.

        The slope is the shipped anti-speckle term, so it is named, positive and bounded:
        a slope so steep nothing but a vertical wall survives, or so flat it stops
        rejecting, is both a regression and a re-diagnosis. The CPU mirror reads the two
        shipped coefficients out of the shader and shows the property the hard skip used to
        buy without buying the near-field erasure with it -- a sample sitting just above the
        texel base, a petal's own depth wobble, is rejected once the march has strayed,
        while a crevice wall rising at a real angle survives at that same distance.
        """
        body, text = self._gtao_body()
        slope_match = re.search(r"const ARP_GTAO_SLOPE: f32 = ([0-9.]+);", text)
        self.assertIsNotNone(slope_match, "cs_gtao no longer names its self-occlusion slope")
        slope = float(slope_match.group(1))
        self.assertGreater(slope, 0.0,
                           "a zero slope drops the distance-scaled margin and the petal "
                           "speckle returns; this term is what replaced the hard skip")
        self.assertLessEqual(slope, 1.0,
                             "ARP_GTAO_SLOPE %s demands a horizon steeper than forty-five "
                             "degrees everywhere: the crevice the lane finds goes with the "
                             "noise" % slope)
        base_match = re.search(
            r"let margin = ([0-9.]+) \* max\(arp_ao_texel_world\(cam, march_eye\)\.y, "
            r"1\.0e-5\)\n\s*\+ ARP_GTAO_SLOPE \* lateral;", body)
        self.assertIsNotNone(base_match,
                             "the self-occlusion margin no longer combines a texel base with "
                             "ARP_GTAO_SLOPE * lateral")
        base = float(base_match.group(1))
        self.assertEqual(1, body.count("if (h <= margin) { continue; }"),
                         "the margin is computed but no longer gates the sample")

        # CPU mirror of the shipped reject. ``texel`` is the world size of one texel at
        # the march depth; a petal's own relief is a depth wobble of a fraction of it, so
        # its height above the plane stays near base * texel, while a crevice wall rises
        # at a genuine angle. The margin is what separates them, and only because it grows.
        def clears(h, lateral, texel):
            return h > base * max(texel, 1.0e-5) + slope * lateral

        texel = 1.0e-3
        stray = 6.0 * texel                       # the march has left the query texel
        wobble = base * texel + 0.5 * slope * stray   # a hair over the texel base alone
        self.assertFalse(clears(wobble, stray, texel),
                         "a shallow near-flat sample at a real lateral distance still clears "
                         "the margin: the slope term is not rejecting the widening noise cone")
        self.assertTrue(clears(wobble, 0.0, texel),
                        "sanity: the wobble is above the texel base, so a slope-free margin "
                        "would have booked it -- that is exactly the speckle the slope removes")
        wall = slope * stray + base * texel + 0.5 * stray   # rises well above the margin line
        self.assertTrue(clears(wall, stray, texel),
                        "a genuine crevice wall is being rejected too: the margin erases "
                        "structure, not just noise")

    def test_the_slice_stops_on_saturation_and_not_on_a_distance_ceiling(self):
        """The early exit may only use a bound the term actually obeys.

        The break used to test the next step's decay, ``1 - step_world / radius``, on the
        assumption that a tap is never nearer along the tangent plane than the distance
        marched. ``lateral`` is the in-plane distance to the surface found at the march
        texel, and a wall leaning over the query point is found late along the march while
        standing close along the plane, so a later step can book a decay larger than an
        earlier step's ceiling promised -- the exit could cut a slice that was still rising.
        Only ``scale_cap`` bounds every remaining tap. A distance bound may come back with
        a proof, and until then it is a wrong answer that runs.
        """
        body, _text = self._gtao_body()
        self.assertEqual(1, body.count("if (dir_occ >= scale_cap) {"))
        self.assertNotIn("scale_cap * (1.0 - ", body)
        self.assertIn("let scale_cap = min(max(par.gtao_scale, 0.0), 1.0);", body)


class TestDfaoTapKernelCPU(unittest.TestCase):
    """A DFAO hit is worth the angle its own voxel subtends, at every resolution.

    The shipped march scored a hit at distance ``t`` with ``1 - t / range_w``: a straight ramp
    off ``dfao.range`` that made a tap's weight a question about the QUERY and never about the
    tap, and left ``dfao.resolution`` sizing the volume while saying nothing about the picture
    (``README.md`` still records 32/64/128 as buying rebuild cost and no difference, which is a
    measurement of the frame this kernel replaces). The owner's ruling replaced the ramp with a
    solid angle anchored at the march's lift, which is the right shape and the wrong
    normalisation: a ray that stops on its first tap has ``t == lift == near``, so the anchored
    ratio ``(k^2 + n^2) / (k^2 + t^2)`` is exactly 1 for EVERY voxel -- the kernel's value at the
    march's own anchor was the reach factor and nothing else. Measured, the row booked 0.8500000
    at ``dfao.resolution`` 32, 64 and 128 alike, and a rebuild does change the field -- 0.069 per
    cent of its reads flip their clear/solid verdict between 64 and 128 -- while the picture
    stayed put. ``docs/CONTRACT.md`` 10.107 measured the consequence on the card: the three
    published values of the row came out of a 560x560 frame byte-identical at the shipped
    defaults, and with GTAO off 64 and 128 were byte-identical while 32 moved 3 texels of 313,600
    by one LSB.

    An earlier reading of the same numbers (recorded in ``docs/CONTRACT.md`` 10.106) blamed the
    size of ``k^2`` against ``n^2`` and ``t^2``, which is wrong: measured ``k^2 / n^2`` on the
    shipped canopy is 1.318, 0.329 and 0.082 for 32, 64 and 128 -- the same order, straddling
    one -- and the cancellation is structural rather than a matter of scale, because the anchor
    and the first tap are the same length by construction. A re-tuned constant cannot fix that;
    the numerator's form has to change.

    The entry now credits a tap with the extent the march is allowed to claim at it,
    ``s = max(voxel, near)``, so a blocker narrower than the first trusted tap still counts for
    that tap's own angle while a blocker a coarse cell wide counts for the cell::

        w(t) = clamp(reach(t) * s * s / (k * k + t * t), 0, 1),  s = max(k, n)

    Four properties carry the ruling, and each is a case below:

    * the contact tap moves with the row -- 0.553885, 0.749788 and 0.822517 for 32, 64 and 128
      on the shipped canopy, where the anchored law said 0.850000 in all three -- and those are
      the three values the row publishes, ordered so a finer field occludes a contact harder.
      :meth:`TestDfaoTapKernelCPU.test_the_contact_tap_itself_is_worth_different_at_different_resolutions`
      pins them by decimal; the group before the volume was decoupled from ``dfao.range`` read
      0.483231 / 0.639394 / 0.785331 for the same three arms, and that set is a historical
      reading only.
    * ``max(k, n)^2 <= k^2 + n^2``, so the conservatism the anchor bought survives intact: no
      tap is ever worth more than the shipped ramp paid the same tap;
    * both degenerate voxels return to the anchored law exactly -- a collapsed or absurdly
      narrow cell collapses to the lift's own angle, a cell wider than the box to the full
      reach -- so a volume this stage cannot resolve behaves as it did before the edit instead
      of becoming a third case;
    * the profile stays resolution-dependent in the direction the tooltip sells: the share of a
      contact's weight a far tap keeps runs 0.0530 at a point blocker to 0.5882 at an
      unresolvable one, which is the ramp's own ``0.5 / 0.85`` -- a coarse field does fall back
      onto the range falloff alone.

    What this does NOT claim, so the shape of the fix is on the record: at a fixed voxel the new
    kernel is the old one times a constant, so one field's near/far SHAPE is untouched by the
    edit -- what was missing, and what the row now sets, is the authority of the anchor tap
    itself. And the anchor is a V in the voxel rather than a line: it is weakest where the voxel
    matches the lift (0.425000 at the CPU constants, res 36.7 on the shipped canopy), rising
    toward the reach on both sides. All three published resolutions sit far enough up the fine
    side of that dip to order 32 < 64 < 128 monotonically, which is what
    ``test_the_contact_tap_itself_is_worth_different_at_different_resolutions`` pins.

    Constants throughout: ``range_w`` 1.0, ``voxel`` 0.25, lift ``max(0.1, 1e-4) * 1.5`` = 0.15,
    so ``s^2 = k^2 = 0.0625``, the anchored numerator was ``0.085``, and the reachable window is
    0.15 .. 1.0.
    """

    RANGE = 1.0
    VOXEL = 0.25

    #: The shipped draw set of ``assets/yoshino_cherry_01`` at the tier D camera, measured off
    #: the live scene AABB with ``dfao.range`` 0.5 against a scene radius of 1.2939175.
    CANOPY_LO = [-1.06778169, 0.80319595, -1.23691154]
    CANOPY_HI = [1.43107128, 2.52826786, 1.35092354]
    CANOPY_RANGE_W = 0.5 * 1.2939175367355347

    def lift(self, range_w=None):
        """The march's own first tap: ``step_floor * 1.5`` in world units."""
        rng = self.RANGE if range_w is None else range_w
        return max(rng * 0.1, 1.0e-4) * 1.5

    def by_hand(self, t, voxel=None, range_w=None, near=None):
        """``max(1 - t / r, 0) * max(k, n)^2 / (k^2 + t^2)``, in float64."""
        k = self.VOXEL if voxel is None else voxel
        r = self.RANGE if range_w is None else range_w
        n = self.lift() if near is None else near
        if n >= r:
            return 0.0
        solid = max(k, n)
        return max(1.0 - t / r, 0.0) * solid * solid / (k * k + t * t)

    def weight(self, t, voxel=None, range_w=None, near=None):
        return shader_tap_weight(
            t, self.VOXEL if voxel is None else voxel,
            self.RANGE if range_w is None else range_w,
            self.lift() if near is None else near)

    def march(self, hits, voxel=None, range_w=None, power=1.0):
        """``cs_dfao_sample``'s accumulation over a fake field, replayed by hand.

        ``hits`` is the ``(distance, hull fill)`` pair the box walk returns for each ray,
        which is all the entry knows when it scores one: the tap it stopped on and how much
        of the toucher is geometry rather than a filled triangle.
        """
        rng = self.RANGE if range_w is None else range_w
        near = self.lift(rng)
        occ = 0.0
        for t, fill in hits:
            # 0.15 and ``max(0.1, 1e-4) * 1.5`` are the same float32 tap and different
            # float64 ones; the guard is against a tap the march could not reach.
            self.assertGreaterEqual(t, near - 1.0e-12,
                                    "a tap under the lift never happens")
            self.assertLess(t, rng, "a tap past the wall never happens")
            occ += fill * shader_tap_weight(
                t, self.VOXEL if voxel is None else voxel, rng, near)
        vis = max(1.0 - occ / len(hits), 0.0)
        return vis ** power

    # -- the mirror is only honest while it matches the entry ------------------

    def test_the_shader_still_scores_a_hit_with_the_kernel_this_file_mirrors_it(self):
        """The two WGSL entries are the authority; a drift re-reads this file."""
        with open(os.path.join(SHADER_DIR, "arp_ao.wgsl"), encoding="utf-8") as handle:
            text = handle.read()
        kernel = text[text.index("fn arp_ao_tap_weight("):]
        kernel = kernel[:kernel.index("\n}") + 2]
        for line in (
            "    if (near >= range_w) {",
            "    let k2 = voxel * voxel;",
            "    let solid = max(voxel, near);",
            "    let reach = max(1.0 - t / range_w, 0.0);",
            "    return clamp(reach * solid * solid / max(k2 + t * t, 1.0e-9), 0.0, 1.0);",
        ):
            self.assertEqual(1, kernel.count(line),
                             "arp_ao_tap_weight no longer spells %r" % line)
        # The anchor that made the row inert must not come back as a co-existing term: a
        # numerator that adds the lift to the voxel is 1 at the lift for every voxel, which is
        # the defect, not a variant of the fix.
        self.assertNotIn("let n2 = near * near;", kernel)
        self.assertNotIn("k2 + n2", kernel)
        edge = text[text.index("fn arp_ao_voxel_edge("):]
        edge = edge[:edge.index("\n}") + 2]
        for line in (
            "    let res = max(arp_ao_scratch.y, 1u);",
            "    let cell = (arp_ao_field_hi() - arp_ao_field_lo()) / vec3<f32>(f32(res));",
            "    return max((cell.x + cell.y + cell.z) / 3.0, 1.0e-5);",
        ):
            self.assertEqual(1, edge.count(line),
                             "arp_ao_voxel_edge no longer spells %r" % line)
        entry = text[text.index("fn cs_dfao_sample("):]
        entry = entry[:entry.index("\n}") + 2]
        self.assertEqual(1, entry.count("    let lift = step_floor * 1.5;"))
        self.assertEqual(1, entry.count(
            "    let voxel = arp_ao_voxel_edge();"))
        self.assertEqual(1, entry.count("        var t = lift;"))
        self.assertEqual(1, entry.count(
            "                hit = open_fill * arp_ao_tap_weight(t, voxel, range_w,"
            " lift);"))
        # The ramp this kernel replaces is gone, not merely unused beside it.
        self.assertNotIn("clamp(1.0 - t / range_w, 0.0, 1.0)", text)

    def test_the_volume_the_kernel_measures_is_the_volume_the_build_wrote(self):
        """The kernel's voxel is the build's grid, or resolution means two things."""
        with open(os.path.join(SHADER_DIR, "arp_ao.wgsl"), encoding="utf-8") as handle:
            text = handle.read()
        # The volume is mapped in exactly one place per corner -- arp_ao_field_lo and
        # arp_ao_field_hi -- and cs_dfao_build, arp_ao_field_uv and arp_ao_voxel_edge all
        # read through those two. A third corner expression would be a third opinion on the
        # map, and a kernel measured against a different grid than the field it reads is
        # wrong in a way no picture localises. This is a tighter pin than the count of an
        # inflated-corner spelling it replaces: it holds for whatever the corners are, and
        # it forbids the range back out of them outright, because a corner that mentions
        # range_w is not one of these two lines.
        self.assertEqual(1, text.count("arp_ao_boxes[0].xyz"),
                         "the volume's near corner is derived more than once")
        self.assertEqual(1, text.count("arp_ao_boxes[1].xyz"),
                         "the volume's far corner is derived more than once")
        self.assertEqual(2, text.count("return arp_ao_boxes[0].xyz;")
                         + text.count("return arp_ao_boxes[1].xyz;"),
                         "the corners are not behind the two helpers the readers share")
        for spelling in ("arp_ao_boxes[0].xyz - vec3<f32>(range_w)",
                         "arp_ao_boxes[1].xyz + vec3<f32>(range_w)"):
            self.assertNotIn(spelling, text,
                             "the volume grew a range term again: %r" % spelling)

    def test_the_cpu_mirror_now_scores_the_same_weight_as_the_shader(self):
        """The mirror and the transcription are two readings of one entry, so they must agree.

        ``ao.dfao_tap_weight`` used to sit one line behind the entry, crediting the anchor with
        ``k^2 + n^2`` where the shader had moved to ``max(k, n)^2``. That gap made the mirror
        answer 0.85 for a contact the pass booked at 0.64, and the mirror is the function a
        caller outside the shader reaches for, so it is pinned against the transcription here
        across the whole window rather than at one tap: the two disagree everywhere except at
        the ends, and a case that only checked the ends would have passed on the stale copy.
        """
        near = self.lift()
        steps = [near + (self.RANGE - near) * i / 8.0 for i in range(9)]
        for voxel in (0.05, 0.1114, 0.25):
            for t in steps:
                self.assertAlmostEqual(
                    shader_tap_weight(t, voxel, self.RANGE, near),
                    ao_mod.dfao_tap_weight(t, voxel, self.RANGE, near),
                    places=6, msg="mirror drift at voxel %s, t %s" % (voxel, t))
        # The anchor is what the fix was for, so it is named in decimals as well as compared.
        for res, booked in ((32, 0.553885), (64, 0.749788), (128, 0.822517)):
            voxel = ao_mod.dfao_voxel_edge(self.CANOPY_LO, self.CANOPY_HI,
                                           self.CANOPY_RANGE_W, res)
            lift = self.lift(self.CANOPY_RANGE_W)
            self.assertAlmostEqual(
                booked, ao_mod.dfao_tap_weight(lift, voxel, self.CANOPY_RANGE_W, lift),
                places=6, msg="mirror anchor at res %d is no longer the law the frame books"
                              % res)
        # Guards that never depended on the numerator, kept on both readings so a future
        # edit to either side cannot drop the no-window answer or the wall.
        for args in ((0.2, 0.25, 0.1, 0.15), (0.05, 0.25, 0.1, 0.1), (0.1, 0.25, 0.1, 0.1)):
            self.assertEqual(0.0, ao_mod.dfao_tap_weight(*args))
            self.assertEqual(0.0, shader_tap_weight(*args))
        self.assertEqual(0.0, ao_mod.dfao_tap_weight(1.0, 0.25, self.RANGE, near))
        self.assertEqual(0.0, shader_tap_weight(1.0, 0.25, self.RANGE, near))
        self.assertIsNone(ao_mod.dfao_tap_weight(float("nan"), 0.25, 1.0, 0.15))
        self.assertIsNone(ao_mod.dfao_tap_weight(0.3, "x", 1.0, 0.15))

    # -- the kernel's own shape ------------------------------------------------

    def test_the_kernel_is_the_credited_angle_at_the_lift_and_zero_at_the_wall(self):
        """Both ends of the window, and nothing between them out of order.

        At the lift the entry credits ``s^2 / (k^2 + n^2)`` -- 0.0625 / 0.085 here, so 0.735 of
        the reach and 0.625 of ambient -- and it never hands a tap more than the ramp would
        have. At the wall the reach factor is 0, so the product is 0 and a tap the volume
        refuses matches a tap past it.
        """
        near = self.lift()
        self.assertAlmostEqual(0.625, self.weight(near), places=6)
        self.assertEqual(0.0, self.weight(self.RANGE))
        steps = [near + (self.RANGE - near) * i / 16.0 for i in range(17)]
        weights = [self.weight(t) for t in steps]
        self.assertTrue(all(later < earlier for earlier, later in zip(
            weights, weights[1:])), "the tap weight is not strictly falling: %s"
            % weights)
        self.assertTrue(all(0.0 <= w <= 1.0 for w in weights))

    def test_no_tap_is_worth_more_than_the_ramp_paid_it(self):
        """The bound the anchor bought survives the de-anchoring, term by term.

        ``max(k, n)^2 <= k^2 + n^2`` is why: the new numerator is never larger than the
        anchored one, the anchored one is never larger than the denominator for a tap at or
        past the lift, so the kernel can only ever take authority away from a tap relative to
        the shipped ramp and never give it one. Whatever the picture does, it cannot come out
        darker than the arithmetic that ``dfao.range`` and ``dfao.power`` were tuned against.
        The equality is now reserved for the two degenerate voxels rather than being the whole
        curve's value at the lift.
        """
        for t in (0.15, 0.2, 0.4, 0.7, 0.999, 1.0, 1.3):
            shipped = max(1.0 - t / self.RANGE, 0.0)
            self.assertLessEqual(self.weight(t), shipped + 1.0e-7,
                                 "tap at %s: kernel %r, ramp %r"
                                 % (t, self.weight(t), shipped))
        self.assertLess(self.weight(self.lift()), max(1.0 - self.lift() / self.RANGE, 0.0),
                        msg="equality belongs to the degenerate voxels, not to the lift")
        for voxel in (1.0e-9, 1.0e6):
            self.assertAlmostEqual(0.85, self.weight(self.lift(), voxel=voxel), places=6,
                                   msg="the degenerate limit is the anchored law, exactly")

    def test_the_contact_tap_itself_is_worth_different_at_different_resolutions(self):
        """The regression this edit exists for, pinned so the old law cannot return.

        Every published value of ``dfao.resolution`` on the shipped canopy books a different
        contact: 0.553885 at 32 voxels, 0.749788 at 64 (the default), 0.822517 at 128. Under the
        anchored numerator these were one number -- 0.850000 -- and that single equality is what
        made the row inert: 0 texels of 313,600 moved between 32, 64 and 128 at the shipped
        defaults, and 3 moved by one LSB with GTAO off (``docs/CONTRACT.md`` 10.107). Measured
        again on the card at this head the same three arms are three different pictures: on the
        tier D bake at 560x560, res 64 against res 32 moves 16,349 texels of 313,600 by more than
        one LSB inside the shipped stack (7.79%) and 16,748 with GTAO off (7.97%), res 128 moves
        16,862 (8.03%) and 17,351 (8.26%). The comparison is against the mean of the last sixteen
        frames of each arm rather than the single accumulated frame 10.107 compared, because an
        ARP frame never settles -- two consecutive frames of ONE state here differ by 4.6 LSB,
        which is more than this row is worth -- and a one-frame ruler cannot tell the two apart.
        On the DFAO term alone at 900x900 frame-filling the ladder reads -0.717 LSB mean against
        res 32 and -0.991 against res 128, 3.90 and 4.77 LSB inside the hottest crop.

        The direction is the one the row's own tooltip sells: a finer field is allowed a harder
        contact. It is also the ordering the shipped triple is allowed to have -- the anchor dips
        to 0.425000 where the voxel matches the lift, res 23.4 with the scene box as the volume,
        so a coarser pick than that comes back up toward the reach instead of down. All three
        published arms are finer than the dip now, which is why the bounds are spelled against
        the contact rather than only against the anchor: an anchor below the dip is running at
        the reach's own ceiling of 0.85, and a fixed absolute gap between two arms near a common
        asymptote measures the asymptote rather than the row's bite. ``contact`` -- what a walled
        texel actually loses -- has no ceiling to crowd against, so a fifth of it per doubling is
        a demand the row cannot meet by sitting still. The triple this file pinned before the
        volume was decoupled from the range (0.483231 / 0.639394 / 0.785331, contacts 0.516769 /
        0.360606 / 0.214669) passes every bound below as well: gaps 0.156 and 0.146, contact
        removed 30.2% then 40.5%, span 71.1% of the reachable window. Nothing here is a bound the
        old kernel met and the new one does not; the decimals are what the new grid books.
        """
        lift = self.lift(self.CANOPY_RANGE_W)
        anchors = {}
        for res in (32, 64, 128):
            voxel = ao_mod.dfao_voxel_edge(self.CANOPY_LO, self.CANOPY_HI,
                                           self.CANOPY_RANGE_W, res)
            anchors[res] = shader_tap_weight(lift, voxel, self.CANOPY_RANGE_W, lift)
        contact = {res: max(1.0 - anchors[res], 0.0) for res in anchors}
        self.assertAlmostEqual(0.553885, anchors[32], places=6)
        self.assertAlmostEqual(0.749788, anchors[64], places=6)
        self.assertAlmostEqual(0.822517, anchors[128], places=6)
        self.assertGreater(anchors[64], anchors[32] + 0.10,
                           "res 64 booked the same contact as res 32: %.6f" % anchors[64])
        for coarse, fine in ((32, 64), (64, 128)):
            self.assertGreater(anchors[fine], anchors[coarse] + 0.05,
                               "res %d booked the same contact as res %d: %.6f"
                               % (fine, coarse, anchors[fine]))
            self.assertLess(contact[fine], contact[coarse] * 0.8,
                            "doubling the grid took less than a fifth of the contact: "
                            "%d -> %d books %.6f against %.6f"
                            % (coarse, fine, contact[coarse], contact[fine]))
        self.assertGreater(anchors[128] - anchors[32], 0.6 * (0.85 - 0.425),
                           "the published triple spans less than three fifths of the window "
                           "the kernel can reach: %.6f" % (anchors[128] - anchors[32]))
        # The consequence the card sees: a texel whose rays all stop on the first tap is no
        # longer one constant dimmer, it is a function of the grid.
        self.assertAlmostEqual(0.4461150, contact[32], places=6)
        self.assertAlmostEqual(0.2502120, contact[64], places=6)
        self.assertAlmostEqual(0.1774832, contact[128], places=6)
        for coarse, fine in ((32, 64), (64, 128), (32, 128)):
            self.assertGreater(contact[coarse], contact[fine],
                               "a finer field did not darken the walled texel")
        for res in (32, 64, 128):
            voxel = ao_mod.dfao_voxel_edge(self.CANOPY_LO, self.CANOPY_HI,
                                           self.CANOPY_RANGE_W, res)
            lane = self.march([(lift, 1.0)] * 8, voxel=voxel,
                              range_w=self.CANOPY_RANGE_W)
            self.assertAlmostEqual(contact[res], lane, places=6,
                                   msg="the replay disagrees with the anchor at res %d" % res)

    def test_one_first_tap_outranks_every_tap_the_march_could_still_take(self):
        """One first tap outranks every tap the march could still take, as arithmetic.

        The march takes its first trusted tap at ``step_floor * 1.5`` and every later tap one
        ``step_floor`` further, so over the reach window a ray has exactly EIGHT chances after
        the first at every published resolution -- ``range_w / step_floor`` is 10 by construction,
        because ``step_floor`` is a tenth of ``dfao.range``. What this case pins is how the kernel
        spends its authority across those nine chances at the tier D cherry's own box (scene radius
        1.2939175, ``dfao.range`` 0.5, so ``range_w`` 0.6469588, ``step_floor`` 0.0646959, lift
        0.0970438):

        * res 32: the first tap books 0.5538851 and the eight that could follow sum to 0.4587494,
          which is 82.8 per cent of the one tap;
        * res 64 (the default): 0.7497881 against 0.5018393, 66.9 per cent;
        * res 128: 0.8225169 against 0.5142280, 62.5 per cent.

        One hit at the lift therefore outweighs everything the same ray could book for the rest of
        its life, and the second tap alone is worth a third of it (0.3435707 at the default). A ray
        that stops on its first tap contributes a constant times the hull fill of whatever it
        stopped on and nothing else: distance -- the only quantity a distance field is supposed to
        carry -- has no share in the answer, and the finer the grid the less share it has.

        That is the arithmetic half. The other half is what the field lets the march do with it.
        Under the field this kernel first shipped -- a union of world boxes, saturated everywhere
        its hulls reached -- the property above collapsed the lane into a pedestal: the instrumented
        march of that wave (1280x720, fill 0.80, ``taa.jitter 0``, 40 warm frames, HEAD ``f4b2a8f``,
        ``cache/probe/dev2/pic3.py`` and ``pic4.py``) booked every DFAO hit at ``t == lift`` -- the
        tap's own ``t / range_w`` read 0.1499 from its 25th to its 99th percentile -- a third of the
        rays booked from a probe already inside a foreign draw box, the rest from a foreign shell
        within one ``step_floor`` of the first probe, and the lane read 0.7582 mean with 0.0549
        spread against GTAO's 0.8296 and 0.1496. A texel whose rays each book one lift hit of hull
        fill ``f`` reads ``1 - f * w(lift)``, so that mean implied an effective fill of 0.3225.

        The occupied-cells field this head ships (dev2e's chain) stores true distance, so the march
        now travels: hits book at varied ``t``, and the same acceptance framing reads 0.78788 mean
        with 0.07235 spread -- wider than the pedestal's, still far inside GTAO's, with the crevice
        differential keeping its opposite sign (faces lose about 1.1 LSB more than crack walls).
        The kernel property is what keeps that travel local: a hit booked further out is worth less
        than the lift tap by the ratios pinned above, so contact stays contact instead of smearing
        down the ray.

        The consistency check below survives the change of field: the measured lane mean, divided
        by the first tap's weight, must still land inside the 0.27..0.38 fill band this asset's
        mesh leaf representations publish in ``README.md`` -- 0.2829 at this head against the
        saturated field's 0.3225, both inside -- so the mean cannot wander outside what the boxes'
        own fills can produce, whatever mix of taps books it.
        """
        rng = self.CANOPY_RANGE_W
        step = max(rng * 0.1, 1.0e-4)
        lift = self.lift(rng)
        self.assertAlmostEqual(10.0, rng / step, places=6,
                               msg="the reach window no longer holds ten taps, so the count "
                                   "this case is built on has moved")
        ratios = {}
        for res in (32, 64, 128):
            voxel = ao_mod.dfao_voxel_edge(self.CANOPY_LO, self.CANOPY_HI, rng, res)
            first = self.weight(lift, voxel=voxel, range_w=rng, near=lift)
            later = []
            t = lift + step
            while t < rng:
                later.append(self.weight(t, voxel=voxel, range_w=rng, near=lift))
                t += step
            self.assertEqual(8, len(later),
                             "res %d: the march has %d taps after the lift, not eight"
                             % (res, len(later)))
            self.assertLess(sum(later), first,
                            "res %d: the eight taps a ray could still take after its first sum "
                            "to %.6f against the first tap's %.6f, so a stopped ray is no longer "
                            "a constant and the first-tap dominance this case pins is wrong"
                            % (res, sum(later), first))
            ratios[res] = sum(later) / first
        self.assertAlmostEqual(0.8282393, ratios[32], places=6)
        self.assertAlmostEqual(0.6693082, ratios[64], places=6)
        self.assertAlmostEqual(0.6251884, ratios[128], places=6)
        self.assertLess(ratios[128], ratios[64])
        self.assertLess(ratios[64], ratios[32])
        # The default's own decimals, so a re-tuned kernel shows up here and not only in the
        # contact ladder the case above pins.
        voxel = ao_mod.dfao_voxel_edge(self.CANOPY_LO, self.CANOPY_HI, rng, 64)
        first = self.weight(lift, voxel=voxel, range_w=rng, near=lift)
        second = self.weight(lift + step, voxel=voxel, range_w=rng, near=lift)
        self.assertAlmostEqual(0.7497881, first, places=6)
        self.assertAlmostEqual(0.2576052, second, places=6)
        self.assertAlmostEqual(0.3435707, second / first, places=6)
        self.assertAlmostEqual(2.735330, lift / voxel, places=6)
        # The consistency check the docstring promises: the measured lane mean, divided by
        # the first tap's weight, stays inside the fill band this asset's leaf rows publish --
        # 0.78788 at this head (occupied-cells field), 0.7582 under the saturated union --
        # so the mean cannot wander outside what the boxes' own fills can produce.
        implied = (1.0 - 0.78788) / first
        self.assertGreater(implied, 0.27)
        self.assertLess(implied, 0.38)
        # And the same arithmetic bounds how far a travelling field can smear a contact: a
        # ray stopped one step past the lift keeps a third of the contact, so a hit booked
        # off the first tap is still a neighbour's touch and not the far wall's.
        self.assertGreater(second, 0.3 * first)
        self.assertLess(second, 0.4 * first)

    def test_a_near_hit_outranks_the_far_wall_by_the_inverse_square_law(self):
        """The owner's sentence, as arithmetic: close counts for more than far.

        The mid numbers are ``(1 - t) * 0.0625 / (0.0625 + t^2)`` written in longhand, not read
        back from the transcription: t 0.25 leaves 0.0625 / 0.125, t 0.5 leaves 0.0625 / 0.3125,
        t 0.75 leaves 0.0625 / 0.625. A tap three times as far out is worth an eighth of the
        nearer one (8.24), where the ramp called the same pair a factor of two, and half of a
        contact's weight is spent before the ray has crossed 0.54 of a voxel -- which is the
        softening doing its job: the field cannot localise inside a cell, so the fall starts one
        cell out.
        """
        for t in (0.2, 0.35, 0.5, 0.75, 0.9):
            self.assertAlmostEqual(self.by_hand(t), self.weight(t), places=6,
                                   msg="tap at %s" % t)
        self.assertAlmostEqual(0.375, self.weight(0.25), places=6)
        self.assertAlmostEqual(0.1, self.weight(0.5), places=6)
        self.assertAlmostEqual(0.025, self.weight(0.75), places=6)
        contact = self.weight(self.lift())
        self.assertGreater(self.weight(0.2), 8.0 * self.weight(0.6),
                           "a tap three times closer is worth less than eight times more")
        self.assertGreater(self.weight(0.28), 0.5 * contact)
        self.assertLess(self.weight(0.29), 0.5 * contact)
        self.assertLess((0.284 - self.lift()) / self.VOXEL, 0.6)

    # -- a fake field, weighted by hand ---------------------------------------

    def test_a_fake_field_march_lands_the_weighted_value_by_hand(self):
        """Two rays, two distances, one number a reader can re-derive in longhand.

        Both boxes closed (fill 1.0). The near ray stops on the lift and keeps 0.625. The far
        ray stops at t = 0.55, where the reach factor is 0.45 and the angle ratio is
        ``0.0625 / (0.0625 + 0.3025) = 0.0625 / 0.365``:

            0.45 * 0.0625 / 0.365 = 0.028125 / 0.365 = 0.0770548

        and the lane is ``1 - (0.625 + 0.0770548) / 2`` = 0.6489726. The same field under the
        shipped ramp scored the two taps 0.85 and 0.45 for a lane of 0.35: the wall tap kept
        more than half of the contact's authority, and that is the model this replaces. Under
        the anchored kernel the pair was 0.85 and 0.1047945 for 0.5226027 -- the shape already
        favoured the contact, and only the contact's own value was frozen.
        """
        far = 0.028125 / 0.365
        self.assertAlmostEqual(0.0770548, far, places=6)
        got = self.march([(0.15, 1.0), (0.55, 1.0)])
        self.assertAlmostEqual(0.6489726, got, places=6)
        self.assertAlmostEqual(1.0 - (0.625 + far) / 2.0, got, places=7)
        self.assertGreater(got, 0.5226027,
                           "de-anchoring must lighten the tap it stops pinning")
        self.assertGreater(got, 0.35,
                           "the kernel must occlude LESS than the ramp at the wall")
        self.assertAlmostEqual(got * got,
                               self.march([(0.15, 1.0), (0.55, 1.0)], power=2.0),
                               places=9, msg="dfao.power is still the outer exponent")

    def test_a_sparse_hull_and_a_closed_box_differ_only_by_fill(self):
        """The kernel multiplies the hull fraction; it does not replace it.

        The ruling moved the distance factor and nothing else, so a row whose triangles
        spread over a tenth of its box still scores a tenth of the tap, at whatever
        distance that tap is worth.
        """
        for t in (0.15, 0.4, 0.9):
            self.assertAlmostEqual(0.1 * self.weight(t), 1.0 - self.march([(t, 0.1)]),
                                   places=6)
        self.assertAlmostEqual(1.0 - self.march([(0.4, 1.0)]),
                               2.0 * (1.0 - self.march([(0.4, 0.5)])), places=6)

    def test_the_weighting_is_neutral_when_the_box_holds_no_window(self):
        """A wall at or inside the lift takes no tap, so the lane stays at 1.

        The march starts at ``step_floor * 1.5`` and breaks at the wall, so the kernel must
        answer 0 for a window that contains nothing -- that is what keeps ``dfao.range`` 0
        identity, and identity is what the composite's absent terms are specified against.
        It does, for both numerators, because the guard is the first line of the entry.

        The floor a walled texel keeps moved with the fix, and moved on purpose: an all-contact
        texel used to answer ``1 - reach(lift)`` = 0.15 whatever the grid, which is the flat
        self-occlusion the entry's comment used to tell, and it now answers ``1 - w(lift)`` =
        0.375 at the CPU voxel. That is the same quantity the row is now allowed to set, and on
        the shipped canopy it runs 0.517 / 0.361 / 0.215 across 32 / 64 / 128.
        """
        self.assertEqual(0.0, shader_tap_weight(0.2, 0.25, 0.1, 0.15))
        self.assertEqual(0.0, shader_tap_weight(0.05, 0.25, 0.1, 0.1))
        self.assertEqual(0.0, shader_tap_weight(0.1, 0.25, 0.1, 0.1))
        self.assertAlmostEqual(0.375, self.march([(self.lift(), 1.0)]), places=6)
        self.assertNotAlmostEqual(self.lift() / self.RANGE,
                                  self.march([(self.lift(), 1.0)]), delta=0.1,
                                  msg="the walled floor is no longer the lift over the range")
        worst = self.march([(self.lift(), 1.0)] * 8)
        for mix in ([(0.15, 1.0), (0.4, 1.0), (0.9, 1.0)], [(0.2, 1.0)] * 4,
                    [(0.15, 0.5)] * 4, [(0.99, 1.0)] * 4):
            self.assertGreaterEqual(self.march(mix), worst,
                                    "a field darker than all-contacts: %s" % mix)

    def test_the_kernel_stays_finite_over_every_degenerate_volume(self):
        """No input the stage can build mints a NaN, an infinity or an out-of-range tap.

        Both limits of the closed form are finite, and both are the anchored law: a cell wider
        than the box leaves the reach alone (``s = k`` cancels into the denominator), a
        collapsed one is credited the lift's angle and falls as ``(n / t)^2``. The clamps are
        what keep a caller that asks outside the window inside the answer.
        """
        near = self.lift()
        anchor = {1.0e-9: 0.85, 1.0e-5: 0.85, 0.25: 0.625, 1.0: 0.831296, 1.0e6: 0.85}
        for voxel in (1.0e-9, 1.0e-5, 0.25, 1.0, 1.0e6):
            for t in (near, 0.3, 0.999, 1.0, 1.5):
                got = self.weight(t, voxel=voxel)
                self.assertIsNotNone(got)
                self.assertTrue(got == got, "NaN at voxel %r t %r" % (voxel, t))
                self.assertLessEqual(0.0, got)
                self.assertGreaterEqual(1.0, got)
            self.assertAlmostEqual(anchor[voxel], self.weight(near, voxel=voxel), places=6,
                                   msg="the contact at voxel %r" % voxel)
            self.assertEqual(0.0, self.weight(1.0, voxel=voxel))
        self.assertAlmostEqual(0.7, self.weight(0.3, voxel=1.0e6), places=6,
                               msg="an unresolvable blocker is the shipped line")
        self.assertAlmostEqual(0.5 * (near / 0.5) ** 2, self.weight(0.5, voxel=1.0e-9),
                               places=6, msg="a point blocker is the pure inverse square")

    # -- the coupling to dfao.resolution --------------------------------------

    def test_a_coarse_field_flattens_the_weighting_and_a_fine_one_sharpens_it(self):
        """Why the tooltip now says the row weights as well as sizes.

        The voxel is ``span / resolution``, and the share of a contact's weight that a far tap
        keeps -- ``w(0.5) / w(lift)``, the shape of the curve rather than its height -- rises
        with the voxel, and in the limit it is the shipped ramp's own profile: a cell wider than
        the box answers ``0.5 / 0.85`` = 0.5882353 for a tap half the box out, which is what
        "falls back on the range falloff alone" means as arithmetic. A field too coarse to tell
        near from far is allowed no opinion about which is which. The ``s^2`` the two taps share
        cancels inside the ratio, so every row is ``(0.5 / 0.85) * (k^2 + n^2) / (k^2 + 0.25)``:
        monotone in the voxel even where the absolute weight is not, which is why this test reads
        ratios rather than the ladder of heights the anchored kernel used to pin.
        """
        ladder = [(1.0e-9, 0.0529412), (0.125, 0.0844291), (0.15, 0.0971398),
                  (0.25, 0.16), (0.5, 0.3205882), (1.0, 0.4811765), (1.0e6, 0.5882353)]
        ratios = []
        for voxel, want in ladder:
            ratio = self.weight(0.5, voxel=voxel) / self.weight(self.lift(), voxel=voxel)
            self.assertAlmostEqual(want, ratio, places=6, msg="voxel %r" % voxel)
            ratios.append(ratio)
        self.assertTrue(all(later > earlier for earlier, later in zip(
            ratios, ratios[1:])), "a coarser field did not flatten: %s" % ratios)
        self.assertAlmostEqual(0.5 / 0.85, ratios[-1], places=6,
                               msg="the coarse limit is the shipped ramp, not a third model")
        for t in (0.16, 0.25, 0.5, 0.9):
            sharp = [self.weight(t, voxel=k) / self.weight(self.lift(), voxel=k)
                     for k in (0.02, 0.05, 0.125, 0.25, 0.5, 2.0)]
            self.assertTrue(all(later > earlier for earlier, later in zip(
                sharp, sharp[1:])), "a tap at %s did not flatten with the voxel: %s"
                % (t, sharp))

    def test_the_voxel_edge_is_the_build_grid_and_halves_with_resolution(self):
        """``dfao_voxel_edge`` is ``scene / res``, averaged over axes, and not of the range.

        The third row used to be ``(2 + 2 * 1) / 4`` = 1.0 and its message was the law: the
        volume was the scene AABB inflated by ``range_w``, so the reach knob set the width of
        the grid it queries. That is what broke the monotone darkening -- at the shipped
        resolution 64 the domain's own five values came out 42.1434, 42.1120, 42.1147, 42.0906,
        42.0467 mean luma, brighter at 0.25 than at 0.12, because a cell five times wider
        cannot see the occluder the narrow query proved. The voxel is now the scene box over
        ``dfao.resolution`` and nothing else, which is the pin the last four lines add.
        """
        lo = [-1.0, -1.0, -1.0]
        hi = [1.0, 1.0, 1.0]
        self.assertAlmostEqual(0.5, ao_mod.dfao_voxel_edge(lo, hi, 0.0, 4), places=6)
        self.assertAlmostEqual(0.25, ao_mod.dfao_voxel_edge(lo, hi, 0.0, 8), places=6)
        self.assertAlmostEqual(0.5, ao_mod.dfao_voxel_edge(lo, hi, 1.0, 4), places=6,
                               msg="the range must not widen the volume it queries")
        for range_w in (0.0, 0.1, 0.5, 1.0, 10.0):
            self.assertAlmostEqual(0.5, ao_mod.dfao_voxel_edge(lo, hi, range_w, 4), places=9,
                                   msg="a reach of %s changed the grid" % range_w)
        self.assertAlmostEqual(2.0, ao_mod.dfao_voxel_edge([0.0, 0.0, 0.0],
                                                          [2.0, 4.0, 6.0], 0.0, 2),
                               places=6, msg="the mean of the three cell edges")
        self.assertEqual(ao_mod._DFAO_VOXEL_FLOOR,
                         ao_mod.dfao_voxel_edge([0.0] * 3, [0.0] * 3, 0.0, 64),
                         "a collapsed volume must not narrow the kernel to nothing")
        self.assertAlmostEqual(2.0, ao_mod.dfao_voxel_edge(lo, hi, 0.0, 0), places=6,
                               msg="a 0 row still gets the shader's max(res, 1u)")
        self.assertIsNone(ao_mod.dfao_voxel_edge([1.0, 2.0], [3.0, 4.0], 0.0, 4))
        self.assertIsNone(ao_mod.dfao_voxel_edge([0, 0, 0], [1, 1, float("nan")], 0.0, 4))

    def test_the_shipped_canopy_ladder_moves_the_weighting_as_well_as_the_box(self):
        """The tier D bake, as the frame reports it: the row is now the whole story.

        Measured off the live draw set (scene radius 1.2939 against ``dfao.range`` 0.5, so
        ``range_w`` 0.646959, scene AABB 2.499 x 1.725 x 2.588). At the default 64 voxels the
        kernel is 0.035478 wide -- the scene box over 64, which no value of ``dfao.range``
        changes, the last six lines being the point of the whole edit -- the lift sits at
        0.097044, 2.74 voxels, and the reachable window is 18.2 voxels across, so the weighting
        has somewhere to fall and a value of its own to fall from. The contact tap is 0.553885 /
        0.749788 / 0.822517 across the three published resolutions (see the case above), and a
        tap half the box out is 0.042934 / 0.044465 / 0.044865: monotone now, and monotone the
        other way from the straddled triple this case pinned before, because with every arm
        finer than the dip the tap's credited extent is the lift for all three and the voxel
        reaches the answer only through ``k^2`` in the denominator -- a finer cell localises the
        same blocker better, so it is worth slightly more rather than the coarse cell's inflated
        claim of being a wider blocker. Four per cent across the whole row: the mid-box tap is
        set by the inverse square and the reach, and the row's authority lives at the contact,
        which is where the picture is dark. The far wall barely answers at any of them --
        0.002737 / 0.002768 / 0.002775, a third of one per cent of ambient -- and the share of a
        contact that wall keeps falls with the row, 0.004942 at 32 voxels against 0.003374 at
        128, which is the tooltip's "a fine one lets a contact outweigh the far wall of the box"
        said in the one number that carries it.
        """
        range_w = self.CANOPY_RANGE_W
        lift = self.lift(range_w)
        self.assertAlmostEqual(0.097044, lift, places=5)
        seen = {}
        for res in (32, 64, 128):
            voxel = ao_mod.dfao_voxel_edge(self.CANOPY_LO, self.CANOPY_HI, range_w, res)
            seen[res] = voxel
            self.assertLess(shader_tap_weight(0.9 * range_w, voxel, range_w, lift),
                            0.01, "the far wall must barely answer")
        self.assertAlmostEqual(0.070956, seen[32], places=5)
        self.assertAlmostEqual(0.035478, seen[64], places=5)
        self.assertAlmostEqual(0.017739, seen[128], places=5)
        # The grid is the scene's: the reach knob walks the whole published domain and the
        # cell it queries in does not move. This is the regression the decoupled volume exists
        # for, stated as arithmetic next to the acceptance case that states it as a picture.
        for res, edge in seen.items():
            for rng in (0.0, 0.12, 0.25, 0.5, 1.0):
                self.assertAlmostEqual(
                    edge, ao_mod.dfao_voxel_edge(self.CANOPY_LO, self.CANOPY_HI,
                                                 rng * 1.2939175367355347, res),
                    places=9, msg="resolution %d at dfao.range %s found a different cell"
                                  % (res, rng))
        half = {res: shader_tap_weight(0.5 * range_w, voxel, range_w, lift)
                for res, voxel in seen.items()}
        self.assertAlmostEqual(0.042934, half[32], places=5)
        self.assertAlmostEqual(0.044465, half[64], places=5)
        self.assertAlmostEqual(0.044865, half[128], places=5)
        self.assertLess(half[32], half[64],
                        "the mid-box tap is not monotone in the row: 32 books %.6f "
                        "against 64's %.6f" % (half[32], half[64]))
        self.assertLess(half[64], half[128],
                        "the mid-box tap is not monotone in the row: 64 books %.6f "
                        "against 128's %.6f" % (half[64], half[128]))
        wall = {res: shader_tap_weight(0.9 * range_w, voxel, range_w, lift)
                for res, voxel in seen.items()}
        self.assertAlmostEqual(0.002737, wall[32], places=5)
        self.assertAlmostEqual(0.002768, wall[64], places=5)
        self.assertAlmostEqual(0.002775, wall[128], places=5)
        keep = {res: wall[res] / shader_tap_weight(lift, seen[res], range_w, lift)
                for res in seen}
        self.assertAlmostEqual(0.004942, keep[32], places=5)
        self.assertAlmostEqual(0.003691, keep[64], places=5)
        self.assertAlmostEqual(0.003374, keep[128], places=5)
        self.assertGreater(keep[64], keep[128],
                           "a finer field did not sharpen the contact against the wall")
        self.assertGreater(keep[32], keep[64], "res 32 was already sharper than the default")


# ---------------------------------------------------------------------------
# The contact start ceiling (CPU tier: the clamp is a device-free fact)
# ---------------------------------------------------------------------------


class TestContactStartCeiling(unittest.TestCase):
    """An inert half of ``contact.min_distance`` has to name its ceiling.

    The row is published 0.0..0.2 step 0.002 with a default of 0.01, and ``cs_contact``
    clamps the start to half the march distance before it derives the step:

        let length_max = max(par.contact_length * scene_r, 1.0e-4);
        let start = clamp(par.contact_min_distance * scene_r, 0.0, length_max * 0.5);

    At the shipped ``contact.length`` of 0.14 that ceiling is 0.07, so stops
    0.072..0.200 -- 65 of the 101 a caller can reach -- are one identical frame, and
    nothing outside the shader says which of them the picture ever saw. The rule this
    pins is the project rule: a switch that did nothing explains what limited it. The
    explanation is one line on ``stats()["arp"]["notes"]``, and these cases sweep the
    published range against a device-free stub of the stage state, so the wording, the
    boundary and the count are measured rather than asserted from the shader.
    """

    def setUp(self):
        self.spec = params_mod.spec("contact.min_distance")
        self.length_default = float(params_mod.default("contact.length"))

    def published(self):
        """Every stop the row advertises, off its own bounds and step."""
        count = int(round((self.spec.maximum - self.spec.minimum) / self.spec.step))
        return [self.spec.minimum + index * self.spec.step
                for index in range(count + 1)]

    def ctx(self, **over):
        """One stage state as ``encode`` sees it: the keys, and maybe a camera block."""
        state = {"contact.enable": True, "gtao.enable": False, "dfao.enable": False,
                 "contact.length": self.length_default,
                 "contact.min_distance": self.spec.default}
        camera = over.pop("camera", None)
        state.update(over)
        return type("C", (), {"state": state, "camera": camera})()

    def notes_at(self, **over):
        stage = AoStage(_FakeDevice())
        stage._note_contact_start(self.ctx(**over))
        return stage.notes()

    def test_the_shader_still_clamps_where_this_file_mirrors_it(self):
        """The mirror is only honest while it matches the entry line for line.

        ``arp_ao.wgsl`` is the authority and ``ao.py`` quotes it, so the two lines are
        pinned by text here: an edit that moves the clamp fails this case and forces the
        mirror to be re-read, instead of leaving a note that describes a march the GPU no
        longer runs.
        """
        with open(os.path.join(SHADER_DIR, "arp_ao.wgsl"), encoding="utf-8") as handle:
            text = handle.read()
        entry = text[text.index("fn cs_contact("):]
        entry = entry[:entry.index("\n}") + 2]
        self.assertEqual(1, entry.count(
            "let length_max = max(par.contact_length * scene_r, 1.0e-4);"))
        self.assertEqual(1, entry.count(
            "let start = clamp(par.contact_min_distance * scene_r, 0.0, "
            "length_max * 0.5);"))
        # ``start`` is the key's only read, which is what makes the clamped stops a
        # identical march rather than a weaker one: definition, step_world, travelled.
        self.assertEqual(3, len(re.findall(r"\bstart\b", entry)),
                         "cs_contact reads its clamped start a different number of times "
                         "than the mirror in ao.py assumes")

    def test_the_sweep_notes_exactly_the_inert_stops(self):
        """A note for every stop past half of ``contact.length`` and none below it.

        The expectation is the law stated in decimal, independently of the mirror: a stop
        is inert iff it is greater than half the march distance. 65 of the 101 published
        stops are, and the boundary stop 0.07 is honoured -- it sits on the ceiling, and
        the entry's clamp keeps a value that does not exceed it.
        """
        stops = self.published()
        self.assertEqual(101, len(stops))
        self.assertAlmostEqual(0.002, self.spec.step, places=9)
        self.assertAlmostEqual(0.2, self.spec.maximum, places=9)
        half = round(self.length_default / 2.0, 6)
        inert = []
        for value in stops:
            notes = self.notes_at(**{"contact.min_distance": value})
            self.assertLessEqual(len(notes), 1,
                                 "one stop wrote %d notes" % len(notes))
            if round(float(value), 6) > half:
                self.assertEqual(1, len(notes),
                                 "min_distance %.3f is past the %.3f ceiling and said "
                                 "nothing" % (value, half))
                inert.append(value)
            else:
                self.assertEqual([], notes,
                                 "min_distance %.3f reaches the march and was reported "
                                 "anyway" % (value,))
        self.assertEqual(65, len(inert),
                         "%d of the 101 published stops were inert, not the audited 65"
                         % len(inert))
        self.assertAlmostEqual(0.072, min(inert), places=6)
        self.assertAlmostEqual(0.200, max(inert), places=6)

    def test_the_note_names_the_effective_value_and_the_key_that_gates_it(self):
        """Whoever reads the reply learns both numbers and who owns the ceiling."""
        notes = self.notes_at(**{"contact.min_distance": 0.15})
        self.assertEqual(1, len(notes))
        line = notes[0]
        for token in ("contact.min_distance", "0.1500", "0.0700", "contact.length"):
            self.assertIn(token, line, line)
        self.assertEqual(len(line.splitlines()), 1, line)
        self.assertTrue(line.isascii(), line)
        self.assertTrue(all(ord(char) < 128 for char in line))

    def test_the_ceiling_follows_contact_length_and_not_a_hardcoded_number(self):
        """The note reports the bound of *this* frame, so it moves with the gate.

        A wide march honours a 0.15 start; a narrow one caps it at 0.05. The ceiling in
        the sentence tracks ``contact.length`` in both, because that is the only reading
        under which the note and the pass agree.
        """
        wide = self.notes_at(**{"contact.min_distance": 0.15, "contact.length": 0.4})
        self.assertEqual([], wide,
                         "a 0.4 march has room for a 0.15 start and said something")
        narrow = self.notes_at(**{"contact.min_distance": 0.15, "contact.length": 0.1})
        self.assertEqual(1, len(narrow))
        self.assertIn("0.0500", narrow[0], narrow[0])

    def test_a_scene_radius_cancels_out_of_the_ceiling(self):
        """The entry scales both sides by ``cam.eye.w``, so the note must not depend on it.

        The two ``1.0e-4`` floors are the only world-unit terms, and they bite far below
        any radius a session frames, which is why a state with no camera block reads as
        radius 1.0 and still agrees with the pass.
        """
        for radius in (0.2, 1.0, 40.0):
            cam = np.zeros(96, np.float32)
            cam[83] = radius
            notes = self.notes_at(**{"contact.min_distance": 0.15,
                                     "contact.length": 0.14,
                                     "camera": cam.tobytes()})
            self.assertEqual(1, len(notes), "radius %s: %s" % (radius, notes))
            self.assertIn("clamped to 0.0700", notes[0], notes[0])
        self.assertEqual(self.notes_at(**{"contact.min_distance": 0.15}),
                         self.notes_at(**{"contact.min_distance": 0.15,
                                          "camera": np.ones(96, np.float32).tobytes()}))

    def test_an_unreadable_state_writes_no_note(self):
        """The mirror refuses what the entry could not clamp, instead of guessing.

        ``coerce`` keeps a CLI state inside 0..0.2, so these shapes only arrive from a
        hand-built dict, and a sentence about a march nobody ran is worse than silence.
        """
        for value in (None, "wide", float("nan"), float("inf"), -1.0):
            self.assertEqual([], self.notes_at(**{"contact.min_distance": value}),
                             "min_distance %r produced a note" % (value,))

    def test_the_note_is_a_frame_note_and_not_a_session_one(self):
        """It names the value the caller has on the switch now.

        ``encode`` clears the frame notes and ``reset`` clears them too, so a start lifted
        back under the ceiling stops being reported in the same frame. The box-ceiling
        sentence beside it is deliberately the other shape -- once per session -- because
        a scene that overflows the table stays overflowing every frame.
        """
        stage = AoStage(_FakeDevice())
        stage._note_contact_start(self.ctx(**{"contact.min_distance": 0.15}))
        self.assertEqual(1, len(stage.notes()))
        stage._notes = []                       # what encode() does every frame
        stage._note_contact_start(self.ctx(**{"contact.min_distance": 0.01}))
        self.assertEqual([], stage.notes(), "an honoured start was still reported")
        stage._notes = []
        stage._note_contact_start(self.ctx(**{"contact.min_distance": 0.15}))
        self.assertEqual(1, len(stage.notes()))
        # ``reset`` re-arms the session ceiling sentence and leaves a frame note to the
        # next encode, which is this stage's existing split; ``dispose`` clears both.
        stage.reset("state")
        self.assertEqual(1, len(stage.notes()))
        stage.dispose()
        self.assertEqual([], stage.notes())

    def test_encode_puts_the_note_on_the_lane_before_the_pass_can_fail(self):
        """Wired into the frame, and not only into a helper nothing calls.

        The clamp is a fact about the parameters, so it belongs on the lane even for a
        block whose pipeline cannot be built: the device here is a stub, the contact pass
        fails into its own skip note, and both sentences stand together.
        """
        stage = AoStage(_FakeDevice())
        stage.encode(None, self.ctx(**{"contact.min_distance": 0.15}),
                     type("T", (), {})())
        notes = stage.notes()
        self.assertEqual(0, stage.lane_mask & LANE_CONTACT)
        self.assertTrue(any("min_distance" in line for line in notes), notes)
        self.assertTrue(any("skipped" in line for line in notes), notes)
        for line in notes:
            self.assertEqual(len(line.splitlines()), 1)
            self.assertTrue(line.isascii())

    def test_the_mirror_matches_the_entry_over_a_grid_of_march_lengths(self):
        """The clamp replayed by hand against the mirror, for every published stop.

        The expected column is the shader's own arithmetic in the shader's own order
        (world units, then back to radii) with no call into ``ao.py``. The two have to
        agree on which stops survive or the note is a second opinion, not a report.
        """
        for length in (0.14, 0.3, 0.6, 0.0):
            length_max = max(np.float32(length) * np.float32(1.0), np.float32(1.0e-4))
            ceiling = float(np.float32(length_max * np.float32(0.5)))
            for value in self.published():
                asked = float(np.float32(value))
                want = min(max(asked, 0.0), ceiling)
                got = ao_mod.contact_start_distance(value, length)
                self.assertIsNotNone(got)
                self.assertEqual(asked, got[0])
                self.assertEqual(want, got[1],
                                 "length %s stop %s: mirror %r, entry %r"
                                 % (length, value, got[1], want))
                self.assertEqual(want < asked, got[1] < got[0])


# ---------------------------------------------------------------------------
# The defaults ao.py falls back to are the table's, not a second copy of its own
# ---------------------------------------------------------------------------


class TestFallbackDefaultsMatchTheTable(unittest.TestCase):
    """One source of truth for a DFAO value, including the fallback of a partial state.

    ``_ensure_field`` reads ``dfao.resolution`` and ``dfao.range`` and ``_field_res``
    reads the edge again, each through ``_val`` -- which hands back the caller's own
    fallback when a state omits the key. Those were 32 and 0.25 against a table shipping
    64 and 0.5, so a bare state built a 32-cubed volume and then priced a 32-cubed
    scratch for it while ``stats()`` and every documented number described 64. Reachable
    only around ``ViewerRenderer.set_arp_params`` (which normalises), and unreachable
    through the CLI, which is exactly why it survived: two declared defaults, neither
    wrong on its own, disagreeing with the table and with each other.
    """

    def test_the_module_fallbacks_are_the_table_defaults(self):
        self.assertEqual(int(params_mod.default("dfao.resolution")),
                         ao_mod._DFAO_RESOLUTION_DEFAULT)
        self.assertEqual(float(params_mod.default("dfao.range")),
                         ao_mod._DFAO_RANGE_DEFAULT)
        self.assertEqual(float(params_mod.default("contact.length")),
                         ao_mod._CONTACT_LENGTH_DEFAULT)
        self.assertEqual(float(params_mod.default("contact.min_distance")),
                         ao_mod._CONTACT_MIN_DISTANCE_DEFAULT)

    def test_a_bare_state_sizes_the_volume_and_the_signature_at_the_table(self):
        """One reading, one number: the texture edge, the scratch cost and the key."""
        class _Sized(_TableDevice):
            def __init__(self):
                _TableDevice.__init__(self)
                self.sizes = []

            def create_texture(self, **kwargs):
                self.sizes.append(tuple(kwargs["size"]))
                return _TableDevice.create_texture(self, **kwargs)

        boxes = [(np.array([0, 0, 0], np.float32),
                  np.array([1, 1, 1], np.float32), 1.0)]
        device = _Sized()
        stage = AoStage(device)
        ctx = type("C", (), {"draws": _Draws(signature=1), "scene_aabb": None,
                             "state": {}})()
        want_res = int(params_mod.default("dfao.resolution"))
        want_rng = round(float(params_mod.default("dfao.range")), 6)
        self.assertTrue(stage._ensure_field(ctx, boxes), "a bare state built no volume")
        # The field texture and the two chamfer layers the chain sweeps through:
        # three textures, one edge, all decided by the same reading.
        self.assertEqual([(want_res, want_res, want_res)] * 3, device.sizes)
        self.assertEqual(want_res, stage._field_res(ctx))
        self.assertEqual((want_res, want_rng),
                         (stage._dfao_key[1], stage._dfao_key[2]),
                         "the rebuild key priced a range the table does not declare")

    def test_a_state_that_names_the_keys_still_wins(self):
        """The fallback is a fallback: a state that spells a key is never overruled."""
        stage = AoStage(_FakeDevice())
        named = type("C", (), {"state": {"dfao.resolution": 16,
                                         "dfao.range": 0.3}})()
        self.assertEqual(16, stage._field_res(named))
        small = type("C", (), {"state": {"dfao.resolution": 1}})()
        self.assertEqual(4, stage._field_res(small), "the volume floor moved")

    def test_no_private_default_is_left_in_the_dfao_readings(self):
        """Two readings, zero literals: the shipped source carries no second copy.

        The divergence was invisible because each number looked reasonable on its own.
        Pinning the absence of the old pair is cheap, and it is what stops the next edit
        from re-introducing one rather than reading the table.
        """
        with open(ao_mod.__file__, encoding="utf-8") as handle:
            source = handle.read()
        for needle in ('"dfao.resolution", 32', '"dfao.range", 0.25'):
            self.assertNotIn(needle, source,
                             "ao.py carries a private default again: %s" % needle)


# ---------------------------------------------------------------------------
# The cs_dfao_build gate (CPU tier: the dispatch is a device-free fact)
# ---------------------------------------------------------------------------

# One fill is one PASS, and the pass is a chain (task-arp2d): init, seed, four
# chamfer sweeps, encode -- six dispatches under one "arp_dfao_build" label.
# Every count below is a count of fills, kept in this constant so the
# arithmetic says what it means if the chain's length ever moves again.
BUILD_DISPATCHES = 6


class _GateObject:
    """One fake device resource: distinct per creation, and it says when it died.

    Identity is not incidental here. The gate's whole claim is that the texture the
    sample pass binds is the texture the last build filled, so a stand-in that answered
    the same object for every ``create_texture`` would let a rebuilt volume read as an
    untouched one and pass a frame on an empty texture.
    """

    def __init__(self, kind, label, size=None):
        self.kind = kind
        self.label = label
        self.size = size
        self.writes = []
        self.views = []
        self.destroyed = False

    def create_view(self, **kwargs):
        view = _GateObject("view", kwargs.get("label") or (self.label + "/view"))
        self.views.append(view)
        return view

    def destroy(self):
        self.destroyed = True


class _GatePass:
    """A compute pass that counts its dispatches and can be made to fail inside one."""

    def __init__(self, record, device):
        self._record = record
        self._device = device

    def set_pipeline(self, pipeline):
        self._record["pipeline"] = pipeline

    def set_bind_group(self, index, group):
        self._record["groups"].append((index, group))

    def dispatch_workgroups(self, *size):
        self._record["dispatches"] += 1
        self._record["extent"] = tuple(size)
        self._record["extents"].append(tuple(size))
        if self._device.fail_in == self._record["label"]:
            raise RuntimeError("injected failure in %s" % self._record["label"])

    def end(self):
        self._record["closed"] = True


class _GateEncoder:
    """The one door ``AoStage`` uses on an encoder: ``begin_compute_pass``."""

    def __init__(self, device):
        self._device = device

    def begin_compute_pass(self, **kwargs):
        record = {"label": kwargs.get("label"), "dispatches": 0, "groups": [],
                  "pipeline": None, "closed": False, "extents": []}
        self._device.passes.append(record)
        return _GatePass(record, self._device)


class _GateDevice:
    """Enough ``wgpu`` surface for a whole ``AoStage.encode`` to run with no GPU.

    The point is the pass ledger. ``stats()["dfao_builds"]`` and the absence of a
    ``cs_dfao_build`` dispatch could disagree with each other and agree with the frame
    just as happily, so every case below reads the ledger for the dispatch and the stats
    for the counter, and requires both.
    """

    def __init__(self):
        self.queue = self
        self.objects = []
        self.passes = []
        self.fail_in = None

    def _make(self, kind, label, size=None):
        obj = _GateObject(kind, label, size)
        self.objects.append(obj)
        return obj

    def create_texture(self, **kwargs):
        return self._make("texture", kwargs.get("label", ""), kwargs.get("size"))

    def create_buffer(self, **kwargs):
        return self._make("buffer", kwargs.get("label", ""), kwargs.get("size"))

    def create_sampler(self, **kwargs):
        return self._make("sampler", kwargs.get("label", ""))

    def create_bind_group_layout(self, **kwargs):
        return self._make("bind_group_layout", kwargs.get("label", ""))

    def create_bind_group(self, **kwargs):
        return self._make("bind_group", kwargs.get("label", ""))

    def create_pipeline_layout(self, **kwargs):
        return self._make("pipeline_layout", kwargs.get("label", ""))

    def create_compute_pipeline(self, **kwargs):
        return self._make("pipeline", kwargs.get("label", ""))

    def write_buffer(self, buf, offset, data):
        buf.writes.append(bytes(data))

    def volumes(self):
        """Every DFAO volume this device was asked to create, oldest first."""
        return [obj for obj in self.objects if obj.label == "arp_dfao_field"]

    def dispatches(self, label):
        return sum(record["dispatches"] for record in self.passes
                   if record["label"] == label)

    def passes_named(self, label):
        return [record for record in self.passes if record["label"] == label]


class _GateTargets:
    """The three views the AO lanes read, plus the attributes it publishes onto."""

    def __init__(self, width, height):
        self.visibility_view = _GateObject("view", "gate_visibility_view")
        self.depth_view = _GateObject("view", "gate_depth_view")
        self.hiz_view = _GateObject("view", "gate_hiz_view")
        self.width = width
        self.height = height
        self.hiz_mips = 1


class TestDfaoBuildGate(unittest.TestCase):
    """``cs_dfao_build`` rides the refill of the volume, not the frame (SPEC 5.3).

    The waste was structural: ``_ensure_field`` already keys the distance field on
    (representation, resolution, range) and measured one rebuild in 34 frames on the shipped
    asset, while the pass that fills it ran on every encoded frame -- ``res`` cubed
    cells swept, to recompute bytes that were already there. These cases pin the removed
    work from both sides: a steady frame issues no build, and every event that could
    leave the volume wrong issues exactly one.

    Two things make this more than ``if not refilled: return``, and both are tested by
    name rather than argued:

    * the build pass also reads the scene radius off the per-frame camera block
      (``arp_ao_cam.eye.w``), which the rebuild key never names, so the gate has to know
      about it (:meth:`AoStage._build_inputs`);
    * the answer is a claim about one texture object, so every case that skips a build
      also shows the volume is the same live object the last build filled, and every
      case that invalidates shows it is a different one or a destroyed one.
    """

    WIDTH = 64
    HEIGHT = 32

    def setUp(self):
        self.device = _GateDevice()
        self.module = _GateObject("module", "arp_ao")
        self.targets = _GateTargets(self.WIDTH, self.HEIGHT)
        # DFAO alone: the pass ledger then has exactly two names in it and the counts
        # below cannot be somebody else's dispatch.
        self.state = base_state(**{"gtao.enable": False, "contact.enable": False,
                                   "dfao.resolution": 8, "dfao.steps": 4})
        self.draws = _Draws(signature=1)

    def new_stage(self):
        return AoStage(self.device,
                       module_provider=lambda d, n, inc: self.module)

    def ctx(self, frame=1, state=None, draws=None, width=None, height=None,
            radius=SCENE_RADIUS):
        """One frame's context. ``frame`` moves the jitter and the frame index.

        Deliberately: the jitter and the frame counter are the only lanes of the camera
        block a steady scene moves, and a gate keyed on the block would never fire. The
        cases below vary ``frame`` across every skipped frame so that "steady" means
        "the camera block churned and nothing the build reads moved".
        """
        width = self.WIDTH if width is None else width
        height = self.HEIGHT if height is None else height
        state = self.state if state is None else state
        cam, _jx, _jy = pack_camera(width, height, frame)
        cam[83] = radius
        ctx = type("C", (), {})()
        ctx.camera = cam.tobytes()
        ctx.params = pack_params(state).tobytes()
        ctx.hiz = np.array([width, height, 1, 0.0, 1.0 / width, 1.0 / height,
                            0.0, 0.0], np.float32).tobytes()
        ctx.state = state
        ctx.draws = self.draws if draws is None else draws
        ctx.scene_revision = 1
        ctx.camera_revision = frame
        ctx.frame_index = frame
        ctx.jitter = (0.0, 0.0)
        ctx.scene_aabb = ((-1.0, 0.0, -1.0), (1.0, 1.0, 1.0))
        ctx.scene_radius = radius
        ctx.srgb_target = 0
        ctx.target_format = "rgba8unorm"
        return ctx

    def frame(self, stage, ctx):
        """One encoded frame, and the note lane has to stay clean for it to count."""
        stage.ensure(ctx)
        stage.encode(_GateEncoder(self.device), ctx, self.targets)
        self.assertEqual([], stage.notes(), "the frame was not encoded clean")
        self.assertTrue(stage.lane_mask & LANE_DFAO, "the DFAO lane did not run")

    def drain(self, stage, count=5, **over):
        for step in range(count):
            self.frame(stage, self.ctx(frame=step + 1, **over))

    # -- the steady case ---------------------------------------------------

    def test_a_steady_frame_issues_no_build_pass(self):
        stage = self.new_stage()
        self.drain(stage, 6)
        stats = stage.stats()
        self.assertEqual(BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"),
                         "six clean frames issued %d build dispatches (= %d passes): "
                         "the gate does not hold"
                         % (self.device.dispatches("arp_dfao_build"),
                            self.device.dispatches("arp_dfao_build")
                            // BUILD_DISPATCHES))
        self.assertEqual(6, self.device.dispatches("arp_dfao_sample"),
                         "the consumer still has to run every frame; only the fill moved")
        self.assertEqual(1, stats["dfao_rebuilds"])
        self.assertEqual(1, stats["dfao_builds"])
        self.assertEqual(6, stats["dfao_frames"])
        self.assertEqual(5, stats["dfao_build_skips"])

    def test_the_skipped_build_is_the_whole_pass_and_not_a_narrower_one(self):
        """A frame that skips must not shrink the sample pass it still encodes."""
        stage = self.new_stage()
        self.drain(stage, 1)
        first = self.device.passes_named("arp_dfao_sample")[0]
        self.drain(stage, 3)
        later = self.device.passes_named("arp_dfao_sample")[-1]
        self.assertEqual(first["extent"], later["extent"])
        self.assertEqual(1, first["dispatches"])
        self.assertEqual(len(first["groups"]), len(later["groups"]))

    def test_the_volume_a_skip_reads_is_the_one_the_build_filled(self):
        """The texture-lifetime evidence, read off the device rather than asserted.

        One volume object across six frames, alive, and both of its views made from it:
        that is what makes a skipped fill safe instead of merely cheap.
        """
        stage = self.new_stage()
        self.drain(stage, 1)
        volume = stage._shared["field_texture"]
        read_view = stage._shared["field_view"]
        write_view = stage._shared["field_write_view"]
        self.drain(stage, 5)
        self.assertIs(volume, stage._shared["field_texture"])
        self.assertIs(read_view, stage._shared["field_view"])
        self.assertIs(write_view, stage._shared["field_write_view"])
        self.assertFalse(volume.destroyed, "a skipped fill on a dead volume is garbage")
        self.assertEqual([volume], self.device.volumes(),
                         "the steady frames created another volume")
        self.assertIs(stage._dfao_volume, volume)
        self.assertIn(read_view, volume.views)
        self.assertIn(write_view, volume.views)

    def test_the_fill_dispatch_covers_the_whole_volume_once(self):
        """The build that did run covered ``res`` cubed workgroups, as it always did."""
        stage = self.new_stage()
        self.drain(stage, 4)
        build = self.device.passes_named("arp_dfao_build")
        self.assertEqual(1, len(build))
        res = int(self.state["dfao.resolution"])
        blocks = (res + 3) // 4
        self.assertEqual((blocks, blocks, blocks), build[0]["extent"])
        self.assertTrue(build[0]["closed"], "the pass has to close even so")

    def test_the_fill_is_a_chain_in_the_shader_s_own_order(self):
        """One fill = six dispatches, and the seed's extent names the box workgroup.

        The chain the shader header documents: init, seed, forward-forward-backward
        chamfer, encode. The seed walks one workgroup per buffered ROW plus one for
        the box-only records, and the rows buffer is padded to one row even when no
        record carries triangles -- so a bounds-only fixture seeds its boxes from
        workgroup 1, and a plain ``rows + 1`` extent would leave a boxes-only scene
        unseeded. The ledger reads the dispatch sizes, so the shape is pinned from
        the outside without naming a single entry.
        """
        stage = self.new_stage()
        self.drain(stage, 4)
        build = self.device.passes_named("arp_dfao_build")
        self.assertEqual(1, len(build))
        res = int(self.state["dfao.resolution"])
        blocks = (res + 3) // 4
        volume = (blocks, blocks, blocks)
        # _Draws carries a bounds-only record: no triangles, so the rows buffer
        # holds its one padded row and the box workgroup is workgroup 1.
        self.assertEqual([volume, (2, 1, 1), volume, volume, volume, volume],
                         build[0]["extents"],
                         "the chain's shape moved: %s" % (build[0]["extents"],))
        self.assertEqual(BUILD_DISPATCHES, len(build[0]["extents"]))

    def test_a_triangle_record_change_moves_the_rebuild_key(self):
        """The seed tables are the field's content, so they ride the rebuild key.

        A draw set with no explicit signature is keyed on its payload, and the
        payload is no longer the box list alone: the rows the seed stamps triangles
        from are bytes the field is built from, so a record whose index facts moved
        is a different field even with identical bounds -- and the gate has to fill
        for it without any box moving. Steady frames over the same records still
        settle back to reading.
        """
        streams = {"vertex_buffer": object(), "index_buffer": object(),
                   "params_buffer": object()}

        def draws(count):
            return type("D", (), dict(streams, records=[type("R", (), {
                "bounds": np.array([BOX_LO, BOX_HI], np.float32),
                "index_base": 0, "vertex_base": 0, "index_count": count,
                "params_row": 0})()]))()

        stage = self.new_stage()
        self.draws = draws(12)
        self.drain(stage, 2)
        self.assertEqual(BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        self.draws = draws(36)
        self.drain(stage, 1, draws=self.draws)
        self.assertEqual(2 * BUILD_DISPATCHES,
                         self.device.dispatches("arp_dfao_build"),
                         "three times the triangles at the same bounds, and no fill: "
                         "the seed tables are not in the rebuild key")
        self.assertEqual(2, stage.stats()["dfao_rebuilds"],
                         "the key itself moved, so the volume is re-made with it")
        self.assertEqual(2, stage.stats()["dfao_builds"])
        self.drain(stage, 2, draws=self.draws)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))

    def test_a_triangle_moved_in_place_rebuilds_through_a_warm_signature_cache(self):
        """The identity caches hold the box table, never the seed it stamps.

        task-arp6b's cache shape keyed the whole signature on the box list's
        identity, and the box cache hands back that same list object whenever the
        draw set and its content revision stand still -- which is precisely the
        state of a record whose triangles moved under it: same object, same
        bounds, same revision. Under that shape the moved triangle never reached
        the rebuild key and the field froze on it. The ruling the merged gate
        lands on: only the box-byte digest is identity-cached; the seed-table
        hash is recomputed every frame and always rides the key, so this case
        rebuilds. The steady tail after it settles back to reading, which is what
        the cache is for.
        """
        streams = {"vertex_buffer": object(), "index_buffer": object(),
                   "params_buffer": object()}
        record = type("R", (), {
            "bounds": np.array([BOX_LO, BOX_HI], np.float32),
            "index_base": 0, "vertex_base": 0, "index_count": 12,
            "params_row": 0})()
        self.draws = type("D", (), dict(streams, records=[record]))()

        stage = self.new_stage()
        self.drain(stage, 2)
        self.assertEqual(BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        stats = stage.stats()
        self.assertEqual(1, stats["dfao_build_skips"],
                         "the second frame did not read the warm caches, so the "
                         "mutation below is not exercising the identity path")
        # The triangle changes under a draw set and a content revision that do
        # not move: the box cache answers from its key and hands back the same
        # list object, so the identity cache fires and the box digest repeats.
        # The rows the seed stamps are the key's other half, and only a fresh
        # walk of them can see this move.
        record.index_count = 36
        self.drain(stage, 1)
        self.assertEqual(2 * BUILD_DISPATCHES,
                         self.device.dispatches("arp_dfao_build"),
                         "three times the triangles under warm caches, and no fill: "
                         "the seed-table hash stopped riding the rebuild key")
        self.assertEqual(2, stage.stats()["dfao_rebuilds"],
                         "the key itself moved, so the volume is re-made with it")
        self.assertEqual(2, stage.stats()["dfao_builds"])
        self.drain(stage, 2)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        self.assertEqual(3, stage.stats()["dfao_build_skips"],
                         "a steady scene after the move is not reading")

    def test_an_all_mesh_scene_seeds_a_whole_box_table(self):
        """The shipped asset's shape: every record carries triangles, so the
        box-only table is EMPTY -- and the queue refuses an empty write.

        This is the failure the dev2d lane died hunting on the real scene: the
        pad arithmetic floored ``(16 // 32)`` to zero pads and an empty payload,
        the fill cost its note every frame and the build chain never ran once
        (the captured note: ``arp ao dfao skipped: Invalid data_offset``). The
        arithmetic now pads in whole units and truncates the surplus, so an
        empty table still writes its whole extent: a truncated pair, which
        ``arrayLength / 2`` reads as zero box rows and no seed work at all.
        """
        streams = {"vertex_buffer": object(), "index_buffer": object(),
                   "params_buffer": object()}
        self.draws = type("D", (), dict(streams, records=[type("R", (), {
            "bounds": np.array([BOX_LO, BOX_HI], np.float32),
            "index_base": 0, "vertex_base": 0, "index_count": 12,
            "params_row": 0})()]))()
        stage = self.new_stage()
        self.drain(stage, 2)
        tables = [obj for obj in self.device.objects
                  if obj.label == "arp_dfao_seed_boxes"]
        self.assertEqual(1, len(tables))
        self.assertTrue(tables[0].writes, "the box seed table was never written")
        payload = tables[0].writes[-1]
        self.assertEqual(tables[0].size, len(payload),
                         "a short write leaves the buffer's tail as stale geometry")
        self.assertGreater(len(payload), 0, "the queue refuses an empty write")

    def test_the_box_seed_table_covers_its_pairs_when_it_has_any(self):
        """The other fixture shape: box-only records present, pairs whole.

        A non-empty box table is a multiple of the 32-byte pair, so the pad
        contributes nothing and every write is the exact payload the seed plan
        named -- the shape the bounds-only fixtures always exercised, pinned so
        the truncation fix cannot regress it.
        """
        stage = self.new_stage()
        self.drain(stage, 2)
        tables = [obj for obj in self.device.objects
                  if obj.label == "arp_dfao_seed_boxes"]
        self.assertEqual(1, len(tables))
        payload = tables[0].writes[-1]
        self.assertEqual(tables[0].size, len(payload))
        self.assertEqual(32, len(payload),
                         "one bounds-only record is one whole lo/hi pair")
        pair = np.frombuffer(payload, np.float32).reshape(2, 4)
        lo, hi = pair[0][:3], pair[1][:3]
        self.assertTrue((hi >= lo).all(),
                        "the pair reached the buffer swapped: lo before hi is the "
                        "plan's order, and an inverted pair seeds nothing")

    # -- the lane's liveness claim (the cull's ``active``, scoped) ---------

    def test_a_lane_that_never_completes_reports_itself_inactive(self):
        """The dead-pass shape, held by a test and not only by a note.

        A build chain that fails every frame costs a note and not the frame --
        the fault-tolerance contract -- but it must not be able to hide behind
        the note: ``stats()`` carries the cull's ``active`` claim scoped to the
        lane, and this case holds the claim, the counters and the frame's own
        survival against an injected failure in every build pass.
        """
        stage = self.new_stage()
        self.device.fail_in = "arp_dfao_build"
        for step in range(3):
            ctx = self.ctx(frame=step + 1)
            stage.ensure(ctx)
            stage.encode(_GateEncoder(self.device), ctx, self.targets)
            self.assertEqual(
                [], [n for n in stage.notes()
                     if "injected failure in arp_dfao_build" not in n],
                "the failure surfaced through some other door")
            self.assertFalse(stage.lane_mask & LANE_DFAO,
                             "a failed lane published its view anyway")
        stats = stage.stats()
        self.assertEqual(0, stats["dfao_builds"], "no build ever completed")
        self.assertEqual(0, stats["dfao_frames"],
                         "no encode ever reached its last dispatch")
        self.assertEqual(3, stats["dfao_asks"])
        self.assertFalse(stats["active"],
                         "a lane asked three times and served none is a dead pass")
        self.assertIn("injected failure in arp_dfao_build", stats.get("error", ""),
                      "the claim names the fault it died of")
        self.assertTrue(stage.outputs_ready,
                        "and the frame itself survived, as the contract says")

    def test_a_lane_that_built_once_stays_alive_through_its_skips(self):
        """The healthy shape: a skipped fill is the gate working, not a death.

        ``dfao_asks`` counts every frame the lane was enabled, ``dfao_frames``
        every encode that completed, and one completed frame keeps the claim
        alive forever after -- a later frame that costs a note is the
        fault-tolerance contract, not a dead pass.
        """
        stage = self.new_stage()
        self.drain(stage, 6)
        stats = stage.stats()
        self.assertEqual(6, stats["dfao_asks"])
        self.assertEqual(6, stats["dfao_frames"])
        self.assertEqual(1, stats["dfao_builds"])
        self.assertTrue(stats["active"],
                        "a served lane with a working gate is alive")
        self.assertNotIn("error", stats, "a live lane names no fault")

    def test_a_lane_nobody_asked_for_is_not_accused_of_death(self):
        """A switch that is off is not a dead pass.

        The claim's scope is the lane that was asked for: a state with the DFAO
        switch off never increments ``dfao_asks``, so ``active`` stays true and
        no reader of the row can read an off lane as a failed one.
        """
        state = base_state(**{"gtao.enable": False, "contact.enable": False,
                              "dfao.enable": False, "dfao.resolution": 8,
                              "dfao.steps": 4})
        stage = self.new_stage()
        ctx = self.ctx(state=state)
        stage.ensure(ctx)
        stage.encode(_GateEncoder(self.device), ctx, self.targets)
        stats = stage.stats()
        self.assertEqual(0, stats["dfao_asks"])
        self.assertTrue(stats["active"])
        self.assertNotIn("error", stats)


    def test_a_new_draw_set_fills(self):
        stage = self.new_stage()
        self.drain(stage, 3)
        self.draws = _Draws(signature=2)
        self.drain(stage, 1, draws=self.draws)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        self.assertEqual(2, stage.stats()["dfao_rebuilds"])
        self.assertTrue(self.device.volumes()[0].destroyed,
                        "the replaced volume is destroyed, not merely unreferenced")
        self.drain(stage, 2, draws=self.draws)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"),
                         "and the frames after it settle back to reading")

    def test_a_moved_box_without_a_new_signature_fills(self):
        """Without an explicit signature the digest is the key, so a moved box rebuilds.

        With one, the caller has said the table is the same table, and a changed box
        count is still caught: it is an input the pass reads (``arp_ao_scratch.x``) and
        the rebuild key does not name it, which is the second gap the gate closes.
        """
        stage = self.new_stage()
        self.drain(stage, 2)
        self.assertEqual(BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        moved = type("D", (), {"signature": 1, "records": list(self.draws.records)}
                      )()
        moved.records.append(type("R", (), {"bounds": np.array(
            [(10.0, 10.0, 10.0), (11.0, 11.0, 11.0)], np.float32)})())
        self.drain(stage, 1, draws=moved)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"),
                         "a longer table is a field with one more occluder in it")
        self.assertEqual(1, stage.stats()["dfao_rebuilds"],
                         "the rebuild key did not move; the gate caught it on the pass's own input")
        self.drain(stage, 2, draws=moved)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))

    def test_a_box_content_change_without_a_signature_fills(self):
        stage = self.new_stage()
        plain = type("D", (), {"records": [
            type("R", (), {"bounds": np.array([BOX_LO, BOX_HI], np.float32)})()]})()
        self.draws = plain
        self.drain(stage, 2)
        self.assertEqual(BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        moved = type("D", (), {"records": [
            type("R", (), {"bounds": np.array(
                [(0.2, 0.08, -0.5), (1.2, 1.0, 0.5)], np.float32)})()]})()
        self.drain(stage, 1, draws=moved)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        self.assertEqual(2, stage.stats()["dfao_rebuilds"])
        self.drain(stage, 2, draws=moved)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))

    def test_a_resolution_change_fills_and_rebuilds(self):
        stage = self.new_stage()
        self.drain(stage, 3)
        state = base_state(**{"gtao.enable": False, "contact.enable": False,
                              "dfao.resolution": 16, "dfao.steps": 4})
        self.drain(stage, 1, state=state)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        self.assertEqual(2, stage.stats()["dfao_rebuilds"])
        res = self.device.passes_named("arp_dfao_build")[-1]["extent"]
        self.assertEqual((4, 4, 4), res, "the refill covers the new edge, not the old")
        self.drain(stage, 2, state=state)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))

    def test_a_range_change_fills(self):
        stage = self.new_stage()
        self.drain(stage, 3)
        state = base_state(**{"gtao.enable": False, "contact.enable": False,
                              "dfao.resolution": 8, "dfao.steps": 4,
                              "dfao.range": 0.6})
        self.drain(stage, 1, state=state)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        self.assertEqual(2, stage.stats()["dfao_rebuilds"])

    def test_a_scene_radius_change_fills_without_a_rebuild(self):
        """The one input of the build pass the rebuild key cannot see.

        ``cs_dfao_build`` multiplies ``dfao.range`` by ``arp_ao_cam.eye.w`` to get the
        world distance the field saturates over, and it inflates the scene box by that
        same number. The radius lives in the per-frame camera block and
        ``_dfao_signature`` never names it, so a gate built on the rebuild answer alone
        would hold a stale field through a radius change -- every texel in it wrong, and
        every counter in ``stats()`` reading calm. Keying the rebuild on it instead would
        allocate a fresh volume for a field whose box table did not move. So the radius
        is the gate's own input: fill, no rebuild.
        """
        stage = self.new_stage()
        self.drain(stage, 3)
        self.drain(stage, 1, radius=SCENE_RADIUS * 1.5)
        stats = stage.stats()
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"),
                         "a moved radius changed every texel of the field it filled")
        self.assertEqual(1, stats["dfao_rebuilds"],
                         "and it did that without repacking the box table")
        self.assertIs(self.device.volumes()[0], stage._shared["field_texture"])
        self.drain(stage, 2, radius=SCENE_RADIUS * 1.5)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))

    def test_a_viewport_resize_fills_a_new_volume(self):
        stage = self.new_stage()
        self.drain(stage, 3)
        old = stage._shared["field_texture"]
        self.targets = _GateTargets(96, 48)
        self.drain(stage, 1, width=96, height=48)
        self.assertTrue(old.destroyed, "the resize released the volume it invalidated")
        new = stage._shared["field_texture"]
        self.assertIsNot(old, new)
        self.assertEqual((8, 8, 8), tuple(new.size))
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"),
                         "a created texture has no contents until the fill says so")
        self.assertEqual(2, stage.stats()["dfao_rebuilds"])
        self.drain(stage, 2, width=96, height=48)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))

    def test_a_stage_reset_fills(self):
        """``reset(reason)``: the documented contract is that the field comes back."""
        stage = self.new_stage()
        self.drain(stage, 3)
        volume = stage._shared["field_texture"]
        stage.reset("scene changed")
        self.assertIsNone(stage._dfao_volume,
                          "a reset disarms the gate and not only the rebuild key")
        self.drain(stage, 1)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        self.assertEqual(2, stage.stats()["dfao_rebuilds"])
        self.assertTrue(volume.destroyed)
        self.drain(stage, 2)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))

    def test_turning_dfao_off_and_on_fills(self):
        """The switch tears nothing down, and the frames inside the gap reach no gate.

        ``dfao.enable`` off leaves the volume allocated and filled, so a skip would in
        fact be sound -- and is still not taken. A frame that does not run ``_encode_dfao``
        does not re-validate the claim either, and ``encode`` disarms it on that account:
        the refill happens on the way back in, and the case is an invalidation event
        rather than a hole to argue about.
        """
        stage = self.new_stage()
        self.drain(stage, 2)
        volume = stage._shared["field_texture"]
        off = base_state(**{"gtao.enable": False, "contact.enable": False,
                            "dfao.enable": False, "dfao.resolution": 8,
                            "dfao.steps": 4})
        for step in (1, 2):
            ctx = self.ctx(frame=step + 10, state=off)
            stage.ensure(ctx)
            stage.encode(_GateEncoder(self.device), ctx, self.targets)
            self.assertFalse(stage.lane_mask & LANE_DFAO)
            self.assertIsNone(stage._dfao_volume,
                          "a frame without the lane leaves no claim behind")
        self.assertIs(volume, stage._shared["field_texture"])
        self.assertFalse(volume.destroyed)
        self.drain(stage, 3)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"),
                         "the first frame back fills rather than trusting the gap")
        self.assertEqual(1, stage.stats()["dfao_rebuilds"],
                         "and it fills the volume it already had: no reallocation")
        self.assertIs(volume, stage._shared["field_texture"])

    def test_a_disposed_stage_fills_the_volume_it_recreates(self):
        """The device-lost shape: everything is thrown away and re-made from nothing."""
        stage = self.new_stage()
        self.drain(stage, 2)
        stage.dispose()
        self.assertEqual([], self.device.volumes()[1:])
        self.assertIsNone(stage._dfao_volume)
        self.assertIsNone(stage._shared.get("field_texture"))
        self.drain(stage, 2)
        self.assertEqual(2, len(self.device.volumes()))
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        self.assertFalse(self.device.volumes()[-1].destroyed)
        self.drain(stage, 1)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))

    def test_a_frame_that_failed_to_fill_leaves_no_claim_behind(self):
        """The gate is armed after the dispatch, so a half frame cannot bank a fill.

        The one way this optimisation goes wrong quietly is a frame that creates a volume,
        tells ``_ensure_field`` it rebuilt, and then never fills it -- because the encoder
        was dropped, or because the pass raised on the way out. ``_dfao_volume`` is set
        only past the dispatch, so the next frame is a first frame again.
        """
        stage = self.new_stage()
        self.device.fail_in = "arp_dfao_build"
        ctx = self.ctx(frame=1)
        stage.ensure(ctx)
        stage.encode(_GateEncoder(self.device), ctx, self.targets)
        self.assertFalse(stage.lane_mask & LANE_DFAO,
                         "the block failed, and one failing block never kills a frame")
        self.assertEqual(1, len(self.device.passes_named("arp_dfao_build")),
                         "the pass was opened and closed around the failure")
        self.assertTrue(self.device.passes_named("arp_dfao_build")[0]["closed"])
        self.assertEqual(0, stage.stats()["dfao_builds"],
                         "a dispatch that never completed is not a fill")
        self.assertIsNone(stage._dfao_volume)
        self.device.fail_in = None
        self.drain(stage, 1)
        # The failed pass died in its first dispatch, so the ledger holds that one
        # stranding plus the recovery frame's whole chain. The fill is read off the
        # pass count and the recovery pass's own dispatches, not off a total that a
        # partial pass would break the arithmetic of.
        build_passes = self.device.passes_named("arp_dfao_build")
        self.assertEqual(2, len(build_passes),
                         "so the recovery frame fills the volume the failed frame made")
        self.assertEqual(BUILD_DISPATCHES, build_passes[-1]["dispatches"],
                         "the recovery fill ran the whole chain, not a partial one")
        self.assertEqual(1, stage.stats()["dfao_rebuilds"],
                         "and it reuses that volume rather than allocating a third time")

    def test_a_volume_swapped_behind_the_key_still_gets_filled(self):
        """The identity half of the gate, pinned on its own rather than by luck.

        Every invalidation above also moves the rebuild key, so each would fill with the
        ``_dfao_volume`` term deleted -- which is exactly how a guard like this rots. The
        term exists for the case those paths do not cover: a volume the consumer binds
        from a different allocation than the one the last build wrote, with the key
        agreeing it is unchanged. ``_forget_build`` is what keeps the paths this file owns
        honest; the identity compare is what keeps the gate honest if that ever stops
        being true.
        """
        stage = self.new_stage()
        self.drain(stage, 3)
        self.assertEqual(BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        swapped = self.device._make("texture", "arp_dfao_field", (8, 8, 8))
        stage._shared["field_texture"] = swapped
        stage._shared["field_view"] = swapped.create_view(
            label="arp_dfao_field_view")
        stage._shared.pop("field_write_view", None)
        self.drain(stage, 1)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"),
                         "a volume nobody has filled is not a volume to read")
        self.assertIs(swapped, stage._dfao_volume)
        self.drain(stage, 2)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))

    # -- what the gate must NOT do ----------------------------------------

    def test_a_camera_push_still_skips(self):
        """The win, stated as the thing that must not regress.

        Moving the eye, the matrices, the jitter, the frame index, the depth window or
        ``camera_revision`` moves nothing ``cs_dfao_build`` reads. A gate that keyed on
        the camera block, or on ``frame_index``, would rebuild constantly and the whole
        saving would be a rounding error.
        """
        stage = self.new_stage()
        self.drain(stage, 2)
        for step in range(3, 9):
            cam, _jx, _jy = pack_camera(self.WIDTH, self.HEIGHT, step)
            cam[0:16] = np.float32(step * 0.01)      # view, arbitrary bytes
            cam[16:32] = np.float32(step * 0.02)     # proj
            cam[80:83] = np.float32([step, -step, 0.5 * step])   # eye xyz
            cam[90] = step
            cam[92] = 0.1 + 0.01 * step
            ctx = self.ctx(frame=step)
            ctx.camera = cam.tobytes()
            ctx.camera_revision = step
            stage.ensure(ctx)
            stage.encode(_GateEncoder(self.device), ctx, self.targets)
            self.assertEqual([], stage.notes())
        self.assertEqual(BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"),
                         "a push of an unchanged scene is the steady case, not an event")
        self.assertEqual(8, self.device.dispatches("arp_dfao_sample"))

    def test_an_unrelated_parameter_moves_the_fill_and_not_the_volume(self):
        """The gate is conservative about the params block, in the safe direction only.

        ``_build_inputs`` hashes the whole 64 lane block instead of naming lane 55, so a
        ``gtao.power`` edit refills a field that did not need it. That is one dispatch on
        a deliberate edit, and the alternative is a lane index in this file that has to
        keep step with ``params.ARPPARAMS_FLOAT_LANES`` forever. ``dfao_rebuilds`` proves
        the box table was not repacked behind it.
        """
        stage = self.new_stage()
        self.drain(stage, 2)
        state = base_state(**{"gtao.enable": False, "contact.enable": False,
                              "dfao.resolution": 8, "dfao.steps": 4,
                              "tone.contrast": 1.75})
        self.drain(stage, 1, state=state)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))
        self.assertEqual(1, stage.stats()["dfao_rebuilds"])
        self.assertIs(self.device.volumes()[0], stage._shared["field_texture"])
        self.drain(stage, 2, state=state)
        self.assertEqual(2 * BUILD_DISPATCHES, self.device.dispatches("arp_dfao_build"))

    def test_the_gate_does_not_touch_the_lane_picture_it_publishes(self):
        """Work removed, contract untouched: the lane still publishes every frame."""
        stage = self.new_stage()
        self.drain(stage, 1)
        view = stage.lane_views["dfao"]
        published = self.targets.ao_dfao_view
        self.drain(stage, 4)
        self.assertEqual(LANE_DFAO, stage.lane_mask)
        self.assertIs(view, stage.lane_views["dfao"])
        self.assertIs(published, self.targets.ao_dfao_view)
        self.assertTrue(stage.outputs_ready)
        self.assertEqual(5, stage.stats()["frames"])
        self.assertEqual([], stage.notes())

    def test_the_dfaodisabled_case_reports_a_zero_gate(self):
        """No lane, no frames on the counter: a skip is never counted from nothing."""
        stage = self.new_stage()
        off = base_state(**{"gtao.enable": False, "contact.enable": False,
                            "dfao.enable": False})
        for step in (1, 2, 3):
            ctx = self.ctx(frame=step, state=off)
            stage.ensure(ctx)
            stage.encode(_GateEncoder(self.device), ctx, self.targets)
        stats = stage.stats()
        self.assertEqual(0, stats["dfao_frames"])
        self.assertEqual(0, stats["dfao_builds"])
        self.assertEqual(0, stats["dfao_build_skips"])
        self.assertEqual(0, stats["dfao_rebuilds"])
        self.assertEqual([], self.device.volumes())
        self.assertEqual([], self.device.passes)


# ---------------------------------------------------------------------------
# GPU tier
# ---------------------------------------------------------------------------


class _Env:
    """Device-side stand-ins for dev6's targets: the analytic scene, rastered
    once per size, depth drawn by the test's own pipeline."""

    def __init__(self, device, width, height):
        import wgpu as _w
        self.device = device
        self.queue = device.queue
        self.width = width
        self.height = height
        self._w = _w
        u = _w.TextureUsage
        self.depth_tex = device.create_texture(
            label="t_depth", size=(width, height, 1), sample_count=1,
            dimension="2d", format="depth32float",
            usage=u.RENDER_ATTACHMENT | u.TEXTURE_BINDING, mip_level_count=1)
        self.dummy_tex = device.create_texture(
            label="t_dummy", size=(width, height, 1), sample_count=1,
            dimension="2d", format="rgba8unorm",
            usage=u.RENDER_ATTACHMENT | u.COPY_DST, mip_level_count=1)
        self.vis_tex = device.create_texture(
            label="t_vis", size=(width, height, 1), sample_count=1,
            dimension="2d", format="rgba32uint",
            usage=u.TEXTURE_BINDING | u.COPY_DST, mip_level_count=1)
        self.hdr_tex = device.create_texture(
            label="t_hdr", size=(width, height, 1), sample_count=1,
            dimension="2d", format="rgba16float",
            usage=u.TEXTURE_BINDING | u.COPY_DST, mip_level_count=1)
        self.color_tex = device.create_texture(
            label="t_color", size=(width, height, 1), sample_count=1,
            dimension="2d", format="rgba8unorm",
            usage=u.RENDER_ATTACHMENT | u.COPY_SRC, mip_level_count=1)
        self.hiz_tex = None
        self.draws = _Draws()
        self.module = device.create_shader_module(code=DEPTH_SHADER,
                                                  label="t_depth_shader")
        layout = device.create_bind_group_layout(entries=[{
            "binding": 0,
            "visibility": _w.ShaderStage.VERTEX,
            "buffer": {"type": "uniform", "has_dynamic_offset": False},
        }])
        self.uniform = device.create_buffer(label="t_vp", size=64,
                                            usage=_w.BufferUsage.UNIFORM
                                            | _w.BufferUsage.COPY_DST)
        self.bind = device.create_bind_group(layout=layout, entries=[
            {"binding": 0, "resource": self.uniform}])
        pipeline_layout = device.create_pipeline_layout(
            bind_group_layouts=[layout])
        self.pipeline = device.create_render_pipeline(
            layout=pipeline_layout,
            vertex={"module": self.module, "entry_point": "vs", "buffers": [{
                "array_stride": 12, "step": "vertex", "attributes": [{
                    "format": "float32x3", "offset": 0, "shader_location": 0}]}]},
            primitive={"topology": "triangle-list"},
            depth_stencil={"format": "depth32float", "depth_write_enabled": True,
                           "depth_compare": "less"},
            multisample={"count": 1, "mask": 0xFFFFFFFF,
                         "alpha_to_coverage_enabled": False},
            fragment={"module": self.module, "entry_point": "fs",
                      "targets": [{"format": "rgba8unorm"}]})
        self.targets = type("T", (), {})()
        self.targets.width = width
        self.targets.height = height
        self.targets.depth_view = self.depth_tex.create_view()
        self.targets.visibility_view = self.vis_tex.create_view()
        self.targets.hdr_view = self.hdr_tex.create_view()
        self.targets.color_view = self.color_tex.create_view()
        self.targets.color_format = "rgba8unorm"
        self.targets.hiz_mips = 1
        self.targets.hiz_view = None
        self.provider = make_module_provider()

    # -- per-frame uploads -------------------------------------------------

    def _ground_polygon(self, vpj):
        planes = [vpj[3] + vpj[0], vpj[3] - vpj[0],
                  vpj[3] + vpj[1], vpj[3] - vpj[1], vpj[2]]
        poly = [(-GROUND_HALF, -GROUND_HALF), (GROUND_HALF, -GROUND_HALF),
                (GROUND_HALF, GROUND_HALF), (-GROUND_HALF, GROUND_HALF)]
        for pl in planes:
            a, b, c = float(pl[0]), float(pl[2]), float(pl[3])
            out = []
            n = len(poly)
            for i in range(n):
                p0, p1 = poly[i], poly[(i + 1) % n]
                d0 = a * p0[0] + b * p0[1] + c
                d1 = a * p1[0] + b * p1[1] + c
                if d0 >= 0.0:
                    out.append(p0)
                if (d0 >= 0.0) != (d1 >= 0.0):
                    t = d0 / (d0 - d1)
                    out.append((p0[0] + t * (p1[0] - p0[0]),
                                p0[1] + t * (p1[1] - p0[1])))
            poly = out
            if len(poly) < 3:
                return []
        return poly

    def _depth_vertices(self, vpj):
        verts = []
        poly = self._ground_polygon(vpj)
        for i in range(1, len(poly) - 1):
            for xz in (poly[0], poly[i], poly[i + 1]):
                verts.append((xz[0], 0.0, xz[1]))
        lo = BOX_LO
        hi = BOX_HI
        faces = [
            [(hi[0], lo[1], lo[2]), (hi[0], lo[1], hi[2]),
             (hi[0], hi[1], hi[2]), (hi[0], hi[1], lo[2])],   # +x
            [(lo[0], lo[1], lo[2]), (hi[0], lo[1], lo[2]),
             (hi[0], hi[1], lo[2]), (lo[0], hi[1], lo[2])],   # -z
            [(lo[0], hi[1], lo[2]), (hi[0], hi[1], lo[2]),
             (hi[0], hi[1], hi[2]), (lo[0], hi[1], hi[2])],   # +y
        ]
        for quad in faces:
            for tri in ((0, 1, 2), (0, 2, 3)):
                for idx in tri:
                    verts.append(quad[idx])
        return np.asarray(verts, np.float32)

    def upload_frame(self, ctx):
        cam = np.frombuffer(ctx.camera, np.float32)
        raster = raster_scene(self.width, self.height, cam)
        self.queue.write_texture(
            {"texture": self.vis_tex, "mip_level": 0, "origin": (0, 0, 0)},
            raster["vis"].tobytes(),
            {"bytes_per_row": self.width * 16, "rows_per_image": self.height},
            (self.width, self.height, 1))
        disp = np.zeros((self.height, self.width, 4), np.float64)
        palette = {0: (0.05, 0.06, 0.08), 1: (0.55, 0.55, 0.58),
                   2: (0.60, 0.50, 0.45), 3: (0.50, 0.45, 0.60),
                   4: (0.85, 0.75, 0.60)}
        face = raster["face"]
        for code, rgb in palette.items():
            mask = face == code
            disp[mask, :3] = rgb
            disp[..., 3] = 1.0
        linear = srgb_to_linear_np(disp[..., :3])
        hdr = np.concatenate([linear, disp[..., 3:4]], axis=-1).astype(np.float16)
        self.queue.write_texture(
            {"texture": self.hdr_tex, "mip_level": 0, "origin": (0, 0, 0)},
            hdr.tobytes(),
            {"bytes_per_row": self.width * 8, "rows_per_image": self.height},
            (self.width, self.height, 1))
        levels = hiz_mips(raster["eye"], self.width, self.height)
        if self.hiz_tex is None:
            u = self._w.TextureUsage
            self.hiz_tex = self.device.create_texture(
                label="t_hiz", size=(self.width, self.height, 1), sample_count=1,
                dimension="2d", format="r32float",
                usage=u.TEXTURE_BINDING | u.COPY_DST,
                mip_level_count=len(levels))
            self.targets.hiz_view = self.hiz_tex.create_view(
                mip_level_count=len(levels))
            self.targets.hiz_mips = len(levels)
        for level, data in enumerate(levels):
            mw, mh = data.shape[1], data.shape[0]
            self.queue.write_texture(
                {"texture": self.hiz_tex, "mip_level": level, "origin": (0, 0, 0)},
                np.ascontiguousarray(data).tobytes(),
                {"bytes_per_row": mw * 4, "rows_per_image": mh},
                (mw, mh, 1))
        ctx.hiz = np.array([self.width, self.height, len(levels), 0.0,
                            1.0 / self.width, 1.0 / self.height, 0.0, 0.0],
                           np.float32).tobytes()
        # depth raster: the same scene the CPU raster covers
        vpj = cam[32:48].reshape(4, 4).T.astype(np.float32)
        self.queue.write_buffer(self.uniform, 0, mat_flat(vpj).tobytes())
        verts = self._depth_vertices(vpj.astype(np.float64))
        vbuf = self.device.create_buffer(
            size=max(verts.nbytes, 48),
            usage=self._w.BufferUsage.VERTEX | self._w.BufferUsage.COPY_DST)
        self.queue.write_buffer(vbuf, 0, verts.tobytes())
        enc = self.device.create_command_encoder()
        pass_ = enc.begin_render_pass(
            label="t_depth_pass",
            color_attachments=[{"view": self.dummy_tex.create_view(),
                                "load_op": "clear", "store_op": "store",
                                "clear_value": (0.0, 0.0, 0.0, 1.0)}],
            depth_stencil_attachment={
                "view": self.depth_tex.create_view(),
                "depth_load_op": "clear", "depth_store_op": "store",
                "depth_clear_value": 1.0})
        pass_.set_pipeline(self.pipeline)
        pass_.set_bind_group(0, self.bind)
        pass_.set_vertex_buffer(0, vbuf)
        pass_.draw(verts.shape[0], 1)
        pass_.end()
        self.queue.submit([enc.finish()])
        vbuf.destroy()

    def make_ctx(self, state, frame_index, **over):
        amp = float(state.get("taa.jitter", 0.5))
        cam, jx, jy = pack_camera(self.width, self.height, frame_index, amp)
        ctx = type("C", (), {})()
        ctx.camera = cam.tobytes()
        ctx.params = pack_params(state).tobytes()
        ctx.hiz = None
        ctx.state = state
        ctx.draws = self.draws
        ctx.scene_revision = over.pop("scene_revision", 1)
        ctx.camera_revision = over.pop("camera_revision", 1)
        ctx.frame_index = frame_index
        ctx.jitter = (jx, jy)
        ctx.scene_aabb = ((-1.0, 0.0, -1.0), (1.0, 1.0, 1.0))
        ctx.scene_radius = SCENE_RADIUS
        ctx.srgb_target = over.pop("srgb_target", 0)
        ctx.target_format = over.pop("target_format", "rgba8unorm")
        ctx.ao_lane_mask = over.pop("ao_lane_mask", None)
        for key, value in over.items():
            setattr(ctx, key, value)
        self.upload_frame(ctx)
        return ctx

    def dispose(self):
        for tex in (self.depth_tex, self.dummy_tex, self.vis_tex, self.hdr_tex,
                    self.color_tex, self.hiz_tex):
            if tex is not None:
                try:
                    tex.destroy()
                except Exception:  # noqa: BLE001
                    pass
        for buf in (self.uniform,):
            try:
                buf.destroy()
            except Exception:  # noqa: BLE001
                pass


def run_stages(env, stages, ctx):
    device = env.device
    encoder = device.create_command_encoder()
    for stage in stages:
        stage.ensure(ctx)
    for stage in stages:
        stage.encode(encoder, ctx, env.targets)
    device.queue.submit([encoder.finish()])


def read_color(env):
    return read_texture(env.device, env.queue, env.color_tex, env.width,
                        env.height, 4)[..., :3].astype(np.int32)


def read_f16(env, tex):
    raw = read_texture(env.device, env.queue, tex, env.width, env.height, 8)
    return raw.view(np.float16).astype(np.float32)


class AoGpuCase(unittest.TestCase):
    """GPU frame cases: skipped whole when the FULL tier or a device is absent.

    The gate lives in ``setUp`` (calling ``skipTest`` there) because unittest
    runs ``setUp`` before the test body, so a body-level skip decorator would
    still pay the device assertion.
    """

    def setUp(self):
        if not FULL:
            self.skipTest("GPU frame case: ATREEVIEWER_FULL=1 required")
        self.device = _probe_device()
        if self.device is None:
            self.skipTest("no wgpu device: %s" % _STATE["skip"])
        self.env = _Env(self.device, 128, 64)
        self.provider = self.env.provider
        self._stages = []

    def tearDown(self):
        for holder in getattr(self, "_stages", []):
            try:
                holder.dispose()
            except Exception:  # noqa: BLE001
                pass
        self._stages = []

    def new_ao(self):
        stage = AoStage(self.device, module_provider=self.provider)
        self._stages.append(stage)
        return stage

    def new_post(self):
        stage = PostStage(self.device, module_provider=self.provider)
        self._stages.append(stage)
        return stage


class TestAoGpu(AoGpuCase):
    """The picture-level contract, FULL tier."""

    def test_no_notes_and_finite_picture(self):
        # Smoke case: the whole chain encodes clean on this device.
        ao = self.new_ao()
        post = self.new_post()
        state = base_state()
        ctx = self.env.make_ctx(state, 1)
        run_stages(self.env, [ao, post], ctx)
        self.assertEqual(ao.notes(), [])
        self.assertEqual(post.notes(), [])
        color = read_color(self.env)
        self.assertTrue(np.all(np.isfinite(color)))
        self.assertEqual(ao.lane_mask, LANE_GTAO | LANE_DFAO | LANE_CONTACT)

    def test_disabled_enables_allocate_nothing(self):
        ao = self.new_ao()
        state = base_state(**{"gtao.enable": False, "contact.enable": False,
                              "dfao.enable": False})
        ctx = self.env.make_ctx(state, 1)
        ao.ensure(ctx)
        self.assertEqual(ao._targets, {})
        run_stages(self.env, [ao], ctx)
        self.assertEqual(ao.lane_mask, 0)
        self.assertEqual(ao.lane_views, {})

    def test_gtao_monotonic_in_radius_and_power(self):
        # SPEC: gtao.radius widens the occluder window and gtao.power steepens
        # the falloff; at a ground texel right at the box contact the estimate
        # must only darken.
        texel = self.contact_texel()
        values = {}
        for tag, over in (
            ("r_small", {"gtao.radius": 0.06, "dfao.enable": False,
                         "contact.enable": False}),
            ("r_mid", {"gtao.radius": 0.12, "dfao.enable": False,
                       "contact.enable": False}),
            ("r_big", {"gtao.radius": 0.24, "dfao.enable": False,
                       "contact.enable": False}),
            ("p_mid", {"gtao.radius": 0.12, "gtao.power": 1.5,
                       "dfao.enable": False, "contact.enable": False}),
            ("p_big", {"gtao.radius": 0.12, "gtao.power": 2.5,
                       "dfao.enable": False, "contact.enable": False}),
        ):
            ao = self.new_ao()
            ctx = self.env.make_ctx(base_state(**over), 3)
            run_stages(self.env, [ao], ctx)
            lane = read_f16(self.env, ao._targets["gtao"]["texture"])
            values[tag] = float(lane[texel[1], texel[0], 0])
            ao.dispose()
            self._stages.remove(ao)
        r = [values["r_small"], values["r_mid"], values["r_big"]]
        self.assertLess(r[2], r[1])
        self.assertLessEqual(r[1], r[0])
        p = [values["p_mid"], values["p_big"]]
        self.assertLess(p[1], p[0])

    def test_gtao_darkens_the_crevice_and_leaves_the_open_floor_clear(self):
        """What ``gtao.enable`` being live has to mean on a picture.

        A whole-frame lever cannot answer the audit's row 4e: the number is the same
        statistic whether the term found a crevice or grime, and on the shipped asset it
        is divided away by a silhouette that covers 0.113 of the field. So this case asks
        the question the crop asks, on the analytic scene, where the answer is known in
        advance: a flat floor has no hemisphere to lose, and the place where the floor
        disappears into the wall of a box has one.

        Measured here at 128x64, frame 2, DFAO and contact off so the lane is alone:

        * the floor ten texels clear of the box reads exactly 1.0000, and the composited
          picture is byte-identical there with the switch thrown;
        * the ring of floor touching the box reads mean 0.967, fifth percentile 0.823,
          minimum 0.696, and the picture goes 1.6 LSB darker on average and 30 LSB at the
          worst texel;
        * 1.4 per cent of the floor moves at all.

        The last number is the one that keeps the term honest. Occlusion that darkens
        every texel equally is a tint, and a tint is the neutral-density filter the
        composite used to be (see ``test_advrender_ao_shading``); the lane earns its place
        by being zero almost everywhere and deep where geometry meets.
        """
        env = self.env

        def frames(**over):
            pics = {}
            lanes = {}
            for tag, state in (("on", {"gtao.enable": True}),
                               ("off", {"gtao.enable": False})):
                merged = dict(over)
                merged.update(state)
                merged.setdefault("dfao.enable", False)
                merged.setdefault("contact.enable", False)
                ao = self.new_ao()
                post = self.new_post()
                ctx = env.make_ctx(base_state(**merged), 2)
                run_stages(env, [ao, post], ctx)
                pics[tag] = read_color(env).astype(np.float64)
                if tag == "on":
                    lanes["on"] = read_f16(
                        env, ao._targets["gtao"]["texture"])[..., 0]
                ao.dispose()
                post.dispose()
                self._stages.remove(ao)
                self._stages.remove(post)
            return pics, lanes

        pics, lanes = frames()
        amp = float(base_state().get("taa.jitter", 0.5))
        cam = pack_camera(env.width, env.height, 2, amp)[0]
        face = raster_scene(env.width, env.height, cam)["face"]
        ground = face == 1
        box = face >= 2
        self.assertGreater(int(ground.sum()), 1000, "the fixture lost its floor")
        lane = lanes["on"]
        delta = np.abs(pics["on"] - pics["off"]).max(axis=2)
        signed = (pics["on"] - pics["off"]).mean(axis=2)

        open_floor = ground & ~self._dilate(box, 10)
        crevice = ground & self._dilate(box, 1) & ~box
        self.assertGreater(int(open_floor.sum()), 1000)
        self.assertGreater(int(crevice.sum()), 30)

        # No grime: a flat surface the box cannot reach is not occluded at all.
        self.assertGreaterEqual(float(np.min(lane[open_floor])), 0.999,
                                "GTAO darkens open floor %.4f texels from the box (min %.4f): "
                                "the slice is booking the query surface's own relief, which is "
                                "the speckle wash the march start exists to stop"
                                % (10, float(np.min(lane[open_floor]))))
        self.assertLessEqual(float(np.max(delta[open_floor])), 1.0,
                             "the picture moved %.2f LSB on floor the hemisphere cannot see"
                             % float(np.max(delta[open_floor])))

        # A real crevice dip, and it survives the composite to the picture.
        self.assertLessEqual(float(np.mean(lane[crevice])), 0.98,
                             "the lane reads mean %.4f where the floor meets the wall: the "
                             "term finds no occlusion at a contact the eye is drawn to, so "
                             "the switch has nothing left to be live about"
                             % float(np.mean(lane[crevice])))
        self.assertLessEqual(float(np.min(lane[crevice])), 0.90)
        self.assertLessEqual(float(np.mean(signed[crevice])), -1.0,
                             "GTAO on brightens the crevice by %.3f LSB instead of darkening it"
                             % float(np.mean(signed[crevice])))
        self.assertGreaterEqual(float(np.max(delta[crevice])), 8.0,
                                "the darkest crevice texel moves %.2f LSB of the picture, which "
                                "is not a level a reviewer can find in a crop"
                                % float(np.max(delta[crevice])))

        # And it stays there: the darkening is a field, not a filter.
        moved = float((delta[ground] > 0.0).mean())
        self.assertLessEqual(moved, 0.10,
                             "GTAO moved %.1f per cent of the floor, so the lane is a tint over "
                             "the surface rather than shadow in the crevice" % (100.0 * moved))

    @staticmethod
    def _dilate(mask, steps):
        """Grow a boolean mask by ``steps`` texels in the four cardinal directions."""
        out = mask.copy()
        for _ in range(steps):
            nxt = out.copy()
            nxt[1:, :] |= out[:-1, :]
            nxt[:-1, :] |= out[1:, :]
            nxt[:, 1:] |= out[:, :-1]
            nxt[:, :-1] |= out[:, 1:]
            out = nxt
        return out

    def contact_texel(self):
        """A ground texel where the box meets the ground: the row just under the
        lowest box row, at the column of that row's box run. Scanning every
        column for its own lowest box row instead lands on ground seen past the
        box's far silhouette -- measured 2.95 scene units from the box at the
        128x64 env, outside the reach of any gtao.radius in the sweep.
        """
        cam, _, _ = pack_camera(self.env.width, self.env.height, 1)
        raster = raster_scene(self.env.width, self.env.height, cam)
        ground = raster["face"] == 1
        box = raster["face"] >= 2
        rows = np.where(box.any(axis=1))[0]
        self.assertGreater(rows.size, 0, "no box pixels in the raster")
        bottom = int(rows.max())
        col = int(np.where(box[bottom])[0].mean())
        best = None
        for row in range(bottom + 1, self.env.height - 1):
            if ground[row, col]:
                best = (col, row)
                break
        self.assertIsNotNone(best, "no ground found below the box")
        return best

    def test_contact_stronger_than_gtao_in_gap(self):
        # The gap = ground texels the hemisphere radius cannot reach but the
        # frustum-ray march does: contact must be the darker lane there.
        ao = self.new_ao()
        state = base_state(**{"dfao.enable": False})
        ctx = self.env.make_ctx(state, 3)
        run_stages(self.env, [ao], ctx)
        g = read_f16(self.env, ao._targets["gtao"]["texture"])[..., 0]
        c = read_f16(self.env, ao._targets["contact"]["texture"])[..., 0]
        cam, _, _ = pack_camera(self.env.width, self.env.height, 3)
        raster = raster_scene(self.env.width, self.env.height, cam)
        gap = (raster["face"] == 1) & (g > 0.985)
        diffs = c - g
        hit = gap & (diffs < -0.02)
        self.assertGreater(int(hit.sum()), 16,
                           "contact must bite in the gap where gtao reads clear")
        worst = int(np.argmin(np.where(hit, diffs, 0.0)))
        y, x = divmod(worst, self.env.width)
        self.assertLess(float(c[y, x]), float(g[y, x]))

    def test_composite_is_min_rule_per_texel(self):
        # Full run: resolved == hdr * (1 - (1 - min(gtao, dfao) * contact) * reach)
        # texel by texel, and single-lane runs reproduce their own reduced chain, so
        # "both on" equals the min of the separately-run images.
        #
        # The term still arrives whole and untouched; only what it is allowed to
        # darken moved, from the shaded colour to that colour's ambient share. The
        # application is affine and strictly increasing in the term, so every claim
        # this case made about the min rule it still makes about the min rule -- and
        # it makes them on the same numbers, because the reach comes from the rig the
        # frame was run with rather than from anything measured here.
        env = self.env
        state = base_state()
        ao = self.new_ao()
        post = self.new_post()
        ctx = env.make_ctx(state, 2)
        run_stages(env, [ao, post], ctx)
        resolved = read_f16(env, post._textures["resolved"])
        g = read_f16(env, ao._targets["gtao"]["texture"])[..., 0]
        d = read_f16(env, ao._targets["dfao"]["texture"])[..., 0]
        c = read_f16(env, ao._targets["contact"]["texture"])[..., 0]
        cam = np.frombuffer(ctx.camera, np.float32)
        raster = raster_scene(env.width, env.height, cam)
        palette = np.array([(0.05, 0.06, 0.08), (0.55, 0.55, 0.58),
                            (0.60, 0.50, 0.45), (0.50, 0.45, 0.60),
                            (0.85, 0.75, 0.60)], np.float32)
        hdr_lin = srgb_to_linear_np(palette[raster["face"].astype(np.intp)])
        occ = occlusion_value(g[..., None], d[..., None], c[..., None], 7)
        # The rig the frame ran on, read back out of the state this case handed the
        # chain, so the reach below is the one the composite actually applied.
        reach = post_mod.ambient_reach(
            light_color=state["light.color"],
            light_intensity=state["light.intensity"],
            light_ambient=state["light.ambient"],
            light_ambient_intensity=state["light.ambient_intensity"])
        expected = hdr_lin * post_mod.occlusion_apply(occ, reach)
        np.testing.assert_allclose(resolved[..., :3], expected,
                                   rtol=0.02, atol=0.004)
        # The composite actually darkens: the rule is not a no-op here.
        dark = hdr_lin[..., 0] - resolved[..., 0]
        self.assertGreater(float(np.max(dark)), 0.02)
        # The tolerance is not what decides the combination rule; the disagreement
        # between the candidates is. The composite is affine in the term with slope
        # ``reach``, so a candidate that differs from the min by ``gap`` on average
        # owes a mean residual of at least the colour level times that gap times the
        # shallowest channel reach. Half of that prediction is required of every
        # candidate, and the min rule itself has to land under it, which is what makes
        # the case read the minimum rather than a curve that fits anything.
        base_fit = float(np.mean(np.abs(resolved[..., :3] - expected)))
        level = float(np.mean(hdr_lin))
        candidates = (
            ("max(gtao, dfao) * contact",
             np.maximum(g, d)[..., None] * c[..., None]),
            ("gtao * contact", g[..., None] * c[..., None]),
            ("dfao * contact", d[..., None] * c[..., None]),
            ("contact alone", c[..., None]),
            ("gtao * dfao * contact",
             g[..., None] * d[..., None] * c[..., None]),
        )
        for tag, term in candidates:
            term = np.clip(term, 0.0, 1.0)
            gap = float(np.mean(np.abs(term - occ)))
            self.assertGreater(gap, 1e-4,
                               "%s is the same term as the min rule on this frame, so "
                               "it cannot be discriminated against it" % tag)
            predicted = 0.5 * level * gap * float(reach.min())
            alt_fit = float(np.mean(np.abs(
                resolved[..., :3] - hdr_lin * post_mod.occlusion_apply(term, reach))))
            self.assertGreater(
                alt_fit, base_fit + predicted,
                "the composite fits %s (residual %.6f) as well as it fits the min rule "
                "(%.6f), against the %.6f a term that disagrees by %.6f on average must "
                "leave on a body of level %.3f" % (tag, alt_fit, base_fit, predicted,
                                                   gap, level))
        # And the shutter the case used to expect is rejected on the same grounds, not
        # merely by a tolerance: scaling the whole colour by the raw term removes
        # ``(1 - reach) * (1 - occ)`` more than the rig lets it, which is a residual of
        # the colour level times that, and the picture is nowhere near that far away.
        shutter_fit = float(np.mean(np.abs(resolved[..., :3] - hdr_lin * occ)))
        shutter_predicted = 0.5 * level * (1.0 - float(reach.min())) * float(
            np.mean(1.0 - occ))
        self.assertGreater(
            shutter_fit, base_fit + shutter_predicted,
            "the picture is the shaded colour scaled by the raw occlusion term (residual "
            "%.6f against the min rule's %.6f), so the term is dimming the direct light "
            "as hard as the sky instead of the ambient share of %.4f"
            % (shutter_fit, base_fit, 1.0 - float(reach.min())))
        self.assertEqual(ao.notes(), [])
        self.assertEqual(post.notes(), [])

    def test_min_equals_separately_run_images(self):
        # gtao-only and dfao-only frames; the both-on frame equals their
        # per-texel minimum (the rule's defining property, on pictures).
        env = self.env
        ao1 = self.new_ao()
        p1 = self.new_post()
        ctx = env.make_ctx(base_state(**{"dfao.enable": False,
                                         "contact.enable": False}), 2)
        run_stages(env, [ao1, p1], ctx)
        only_g = read_f16(env, p1._textures["resolved"])[..., :3].copy()
        ao2 = self.new_ao()
        p2 = self.new_post()
        ctx = env.make_ctx(base_state(**{"gtao.enable": False,
                                         "contact.enable": False}), 2)
        run_stages(env, [ao2, p2], ctx)
        only_d = read_f16(env, p2._textures["resolved"])[..., :3].copy()
        ao3 = self.new_ao()
        p3 = self.new_post()
        ctx = env.make_ctx(base_state(**{"contact.enable": False}), 2)
        run_stages(env, [ao3, p3], ctx)
        both = read_f16(env, p3._textures["resolved"])[..., :3]
        np.testing.assert_allclose(
            both, np.minimum(only_g, only_d), atol=0.008)
        lower = np.minimum(only_g, only_d)
        upper = np.maximum(only_g, only_d)
        # Never brighter than either arm run alone.
        self.assertLessEqual(float(np.max(both - lower)), 0.012)
        # Where the arms disagree the composite sits on the darker one -- the
        # min actually selects (mean/maximum chains would not move this much).
        disagree = np.abs(only_g - only_d) > 0.05
        self.assertGreater(int((disagree & (upper - both > 0.03)).sum()), 16)

    def test_a_skipped_fill_leaves_the_lane_byte_identical(self):
        """The gate's claim measured on a real volume instead of argued from the code.

        Two stages see the same five frames. One has its gate disarmed before every
        encode, so it refills the distance field every frame exactly as the stage shipped;
        the other fills once and reads. Their DFAO lanes have to be the same ``uint16``
        words, not merely close: the field is the only thing between them, and a texel
        that differed would say a skipped fill left a hole in it.

        The frames carry a moving jitter and frame index, which is the shape the gate is
        claiming to be steady under.
        """
        env = self.env
        state = base_state(**{"gtao.enable": False, "contact.enable": False})
        gated = self.new_ao()
        ungated = self.new_ao()
        for step in range(1, 7):
            ctx = env.make_ctx(state, step)
            if step >= 4:
                # A radius change and nothing else: the rebuild key does not move, so
                # this is the frame a gate built on ``_ensure_field``'s answer alone
                # skips and shows a field from before the scene was resized.
                cam = np.frombuffer(ctx.camera, np.float32).copy()
                cam[83] = SCENE_RADIUS * 1.5
                ctx.camera = cam.tobytes()
                ctx.scene_radius = SCENE_RADIUS * 1.5
            ungated._dfao_volume = None
            ungated._dfao_inputs = None
            run_stages(env, [gated], ctx)
            run_stages(env, [ungated], ctx)
            if step == 1:
                continue
            held = read_f16(env, gated._targets["dfao"]["texture"])[..., 0]
            built = read_f16(env, ungated._targets["dfao"]["texture"])[..., 0]
            self.assertEqual(held.tobytes(), built.tobytes(),
                             "frame %d: skipping the fill moved the DFAO lane" % step)
            self.assertFalse(np.all(held == held[0, 0]),
                             "an all-one-value lane proves nothing about the field")
        stats = gated.stats()
        self.assertEqual(2, stats["dfao_builds"],
                         "the radius frame refills, and only the radius frame")
        self.assertEqual(6, stats["dfao_frames"])
        self.assertEqual(4, stats["dfao_build_skips"])
        self.assertEqual(1, stats["dfao_rebuilds"],
                         "the radius moved the field, not the box table")
        self.assertEqual(6, ungated.stats()["dfao_builds"])

    def test_dfao_rebuild_once_per_representation(self):
        # SPEC 5.3: rebuild only when (signature, resolution, range) moves.
        ao = self.new_ao()
        state = base_state(**{"gtao.enable": False, "contact.enable": False})
        ctx = self.env.make_ctx(state, 1)
        run_stages(self.env, [ao], ctx)
        run_stages(self.env, [ao], ctx)
        self.assertEqual(ao.stats()["dfao_rebuilds"], 1)
        self.env.draws.signature = 2
        ctx = self.env.make_ctx(state, 2)
        run_stages(self.env, [ao], ctx)
        self.assertEqual(ao.stats()["dfao_rebuilds"], 2)
        run_stages(self.env, [ao], ctx)
        self.assertEqual(ao.stats()["dfao_rebuilds"], 2)
        ao.reset("representation")
        run_stages(self.env, [ao], ctx)
        self.assertEqual(ao.stats()["dfao_rebuilds"], 3)

    def dfao_frame(self, records, **over):
        """One DFAO-only frame over a chosen box table: (lane, box mask, stage).

        The other two lanes are off so the number below is the field's own answer,
        and the mask is the fixture cube's own faces -- the receivers whose volume
        the table has to be able to exclude.
        """
        ao = self.new_ao()
        self.env.draws = type("D", (), {"signature": 1, "records": list(records)})()
        state = base_state(**{"gtao.enable": False, "contact.enable": False})
        state.update(over)
        ctx = self.env.make_ctx(state, 3)
        run_stages(self.env, [ao], ctx)
        lane = read_f16(self.env, ao._targets["dfao"]["texture"])[..., 0]
        cam = np.frombuffer(ctx.camera, np.float32)
        raster = raster_scene(self.env.width, self.env.height, cam)
        return ao, lane, raster["face"]

    def test_a_loose_hull_does_not_paint_its_footprint(self):
        """The floor regression, stated as the shape of the picture.

        A box that reaches the ground with nothing inside it used to answer "solid
        ceiling" for every texel of its footprint, and the shipped asset showed that
        as a hard-edged parallelogram next to the trunk -- straight lines, sharper
        than the shadow beside them, and gone with ``ground.ao`` off.

        One arm each, one box, one number different: ``box_fill`` 1.0 for the arm that
        has to keep its cliff (a closed box really is a ceiling, and the two-body and
        lid laws of this file rest on it) and 0.05 for the arm that has to read as the
        haze of a spray of petals. The measure is the largest step between adjacent
        ground texels -- a silhouette is a step the picture cannot explain -- and the
        spread of the lane across the ground. An integral of a distance field makes
        neither, and a fill lane that never reached the device would leave the arms
        identical and fail here rather than quietly passing.
        """
        def rec(fill):
            return type("R", (), {
                "bounds": np.array([[0.05, 0.2, 0.05], [1.9, 1.6, 1.9]], np.float32),
                "box_fill": np.float32(fill)})()
        shots = {}
        for tag, fill in (("solid", 1.0), ("hull", 0.05)):
            ao, lane, face = self.dfao_frame([rec(fill)],
                                               **{"ground.enable": True,
                                                  "ground.ao": True})
            ground = face == 1
            self.assertGreater(int(ground.sum()), 400, "no ground in the raster")
            flat = np.asarray(lane, np.float64)
            step = []
            if int((ground[:, :-1] & ground[:, 1:]).sum()) > 100:
                step.append(float(np.max(np.abs(
                    flat[:, :-1] - flat[:, 1:])[ground[:, :-1] & ground[:, 1:]])))
            if int((ground[:-1, :] & ground[1:, :]).sum()) > 100:
                step.append(float(np.max(np.abs(
                    flat[:-1, :] - flat[1:, :])[ground[:-1, :] & ground[1:, :]])))
            shots[tag] = (float(flat[ground].min()), float(flat[ground].max()),
                          max(step))
            ao.dispose()
            self._stages.remove(ao)
        (s_min, s_max, s_step) = shots["solid"]
        (h_min, h_max, h_step) = shots["hull"]
        self.assertGreater(s_max - s_min, 0.05,
                           "the closed box arm shows no footprint at all (%.3f..%.3f), "
                           "so the fixture stopped measuring the thing" % (s_min, s_max))
        self.assertGreater(s_step, 0.02,
                           "neither arm has an edge (solid %.4f), so there is no cliff "
                           "to compare against" % s_step)
        self.assertLess(h_step, 0.5 * s_step,
                        "a hull of 0.05 fill still steps like a wall: ground p99 "
                        "neighbour step %.4f against %.4f for the same box closed"
                        % (h_step, s_step))
        self.assertLess(h_max - h_min, 0.5 * (s_max - s_min),
                        "a hull of 0.05 fill still spans %.3f of the lane against the "
                        "%.3f of a closed box, so the footprint was faded and not "
                        "redeemed" % (h_max - h_min, s_max - s_min))

    def test_dfao_excludes_the_volume_the_receiver_sits_in(self):

        """The box the receiver's own draw contributed is not an occluder.

        The defect this pins: every draw row is a WORLD AABB, so the shaded point
        lies inside the box of its own surface, the field is a minimum over the
        union, and each ray met its own volume at the first tap. The shipped
        canopy came out at one flat 0.151 of visibility with no structure at all
        (p10 = p50 = p90), i.e. the term was a constant dimmer, not an occlusion.

        The exclusion is by identity, so the fixture has to name the owner the way
        the raster does: the cube above is draw 0, and the ownership table maps that
        draw id to the row its bounds took in ``arp_ao_boxes``. Three arms, all on
        the same fixture cube:

        * ``open`` -- the receiver's own box, drawn so large that it holds the cube
          clear of every face. Nothing is between the receiver and its sky, so the
          lane is the unoccluded reference.
        * ``wall`` -- the receiver's own box moved off to the corner of the scene
          (a record whose bounds no longer reach its surface), which leaves
          nothing at all within range: the same reference from the other direction,
          and the level the arm below is measured against.
        * ``lid`` -- the swallowing box plus a slab over the cube's top face,
          0.15 above it and inside ``dfao.range`` 0.35. The slab is a foreign row,
          so it is a real occluder: the face under it has to darken and the side
          faces, which it cannot reach, have to stay bright.

        The floor is the regression (``open`` keeping 60 per cent of ``wall``): if the
        march were sent back to its own container, ``open`` would go to the floor while
        ``wall`` -- where that container is nowhere near -- stayed lit. The lid is the
        honesty check, because a term that got bright by being switched off would pass
        the floor alone, and a global dimmer would pass the floor and darken the sides
        with the top.

        The bound on the lid is 0.95 rather than the 0.9 that stood here before the
        anchor tap was de-anchored, and the reason is the kernel's own arithmetic, not
        a tolerance let loose: a hit at the lift now books ``max(k, n) * max(k, n) /
        (k^2 + n^2)`` of its reach factor instead of all of it, and this fixture's
        16-cell field over a 1.5-unit scene sits at the soft end of that fraction.
        Measured on these arms, the face under the lid is 0.9036 of the open reference
        with the shipped kernel against 0.8915 with the anchored one, and its darkest
        texel 0.8252 against 0.8032, while the sides the slab cannot reach stay within
        0.2 per cent of open under both. The looser bound still fails the kernel that
        credits the NARROWER of the two scales -- that one lifts the face to 0.9876 and
        the slab all but disappears -- so the honesty check keeps its bite.

        The 128-cell arm is the resolution row read off the picture, and it is the
        owner's sentence: the same slab over the same face books 0.9036 of a 16-cell
        field against 0.9733 of a 128-cell one, because a coarse cell smears the slab
        over volume a fine cell can see through. Broad and soft at 16, sharp and local
        at 128 -- the row weights the occlusion as well as sizing the box, which is the
        ruling and not the accident it used to be. The fine arm is bounded from the
        other side too, because the ladder alone is satisfied by a kernel that simply
        switches the term off at high resolution: it has to stay under 0.99, where the
        one that puts the credited extent in the denominator as well reads 0.9968 and
        the one that credits the narrower scale reads 0.9965.
        """
        def rec(lo, hi):
            return type("R", (), {"bounds": np.array([lo, hi], np.float32)})()
        arms = {
            "wall": [rec([3.0, 3.0, 3.0], [3.4, 3.4, 3.4])],
            "open": [rec([-0.75, -0.2, -0.75], [0.75, 1.25, 0.75])],
            "lid": [rec([-0.75, -0.2, -0.75], [0.75, 1.25, 0.75]),
                    rec([-1.2, 1.15, -1.2], [1.2, 1.5, 1.2])],
        }
        means = {}
        tops = {}
        sides = {}
        fine = {}
        for tag, records in arms.items():
            ao, lane, face = self.dfao_frame(records)
            box = face >= 2
            self.assertGreater(int(box.sum()), 200, "no cube in the raster")
            self.assertEqual(0, int((~np.isfinite(lane)).sum()))
            means[tag] = float(lane[box].mean())
            tops[tag] = float(lane[face == 3].mean())      # under the lid
            sides[tag] = float(lane[np.isin(face, (2, 4))].mean())
            ao.dispose()
            self._stages.remove(ao)
        # The same two arms through a field eight times finer. ``base_state`` bakes
        # the fixture at dfao.resolution 16; this is the row moved and nothing else.
        for tag in ("open", "lid"):
            ao, lane, face = self.dfao_frame(arms[tag], **{"dfao.resolution": 128})
            fine[tag] = float(lane[face == 3].mean())
            ao.dispose()
            self._stages.remove(ao)
        self.assertGreaterEqual(means["open"], 0.6 * means["wall"],
                                "a receiver inside its own AABB kept only %.3f of the "
                                "%.3f it sees with nothing around it: the field is "
                                "occluding the surface with itself"
                                % (means["open"], means["wall"]))
        self.assertLess(means["lid"], means["open"],
                        "a slab over the cube stopped darkening it (lid %.3f, open %.3f)"
                        % (means["lid"], means["open"]))
        coarse = tops["lid"] / tops["open"]        # the fixture's 16-cell field
        sharp = fine["lid"] / fine["open"]         # the same two arms at 128 cells
        self.assertLess(coarse, 0.95,
                        "the face under the lid kept %.4f of the open reference, so "
                        "the slab over it is taking nothing off it" % coarse)
        self.assertLess(coarse, sharp - 0.03,
                        "a 16-cell field and a 128-cell field booked the same slab "
                        "(%.4f against %.4f of their own open faces), so the "
                        "resolution row still only sizes the volume it does not weight"
                        % (coarse, sharp))
        self.assertLess(sharp, 0.99,
                        "the 128-cell field kept %.4f of its open face under the very "
                        "slab a 16-cell field dims to %.4f, so a field fine enough to "
                        "resolve the contact has stopped crediting it"
                        % (sharp, coarse))
        self.assertGreater(sides["lid"], 0.97 * sides["open"],
                           "faces the lid cannot reach darkened with it (%.3f against "
                           "%.3f), so the term is a dimmer and not an occlusion"
                           % (sides["lid"], sides["open"]))

    def test_an_overflowing_box_table_reports_itself_in_a_live_frame(self):
        """Past the ceiling, the loss is a note and a stat, not a silent break.

        MAX_BOXES + 40 distinct boxes, every row drawn twice, so 1104 rows reach a
        512-slot table: the duplicates fold, 40 distinct boxes do not fit, and the
        frame has to say which of the two happened. The note is once per session
        and re-arms on reset; the census is per frame.
        """
        over = 40
        total = ao_mod.MAX_BOXES + over
        records = []
        for index in range(total):
            x = (index % 16) * 0.05
            y = (index // 16 % 16) * 0.05
            z = (index // 256) * 0.05
            half = 0.02 + 0.001 * (index % 7)
            records.append(type("R", (), {"world_box": np.array(
                [[x - half, y - half, z - half], [x + half, y + half, z + half]],
                np.float32)})())
            records.append(type("R", (), {"world_box": np.array(
                [[x - half, y - half, z - half], [x + half, y + half, z + half]],
                np.float32)})())
        ao, lane, _box = self.dfao_frame(records)
        notes = ao.notes()
        ceiling = [line for line in notes if "box table" in line]
        self.assertEqual(1, len(ceiling), "notes lane: %s" % notes)
        for token in ("512 of %d" % total, "40 dropped", "552 duplicate", "1104 draw rows"):
            self.assertIn(token, ceiling[0])
        self.assertFalse([line for line in notes if "skipped" in line])
        stats = ao.stats()
        self.assertEqual(2 * total, stats["boxes_rows"])
        self.assertEqual(total, stats["boxes_distinct"])
        self.assertEqual(total, stats["boxes_duplicates"])
        self.assertEqual(ao_mod.MAX_BOXES, stats["boxes_kept"])
        self.assertEqual(over, stats["boxes_dropped"])
        self.assertEqual(ao_mod.MAX_BOXES, stats["box_limit"])
        self.assertTrue(np.all(np.isfinite(lane)))
        self.assertTrue(ao.lane_mask & LANE_DFAO)
        # A second frame does not repeat itself.
        ctx = self.env.make_ctx(base_state(**{"gtao.enable": False,
                                              "contact.enable": False}), 4)
        run_stages(self.env, [ao], ctx)
        self.assertEqual(1, len([n for n in ao.notes() if "box table" in n]))
        ao.reset("representation")
        run_stages(self.env, [ao], self.env.make_ctx(
            base_state(**{"gtao.enable": False, "contact.enable": False}), 5))
        self.assertEqual(1, len([n for n in ao.notes() if "box table" in n]))

    def test_taa_off_reports_smaa_and_differs(self):
        env = self.env
        state = base_state(**{"gtao.enable": False, "dfao.enable": False,
                              "contact.enable": False})
        # TAA arm (frame 1: history == current image).
        p_taa = self.new_post()
        ctx = env.make_ctx(dict(state, **{"taa.enable": True}), 5)
        run_stages(env, [p_taa], ctx)
        img_taa = read_color(env)
        self.assertNotIn("smaa-lite", " ".join(p_taa.notes()))
        # SMAA arm.
        p_smaa = self.new_post()
        ctx = env.make_ctx(dict(state, **{"taa.enable": False}), 5)
        run_stages(env, [p_smaa], ctx)
        img_smaa = read_color(env)
        notes = " ".join(p_smaa.notes())
        self.assertIn("smaa-lite", notes)
        stats = p_smaa.stats()
        self.assertEqual(stats["history_frames"], 0)
        self.assertIn("smaa_edge_ms", stats)
        self.assertIn("smaa_weights_ms", stats)
        # Degrade-path allocations exist now and never before.
        self.assertIn("smaa_edge", p_smaa._textures)
        self.assertNotIn("smaa_edge", p_taa._textures)
        # And the picture differs: corner blending is visible on the silhouette.
        diff = np.abs(img_taa - img_smaa).sum(axis=-1)
        self.assertGreater(int((diff > 4).sum()), 8,
                           "smaa path must move edge texels")

    def test_history_converges_monotonically(self):
        # Drive continuous frames (the controller contract). The blend weight is
        # min(taa.history, 1 - 1/frames), and past a full window cs_taa stops taking in a
        # fresh sample for any texel whose reprojection lands back on its own slot, so a
        # still view settles at ZERO rather than at the share of one raw jitter step the
        # schedule alone predicts. Measured for this env (128x64, taa.history 0.85, frames
        # 1..12): the accumulated byte sequence is [0.0535, 0.0316, 0.0316, 0.0227, 0.0141,
        # 0.0114, 0.0, 0.0, 0.0, 0.0, 0.0] and the same frames with weight 0 average 0.1054,
        # which is the raw jitter step the schedule floor is made from.
        #
        # What used to sit here was a two-sided band on the plateau -- tail < 2.0 * floor and
        # tail > 0.5 * floor -- and the second half was not a claim about AO at all. It was
        # the only guard in the case against a history that had gone still because it was
        # dead instead of because it was converged, and once a still view is *supposed* to be
        # byte-identical, a lower bound above zero forbids the shipped behaviour. So the
        # discrimination moves from "the plateau is nonzero" to "the plateau arrives when the
        # window says and not before": still exactly two things to get wrong, and now each
        # assertion can actually fail in both directions.
        env = self.env
        state = base_state(**{"dfao.enable": False})

        def drive(over=None):
            stage = self.new_post()
            run_state = dict(state)
            if over:
                run_state.update(over)
            diffs = []
            prev = None
            for k in range(1, 13):
                run_stages(env, [stage], env.make_ctx(run_state, k))
                img = read_color(env).astype(np.float64)
                if prev is not None:
                    diffs.append(float(np.mean(np.abs(img - prev))))
                prev = img
            return stage, diffs

        post, diffs = drive()
        # Weight zero writes the current image straight through: one raw jitter
        # step through the same tone path is the yardstick the floor is made of.
        _, raw = drive({"taa.history": 0.0})
        head = float(np.mean(diffs[:3]))
        tail = float(np.mean(diffs[-3:]))
        floor = max(1.0 - float(state["taa.history"]), 1e-3) * float(np.mean(raw))
        self.assertGreater(diffs[0], 0.0)
        self.assertLess(tail, 0.60 * head, "the sequence must trend down")
        self.assertLess(max(diffs[3:]), head, "late frames must not re-accentuate")
        self.assertLess(tail, 2.0 * floor, "plateau must sit at the schedule floor")
        # The freeze is not a plateau at some height, it is byte silence, and it is the
        # window that decides where the silence starts. ``diffs[m]`` is what frame ``m + 2``
        # changed, and ``post_mod.convergence_window`` is the one host spelling of the window
        # ``encode`` counts down against, so the two have to agree frame for frame.
        window = post_mod.convergence_window(float(state["taa.history"]))
        self.assertGreater(len(diffs), window - 1, "the drive must outrun the window")
        self.assertEqual(0.0, tail,
                         "a still view past its window is not byte-still: %s" % diffs)
        frozen = next((m for m, delta in enumerate(diffs) if delta == 0.0), len(diffs))
        self.assertLess(frozen, len(diffs),
                        "the still view never froze at all: %s" % diffs)
        self.assertEqual(window, frozen + 2,
                         "the still view went byte-still on frame %d but the window is %d "
                         "samples, so the freeze is not the frame that empties the countdown: %s"
                         % (frozen + 2, window, diffs))
        self.assertTrue(all(delta > 0.0 for delta in diffs[:frozen]),
                        "a still view froze before its window filled, which is a history that "
                        "stopped accumulating rather than one that finished: %s" % diffs)
        # The AO lanes march per pixel: with the sub-pixel jitter removed the
        # accumulated picture is byte-frozen, so every term that reaches it
        # converges through the history.
        _, still = drive({"taa.jitter": 0.0})
        self.assertEqual(max(still), 0.0, "static samples must converge exactly")
        stats = post.stats()
        self.assertEqual(stats["history_frames"], 12)
        self.assertEqual(stats["frames_to_convergence"], 0)
        self.assertEqual(stats["history_clears"], 0)
        self.assertEqual(stats["timing"], "cpu")

    def test_resize_clears_history_byte_identical(self):
        # After a size change the first frame must be byte-identical to what a
        # cold-start stage draws for the same frame: the cleared history is
        # never consulted (frames <= 1 branch).
        env_small = _Env(self.device, 128, 64)
        env_big = _Env(self.device, 64, 128)
        state = base_state(**{"gtao.enable": False, "dfao.enable": False,
                              "contact.enable": False})
        warm = self.new_post()
        try:
            for k in range(1, 6):
                run_stages(env_small, [warm], env_small.make_ctx(state, k))
            self.assertEqual(warm.stats()["history_frames"], 5)
            run_stages(env_big, [warm], env_big.make_ctx(state, 7))
            resized = read_color(env_big)
            self.assertEqual(warm.stats()["history_frames"], 1)
            self.assertIn("history cleared (resize)", " ".join(warm.notes()))
            cold = self.new_post()
            run_stages(env_big, [cold], env_big.make_ctx(state, 7))
            fresh = read_color(env_big)
            np.testing.assert_array_equal(resized, fresh)
        finally:
            env_small.dispose()
            env_big.dispose()

    def test_tone_operators_distinct_and_in_range(self):
        # Each operator changes the picture; outputs stay in [0, 255] (bytes
        # by construction) and nothing lands on the default-clear 0 for a
        # lit scene. The arm list comes off TONE_OPERATOR_CODE rather than a
        # literal triple, because the literal one silently stopped covering the
        # table the day ``none`` was added. Every pair has to differ here, and the
        # reason they all do is ``tone.white`` 2.0: at 1.0 the extended reinhard term
        # x(1 + x/W^2)/(1 + x) cancels to the identity and ``none`` is the same picture
        # as ``reinhard`` by construction, which is pinned as an agreement in
        # test_advrender_acceptance rather than asked for as a difference anywhere.
        env = self.env
        images = {}
        for op in sorted(params_mod.TONE_OPERATOR_CODE):
            post = self.new_post()
            state = base_state(**{"gtao.enable": False, "dfao.enable": False,
                                  "contact.enable": False,
                                  "tone.operator": op, "tone.exposure": 1.3,
                                  "tone.white": 2.0, "tone.contrast": 1.0})
            run_stages(env, [post], env.make_ctx(state, 1))
            images[op] = read_color(env).copy()
            post.dispose()
            self._stages.remove(post)
        ops = sorted(images)
        for i in range(len(ops)):
            for j in range(i + 1, len(ops)):
                self.assertNotEqual(images[ops[i]].tobytes(), images[ops[j]].tobytes(),
                                    "%s and %s drew the same frame at white 2.0"
                                    % (ops[i], ops[j]))
        for op, img in images.items():
            self.assertTrue(img.min() >= 0 and img.max() <= 255, op)

    def test_reinhard_no_clip_below_white(self):
        # A linear ramp 0..2*white through reinhard: only texels at or above
        # white may hit 255; below it reinhard is strictly < 1, so 254 caps.
        env = self.env
        white = 2.0
        xs = np.linspace(0.0, 2.0 * white, env.width, dtype=np.float64)
        ramp = np.broadcast_to(xs[None, :, None], (env.height, env.width, 1))
        data = np.concatenate([ramp, ramp, ramp, np.ones_like(ramp)],
                              axis=-1).astype(np.float16)
        env.queue.write_texture(
            {"texture": env.hdr_tex, "mip_level": 0, "origin": (0, 0, 0)},
            data.tobytes(),
            {"bytes_per_row": env.width * 8, "rows_per_image": env.height},
            (env.width, env.height, 1))
        post = self.new_post()
        state = base_state(**{"gtao.enable": False, "dfao.enable": False,
                              "contact.enable": False, "taa.enable": False,
                              "smaa.threshold": 1.0,
                              "tone.operator": "reinhard",
                              "tone.exposure": 1.0, "tone.white": white,
                              "tone.contrast": 1.0})
        ctx = env.make_ctx(state, 1)
        # make_ctx rewrote hdr from the analytic scene; restore the ramp.
        env.queue.write_texture(
            {"texture": env.hdr_tex, "mip_level": 0, "origin": (0, 0, 0)},
            data.tobytes(),
            {"bytes_per_row": env.width * 8, "rows_per_image": env.height},
            (env.width, env.height, 1))
        run_stages(env, [post], ctx)
        img = read_color(env)
        chan = img[:, :, 0]
        below = xs < white * 0.995
        above = xs >= white * 1.05
        # Reinhard is strictly under one below the white point: no clipping.
        self.assertLess(int(chan[:, below].max()), 255)
        # At/above white the extended curve has reached one: the full byte.
        self.assertEqual(int(chan[:, above].min()), 255)
        # Monotone along the ramp row.
        row = img[env.height // 2, :, 0].astype(np.int64)
        self.assertTrue(np.all(np.diff(row) >= 0))
        # Cross-check the WGSL curve texel by texel against the CPU model
        # (exposure 1, contrast 1 leaves tone = reinhard -> srgb -> byte).
        curve = np.clip(xs * (1.0 + xs / (white * white))
                        / (1.0 + np.maximum(xs, 0.0)), 0.0, 1.0)
        want = np.round(255.0 * linear_to_srgb_np(curve))
        got = img[env.height // 2, :, 0].astype(np.float64)
        self.assertTrue(np.all(np.abs(got - want) <= 2.0),
                        "reinhard ramp must follow x(1+x/W^2)/(1+x): %s vs %s"
                        % (got[:8], want[:8]))

    def test_failure_isolated_to_one_note(self):
        # A corrupt params block cannot swallow the frame: each AO block fails
        # into its own single-line note, the lane mask reads 0, and the same
        # encoder still submits (the frame survives the failure).
        ao = self.new_ao()
        state = base_state()
        ctx = self.env.make_ctx(state, 1)
        ctx.params = b"\x00\x10"
        encoder = self.device.create_command_encoder()
        ao.ensure(ctx)
        ao.encode(encoder, ctx, self.env.targets)
        self.device.queue.submit([encoder.finish()])
        notes = ao.notes()
        self.assertTrue(notes)
        for note in notes:
            self.assertEqual(len(note.splitlines()), 1)
            self.assertTrue(note.isascii())
        self.assertEqual(ao.lane_mask, 0)


if __name__ == "__main__":
    unittest.main()
