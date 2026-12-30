"""Post chain for the Advanced Render Pipeline (owner dev5).

One stage class, pinned section 6.2 shape, driving ``shaders/arp_post.wgsl``:
AO composite (the fixed min(gtao, dfao) * contact rule lives in the shader),
TAA with double-buffered history, the SMAA degrade path that runs only when
``taa.enable`` is off, and the tone operator that writes the FINAL existing
single-sample colour target -- ARP never adds an offscreen copy of it and never
touches an MSAA attachment.

State the stage owns (all resettable, all disposable):

* ``resolved``   per-size rgba16float composite output. A new texture rather
  than an in-place HDR multiply because wgpu on this device rejects
  read-write storage access on rgba16float (arp_post.wgsl's header, same note).
* history pair  ping-pong of pre-tonemap linear images. The
  ``history_a``/``history_b`` views of SPEC section 6.1 are used when the
  targets holder carries BOTH; the stage creates its own pair otherwise and
  only destroys what it created. A borrowed pair is ADOPTED, not remembered:
  it belongs to the holder, the holder belongs to an extent, so a resize (and
  a ``reset``, which is how the pipeline reports one) drops the bindings and
  the next frame takes the pair of the extent it is actually drawing. The
  passes below address the pair by texel coordinate, so a view of the previous
  extent would read its outer ring out of bounds and answer transparent black.
* SMAA pair     edge/weights attachments, allocated ONLY when the degrade path
  is actually taken -- "disabled enables must not allocate their texture".
* prev product  the previous frame's unjittered ``proj * view``, which is the
  matrix that put the history on screen. ``ArpCamera.prev_view_proj`` has exactly
  one reader in the whole pipeline -- ``cs_taa`` -- and the history it reprojects
  into belongs to this stage, so the stage keeps the matrix next to the history
  and writes it into its own copy of the camera block for the TAA pass. A caller
  that leaves the lane empty, or fills it with the reversed product, turns the
  temporal pass into a copy of the current frame and nothing downstream shows it.

  Measured on the tier D cherry at 700x700 with the shipped defaults while the
  caller filled the lane with ``view * proj``: ``taa.history`` 0.0 and
  ``taa.history`` 0.98 moved 0.2% of their texels against each other, and
  ``taa.clamp`` 0.05 against 2.0 the same again. A blend weight of zero and a
  blend weight of 0.98 cannot agree unless both blend with the current image, so
  the reprojection was failing at 99.8% of the frame and no history sample was
  being read at all.

  Unjittered is the right product, and it is only half of the anchoring. The
  history is indexed by DISPLAY slots, so ``cs_taa`` has to ask for the world point
  behind the unjittered centre of the slot, which means adding ``ArpCamera.jitter``
  back to the texel before the inverse (``arp_post_base_world``). Ray from
  ``coord + 0.5``, unjittered matrix: the two errors are the same size and the
  second one is what made the accumulated image walk a texel every frame at
  ``taa.jitter`` 1.0, because the shear moves a sample +-0.5 texel and a truncating
  fetch rounds that to +-1 texel. Both halves are needed; either one alone still
  reads the wrong slot.

History clearing (SPEC section 5.2), each of which makes the next frame exactly
the current image:

* viewport size change,
* ARP master enable or ``taa.enable`` toggling,
* camera jump (eye / view / fov moved past JUMP_* thresholds derived from the
  scene radius; a slow dolly does NOT clear, which is what the convergence
  counter is for),
* scene revision move (asset or representation change),
* an explicit ``reset(reason)``.

Convergence: the blend weight is ``min(taa.history, 1 - 1/frames)`` while the
window fills, and the window is the ``max(8, 1 / (1 - taa.history) + 1)`` frames this
stage counts down to -- the same expression, written the same way, inside ``cs_taa``.
The stage publishes the remaining frame count through ``frames_to_convergence()``; a
controller driving continuous redraws stops when it reads 0. The countdown is
CPU-side bookkeeping of the weight schedule, not a pixel test (the GPU side
converges smoothly; the test measures the real per-frame difference decay).

Reaching 0 now does mean the frame stopped moving, for a still view. Past a full
window ``cs_taa`` hands the history on untouched for any texel whose reprojection
landed back on its own slot, so a still camera gives byte-identical frames instead of
re-injecting ``1 - taa.history`` of a sample that the jitter phase moves every frame.
That residual was the defect: over 11 consecutive pairs of one static view at
1280x720 it measured 1.54 LSB at ``taa.history`` 0.85 and 1.40 at 0.98, and widening
``taa.clamp`` to 2.0 took 0.01 of it, so no value of either knob settled the frame.
A moving view never asks for that release, and the reason is host-side rather than in the
shader: a camera push moves ``ctx.scene_revision``, and this stage clears on any scene
revision move before its own ``JUMP_*`` thresholds are reached. Measured on tier D cherry,
a 0.25 deg yaw step between frames raises ``_clear("scene revision")`` every frame
(``history_clears`` counts one per presented frame over a six-frame walk), while a zoom step
raises that clear and then ``camera jump`` in the same frame -- the jump test is a second
gate, not the first one. So the window empties on every camera move, the blend stays live,
and the bounded fresh share keeps doing the job it exists for: with no motion vector buffer
anywhere, that share is what lets a relit or newly exposed surface escape the history inside
a still view. It also means the accumulation cannot span two camera poses here, which is what
a reader of an orbit has to know before blaming a trail on it. ``taa.history`` 0.0 asks for a
frame that is always fresh and is exempt from the freeze.

Per-frame note: queue uniform writes are ordered by submission, so passes that
read different ctl values (frames/smaa flags) each get their OWN control
buffer -- one shared ctl buffer would make the composite read the tone pass's
values. Camera and params are identical for every pass and stay shared, with one
exception: the TAA pass reads a private camera copy whose prev-view_proj lanes
carry this stage's own record of the frame that wrote the history, because no
caller can be trusted to have kept it (``_taa_camera_bytes``).
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import wgpu

from ...core.errors import single_line_ascii
from .ao import LANE_CONTACT, LANE_DFAO, LANE_GTAO, _as_f32_array

POST_SHADER = "arp_post"
POST_INCLUDES: tuple = ("common",)  # arp_abi is implicit; the chain is abi + common,
# which is where linear_to_srgb and the encode the tone entry finishes with live.

#: CPU thresholds for calling a camera change a jump (SPEC 5.2 says "pan /
#: rotate / zoom past a threshold"; the number is nobody else's contract, so
#: the stage owns it and reset() forces a clear regardless).
JUMP_EYE_FRAC = 0.035
JUMP_VIEW_MAX = 0.05
JUMP_FOV_RATIO = 1.06

#: History accumulation cap: past this the 1 - 1/frames weight is exactly 1.0
#: in float32 anyway, and an unbounded counter would drift the schedule. The
#: shader mirrors it as ``ARP_TAA_FRAMES_CAP`` for the one caller that asks for a
#: history which never saturates.
FRAMES_CAP = 4096

#: The shortest window ``cs_taa`` will freeze on, in samples. A window is
#: ``1 / (1 - taa.history)`` frames, and below this the average is too short to be
#: the picture: ``taa.history`` 0.5 alone claims a two-sample box. ``encode`` floors
#: the countdown target on this number and the shader spells the same expression, so
#: the frame that empties ``frames_to_convergence`` is the frame that freezes.
CONVERGENCE_FLOOR = 8


def convergence_window(history: float) -> int:
    """How many samples ``taa.history`` asks a texel to average before it is done.

    One host spelling of the window, used by ``encode`` for the countdown and mirrored by
    ``arp_post.wgsl``:``cs_taa`` as ``span``, so the frame that empties
    ``frames_to_convergence`` is the frame that freezes. Below 0.999 it is
    ``1 / (1 - history)`` samples, plus one so the window is provably reached rather than
    just full, floored at ``CONVERGENCE_FLOOR`` because a two-sample box is not an average.
    At 0.999 and above the caller asked for a history that never saturates, and the window
    is the counter's own ceiling: such an arm accumulates for ``FRAMES_CAP`` frames and is
    never frozen.
    """
    if history >= 0.999:
        return FRAMES_CAP
    return max(CONVERGENCE_FLOOR, int(1.0 / max(1.0 - history, 1.0e-3)) + 1)

#: ``ArpCamera`` matrix lanes as ``cs_taa`` reads them. Every matrix is uploaded
#: column major (``abi.mat4_column_major``), so one matrix is 16 consecutive
#: floats and ``lane[32:48]`` is ``view_proj``.
CAMERA_VIEW_LANES = slice(0, 16)
CAMERA_PROJ_LANES = slice(16, 32)
CAMERA_PREV_LANES = slice(64, 80)


def unjittered_view_proj(cam):
    """The plain ``proj * view`` of a camera block, as 16 block lanes.

    ``abi.pack_camera`` stores ``view`` and ``proj`` unjittered and folds the
    frame's sub-texel offset into ``view_proj`` alone, so the product of the two
    stored matrices is the frame's unjittered projection -- the matrix that lands
    a world point on the texel it would hold with no jitter, which is the display
    grid the history image is addressed in (``cs_taa``'s header in
    ``arp_post.wgsl``). The other half of that anchoring is on the reading side:
    the ray has to start from the unjittered centre too, or the shear this matrix
    deliberately excludes comes back as a +-1 texel error.

    Host-side and exported for the same reason ``occlusion_value`` is: it is the
    CPU form of a rule the shader applies, and a test that wants to know which
    matrix a reprojection used should call this rather than decode the uploaded
    bytes. Column major on both sides, hence the transposes.
    """
    lanes = np.asarray(cam, dtype=np.float32).reshape(-1)
    view = lanes[CAMERA_VIEW_LANES].reshape(4, 4).T
    proj = lanes[CAMERA_PROJ_LANES].reshape(4, 4).T
    return np.ascontiguousarray((proj @ view).T.reshape(-1), dtype=np.float32)

_UF_FS = wgpu.ShaderStage.FRAGMENT
_UF_CS = wgpu.ShaderStage.COMPUTE

#: Lane bits shared with ArpPostCtl.lanes (spelled by shaders/arp_post.wgsl).
#: Re-exported here so a caller only needs this module to assemble a mask.

def occlusion_value(gtao=1.0, dfao=1.0, contact=1.0, lanes=7):
    """CPU reference for the occlusion TERM of SPEC section 5.4.

    ``min(gtao, dfao) * contact`` with any term whose lane bit is clear (or whose
    value is missing) equal to 1.0 -- the multiplication chain simply omits it, so
    a disabled effect is byte-identical to one that never ran. Values may be
    scalars or numpy arrays.

    This is the term, not the picture: the composite then scales the shading by
    ``occlusion_apply`` of it, because occlusion reaches the ambient share of a
    surface and not the direct light. Feed the two to a test in that order or it
    measures a shutter the shader no longer builds.
    """
    g = gtao if lanes & LANE_GTAO else 1.0
    d = dfao if lanes & LANE_DFAO else 1.0
    c = contact if lanes & LANE_CONTACT else 1.0
    out = np.minimum(g, d) * c
    return float(out) if np.ndim(out) == 0 else out


#: Display-referred rig the composite reads, taken from params.py so the CPU twin
#: cannot drift from the shipped defaults. Read lazily and defensively: this module
#: is imported by the pipeline table, and a hard import of params here would put the
#: parameter registry inside the stage's import graph.
_LIGHT_KEYS = ("light.color", "light.intensity", "light.ambient",
               "light.ambient_intensity")


def light_defaults():
    """The four rig fields the composite's reach reads, at their declared defaults."""
    try:
        from . import params as _params  # noqa: PLC0415
        return dict((k, _params.default(k)) for k in _LIGHT_KEYS)
    except Exception:
        return dict(zip(_LIGHT_KEYS,
                        ((0.82, 0.82, 0.78), 1.6, (0.28, 0.28, 0.30), 2.0)))


