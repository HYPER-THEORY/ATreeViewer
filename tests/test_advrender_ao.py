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
    shift[1, 3] = 2.0 * jy / height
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
TONE_CODE = {"reinhard": 0, "aces": 1, "filmic": 2}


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
        # Full run: resolved == hdr * (min(gtao, dfao) * contact) texel by
        # texel, and single-lane runs reproduce their own reduced chain, so
        # "both on" equals the min of the separately-run images.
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
        expected = hdr_lin * occ
        np.testing.assert_allclose(resolved[..., :3], expected,
                                   rtol=0.02, atol=0.004)
        # The composite actually darkens: the rule is not a no-op here.
        dark = hdr_lin[..., 0] - resolved[..., 0]
        self.assertGreater(float(np.max(dark)), 0.02)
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
        self.assertGreaterEqual(means["open"], 0.6 * means["wall"],
                                "a receiver inside its own AABB kept only %.3f of the "
                                "%.3f it sees with nothing around it: the field is "
                                "occluding the surface with itself"
                                % (means["open"], means["wall"]))
        self.assertLess(means["lid"], means["open"],
                        "a slab over the cube stopped darkening it (lid %.3f, open %.3f)"
                        % (means["lid"], means["open"]))
        self.assertLess(tops["lid"], 0.9 * tops["open"],
                        "the face under the lid did not take the occluder above it: "
                        "%.3f against %.3f" % (tops["lid"], tops["open"]))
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
        # min(taa.history, 1 - 1/frames), so the share of a fresh sample settles
        # at 1 - taa.history: the plateau is that share of one raw jitter step,
        # never zero. Measured for this env (128x64, taa.history 0.85, frames
        # 1..12, cache/dbg_conv4.py): the accumulated byte sequence is
        # [0.0241, 0.0385, 0.0249, 0.0208, 0.0120, 0.0116, 0.0194, 0.0125,
        # 0.0118, 0.0126, 0.0134] and the same frames with weight 0 average
        # 0.0957. The golden-ratio jitter steps alternate 0.227 / 0.332 / 0.423
        # texels, so a single frame's difference swings by a factor 1.86 at every
        # stage of the accumulation -- the decay is compared window to window and
        # the plateau against the floor the weight schedule predicts. The old
        # bounds (last < 0.35 * first, max growth < 0.25 * first) needed 0.0084
        # and 0.0060 where the schedule floor sits at 0.0144, so no stage that
        # honours taa.history can reach them.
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
        self.assertGreater(tail, 0.5 * floor, "history must still track the frame")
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
        # lit scene.
        env = self.env
        images = {}
        for op in ("reinhard", "aces", "filmic"):
            post = self.new_post()
            state = base_state(**{"gtao.enable": False, "dfao.enable": False,
                                  "contact.enable": False,
                                  "tone.operator": op, "tone.exposure": 1.3,
                                  "tone.white": 2.0, "tone.contrast": 1.0})
            run_stages(env, [post], env.make_ctx(state, 1))
            images[op] = read_color(env).copy()
            post.dispose()
            self._stages.remove(post)
        self.assertNotEqual(images["aces"].tobytes(), images["reinhard"].tobytes())
        self.assertNotEqual(images["aces"].tobytes(), images["filmic"].tobytes())
        self.assertNotEqual(images["filmic"].tobytes(),
                            images["reinhard"].tobytes())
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