def _srgb_to_linear(c):
    """CPU twin of common.wgsl:srgb_to_linear, componentwise."""
    c = np.asarray(c, np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def ambient_reach(light_color=None, light_intensity=None, light_ambient=None,
                  light_ambient_intensity=None):
    """CPU twin of arp_post_ambient_reach: the ambient share per channel.

    Returns the length-3 reach the composite multiplies ``(1 - occ)`` by, i.e.
    how much of a texel's colour the occlusion term is allowed to remove. The
    closed form is the mean of ``amb / (amb + m * radiance)`` over isotropic
    surface normals, which makes ``max(m, 0)`` uniform on ``[-1, 1]``:

        reach = 1/2 + (amb / (2 * radiance)) * ln(1 + radiance / amb)

    with both vectors de-encoded from the display-referred rig the shading pass
    used. Defaults come from params.py. It is 0 when there is no ambient to
    occlude and 1 when there is no direct light, so the estimator carries its own
    limits rather than a dial.
    """
    base = light_defaults()
    color = base["light.color"] if light_color is None else light_color
    amb = base["light.ambient"] if light_ambient is None else light_ambient
    inten = base["light.intensity"] if light_intensity is None else light_intensity
    a_inten = (base["light.ambient_intensity"]
               if light_ambient_intensity is None else light_ambient_intensity)
    rad = _srgb_to_linear(color) * max(float(inten), 0.0)
    am = _srgb_to_linear(amb) * max(float(a_inten), 0.0)
    out = np.zeros(3, np.float64)
    for i in range(3):
        a, r = float(am[i]), float(rad[i])
        if a <= 0.0:
            out[i] = 0.0
        elif r <= 0.0:
            out[i] = 1.0
        else:
            out[i] = min(max(0.5 + 0.5 * (a / r) * np.log1p(r / a), 0.0), 1.0)
    return out


def occlusion_apply(occ, reach=None):
    """CPU twin of the composite's application of the term.

    ``1 - (1 - occ) * reach``, clipped to [0, 1] exactly as the shader does.
    ``occ`` is :func:`occlusion_value`'s output (scalar or array), ``reach`` the
    per-channel vector from :func:`ambient_reach`. Monotonic increasing in
    ``occ``, equal to 1 where ``occ`` is 1, never above 1 for ``occ`` <= 1, and
    floored at ``1 - reach`` -- the four properties the composite is pinned to.
    """
    r = ambient_reach() if reach is None else np.asarray(reach, np.float64)
    o = np.clip(np.asarray(occ, np.float64), 0.0, 1.0)
    # A bare 1-D ``occ`` is a list of terms, not a single term with channels, so
    # it gets a trailing axis against the length-3 reach. A shaped array
    # (H, W, 1) already broadcasts on its own and must not gain one.
    if o.ndim == 1 and r.ndim == 1 and o.size != r.size:
        o = o[..., np.newaxis]
    out = np.clip(1.0 - (1.0 - o) * r, 0.0, 1.0)
    return float(out) if np.ndim(out) == 0 else out


__all__ = ["PostStage", "POST_SHADER", "POST_INCLUDES", "FRAMES_CAP",
           "CONVERGENCE_FLOOR",
           "JUMP_EYE_FRAC", "JUMP_VIEW_MAX", "JUMP_FOV_RATIO",
           "CAMERA_VIEW_LANES", "CAMERA_PROJ_LANES", "CAMERA_PREV_LANES",
           "light_defaults", "ambient_reach", "occlusion_value",
           "occlusion_apply", "unjittered_view_proj"]


def _val(state: Dict[str, Any], key: str, default):
    if not isinstance(state, dict):
        return default
    if key in state:
        return state[key]
    node: Any = state
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def _clear_color(value: Any):
    """The caller's target clear as four floats in the order wgpu wants them.

    ``renderer._clear_color`` is the single owner of that colour -- ``set_background_enabled``
    writes it -- and ARP is the only branch that could ignore it, because the tone pass covers
    the whole window. A context that never learned the value gets opaque black, which is what
    an ARP frame drew before the switch reached this file. Anything unreadable falls back the
    same way rather than aborting a frame over a clear value.
    """
    try:
        lanes = [float(v) for v in value]
    except (TypeError, ValueError):
        return (0.0, 0.0, 0.0, 1.0)
    if len(lanes) != 4:
        return (0.0, 0.0, 0.0, 1.0)
    return tuple(max(0.0, min(1.0, v)) for v in lanes)


class _Aborted(Exception):
    """Internal: this frame's post chain stops here, with one note."""


class PostStage:
    """TAA/SMAA/tone stage. See the module docstring for the contract."""

    def __init__(self, device, adapter=None, module_provider: Optional[
        Callable[[Any, str, tuple], Any]
    ] = None) -> None:
        self.device = device
        self.adapter = adapter
        self._module_for = module_provider or self._default_provider
        self._queue = device.queue
        self._size = (0, 0)
        self._textures: Dict[str, Any] = {}
        self._views: Dict[str, Any] = {}
        self._pipelines: Dict[str, Any] = {}
        self._layouts: Dict[str, Dict[int, Any]] = {}
        self._buffers: Dict[str, Any] = {}
        self._modules: Dict[str, Any] = {}
        self._accum = 0             # frames present in the history read slot
        self._read = "history_a"    # view key of the history read slot
        self._write = "history_b"   # view key of the history write slot
        self._external: set = set()  # view keys owned by dev6's targets
        # Bind groups already naming exactly the objects a pass is about to bind. See
        # :meth:`_bind`.
        self._groups: Dict[tuple, tuple] = {}
        self._group_builds = 0
        self._group_hits = 0
        self._last_taa: Optional[bool] = None
        self._last_enable: Optional[bool] = None
        self._last_scene_revision: Optional[int] = None
        self._last_cam = None       # (eye3, view16, p11) of the last frame
        self._prev_base = None      # unjittered view_proj of the last TAA frame
        self._frames_total = 0
        self._clears = 0
        self._notes: List[str] = []
        self._timings: Dict[str, float] = {}
        self._dead = False
        # Refused ``arp_post`` compiles, counted in ``_module`` before the raise. The
        # refusal is swallowed inside ``ensure`` (it latches ``_dead`` instead of
        # raising), so no pipeline lane counter ever sees it -- the raster stage's
        # ``compile_refusals`` lesson again: a note is not an assertion. The latch
        # holds between frames -- a latched stage never knocks on the compile door
        # again -- and a reset is the fresh attempt: the count is cumulative for the
        # stage's life, the ``_RasterStage`` counter's shape.
        self._compile_refusals = 0
        self._convergence_target = 8
        #: Optional pin from the controller; None lets the stage derive the
        #: target from taa.history (and dev6's pipeline default, when merged,
        #: may set it explicitly).
        self.convergence_frames: Optional[int] = None

    # -- module resolution -----------------------------------------------------

    def _default_provider(self, device, name, includes):
        try:
            from . import loader  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("arp loader unavailable: %s" % exc) from exc
        fn = getattr(loader, "module_for", None)
        if fn is None:
            raise RuntimeError("arp loader has no module_for")
        try:
            return fn(device, name, includes=tuple(includes))
        except TypeError:
            return fn(device, name, True)

    def _module(self):
        cached = self._modules.get(POST_SHADER)
        if cached is None:
            try:
                cached = self._module_for(self.device, POST_SHADER, POST_INCLUDES)
            except Exception:  # noqa: BLE001 - counted, then ensure latches the stage down
                # Counted before the raise, the ``_RasterStage._module`` shape. Between
                # resets nothing re-opens this door: a latched stage returns from
                # ``ensure`` before reaching ``_module`` again. A reset does re-open it
                # (``reset`` lifts the latch), and a refusal after one counts again.
                self._compile_refusals += 1
                raise
            self._modules[POST_SHADER] = cached
        return cached

    # -- frame reads -------------------------------------------------------------

    def _cam_array(self, ctx) -> Optional[np.ndarray]:
        value = getattr(ctx, "camera", None)
        if value is None:
            return None
        try:
            if isinstance(value, np.ndarray):
                arr = np.ascontiguousarray(value, dtype=np.float32)
            else:
                # frombuffer reinterprets; asarray(memoryview, float32) would
                # CAST each byte and produce 384 lanes from a 96-lane block.
                arr = np.frombuffer(value, dtype=np.float32)
        except (TypeError, ValueError):
            return None
        return arr if arr.size == 96 else None

    def _frame_size(self, ctx) -> tuple:
        cam = self._cam_array(ctx)
        if cam is not None:
            return (max(int(cam[84]), 1), max(int(cam[85]), 1))
        targets = getattr(ctx, "targets", None)
        return (max(int(getattr(targets, "width", 1) or 1), 1),
                max(int(getattr(targets, "height", 1) or 1), 1))

    # -- ensure ------------------------------------------------------------------

    def ensure(self, ctx) -> None:
        """Prepare what needs no per-frame data; failures become notes.

        The whole chain shares one module, so if the shader will not compile
        the stage marks itself dead once and every later encode is a no-op,
        which reads exactly like "the post effects never ran": the colour
        target is left to whatever the shading pass drew into it. The latch
        holds between frames, and :meth:`reset` lifts it -- the
        ``_RasterStage.reset`` fresh-attempt rule -- so the frame after a
        reset asks the compile door once more; a refusal latches again.
        """
        self._notes = []
        if self._dead:
            return
        try:
            self._module()
        except Exception as exc:  # noqa: BLE001
            self._dead = True
            self._notes.append("arp post unavailable: %s" % single_line_ascii(exc))

    # -- resources ---------------------------------------------------------------

    def _2d_texture(self, key: str, fmt: str, usage):
        tex = self._textures.get(key)
        if tex is not None:
            return tex
        width, height = self._size
        tex = self.device.create_texture(
            label="arp_post_" + key,
            size=(width, height, 1),
            sample_count=1,
            dimension="2d",
            format=fmt,
            usage=usage,
            mip_level_count=1,
        )
        self._textures[key] = tex
        return tex

    def _view(self, key: str):
        view = self._views.get(key)
        if view is not None:
            return view
        view = self._textures[key].create_view(label="arp_post_%s_view" % key)
        self._views[key] = view
        return view

    def _drop_size_textures(self) -> None:
        for key in list(self._textures):
            obj = self._textures.pop(key)
            self._views.pop(key, None)
            self._external.discard(key)
            try:
                obj.destroy()
            except Exception:  # noqa: BLE001
                pass
        # Every view a cached group could name has just been destroyed with its texture.
        self._groups.clear()

    def _drop_borrowed_views(self) -> None:
        """Unadopt dev6's history pair, destroying nothing of it.

        A borrowed view names a texture of the extent the holder was built at, so it is
        size-keyed state even though this stage did not allocate it -- and
        :meth:`_drop_size_textures` cannot reach it, because a borrowed key is by
        definition absent from ``_textures``. Held across a resize it is worse than stale:
        the pair keeps the PREVIOUS extent alive (the pool caches its sets), so every
        coordinate the TAA and tone passes use stays legal, and only the texels outside
        the old box come back as the out-of-bounds read they are. Dropping the bindings
        here is what makes ``context.py``'s "history lives with the extent it was drawn
        at" true of this stage as well as of the holder.
        """
        for key in list(self._external):
            self._views.pop(key, None)
            self._external.discard(key)
        # The pair is inside ``cs_taa``'s group 3/4 and inside ``fs_tone``'s group 1, so
        # unadopting it retires those groups with it.
        self._groups.clear()

    def _white_view(self):
        """1x1 rgba16float (1,1,1,1): bound for lanes that never ran."""
        if "white" not in self._textures:
            tex = self.device.create_texture(
                label="arp_post_white",
                size=(1, 1, 1), sample_count=1, dimension="2d",
                format="rgba16float",
                usage=wgpu.TextureUsage.TEXTURE_BINDING
                | wgpu.TextureUsage.COPY_DST,
                mip_level_count=1,
            )
            ones = np.ones(4, dtype=np.float16)
            self._queue.write_texture(
                {"texture": tex, "mip_level": 0, "origin": (0, 0, 0)},
                ones.tobytes(),
                {"bytes_per_row": 8, "rows_per_image": 1},
                (1, 1, 1),
            )
            self._textures["white"] = tex
        return self._view("white")

    def _uniform(self, key: str, data: bytes, size: int):
        buf = self._buffers.get(key)
        if buf is None:
            buf = self.device.create_buffer(
                label="arp_post_" + key, size=size,
                usage=wgpu.BufferUsage.UNIFORM | wgpu.BufferUsage.COPY_DST,
            )
            self._buffers[key] = buf
        self._queue.write_buffer(buf, 0, data)
        return buf

    def _ctl(self, key: str, lanes: int, srgb: int, frames: int, smaa: int):
        data = np.array([lanes, srgb, frames, smaa], dtype=np.uint32).tobytes()
        return self._uniform(key, data, 16)

    # -- history bookkeeping --------------------------------------------------------

    def _clear(self, reason: str) -> None:
        self._accum = 0
        self._prev_base = None      # nothing left for it to reproject onto
        self._read, self._write = "history_a", "history_b"
        self._clears += 1
        self._notes.append("arp post: history cleared (%s)" % reason)

    def _camera_jumped(self, cam: np.ndarray) -> bool:
        eye = cam[80:83].copy()
        view = cam[0:16].copy()
        p11 = abs(float(cam[21]))  # proj[1][1]: block base 16 + col 1 * 4 + 1
        radius = max(abs(float(cam[83])), 1.0e-4)
        prev = self._last_cam
        self._last_cam = (eye, view, p11)
        if prev is None:
            return False
        old_eye, old_view, old_p11 = prev
        if float(np.max(np.abs(eye - old_eye))) > JUMP_EYE_FRAC * radius:
            return True
        if float(np.max(np.abs(view - old_view))) > JUMP_VIEW_MAX:
            return True
        if old_p11 <= 1.0e-5 or p11 <= 1.0e-5:
            return True
        ratio = max(p11 / old_p11, old_p11 / p11)
        return ratio > JUMP_FOV_RATIO

    def _taa_camera_bytes(self, cam: np.ndarray) -> bytes:
        """This frame's camera block with the prev lane filled from the stage record.

        Only lanes 64..79 move, and only in this pass's private copy of the
        buffer, so every other pass keeps the block the caller handed over. The
        record is of the frame that wrote the read slot, which is the previous
        encode whenever the history survived (``_clear`` drops both together) and
        empty on the frame after a clear, where ``cs_taa`` short-circuits on
        ``frames <= 1`` and cannot reach the lane anyway.
        """
        out = np.array(cam, dtype=np.float32, copy=True)
        if self._prev_base is not None:
            out[CAMERA_PREV_LANES] = self._prev_base
        return out.tobytes()

    # -- bind group layouts ------------------------------------------------------------

    def _layouts_for(self, pipeline_key: str) -> Dict[int, Any]:
        """Layouts mirroring exactly what each WGSL entry references.

        wgpu rejects a pipeline whose layout declares bindings the entry point
        does not use, so every list below was taken from the shader text:
        cs_composite: cam, par, ctl | hdr, 3 lanes | resolved
        cs_composite_sky: cam, par, ctl | hdr, 3 lanes, depth | resolved
        cs_taa:       cam, par, ctl | resolved, depth, history read | history w
        fs_smaa_edge: cam, par | resolved
        fs_smaa_weights: cam, par | resolved, edges
        fs_tone:      cam, par, ctl | weights, tone input
        fs_tone_bg:   cam, par, ctl | weights, tone input, depth
        """
        cached = self._layouts.get(pipeline_key)
        if cached is not None:
            return cached
        camera = {"buffer": {"type": "uniform", "has_dynamic_offset": False}}
        float_tex = {"texture": {"sample_type": "unfilterable-float",
                                 "view_dimension": "2d", "multisampled": False}}
        depth_tex = {"texture": {"sample_type": "depth", "view_dimension": "2d",
                                 "multisampled": False}}
        out16 = {"storage_texture": {"format": "rgba16float",
                                     "view_dimension": "2d",
                                     "access": "write-only"}}
        spec: Dict[int, List[Any]]
        visibility = _UF_CS
        if pipeline_key == "composite":
            # par joins cam and ctl because the composite now reads the light rig: the
            # occlusion term reaches the ambient share of the shading and that share is
            # computed from the same two ArpParams vectors arp_shade_light multiplied by.
            spec = {0: [(0, camera), (1, camera), (5, camera)],
                    3: [(0, float_tex), (1, float_tex), (2, float_tex),
                        (3, float_tex)],
                    4: [(0, out16)]}
        elif pipeline_key == "composite_sky":
            # The same references plus the depth view. It is a separate key rather than a
            # branch inside "composite" for the reason stated in the docstring above: the
            # layout may not declare a binding the entry point ignores, so an entry point
            # that tests for an empty texel has to be the one that reads the depth, and the
            # frames that never ask for one must not grow a binding.
            spec = {0: [(0, camera), (1, camera), (5, camera)],
                    3: [(0, float_tex), (1, float_tex), (2, float_tex),
                        (3, float_tex), (5, depth_tex)],
                    4: [(0, out16)]}
        elif pipeline_key == "taa":
            spec = {0: [(0, camera), (1, camera), (5, camera)],
                    3: [(4, float_tex), (5, depth_tex), (6, float_tex)],
                    4: [(1, out16)]}
        elif pipeline_key == "smaa_edge":
            visibility = _UF_FS
            spec = {0: [(0, camera), (1, camera)],
                    1: [(0, float_tex)]}
        elif pipeline_key == "smaa_weights":
            visibility = _UF_FS
            spec = {0: [(0, camera), (1, camera)],
                    1: [(0, float_tex), (1, float_tex)]}
        elif pipeline_key == "tone":
            visibility = _UF_FS
            spec = {0: [(0, camera), (1, camera), (5, camera)],
                    1: [(2, float_tex), (3, float_tex)]}
        elif pipeline_key == "tone_bg":
            # tone's references plus the depth view, which is what tells the empty texels
            # from the covered ones. A separate key rather than a lane of the ctl block for
            # the reason composite_sky above gives: a binding the entry point does not
            # reference may not appear in its layout, so the frames that carry no background
            # keep the pipeline they had before this entry point existed.
            visibility = _UF_FS
            spec = {0: [(0, camera), (1, camera), (5, camera)],
                    1: [(2, float_tex), (3, float_tex), (4, depth_tex)]}
        else:
            raise RuntimeError("unknown post pipeline %s" % pipeline_key)
        built: Dict[int, Any] = {}
        for group, items in spec.items():
            entries = []
            for binding, block in items:
                merged = {"binding": binding, "visibility": visibility}
                merged.update(block)
                entries.append(merged)
            built[group] = self.device.create_bind_group_layout(
                label="arp_post_%s_g%d" % (pipeline_key, group), entries=entries)
        self._layouts[pipeline_key] = built
        return built

    #: How many distinct identity sets this stage remembers a group for. Past the limit the
    #: table is dropped, which is the pre-cache behaviour: a bound cost, never a wrong texel.
    _GROUP_CACHE_LIMIT = 24

    def _bind(self, pipeline_key: str, group: int, resources: Dict[int, Any]):
        """The bind group for one pass's group index, reused while every name still holds.

        *Why reuse cannot move a pixel.* A bind group records which buffer, which texture view
        and which sampler a binding refers to; it is not a snapshot of what they contained when
        it was made. Everything this stage varies per frame reaches a pass through the contents
        of a persistent object -- :meth:`_uniform` and :meth:`_ctl` ``write_buffer`` into the
        same buffer for a given key, and the TAA weight and the AO lane mask live there rather
        than in the group. A cached group therefore reads this frame's bytes, and re-creating
        it would read the same bytes. The only way a cached group could serve a stale resource
        is if this stage wrote a frame's values through a *different* object while the group
        still named the old one, and the key forbids exactly that.

        *What the key holds, and what clears it.* A view is sized by the texture it came from
        and a buffer by its ``size``, both immutable, so identity carries the extent of anything
        the group names. It carries nothing about the frame the group is bound into, and about
        the pair borrowed from ``ArpTargets`` in particular -- which is the trap that bit this
        stage twice (``1afa621``, ``cac079f``: a borrowed history pair is sized by the holder
        that lent it). So the key also names this stage's ``(width, height)``, and the table is
        cleared by every path that releases a named object: :meth:`_drop_size_textures`,
        :meth:`_drop_borrowed_views` (reached by a resize in ``_encode_inner`` and by
        :meth:`reset`), and :meth:`reset` itself. That is ``pipeline.RESET_ACTIONS`` applied
        rather than a third rule: a camera-only frame sends no reset and changes no identity,
        so its groups survive the orbit; a resize or a content change rebuilds them.

        The history ping-pong is why this is a table and not one slot per group index:
        ``self._read``/``self._write`` exchange on every accepted frame, so ``cs_taa`` binds two
        alternating identity sets and both are resident after the second frame.
        """
        layout = self._layouts_for(pipeline_key)[group]
        ordered = [resources[b] for b in sorted(resources)]
        key = ("%s:g%d" % (pipeline_key, group), self._size, id(layout)) \
            + tuple(id(obj) for obj in ordered)
        held = self._groups.get(key)
        if held is not None and held[2] is layout and \
                all(a is b for a, b in zip(held[1], ordered)):
            self._group_hits += 1
            return held[0]
        group_object = self.device.create_bind_group(
            label="arp_post_%s_g%d" % (pipeline_key, group), layout=layout,
            entries=[{"binding": b, "resource": r} for b, r in resources.items()],
        )
        if len(self._groups) >= self._GROUP_CACHE_LIMIT:
            self._groups.clear()
        # The held list is what keeps ``id`` honest: an object named here cannot be collected,
        # so its address cannot be recycled onto a different resource.
        self._groups[key] = (group_object, ordered, layout)
        self._group_builds += 1
        return group_object

    # -- pipelines ---------------------------------------------------------------

    def _compute_pipeline(self, key: str, entry: str):
        cached = self._pipelines.get(key)
        if cached is not None:
            return cached
        layouts = self._layouts_for(key)
        full = [layouts.get(g) or self.device.create_bind_group_layout(entries=[])
                for g in range(max(layouts) + 1)]
        pipeline = self.device.create_compute_pipeline(
            label="arp_post_" + key,
            layout=self.device.create_pipeline_layout(
                label="arp_post_%s_layout" % key, bind_group_layouts=full),
            compute={"module": self._module(), "entry_point": entry},
        )
        self._pipelines[key] = pipeline
        return pipeline

    def _render_pipeline(self, key: str, fragment_entry: str, color_format: str):
        cache_key = "%s@%s" % (key, color_format)
        cached = self._pipelines.get(cache_key)
        if cached is not None:
            return cached
        layouts = self._layouts_for(key)
        full = [layouts.get(g) or self.device.create_bind_group_layout(entries=[])
                for g in range(max(layouts) + 1)]
        module = self._module()
        pipeline = self.device.create_render_pipeline(
            label="arp_post_" + key,
            layout=self.device.create_pipeline_layout(
                label="arp_post_%s_layout" % key, bind_group_layouts=full),
            vertex={"module": module, "entry_point": "vs_post", "buffers": []},
            primitive={"topology": "triangle-list"},
            depth_stencil=None,
            multisample={"count": 1, "mask": 0xFFFFFFFF,
                         "alpha_to_coverage_enabled": False},
            fragment={"module": module, "entry_point": fragment_entry,
                      "targets": [{"format": color_format,
                                   "write_mask": wgpu.ColorWrite.ALL}]},
        )
        self._pipelines[cache_key] = pipeline
        return pipeline

    # -- encode -------------------------------------------------------------------

    @staticmethod
    def _compute_pass(encoder, label, pipeline, groups, size):
        """One compute pass whose encoder always closes (mirrors AoStage).

        A raise between begin and end would leave the encoder locked and let
        one bad pass swallow the whole frame; ``finally`` keeps the damage
        inside this pass so the frame-level handler can note and continue.
        """
        pass_ = encoder.begin_compute_pass(label=label)
        try:
            pass_.set_pipeline(pipeline)
            for index, group in groups:
                pass_.set_bind_group(index, group)
            pass_.dispatch_workgroups(*size)
        finally:
            pass_.end()

    @staticmethod
    def _draw_pass(encoder, label, attachment, pipeline, groups):
        """One fullscreen-triangle render pass that always closes."""
        pass_ = encoder.begin_render_pass(label=label,
                                          color_attachments=[attachment])
        try:
            pass_.set_pipeline(pipeline)
            for index, group in groups:
                pass_.set_bind_group(index, group)
            pass_.draw(3, 1)
        finally:
            pass_.end()

    def encode(self, encoder, ctx, targets) -> None:
        """Run the post chain; any failure leaves one note and a live frame."""
        self._notes = []
        if self._dead:
            self._notes.append("arp post skipped: stage unavailable")
            return
        state = getattr(ctx, "state", None) or {}
        taa_on = bool(_val(state, "taa.enable", True))
        master = bool(_val(state, "enable", True))
        history = float(_val(state, "taa.history", 0.85))
        if history >= 0.999:
            target = FRAMES_CAP
        else:
            target = max(CONVERGENCE_FLOOR,
                         int(1.0 / max(1.0 - history, 1.0e-3)) + 1)
        self._convergence_target = target
        started = time.perf_counter()
        try:
            self._encode_inner(encoder, ctx, targets, taa_on, master)
        except _Aborted as exc:
            self._notes.append(single_line_ascii(exc))
        except Exception as exc:  # noqa: BLE001
            self._notes.append("arp post skipped: %s" % single_line_ascii(exc))
        self._timings["total_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
        self._frames_total += 1

    def _encode_inner(self, encoder, ctx, targets, taa_on, master):
        width, height = self._frame_size(ctx)
        if (width, height) != self._size:
            # A cold stage has nothing to clear: the (0, 0) -> real-size move
            # is not a resize, and noting it would read as history loss.
            cold = self._size == (0, 0)
            self._drop_size_textures()
            # The pair borrowed from this frame's holder is sized with it, so a new
            # extent invalidates the binding exactly like a texture of this stage's.
            self._drop_borrowed_views()
            self._size = (width, height)
            self._last_cam = None
            if not cold:
                self._clear("resize")
        if self._last_taa is not None and self._last_taa != taa_on:
            self._clear("taa toggle")
        self._last_taa = taa_on
        if self._last_enable is not None and self._last_enable != master:
            self._clear("arp enable toggle")
        self._last_enable = master
        revision = getattr(ctx, "scene_revision", None)
        if revision is not None and self._last_scene_revision is not None \
                and revision != self._last_scene_revision:
            self._clear("scene revision")
        self._last_scene_revision = revision

        cam = self._cam_array(ctx)
        if cam is None:
            raise _Aborted("arp post needs a 96 lane camera block")
        par = getattr(ctx, "params", None)
        if par is None:
            raise _Aborted("arp post needs the packed params block")
        par_arr = _as_f32_array(par, 64)
        if par_arr is None:
            raise _Aborted("arp post needs a 64 lane params block")
        self._uniform("camera", cam.tobytes(), 384)
        self._uniform("params", par_arr.tobytes(), 256)
        if self._camera_jumped(cam):
            self._clear("camera jump")

        # AO lanes: an explicit mask on ctx (dev6/tests) wins, else the lanes
        # are whichever views the AO stage published. A lane whose bit is set
        # but whose view is missing loses its bit: the composite then treats it
        # exactly as "never ran" (SPEC 5.4).
        mask = getattr(ctx, "ao_lane_mask", None)
        lanes = 0 if mask is None else int(mask)
        lane_views: Dict[str, Any] = {}
        for bit, key in ((LANE_GTAO, "gtao"), (LANE_DFAO, "dfao"),
                         (LANE_CONTACT, "contact")):
            view = getattr(targets, "ao_%s_view" % key, None)
            lane_views[key] = view
            if mask is not None and (lanes & bit) and view is None:
                lanes &= ~bit
                self._notes.append(
                    "arp post: ao lane %s missing, treated as never ran" % key)
        if mask is None:
            lanes = 0
            for bit, key in ((LANE_GTAO, "gtao"), (LANE_DFAO, "dfao"),
                             (LANE_CONTACT, "contact")):
                if lane_views[key] is not None:
                    lanes |= bit

        hdr_view = getattr(targets, "hdr_view", None)
        if hdr_view is None:
            raise _Aborted("arp post skipped: no hdr view on the targets holder")
        depth_view = getattr(targets, "depth_view", None)
        srgb = int(getattr(ctx, "srgb_target", 0) or 0)
        white = self._white_view()

        # 1) composite: hdr * fixed AO rule -> resolved
        self._2d_texture("resolved", "rgba16float",
                         wgpu.TextureUsage.STORAGE_BINDING
                         | wgpu.TextureUsage.TEXTURE_BINDING
                         | wgpu.TextureUsage.COPY_SRC)
        # The sky variant runs only when the caller asked for a clear that can show through,
        # so a frame with the gradient on keeps the entry point -- and the bind group -- it
        # had before this switch existed.
        sky_clear = 1 if (_clear_color(getattr(ctx, "clear_color", None))[3] < 1.0
                          and depth_view is not None) else 0
        composite_key = "composite_sky" if sky_clear else "composite"
        composite = self._compute_pipeline(composite_key,
                                           "cs_composite" + ("_sky" if sky_clear else ""))
        group0 = self._bind(composite_key, 0, {
            0: self._buffers["camera"],
            1: self._buffers["params"],
            5: self._ctl("ctl_" + composite_key, lanes, srgb, 1, 0)})
        group3 = {
            0: hdr_view,
            1: lane_views["gtao"] or white,
            2: lane_views["dfao"] or white,
            3: lane_views["contact"] or white,
        }
        if sky_clear:
            group3[5] = depth_view
        group3 = self._bind(composite_key, 3, group3)
        group4 = self._bind(composite_key, 4, {0: self._view("resolved")})
        t0 = time.perf_counter()
        self._compute_pass(encoder, "arp_post_composite", composite,
                           [(0, group0), (3, group3), (4, group4)],
                           ((width + 7) // 8, (height + 7) // 8, 1))
        self._timings["composite_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)

        frames = min(self._accum + 1, FRAMES_CAP)

        # 2) temporal or spatial AA
        if taa_on:
            self._ensure_history_views(targets)
            if depth_view is None:
                raise _Aborted("arp post skipped: taa needs the arp depth view")
            taa = self._compute_pipeline("taa", "cs_taa")
            group0 = self._bind("taa", 0, {
                0: self._uniform("camera_taa", self._taa_camera_bytes(cam), 384),
                1: self._buffers["params"],
                5: self._ctl("ctl_taa", lanes, srgb, frames, 0)})
            group3 = self._bind("taa", 3, {
                4: self._view("resolved"), 5: depth_view,
                6: self._views[self._read]})
            group4 = self._bind("taa", 4, {1: self._views[self._write]})
            t0 = time.perf_counter()
            self._compute_pass(encoder, "arp_post_taa", taa,
                               [(0, group0), (3, group3), (4, group4)],
                               ((width + 7) // 8, (height + 7) // 8, 1))
            self._timings["taa_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
            self._accum = frames
            self._prev_base = unjittered_view_proj(cam)
            self._read, self._write = self._write, self._read
            tone_in = self._views[self._read]   # the slot just written
            smaa_active = 0
        else:
            # Degrade path only: allocate the two attachments now, never before.
            renderable = (wgpu.TextureUsage.RENDER_ATTACHMENT
                          | wgpu.TextureUsage.TEXTURE_BINDING
                          | wgpu.TextureUsage.COPY_SRC)
            for key in ("smaa_edge", "smaa_weights"):
                self._2d_texture(key, "rgba8unorm", renderable)
            self._notes.append("arp post: smaa-lite active (taa off), "
                               "corner blend degrade path")
            edge = self._render_pipeline("smaa_edge", "fs_smaa_edge", "rgba8unorm")
            weights = self._render_pipeline("smaa_weights", "fs_smaa_weights",
                                            "rgba8unorm")
            g0 = self._bind("smaa_edge", 0, {
                0: self._buffers["camera"], 1: self._buffers["params"]})
            g1 = self._bind("smaa_edge", 1, {0: self._view("resolved")})
            t0 = time.perf_counter()
            self._draw_pass(
                encoder, "arp_post_smaa_edge",
                {"view": self._view("smaa_edge"), "load_op": "clear",
                 "store_op": "store", "clear_value": (0.0, 0.0, 0.0, 0.0)},
                edge, [(0, g0), (1, g1)])
            self._timings["smaa_edge_ms"] = round(
                (time.perf_counter() - t0) * 1000.0, 3)
            g0 = self._bind("smaa_weights", 0, {
                0: self._buffers["camera"], 1: self._buffers["params"]})
            g1 = self._bind("smaa_weights", 1, {
                0: self._view("resolved"), 1: self._view("smaa_edge")})
            t0 = time.perf_counter()
            self._draw_pass(
                encoder, "arp_post_smaa_weights",
                {"view": self._view("smaa_weights"), "load_op": "clear",
                 "store_op": "store", "clear_value": (0.0, 0.0, 0.0, 0.0)},
                weights, [(0, g0), (1, g1)])
            self._timings["smaa_weights_ms"] = round(
                (time.perf_counter() - t0) * 1000.0, 3)
            tone_in = self._view("resolved")
            smaa_active = 1

        # 3) tone + one display encode into the existing single-sample target.
        color_format = str(getattr(ctx, "target_format", "")
                           or getattr(targets, "color_format", "")
                           or "rgba8unorm")
        final_view = None
        for attr in ("color_view", "final_view", "target_view"):
            final_view = getattr(targets, attr, None)
            if final_view is not None:
                break
        if final_view is None:
            raise _Aborted("arp post skipped: no single-sample color target view")
        # ``set_background_enabled(False)`` is a claim about the clear value, and an ARP frame
        # has one writer of the target, so the switch has to reach this attachment or it means
        # nothing behind the branch. Two halves: the attachment clears with the caller's own
        # colour instead of a literal, and ``cs_composite_sky`` leaves the texels the depth
        # buffer reports as empty for that clear to survive in -- the same construct the
        # shipped path uses, where the gradient pass is absent and discarded fragments keep
        # the clear. With the gradient on, the clear is opaque black and nothing shows it: the
        # gradient the shipped frame has behind its geometry had no way to reach an ARP frame,
        # and ``fs_tone_bg`` is how it does now. One writer, two entry points, and the choice
        # between them is the choice the caller already made about its clear colour.
        #
        # The colour has to be a colour the caller actually named. ``_clear_color`` falls back
        # to opaque black for a context that never learned the value, which is the right clear
        # for the attachment and the wrong reason to paint a sky: a frame built without the
        # field is a frame that is not asking about the background at all, and the ramp would
        # arrive in the middle of a measurement of the tone curve. ``ArpFrameContext`` declares
        # the field and ``renderer._arp_context`` fills it, so every real frame states
        # its clear and only a stated opaque one buys the gradient.
        declared = getattr(ctx, "clear_color", None)
        clear = _clear_color(declared)
        tone_key = ("tone_bg" if (declared is not None and clear[3] >= 1.0
                                  and depth_view is not None) else "tone")
        tone_entry = "fs_tone_bg" if tone_key == "tone_bg" else "fs_tone"
        tone = self._render_pipeline(tone_key, tone_entry, color_format)
        g0 = self._bind(tone_key, 0, {
            0: self._buffers["camera"], 1: self._buffers["params"],
            5: self._ctl("ctl_tone", lanes, srgb, frames, smaa_active)})
        tone_inputs = {
            2: self._views.get("smaa_weights") or white,
            3: tone_in}
        if tone_key == "tone_bg":
            tone_inputs[4] = depth_view
        g1 = self._bind(tone_key, 1, tone_inputs)
        t0 = time.perf_counter()
        self._draw_pass(
            encoder, "arp_post_tone",
            {"view": final_view, "load_op": "clear", "store_op": "store",
             "clear_value": clear},
            tone, [(0, g0), (1, g1)])
        self._timings["tone_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)

    def _ensure_history_views(self, targets) -> None:
        """Use dev6's history pair when the holder carries both, else our own.

        Re-adoption is by IDENTITY, not by "do I already have something": the pair is the
        holder's, the holder is per extent, and a resize hands over a different pair. An
        early return on mere presence kept the pair of the extent before the resize bound
        into ``cs_taa`` and into the tone pass, which reads the frame's whole new box out of
        a texture that stops at the old one.
        """
        ext_a = getattr(targets, "history_a_view", None)
        ext_b = getattr(targets, "history_b_view", None)
        if ext_a is not None and ext_b is not None:
            if (self._views.get("history_a") is not ext_a
                    or self._views.get("history_b") is not ext_b):
                self._views["history_a"] = ext_a
                self._views["history_b"] = ext_b
                self._external.update(("history_a", "history_b"))
            return
        for key in ("history_a", "history_b"):
            if key in self._external:
                # Borrowed from a holder that no longer names a pair: another set's
                # texture is not this frame's history either way.
                self._views.pop(key, None)
                self._external.discard(key)
            if key in self._views:
                continue
            self._2d_texture(key, "rgba16float",
                             wgpu.TextureUsage.STORAGE_BINDING
                             | wgpu.TextureUsage.TEXTURE_BINDING)
            self._view(key)

    # -- reporting ------------------------------------------------------------

    def frames_to_convergence(self) -> int:
        """Frames still needed until the TAA blend weight saturates.

        A controller drives continuous redraws while this reads > 0 and stops
        when it reaches 0; any history clear pushes it back up. When
        ``convergence_frames`` is pinned the pin wins (dev6's pipeline constant,
        once merged, is the expected setter).
        """
        target = self.convergence_frames
        if target is None:
            target = self._convergence_target
        return max(0, int(target) - min(self._accum, FRAMES_CAP))

    def notes(self) -> List[str]:
        return list(self._notes)

    def stats(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "timing": "cpu",
            "frames": self._frames_total,
            # Refused ``arp_post`` compiles since the stage was built, cumulative
            # across resets: a reset re-opens the compile door, and a refusal after
            # one counts again. Between resets the stage latches itself dead on the
            # first refusal, so the count moves at most once per reset -- it is the
            # latch evidence, not a per-frame tally.
            "compile_refusals": int(self._compile_refusals),
            "history_frames": self._accum,
            "history_clears": self._clears,
            "frames_to_convergence": self.frames_to_convergence(),
            # The bind-group cache ledger, same shape as ``AoStage.stats()``: ``builds`` is
            # what this stage used to pay once per frame, ``cached`` the resident identity sets.
            "bind_group_builds": int(self._group_builds),
            "bind_group_hits": int(self._group_hits),
            "bind_group_cached": len(self._groups),
        }
        out.update(self._timings)
        return out

    def reset(self, reason: str) -> None:
        """Drop the accumulation AND the borrowed history pair: a cache-dropping action.

        The two halves are different claims and they arrive here together only because the
        caller that reaches this method always means both. ``_clear`` retires the accumulated
        image -- the history is a picture of a view, so any reason at all voids it, and this
        stage voids it on its own from :meth:`_encode_inner` (the ``scene_revision``, resize,
        TAA-toggle and camera-jump gates) whether or not the pipeline asks.
        ``_drop_borrowed_views`` retires an *object*, the pair lent by the holder at the
        extent it was built for, and only an extent change or a teardown can make it the
        wrong object.

        That is the audit result for a camera-only frame, which no longer calls this method:
        the history still clears, through the stage's own gate, and the borrowed pair stays
        bound because the extent that sized it did not move. ``_encode_inner`` drops it on
        any ``self._size`` change of its own, so the re-adoption rule the resize fix rests on
        does not depend on reaching ``reset`` at all.

        The failure latch lifts here too -- ``self._dead = False``, the rule
        ``_RasterStage.reset`` states ("including the failure latch") and the symmetry rev5's
        audit flagged: reset is the pipeline's one lever on everything a stage keeps across
        frames, and ``_dead`` is exactly that, a cached refusal of the compile door. Between
        resets the latch still holds (a dead stage never knocks on the driver per frame);
        a reset is the wider action the caller already pays for, so the next ``ensure`` asks
        the door once and a refusal latches again. What the old shape bought -- a post chain
        that stayed dead through every reset until the renderer was rebuilt -- was the one
        recovery no reset path could reach, and no docstring ever claimed it on purpose.
        """
        self._clear(single_line_ascii(reason) or "reset")
        # The caller resets for a size change it detected on the holder, and the borrowed
        # pair belongs to that holder: forget it so the next frame adopts the pair of the
        # extent it is actually drawing, rather than this stage's memory of the last one.
        self._drop_borrowed_views()
        # The fresh attempt. Cleared last so a reset of an already-dead stage reads the
        # same whichever order the two cache drops above ran in.
        self._dead = False

    def dispose(self) -> None:
        # Only textures this stage created are destroyed; dev6's views die with
        # their own holder.
        self._drop_size_textures()
        self._views.clear()
        self._external.clear()
        for holder in (self._buffers, self._pipelines, self._layouts,
                       self._modules):
            for obj in list(holder.values()):
                try:
                    if hasattr(obj, "destroy"):
                        obj.destroy()
                except Exception:  # noqa: BLE001
                    pass
            holder.clear()
        self._notes = []
