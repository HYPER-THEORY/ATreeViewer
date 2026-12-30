"""ViewerRenderer: the two render passes and the per frame timing.

Stages of the geometry pass, in order:

1. background fullscreen triangle (only when enabled, depth compare always,
   depth write off)
2. mesh representations, indexed triangles, one draw per material range
3. voxel representations, CPU expanded boxes, same draw loop
4. compute voxel resolve, one indirect full screen draw whose test is a depth
   comparison against what stages 2 and 3 wrote

On an MSAA frame these four run inside pass A, whose color attachment is the
multisampled texture and whose ``resolve_target`` is the single-sample view the
caller handed in; the selection tint and the debug overlay are recorded after
the resolve, in a single-sample pass B, so their per-pixel semantics (one tint
layer per pixel via the stencil plane, crisp overlay text) hold. On a frame
that runs at 1x -- the fallback when the device refuses 4x -- everything stays
in one pass, byte for byte the pre-MSAA structure.

Pipeline layouts are per pass and must match exactly what the shader module
declares: wgpu-native refuses a draw when a pipeline layout mentions a bind
group that was never bound, so the background pass has its own one entry layout.

Timing
------
Three numbers, two of them CPU side, and the names say which is which.
``render()`` returns the CPU wall clock milliseconds of the frame and stores it
in ``last_frame_ms``: ``time.perf_counter()`` around the encode and the
``queue.submit`` call, so it is "time the app was busy producing this frame",
never a statement about the GPU. ``last_submit_ms`` brackets only
``queue.submit``. ``last_background_ms`` brackets only the viewport background
record -- the two binds and the one full screen triangle -- so the cost of
drawing the gradient on top of the clear op is separately checkable. See
``BackgroundRecordCostTest`` in ``tests/test_render_channels.py``.

``last_gpu_wait_ms`` is the one number here that is about the GPU: the wall
clock from the instant before ``queue.submit`` until the submitted work is known
to have finished. The frame's encoder ends with a four byte copy of a sentinel
buffer, and the wait is the ``map_sync`` of that copy's destination, which
wgpu-core only resolves once the queue has reached the copy -- so the read
value is the proof, and a frame whose sentinel comes back anything but the magic
word reports ``None`` rather than a guess. The probe is off until a caller asks
for it (:meth:`ViewerRenderer.set_gpu_wait_measurement`) because answering the
question means blocking on the answer; the CLI frame door turns it on for the
frames it downloads anyway. The number includes the ``submit`` call itself and
the CPU's wake-up, so it is a ceiling on the GPU span rather than that span.

The claim this section used to make -- "wgpu-py has no timestamp query wrapper
here" -- was true of the shared default device and false of the library. On this
machine (RTX 4070 SUPER, Vulkan, wgpu 0.33.0) ``create_query_set``,
``resolve_query_set`` and ``begin_render_pass(timestamp_writes=...)`` all exist,
the adapter advertises ``timestamp-query``, and a device requested with
``required_features=("timestamp-query",)`` yields readable 1 ns counters. The
process wide default device this renderer draws on is asked for
``device.PREFERRED_FEATURES`` -- ``primitive-index`` and nothing else -- so
``timestamp-query`` is not among its features and a query set on it is a
validation error (a ``GPUValidationError`` on this machine). The gap is that
list rather than the library: naming the feature in it reaches the *same*
shared device, because the door unions the wish with what the adapter carries,
whereas a second device would still not share buffers with the one the frame
draws on. The ask stays a wish because a hard requirement cannot be expressed
on the shared door at all, and no query set has been measured on a shared
device that does carry the feature. That is why the honest number here is a
completion wait and not a GPU timestamp, and
:func:`atreeviewer.render.gpu_time.timestamp_probe` measures both on a dedicated
device so the substitution stays checkable.

Idle behaviour
--------------
The upper layer stops calling ``render()`` when the view is static. Nothing in
this class clears or releases the color target outside ``render()``, so the last
presented image stays on screen indefinitely.
"""

from __future__ import annotations

import os
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

import wgpu

from . import channels as channels_module
from . import debug_overlay as debug_overlay_module
from . import gpu_time as gpu_time_module

#: The MSAA request and the probe that answers it live in ``render.device`` next to the
#: adapter handling, so the module that knows what the GPU reports owns both the ask and
#: the one measurement. The renderer must not keep a second probe: two code paths asking
#: "does this device take 4x?" can and did disagree (the renderer tested only the color
#: format and built a view; ``device`` tests color and depth without a view), which would
#: let ``stats()["msaa_samples"]`` and ``describe()["msaa_samples"]`` tell different stories.
from .device import (
    MSAA_SAMPLES,
    last_msaa_note,
    msaa_sample_count,
    srgb_target_is_linearizing,
)
from .geometry import (
    COLOR_A_ANISOTROPY,
    COLOR_A_COVERAGE,
    COLOR_A_OPACITY,
    DRAW_PARAMS_SIZE,
    FRAME_UNIFORM_SIZE,
    GeometryCache,
    RenderItem,
    VERTEX_STRIDE,
    pack_draw_params,
    pack_frame_uniform,
    vertex_attributes,
)
from .materials_gpu import DEFAULT_ALPHA_CLIP, MaterialLibrary
# ``UNIT_BRICK`` is ``render/voxel.py``'s own name for the granularity, mirrored by
# ``channels.VOXEL_GRANULARITY_NAMES``; the note branch below compares against it rather
# than spelling the id again so one switch has one spelling of its own name in the layer.
from .voxel import UNIT_BRICK


def _frame_content_signature(renderer: Any, block: Any) -> Tuple[bytes, str]:
    """The scene-only half of :meth:`ViewerRenderer._frame_state_signature`.

    The same pair of facts with :data:`FRAME_CAMERA_LANES` dropped from the front of the
    block, so two calls that hash equal here can differ only in where the viewer stands.
    ``_scene_revision`` keeps the full-block answer because its other consumer -- the ARP
    history rules -- has to see a camera jump. This one feeds the caches whose content a
    camera jump provably cannot change, and it is a module function rather than a method so
    that a seam stand-in which never mentions it keeps working.
    """
    return (np.asarray(block).reshape(-1)[FRAME_CAMERA_LANES:].tobytes(),
            str(renderer._sample_format))


SHADER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shaders")
DEPTH_FORMAT = "depth24plus-stencil8"

#: The lanes of the frame uniform that a camera occupies: ``pack_frame_uniform`` writes
#: ``view`` into 0..15, ``proj`` into 16..31 and ``eye`` into 32..35. Every lane from here
#: on is scene state -- the light trio, the channel code, the sRGB lane, the mip level, the
#: two sided default, the alpha clip and the vertex colour mode.
#: :func:`_frame_content_signature` hashes from this lane, which is what
#: keeps a camera push from being reported to the draw set caches as a scene change.
FRAME_CAMERA_LANES = 36
#: The stencil plane is not decoration. One render pass owns one depth-stencil
#: attachment, and the stencil half of it is the only per-pixel memory that can say
#: "this pixel is already tinted", which is what holds the selection wash to a single
#: even layer where a node's own surfaces cross the view ray. ``depth24plus`` has no
#: stencil aspect and wgpu refuses a stencil load op for it.
OFFSCREEN_FORMAT = "rgba8unorm"
#: Neutral clear color used when the background pass is switched off. Mostly a
#: test hook: with no background drawn, discarded fragments stay exactly here.
NO_BACKGROUND_CLEAR: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)

#: The single stencil bit the tint pass owns, and the face state that marks a pixel
#: with it. ``increment_clamp`` and not ``replace`` on purpose: ``replace`` writes the
#: stencil reference, and the reference must stay 0 for ``equal`` to recognise an
#: untouched pixel, so replacing with it would mark nothing and every overlapping
#: surface would blend a fresh layer anyway.
HIGHLIGHT_STENCIL_BIT = 1
HIGHLIGHT_STENCIL_FACE = {
    "compare": wgpu.CompareFunction.equal,
    "fail_op": wgpu.StencilOperation.keep,
    "depth_fail_op": wgpu.StencilOperation.keep,
    "pass_op": wgpu.StencilOperation.increment_clamp,
}


#: How many off-extent view pairs each of ``_depth_cache`` and ``_msaa_cache`` keeps. A
#: live window drag produces one new extent per frame, so an unbounded cache holds one
#: texture per intermediate size; the cap is what bounds residency, not the working set
#: (see ``_touch``). It is a floor as much as a ceiling: the entries ``_evict_views`` is
#: told to protect stay resident, so a cache holds the cap plus however many of its own
#: extents are currently in play. The two caches share it because they retire together.
VIEW_CACHE_LIMIT = 4

# -- ARP seam (SPEC 7.1, owner dev8) -------------------------------------
# The names below are the seam's whole debt to the ``render/advrender`` modules: the
# renderer only ever reaches them through ``_ensure_arp`` and ``_arp_context``, so a
# tree that has not landed them yet still renders every frame it did before, with the
# reason written into the ``arp`` lanes instead of an import error.

#: ARP renders single sample by decision (SPEC 5.2: never a second MSAA probe). The
#: value is a statement of intent, not a request: nothing here asks ``device`` again.
ARP_TARGET_SAMPLES = 1

#: Fallback for ``advrender.pipeline.ARP_CONVERGENCE_FRAMES``, the number of frames a
#: TAA history wants before the picture is settled. Read off the pipeline module when it
#: exists, so this constant is the contract the seam holds dev6 to, not a second owner.
ARP_CONVERGENCE_FRAMES = 32

#: ARP state keys whose movement throws the accumulated history away (SPEC 5.2).
ARP_HISTORY_KEYS: Tuple[str, ...] = (
    "enable",
    "taa.enable",
    "shadow.resolution",
    "shadow.extent",
    "dfao.resolution",
)

#: ``light.*`` ARP keys to the ``pack_frame_uniform`` keyword that carries them. Lanes
#: 36..47 of the frozen 56 lane frame uniform are reserved and unread, which is what lets
#: the ARP light parameters use them without a layout change and without an ABI bump.
ARP_LIGHT_KWARGS: Dict[str, str] = {
    "light.dir": "light_dir",
    "light.color": "light_color",
    "light.ambient": "ambient",
}

#: Every ``advrender`` member the seam needs before it will call a pipeline, in the form
#: ``module attribute``. A missing entry is reported by name, which is the difference
#: between "ARP is off" and "ARP was asked for and this is what is not there yet". The
#: shadow block is absent from this list on purpose: the seam packs the camera, the params
#: and the Hi-Z shape, and hands ``ArpShadow`` over from the registered stage, so a member
#: the seam no longer touches would be a gate on somebody else's contract. A missing
#: ``shadow.py`` costs the shadow slot its registration and a named reason
#: (``advrender/stages.py``), never the whole side path.
#:
#: One entry may be a tuple of names instead of a name: that means the module answers the one
#: call under any of them, and the row is satisfied when one is callable. ``sources`` is the
#: only such row today, and it exists because the draw-set builder was renamed.
#:
#: Every entry in the row is required. A row used to be satisfied by *any* of its names, which
#: is how ``ids.jitter_sequence`` certified the ``ids`` row: the seam stopped calling it when
#: ``ids.temporal_sampling`` took the jitter over, but the name stayed callable inside that
#: helper, so the row kept passing while ``temporal_sampling`` -- absent from an older
#: ``ids.py`` -- went uncertified. The seam would then have raised at its first frame on a name
#: the door had just declared present, and the note lane would have said nothing about it. So a
#: stale certified name cannot hide a missing required one, and a row that offers alternatives
#: names all of them in the gap it reports.
ARP_REQUIRED_MEMBERS: Tuple[Tuple[str, Tuple[Any, ...]], ...] = (
    ("pipeline", ("AdvRenderPipeline",)),
    ("context", ("ArpFrameContext",)),
    ("abi", ("pack_camera", "pack_params", "pack_hiz")),
    ("ids", ("temporal_sampling", "mip_chain_size")),
    ("sources", (("build_arp_draws", "build"),)),
    ("params", ("defaults", "normalize")),
)


#: How far into a stage's own report the ``stats()["arp"]["stages"]`` lane is followed. Two
#: levels are the lane itself -- ``{slot: {key: value}}`` -- and the two below that are the
#: tables a stage groups (``members``, ``calls``, ``shared``). Deeper than that is an object
#: a frame owns, not a number a caller can read.
ARP_WIRE_DEPTH = 4

#: Marker for "this value has no form a reply can carry". It is never a value: a key whose
#: content answers with it is dropped from the lane whole, because a stage report that names
#: a live texture or buffer (``shadow_painted_for`` is one) has no reading in a process that
#: holds no device, and a ``repr()`` of an address would be a field nobody can assert on.
ARP_UNPLAIN = object()

#: Marker for "no previous view projection was passed", not for "there is none". ``None``
#: is a legitimate answer -- the first ARP frame of a session has no previous matrix --
#: so ``_arp_camera_block`` needs its own absence value to decide between "call
#: ``_arp_prev_view_proj`` yourself, as every caller before the sampling clock did" and
#: "the caller ran it already; pack what it returned, even when that is ``None``".
_ARP_PREV_UNSET = object()


def arp_wire_field(value: Any, depth: int = ARP_WIRE_DEPTH) -> Any:
    """One field of a stage report as a reply can carry it, or :data:`ARP_UNPLAIN`.

    Scalars travel as themselves and a container travels only when every member of it
    travels, so dropping is per key and never a silently truncated table. ``numpy`` scalars
    are unwrapped because a stage counts with them, and a float with no JSON form is answered
    with ``None``: ``protocol.envelope`` dumps with ``allow_nan=False``, and contract 9.5
    already says a value that cannot be stated is null rather than a number.
    """
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        return value if bool(np.isfinite(value)) else None
    unwrap = getattr(value, "item", None)
    if callable(unwrap):
        # A numpy scalar answers ``item()`` with the Python number the reply carries anyway;
        # an array raises, and an array is not one field of a report.
        try:
            scalar = unwrap()
        except Exception:  # noqa: BLE001 - not a scalar, which is the answer
            return ARP_UNPLAIN
        if scalar is None or isinstance(scalar, (bool, str, int)):
            return scalar
        if isinstance(scalar, float):
            return scalar if bool(np.isfinite(scalar)) else None
        return ARP_UNPLAIN
    if depth <= 0:
        return ARP_UNPLAIN
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for key, member in value.items():
            if not isinstance(key, str):
                return ARP_UNPLAIN
            field = arp_wire_field(member, depth - 1)
            if field is ARP_UNPLAIN:
                return ARP_UNPLAIN
            out[key] = field
        return out
    if isinstance(value, (list, tuple)):
        rows: List[Any] = []
        for member in value:
            field = arp_wire_field(member, depth - 1)
            if field is ARP_UNPLAIN:
                return ARP_UNPLAIN
            rows.append(field)
        return rows
    return ARP_UNPLAIN


def arp_plain_fields(value: Any, depth: int = ARP_WIRE_DEPTH,
                     path: str = "", held: Optional[List[str]] = None) -> Any:
    """A report with the fields a reply cannot carry dropped one key at a time.

    :func:`arp_wire_field` is a veto: one live object anywhere inside a field makes the field
    uncarryable, which is right for a reply line and too blunt for a whole stage table, where
    ``shadow_painted_for`` naming three buffers should not take that stage's ``frames`` count down
    with it. This applies the same rule per key: a mapping keeps the members it can carry, a live
    object is left out and the table holding it records that member's dotted path in ``held``, and
    a list stays one value because dropping one row of a table would read as a row that never
    existed. A field only the depth budget dropped is named the same way: ``held`` means "not
    quoted here", which is the truth in either case.

    The depth budget is the lane's, so a projected report has nothing in it that
    ``stats()["arp"]["stages"]`` is not already allowed to show. A container whose every member is
    uncarryable answers ``ARP_UNPLAIN`` like its member does: there is nothing left to name.
    """
    field = arp_wire_field(value, depth)
    if field is not ARP_UNPLAIN:
        return field
    if isinstance(value, dict) and depth > 0:
        out: Dict[str, Any] = {}
        for key, member in value.items():
            if not isinstance(key, str):
                # The table itself has no reply form: a non string key cannot be named either.
                return ARP_UNPLAIN
            kept = arp_plain_fields(member, depth - 1,
                                    "%s.%s" % (path, key) if path else key, held)
            if kept is ARP_UNPLAIN:
                if held is not None:
                    held.append("%s.%s" % (path, key) if path else key)
                continue
            out[key] = kept
        return out
    return ARP_UNPLAIN


def arp_params_module() -> Tuple[Any, str]:
    """``(params module, reason)`` for the ARP parameter table.

    The table is the owner of every key name, kind and default the seam validates, and it
    lives in ``render/advrender/params.py`` next to the packer that reads it. It is
    imported here rather than at module scope for one reason: a tree without that file
    must still import ``renderer``, because every pixel the viewer has ever drawn comes
    out of this module. The reason string is what the ``arp`` lanes report when the
    tuple's first half is ``None``.
    """
    try:
        from .advrender import params as module
    except Exception as exc:  # pragma: no cover - environment dependent
        return None, "advrender.params cannot be imported (%s)" % sanitize(str(exc))
    return module, ""


class ShaderCompileError(RuntimeError):
    """A WGSL module failed to compile or a pipeline failed to build."""

    def __init__(self, stage: str, detail: str) -> None:
        self.stage = stage
        self.detail = detail
        super().__init__("%s failed: %s" % (stage, one_line(detail)))


class ShaderSourceError(RuntimeError):
    """A ``.wgsl`` file is missing or contains non ASCII bytes."""


def one_line(text: str) -> str:
    """Collapse to a single printable ASCII line, for the CLI reply envelope.

    The contract requires the ``err`` field to be one ASCII line. Whitespace is
    run together instead of using ``repr``, so a driver message stays readable
    after passing through here.
    """
    return " ".join(sanitize(text).split())


def sanitize(text: str) -> str:
    """Return printable ASCII only.

    Two jobs. Contract section 7 requires ASCII in every artifact and a wgpu
    shader error carries box drawing characters for the source location, which
    become their escape form here. Tabs, carriage returns and newlines become
    spaces so the result always fits on the CLI's single json output line. The
    return value is always safe to ``encode("ascii")``.
    """
    text = str(text)
    text = "".join(char if 32 <= ord(char) < 127 else " " for char in text)
    text = " ".join(text.split())
    return text.encode("ascii", "backslashreplace").decode("ascii")


def _weak_or_none(value: Any) -> Any:
    """A weak reference to ``value``, or ``None`` when it refuses one.

    Target views are tracked by identity through a weak reference so the renderer can
    recognise a view it was told is destroyed without being the reason that view stays
    alive. Objects that cannot be weak referenced (a plain stand-in in a test) are
    simply not remembered, which leaves the per entry flag as the only guard.
    """
    if value is None:
        return None
    try:
        return weakref.ref(value)
    except TypeError:
        return None


def _same_object(reference: Any, value: Any) -> bool:
    """Whether ``reference`` is a live weak reference to exactly ``value``."""
    if reference is None or value is None:
        return False
    return reference() is value


def _map_promise_done(promise: Any) -> bool:
    """Whether a ``map_async`` promise has received its result, checked without waiting.

    wgpu-py completes a buffer map on the device's poll thread, but the callback that
    flips ``buffer.map_state`` runs on the thread that resolves the promise, and it is
    scheduled through an event loop only when one is running. This process pumps Qt, not
    asyncio, so a pipelined harvest must notice the arrival itself: the binding marks an
    arrived promise by setting its thread event (and moving its state off ``"pending"``),
    after which ``sync_wait`` is a flag check rather than a wait. A promise from a binding
    that shapes this differently is answered ``False``, which keeps the copy in flight for
    the drain instead of guessing at it.
    """
    if promise is None:
        return False
    event = getattr(promise, "_thread_event", None)
    if event is not None:
        return bool(event.is_set())
    return str(getattr(promise, "_state", "pending")) != "pending"


def read_source_file(name: str) -> str:
    """Read ``<name>.wgsl`` from disk and require pure ASCII bytes."""
    path = os.path.join(SHADER_DIR, "%s.wgsl" % name)
    if not os.path.isfile(path):
        raise ShaderSourceError("shader source missing: %s" % path)
    with open(path, "rb") as handle:
        raw = handle.read()
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ShaderSourceError(
            "shader %s is not pure ASCII at byte %d" % (name, int(exc.start))
        ) from exc


def read_shader(name: str) -> str:
    """Return ``common.wgsl`` followed by ``<name>.wgsl``.

    WGSL has no include mechanism, so the shared structs and channel functions
    are concatenated in Python. Every file is checked for non ASCII bytes here,
    which is also where contract rule 7.1 is enforced for the shader subtree.
    """
    body = read_source_file(name)
    source = common_source() + "\n" + body
    try:
        source.encode("ascii")
    except UnicodeEncodeError as exc:
        # Also catches a non ASCII fragment contributed by a replaced
        # common_source, which is how the test injects one.
        raise ShaderSourceError(
            "assembled shader %s is not pure ASCII at character %d"
            % (name, int(exc.start))
        ) from exc
    return source


_COMMON_CACHE: Dict[str, str] = {}


def common_source() -> str:
    """Return ``common.wgsl`` text, read once."""
    cached = _COMMON_CACHE.get("common")
    if cached is not None:
        return cached
    text = read_source_file("common")
    _COMMON_CACHE["common"] = text
    return text


@dataclass
class _Draw:
    """One resolved draw command for the current item list.

    The GPU buffers are read *through* ``geo`` at frame time instead of being copied
    into this record.  ``GpuGeometry.release`` destroys them and sets the attributes to
    ``None``, and a record that still named a destroyed buffer would abort the process
    inside ``wgpuQueueSubmit`` with a Rust panic -- no Python exception to catch, and
    wgpu-py 0.33 offers no ``destroyed`` query to test after the fact (measured in phase
    7).  Going through the entry is the only way a later frame can tell the difference.
    """

    voxel: bool
    two_sided: bool
    index_count: int
    first_index: int
    params_group: Any
    material_group: Any
    node: int
    representation_index: int
    material_index: int
    #: The uploaded geometry this record draws from, or ``None`` for a record built
    #: without one. Source of the three buffer properties below.
    geo: Any = None
    #: Representation local bounds and the model matrix, used for the frustum test.
    bounds: Any = None
    #: Local space hull of the boxes this record draws, from ``GpuGeometry.box_bounds``.
    #: ``bounds`` is the representation's stored box, which a brick reaches past, so the cull asks
    #: for this one and falls back to the centre span grown by half a cell.
    box_bounds: Any = None
    #: What one drawn box stands for here, copied off the uploaded entry so a note can say
    #: which unit was being culled.
    voxel_unit: str = "voxel"
    model: Any = None
    #: Box edge length of a voxel representation, 0.0 for a mesh representation. The debug overlay
    #: uses it to place the voxel lattice of ``voxel_grid_hint``, and the compute cull
    #: to widen a centre span into the box span the representation actually covers.
    voxel_size: float = 0.0
    #: The compute raster job, filled on demand by ``VoxelComputeRaster.job_for``.
    #: It lives and dies with this record because it wraps this record's bind groups.
    voxel_job: Any = None
    #: The frame invariant half of the compute cull for this record: what
    #: :func:`voxel_cull_bounds` answered for its local box, and the two
    #: :func:`_box_is_absent` judgements that fed it. ``bounds``, ``box_bounds``,
    #: ``voxel_size`` and ``model`` are copied in when the record is built and nothing
    #: rewrites them, so working them out again is the same arithmetic over again: measured
    #: on asset D at 1280x720 and LOD0 only, 292 voxel records, the cull cost 4.7 ms of the
    #: compute arm's 5.3 ms host encode and 0.66 ms once every record had its box. It lives
    #: and dies with the record for the same reason ``voxel_job`` does: a rebuilt draw set
    #: means new records, and new records need the box again.
    cull_cache: Any = None
    #: Set for a voxel record the compute raster could not take, per frame, by
    #: ``_voxel_jobs``. ``_encode_draws`` sends those back to the triangle pipeline:
    #: the resolve replaces the voxel draws it *does* own, and a record dropped from
    #: the job list without this flag is drawn by neither path.
    voxel_fallback: bool = False
    #: The ``DrawParams`` row of this record inside ``_params_buffer``, and the packed
    #: ``Material`` row of its material. The merged compute dispatch reads both out of
    #: per texture set arrays instead of binding one record per dispatch.
    params_row: Any = None
    material_row: Any = None

    def _buffer(self, name: str) -> Any:
        return None if self.geo is None else getattr(self.geo, name, None)

    @property
    def vertex_buffer(self) -> Any:
        return self._buffer("vertex_buffer")

    @property
    def index_buffer(self) -> Any:
        return self._buffer("index_buffer")

    @property
    def voxel_buffer(self) -> Any:
        """Per voxel record buffer of the source geometry, ``None`` for a mesh representation.

        The compute backend binds a slice of it instead of drawing the expanded boxes.
        """
        return self._buffer("voxel_buffer")


def _buffer_unusable(buffer: Any) -> bool:
    """True when a draw may not name ``buffer`` to the device.

    ``GpuGeometry.release`` destroys its buffers and leaves ``None`` behind, which is the
    only signal this binding offers: wgpu-py 0.33 has no ``destroyed`` query on a buffer
    (measured, the attribute does not exist), so asking the entry after the fact cannot
    work and the draw records read through it instead.  The flag is still honoured when a
    binding does expose one, and a missing buffer is always unusable.
    """
    if buffer is None:
        return True
    return bool(getattr(buffer, "destroyed", False))


def _box_is_absent(bounds: Any) -> bool:
    """True when a bounds entry carries no extent information at all.

    An all zero ``((2, 3) == 0)`` box is what ``core.model.positions_bounds`` writes
    for an empty point cloud and what :func:`atreeviewer.render.geometry` falls back
    to for bounds it could not read, so it means "no box" rather than "a representation
    flattened onto the origin". Reading it as a real box hands the cull a point at
    world zero, which is off screen for almost every pose, and the representation disappears
    -- the opposite of the rule that a missing box may cost frames but never pixels.

    A ragged or non numeric entry is reported as *present* because this predicate
    cannot judge it: the caller's own conversion fails on it and takes the path that
    does.
    """
    if bounds is None:
        return True
    try:
        flat = np.asarray(bounds, np.float32).reshape(-1)
    except (TypeError, ValueError):
        return False
    return bool(flat.size) and not bool(np.any(flat))


def world_aabb(bounds: Any, transform: Any) -> Optional[np.ndarray]:
    """Return the ``(2, 3)`` world space box of one representation, or ``None``.

    The representation bounds and the model matrix both live in local space, so the
    corners have to be transformed before the frustum test means anything. A
    missing or degenerate box yields ``None``, which the caller treats as
    "cannot cull" rather than "cull".

    Only the two documented failures are absorbed: ``TypeError`` and ``ValueError``
    from a bounds column that is absent, ragged or non numeric. Culling is an
    optimization, so an unusable box costs frames and never pixels. A malformed
    ``transform`` is deliberately not caught here: that matrix comes from
    :func:`atreeviewer.render.geometry.transform_for`, so a wrong shape means the
    caller built a draw record out of nothing, and raising is the honest answer.
    """
    try:
        local = np.asarray(bounds, np.float32).reshape(2, 3)
    except (TypeError, ValueError):
        return None
    if not np.all(np.isfinite(local)) or np.any(local[1] < local[0]) or _box_is_absent(local):
        return None
    matrix = np.eye(4, dtype=np.float32) if transform is None else np.asarray(
        transform, np.float32
    ).reshape(4, 4)
    xs = (local[0][0], local[1][0])
    ys = (local[0][1], local[1][1])
    zs = (local[0][2], local[1][2])
    corners = np.array(
        [(x, y, z, 1.0) for x in xs for y in ys for z in zs], np.float32
    )
    world = corners @ matrix.T
    return np.stack([world[:, :3].min(0), world[:, :3].max(0)]).astype(np.float32)


def world_aabbs(bounds: Sequence[Any], models: Sequence[Any], absent: Any = None):
    """World space ``(N, 2, 3)`` boxes for a whole frame, plus a usable row mask.

    :func:`world_aabb` per representation costs a Python corner list, a matrix product and a
    reduction each, which for the two hundred ninety representations of a real tree came to
    twelve milliseconds a frame -- more than the raster dispatch it was protecting.
    The same box comes out of transforming the centre and pushing the half extents
    through the absolute rotation block, both done as one batched product for the frame.

    A row whose bounds are absent, empty, an all zero box, ragged, non numeric or
    inverted, or whose matrix holds a non finite value, is reported unusable and is
    filled with zeros; the caller keeps such a representation, which is the same answer
    ``None`` gives in the single box path. Filling with zeros is why the mask cannot be
    read back out of the boxes: the padding value and an absent asset look identical
    once they are in the array, so :func:`_box_is_absent` judges the entry the caller
    handed in. A malformed *matrix* still raises, exactly as it does there.

    ``absent`` is that judgement already, as ``len(bounds)`` booleans. It is offered
    because the predicate costs a per entry ``np.asarray`` of a ``((2, 3))`` pair -- two
    microseconds a row, 0.6 ms over the 292 voxel records the compute arm culls -- and it
    only depends on the entry, which that arm reuses across frames. A caller that hands it
    in has judged the same objects this function is handed, so the mask is the same one;
    ``None`` keeps the judgement here, which is the path every other caller takes.
    """
    count = len(bounds)
    boxes = np.zeros((count, 2, 3), np.float32)
    if count == 0:
        return boxes, np.zeros(0, bool)
    try:
        local = np.asarray(
            [np.zeros((2, 3), np.float32) if item is None else item
             for item in bounds], np.float32).reshape(count, 2, 3)
    except (TypeError, ValueError):
        usable = np.zeros(count, bool)
        for position, (item, model) in enumerate(zip(bounds, models)):
            box = world_aabb(item, model)
            if box is not None:
                boxes[position] = box
                usable[position] = True
        return boxes, usable
    identity = np.eye(4, dtype=np.float32)
    try:
        matrices = np.asarray(
            [identity if model is None else model for model in models],
            np.float32).reshape(count, 4, 4)
    except (TypeError, ValueError):
        # One matrix the batch cannot read: resolve every row on its own so the
        # malformed one raises here exactly as the single box path raises for it.
        matrices = np.tile(identity, (count, 1, 1))
        for position, model in enumerate(models):
            if model is not None:
                matrices[position] = np.asarray(model, np.float32).reshape(4, 4)
    rotation = matrices[:, :3, :3]
    center = (local[:, 0] + local[:, 1]) * 0.5
    half = (local[:, 1] - local[:, 0]) * 0.5
    moved = np.einsum("nij,nj->ni", rotation, center) + matrices[:, :3, 3]
    reach = np.einsum("nij,nj->ni", np.abs(rotation), np.abs(half))
    boxes[:, 0] = moved - reach
    boxes[:, 1] = moved + reach
    if absent is None:
        absent = np.fromiter((_box_is_absent(item) for item in bounds), bool, count)
    else:
        absent = np.asarray(absent, bool).reshape(count)
    usable = (
        ~absent
        & np.isfinite(local).all(axis=(1, 2))
        & (local[:, 1] >= local[:, 0]).all(axis=1)
        & np.isfinite(matrices).all(axis=(1, 2))
    )
    return boxes, usable


def voxel_cull_bounds(bounds: Any, voxel_size: float, lod_error: float = 0.0,
                      drawn: Any = None) -> Any:
    """A local space box that contains every box the representation draws, for the frustum test.

    ``drawn`` is that box already, as ``GpuGeometry.box_bounds``: the hull of the expanded
    boxes, read off the same centre and extent lanes the rasterizer uses. When it is there
    it is the answer, because it is the thing being drawn and it is right at any granularity.

    ``voxel_size`` is the fallback, and it is only right for one unit. A cell box is
    ``voxel_size`` wide around an occupied centre, and ``core.decode.voxel_centers`` reports
    the centres, whose ``positions_bounds`` is what lands in ``draw.bounds``, so the center
    span grown by half an edge spans the cells exactly. A brick is not: its half range is
    ``brick_extent * voxel_size / 2`` per axis, so a brick whose cells reach four deep
    stands two cells proud of the centre it was counted from, and a box inflated by half a
    cell does not contain it. Culling on that smaller box drops a representation whose bricks cover
    screen pixels, with nothing said about it. Ruling 10.67 only holds while the bricks fill
    their lattice, and the shipped format 5 assets do: the worst brick hull of 180,974 bricks in
    tier A, 169,142 in B, 37,004 in C and 21,401 in D sits exactly on the inflated centre box.
    That is a property
    of the bake rather than a rule: a single occupied cell at offset ``(3, 3, 3)`` of a
    four wide brick puts its centre at ``3.5 * pitch``, draws a box from ``0`` to
    ``4 * pitch``, and leaves the inflated centre box short by three cells on the low side.

    ``lod_error`` stays as the pitch stand-in it always was. The inflate is done in local
    space so ``world_aabbs`` pushes the margin through the instance rotation the same way it
    pushes the box.
    """
    if bounds is None or _box_is_absent(bounds):
        return bounds
    if drawn is not None and not _box_is_absent(drawn):
        try:
            hull = np.asarray(drawn, np.float32).reshape(2, 3)
        except (TypeError, ValueError):
            hull = None
        if hull is not None and bool(np.isfinite(hull).all()) and bool(
                (hull[1] >= hull[0]).all()):
            return hull
    size = float(voxel_size or 0.0) or float(lod_error or 0.0)
    if size <= 0.0:
        return bounds
    try:
        local = np.asarray(bounds, np.float32).reshape(2, 3)
    except (TypeError, ValueError):
        return bounds
    # Exactly enough and no more. A cell box is ``voxel_size`` wide on an occupied centre, so
    # the centre span grown by half an edge is the union of the cells, to the last bit of the
    # arithmetic: the format 5 assets put the worst per representation over-reach of the drawn
    # boxes at 0.5000 cell against an inflation of exactly 0.5, with zero brick hull on either
    # side of its own cells in any of the 408,521 bricks of the four tiers. That is
    # 10.67's "the union of the brick boxes is the union of the cells they wrap" read as a margin
    # instead of as a box. The margin is therefore zero, and a few of those representations come back a
    # hair above half a cell in float32 -- ULP scale at the asset's own coordinates, not a fact
    # about the lattice. This line does not buy slack for it, because an epsilon here is a number
    # nobody measured; the case where the margin matters at all is the brick draw, and that one
    # reads ``drawn``.
    half = np.float32(size * 0.5)
    return np.stack([local[0] - half, local[1] + half]).astype(np.float32)


def eye_plane_for(camera: Dict[str, Any]) -> Optional[np.ndarray]:
    """The view row the compute rasterizer measures its own reject against, or ``None``.

    ``voxel_compute.boxes_reach_eye`` needs the matrix the frame was drawn with, not the
    frustum planes derived from it: the shader declines a box at the eye plane, and the
    projected near plane is a different plane. Same ``None`` door as
    :func:`frustum_planes_for` -- no view, or an unreadable one, means count nothing.
    """
    try:
        from .voxel_compute import eye_plane
    except ImportError:
        return None
    view = camera.get("view") if isinstance(camera, dict) else None
    return eye_plane(view)


def frustum_planes_for(camera: Dict[str, Any]) -> Optional[np.ndarray]:
    """Six inward planes for the active camera, or ``None`` when unusable.

    ``None`` means "do not cull", which is the safe answer before the first
    ``set_camera`` call has produced a projection matrix.

    Each absorbed error is named rather than caught broadly: ``ImportError`` for a
    partial install without the compute module, ``TypeError``/``ValueError`` for a
    camera dict that does not hold two 4x4 matrices. Both mean "the frustum is
    unknown", which keeps every representation in the draw list.
    """
    try:
        from .voxel_compute import frustum_planes
    except ImportError:
        return None
    view = camera.get("view")
    proj = camera.get("proj")
    if view is None or proj is None:
        return None
    try:
        planes = frustum_planes(view, proj)
    except (TypeError, ValueError):
        return None
    if not np.all(np.isfinite(planes)):
        return None
    return planes


@dataclass
class RenderStats:
    draws: int = 0
    items: int = 0
    vertices: int = 0
    indices: int = 0
    materials: int = 0
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "draws": self.draws,
            "items": self.items,
            "vertices": self.vertices,
            "indices": self.indices,
            "materials": self.materials,
            "notes": list(self.notes),
        }


class ViewerRenderer:
    """Contract section 4 renderer."""

    def __init__(
        self,
        device: Any,
        sample_format: str = OFFSCREEN_FORMAT,
        width: int = 1280,
        height: int = 800,
        alpha_clip: float = DEFAULT_ALPHA_CLIP,
        materials: Optional[MaterialLibrary] = None,
        depth_format: str = DEPTH_FORMAT,
        has_vertex_colors: Optional[bool] = None,
    ) -> None:
        self._device = device
        self._queue = device.queue
        self._sample_format = str(sample_format)
        self._depth_format = str(depth_format)
        self._width = max(1, int(width))
        self._height = max(1, int(height))
        self._alpha_clip = float(alpha_clip)
        self._srgb_target = 1 if srgb_target_is_linearizing(self._sample_format) else 0

        #: The asset's ``bHasVertexColors`` for every upload this renderer's cache serves;
        #: ``geometry_cache.has_vertex_colors`` is the door for a renderer that outlives its
        #: asset. Format 5 stores a colour field per mesh vertex either way, so the flag is
        #: what tells a real colour from the builder's white fill (AssemblyTreeResources.h:184).
        self._cache = GeometryCache(device, has_vertex_colors=has_vertex_colors)
        self._materials = materials or MaterialLibrary(device)
        self._owns_materials = materials is None

        self._items: List[RenderItem] = []
        self._draws: List[_Draw] = []
        #: Voxel ranges the compute raster refused this frame, so a caller can see the
        #: hardware fallback happening instead of wondering where the representation went.
        self._voxel_fallback_ranges = 0
        #: Ranges the coverage witness sent back to the hardware path this frame, and the
        #: arm that says it is standing. See ``VoxelComputeRaster.encode_witness``.
        self._voxel_witness_fallbacks = 0
        self._voxel_witness_arm = False
        self._fallback_group: Any = None
        #: Content revision of the material table. Only a table that really
        #: resolved to different rows moves it, see ``set_materials``.
        self._material_revision = 0
        #: Signature of the draw list inputs: the item identity tuple plus
        #: ``_material_revision``. ``_rebuild_draws`` returns without touching the
        #: GPU while it matches, which is what keeps a steady state frame from
        #: rebuilding the draw set at all (contract 10.32).
        self._draw_signature_value: Optional[Tuple[Any, ...]] = None
        #: Items the signature above was taken from, kept alive so the ``id`` values
        #: it holds cannot be recycled under it.
        self._draw_signature_keep: Tuple[Any, ...] = ()
        #: Params bind groups, keyed by their slice offset in ``_params_buffer``.
        #: They are only valid for the buffer they were created with, so the owner
        #: is checked before every reuse.
        self._params_groups: Dict[int, Any] = {}
        self._params_group_owner: Any = None

        self._channel = channels_module.DEFAULT_CHANNEL
        self._channel_code = channels_module.channel_code(self._channel)
        self._camera = {
            "view": np.eye(4, dtype=np.float32),
            "proj": np.eye(4, dtype=np.float32),
            "eye": np.zeros(3, np.float32),
        }
        self._background_enabled = True
        self._two_sided_default = 0
        self._mip = 0
        self._color_mode = 0
        #: "hardware" (default, the CPU expanded triangle boxes drawn by the hardware
        #: rasterizer) or "compute" (the screen cell rasterizer in render/voxel_compute.py).
        self._voxel_backend = "hardware"
        #: What one drawn voxel box stands for: "voxel" (an occupied cell, the picture
        #: every baseline holds) or "voxel_brick" (one stored PackedBrick, at its own
        #: origin..origin+block_max range). See set_voxel_granularity.
        self._voxel_granularity = channels_module.DEFAULT_VOXEL_GRANULARITY
        #: Whether the voxel pipeline may skip the back faces of the boxes it draws.
        #: ``voxel._BOX_TRIANGLES`` winds every one of a box's 12 triangles counter
        #: clockwise seen from outside, so half of them face away from the eye for every
        #: box on the frame; ``_cull_mode`` says why the material's own ``two_sided``
        #: answer does not carry over to the box that stands in for it.
        self._voxel_cull_back = True
        self._raster: Any = None
        self._last_jobs: List[Any] = []
        self._debug_layers = {name: False for name in channels_module.DEBUG_LAYER_NAMES}
        self._overlay: Any = None
        #: Node table for the bvh/lod/mip layers, see set_debug_source. The
        #: renderer never imports core, so whoever owns the resource hands it in.
        self._debug_source: Any = None
        #: Node ids the UI reports as selected, see set_debug_selection.
        self._debug_selection: List[int] = []
        #: Whether the selection tint pass runs, see set_selection_highlight. The
        #: three counts are frame claims in the sense of ``_voxel_fallback_ranges``:
        #: ``_render`` zeroes them and ``_encode_highlight`` refills them, so they
        #: describe the frame on screen, not the switch.
        self._selection_highlight_enabled = False
        self._highlight_records = 0
        self._highlight_matched = 0
        self._highlight_skipped = 0
        #: Set whenever overlay content depends on state that just changed. The
        #: vertex buffer is static in world space, so a camera move never sets it.
        self._overlay_dirty = True
        #: Externally attached target (a canvas view), see attach_target.
        self._attached: Optional[Dict[str, Any]] = None
        #: Weak reference to the target the caller most recently detached, so a
        #: ``mark_target_destroyed`` that arrives after ``detach_target`` (the order
        #: the canvas teardown uses) still knows which view died.
        self._detached_ref: Any = None
        #: Weak reference to the view that was marked destroyed. A destroyed view can
        #: never be submitted again, so ``_active_target`` refuses it by identity and
        #: a freshly created swapchain view stays usable.
        self._destroyed_ref: Any = None
        #: Device level notes (backend fallbacks, dead targets), see _note.
        self._runtime_notes: List[str] = []
        #: Notes about the frame now in the target, see _note_frame. Cleared by every
        #: ``_render``, so a sentence that was true of one frame cannot be read out of
        #: the next one; ``_runtime_notes`` is the opposite scope and stays put.
        self._frame_notes: List[str] = []

        # -- ARP seam (SPEC 7.1, owner dev8) --------------------------------
        # The side pipeline is opt in and it owns nothing until it is asked to:
        # every field below is inert while ``_arp_enabled`` is false, which is what
        # lets an ARP-off frame stay byte identical to the pre-ARP renderer.
        self._arp_enabled = False
        #: ARP state as the renderer last received it (``None`` = never told).
        self._arp_state: Optional[Dict[str, Any]] = None
        #: The pipeline object, built lazily by ``_ensure_arp`` on the first ARP
        #: frame. Never built while ARP is off.
        self._arp: Any = None
        #: Set once an ARP build or frame failed: the session stops retrying so a
        #: broken side path cannot cost every later frame, and the sentence below is
        #: what ``stats`` and the notes report instead.
        self._arp_failed = False
        self._arp_error = ""
        #: Light values an ARP session fed into the frozen frame uniform lanes 36..47,
        #: empty while the caller never touched them (see ``_arp_light_kwargs``).
        self._arp_light: Dict[str, Any] = {}
        #: Frames the ARP pipeline still wants before its picture is settled.
        self._arp_convergence = 0
        #: ARP modules resolved by ``_ensure_arp`` (``{}`` until one has run).
        self._arp_modules: Dict[str, Any] = {}
        #: ``sources.ArpSourceCache`` for the merged draw set. ARP owns this one: the
        #: shipped ``GeometryCache`` is a different object with a different contract.
        self._arp_source_cache: Any = None
        #: Why a pass slot has no stage, one ASCII line per group. The pipeline reports the
        #: absence; this is the assembly's reason for it, which is the difference between a
        #: gap somebody else still owes and a bug in the seam.
        self._arp_stage_notes: List[str] = []
        #: Notes about the ARP frame now in the target, the ``arp`` note lane.
        self._arp_frame_notes: List[str] = []
        #: Reads that downloaded an ARP picture without drawing the frames its history
        #: still wanted (``read_pixels(converge=False)``). A pump counts, so a caller that
        #: skipped the catch-up can tell a short history from a settled one.
        self._arp_readback_unconverged = 0
        #: Frames drawn by the ARP path, and the CPU milliseconds of the last one.
        self._arp_frames = 0
        self._arp_frame_ms = 0.0
        self._arp_encode_ms = 0.0
        #: ARP frames since the history was last thrown away, and the camera revision
        #: the seam keeps for ``ctx.camera_revision``. Derived from the matrix bytes
        #: here instead of a counter in the camera setters, so the shipped path owns
        #: nothing new.
        self._arp_history_frames = 0
        self._arp_camera_revision = 0
        self._arp_camera_stamp: Optional[Tuple[Any, ...]] = None
        self._arp_prev_matrix: Optional[Any] = None
        #: Scene bounds cache: keyed on the draw signature ``_build_draws`` reports.
        self._arp_bounds_key: Optional[Tuple[Any, int]] = None
        self._arp_bounds_value: Tuple[Any, float] = (
            ((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0)), 1.0)
        #: Memos for the parts of ``_arp_context`` that a frame does not change: the normalised
        #: state and its packed block against the state object, the packed Hi-Z block against
        #: the extent, and the merged draw set against the objects ``_rebuild_draws`` replaces
        #: when the scene moves. The state and the extent are keyed apart because a resize moves
        #: one and not the other. Each holds its key objects alive, which is what makes an
        #: identity test a rule instead of a race.
        self._arp_state_memo: Optional[Tuple[Any, ...]] = None
        self._arp_hiz_memo: Optional[Tuple[Any, ...]] = None
        self._arp_draws_memo: Optional[Tuple[Any, ...]] = None

        #: Frames a TAA history wants before the picture is called settled. The owner
        #: is ``advrender/pipeline.py`` (SPEC 7.1); this is the fallback it is held to.
        self._arp_convergence_target = ARP_CONVERGENCE_FRAMES

        #: Per frame ARP report: timings, stage notes and the pass list. Rebuilt by
        #: every ``_render_arp``, which is the scope the ``arp`` notes lane uses.
        self._arp_report: Optional[Dict[str, Any]] = None
        #: Memo for the ``stats()["arp"]["stages"]`` lane, held as ``(report, lane)``: the
        #: report object is replaced by every ARP frame, so identity is the whole invalidation
        #: rule and a caller that asks for stats ten times between two frames reads the frame
        #: it is looking at rather than rebuilding a copy ten times. ``None`` whenever there is
        #: no report, which also releases the last frame's stage handles.
        self._arp_stage_view: Optional[Tuple[Dict[str, Any], Dict[str, Any]]] = None
        #: Sessions never saw an ARP frame: the ``arp`` lane reports ``None`` until one
        #: has run, which is the difference between "nothing to report" and "no lane".
        self._arp_seen = False

        self._frame_block = pack_frame_uniform(
            self._camera["view"],
            self._camera["proj"],
            self._camera["eye"],
            self._channel_code,
            self._srgb_target,
            self._alpha_clip,
            two_sided=self._two_sided_default,
            mip=self._mip,
            color_mode=self._color_mode,
        )
        #: What the constructor's pack says the frame looks like, in the same form
        #: ``_write_frame`` compares against. Seed it here so the first no-op setter
        #: after construction is recognised as a no-op rather than a change.
        self._frame_signature = self._frame_state_signature(self._frame_block)
        #: The frame uniform is only uploaded by ``_flush_frame``. Before the first
        #: rendered frame nothing touches the GPU, so a caller may set the channel,
        #: the color mode, the voxel backend and the debug layers the moment the
        #: renderer exists, before it has a camera, an item list or a target.
        self._frame_dirty = True
        self._frame_flushes = 0
        #: How many times the frame uniform was repacked. ``_write_frame`` counts every
        #: call; ``_scene_revision`` only moves when the pack changed the bytes, so the
        #: pair separates "a setter ran" from "the scene moved".
        self._frame_repacks = 0
        #: Scene revision counter, and the revision the frame now in the color
        #: target was drawn from. ``read_pixels`` keys its per frame memo on the
        #: second one (contract 10.32): the copy describes the drawn frame, so a
        #: setter that runs after a render cannot make it wrong, and the next
        #: render that does change the target moves the key.
        self._scene_revision = 0
        self._frame_scene_revision = 0
        #: Scene revision counted WITHOUT the camera. ``_scene_revision`` moves when ANY
        #: byte of the frame uniform moves, and the view, projection and eye are lanes
        #: 0..35 of that block, so a camera push moves it too. ARP's temporal stages want
        #: precisely that -- a camera jump has to restart the accumulation -- but the draw
        #: set caches do not: ``advrender/sources.plan`` and ``draw_signature`` read the
        #: draw list and the parameter table and nothing else, so a camera push changes no
        #: byte of what they build. This counter moves with the scene alone, and it is what
        #: :meth:`advrender.sources.build` gates on, so orbiting reuses the merged draw set
        #: instead of re-planning it -- 41 ms of host time a frame on tier D.
        self._content_revision = 0
        self._content_signature = _frame_content_signature(self, self._frame_block)
        self._frame_buffer = device.create_buffer(
            label="atree-frame",
            size=FRAME_UNIFORM_SIZE,
            usage=int(wgpu.BufferUsage.UNIFORM) | int(wgpu.BufferUsage.COPY_DST),
        )

        # VERTEX | FRAGMENT | COMPUTE: the frame uniform is read by the raster
        # stage too, and one bind group has to serve the mesh, hardware voxel
        # expansion, voxel compute and resolve passes.
        _all_stages = int(
            wgpu.ShaderStage.VERTEX | wgpu.ShaderStage.FRAGMENT | wgpu.ShaderStage.COMPUTE
        )
        self._frame_layout = device.create_bind_group_layout(
            label="atree-frame-layout",
            entries=[
                {
                    "binding": 0,
                    "visibility": _all_stages,
                    "buffer": {
                        "type": str(wgpu.BufferBindingType.uniform),
                        "has_dynamic_offset": False,
                        "min_binding_size": FRAME_UNIFORM_SIZE,
                    },
                }
            ],
        )
        self._frame_group = device.create_bind_group(
            label="atree-frame-group",
            layout=self._frame_layout,
            entries=[{"binding": 0, "resource": self._frame_buffer}],
        )
        self._draw_layout = device.create_bind_group_layout(
            label="atree-draw-layout",
            entries=[
                {
                    "binding": 0,
                    "visibility": _all_stages,
                    "buffer": {
                        "type": str(wgpu.BufferBindingType.read_only_storage),
                        "has_dynamic_offset": False,
                        "min_binding_size": DRAW_PARAMS_SIZE,
                    },
                }
            ],
        )
        self._params_buffer = device.create_buffer(
            label="atree-draw-params",
            size=max(DRAW_PARAMS_SIZE, DRAW_PARAMS_SIZE * 16),
            usage=int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.COPY_DST),
        )

        # -- MSAA decision, before any pipeline exists ----------------------
        #: 4 is the only sample count a WebGPU implementation must support without
        #: an optional feature (8 and 16 are feature-gated), so the request is a
        #: constant rather than a capability. The *effective* count is settled here
        #: because ``multisample.count`` is pipeline state, and wgpu rejects a
        #: pipeline whose count differs from the pass it is bound in -- so the
        #: answer has to be settled before ``_build_pipelines`` runs, and a refusal
        #: lands on 1x with the reason kept for ``stats()`` instead of an exception.
        self._msaa_requested = max(1, int(MSAA_SAMPLES))
        self._msaa_samples = 1
        self._msaa_fallback = ""
        if self._msaa_requested > 1:
            self._probe_msaa()

        self._modules: Dict[str, Any] = {}
        self._pipelines: Dict[Tuple[str, str, bool, int], Any] = {}
        # One layout per pipeline, under the identical key. ``create_render_pipeline``
        # does not take ownership of the layout object, so a rebuilt pipeline leaves its
        # layout reachable only from here -- measured on the real device, and see
        # ``_release_pipelines``.
        self._pipeline_layouts: Dict[Tuple[str, str, bool, int], Any] = {}
        self._build_pipelines()

        self._color_texture = None
        self._color_view = None
        self._depth_texture = None
        self._depth_view = None
        #: The multisampled pair pass A renders into. Same extent and format as the
        #: two single-sample textures above, because pass A resolves the color one
        #: into ``_color_view`` and ``read_pixels`` never sees the MSAA texture at
        #: all. They live and die with the single-sample target in ``_ensure_targets``.
        self._msaa_color_texture = None
        self._msaa_color_view = None
        self._msaa_depth_texture = None
        self._msaa_depth_view = None
        #: The extent ``_msaa_color_view``/``_msaa_depth_view`` were built for, or
        #: ``None`` with no pair standing.
        self._msaa_primary_size: Optional[Tuple[int, int]] = None
        #: Extra multisampled pairs for render extents the internal target does not
        #: cover (a canvas backbuffer never pushed through ``resize``), under the
        #: same LRU ceiling as ``_depth_cache``. Keyed by ``(width, height)`` only:
        #: the effective sample count is settled at construction and only ever lowered
        #: after (a late ``_enter_msaa_fallback``, or a format switch re-probe in
        #: ``set_target_format``), and every one of those runs through ``_ensure_targets``
        #: which drops this cache -- so one key space cannot mix two counts.
        self._msaa_cache: Dict[Tuple[int, int], Tuple[Any, Any, Any, Any]] = {}
        self._read_buffer = None
        self._read_stride = 0
        #: Generation of the color target. ``_ensure_targets`` bumps it whenever it
        #: reallocates, so a memo can never outlive the texture it was copied from.
        self._target_generation = 0
        #: ``read_pixels`` memo: ``{"key": tuple, "array": np.ndarray}`` for the one
        #: frame that is currently in the color target.
        self._read_cache: Optional[Dict[str, Any]] = None
        #: Pipelined presentation readback (``read_pixels_pipelined``).  ``_read_pool`` holds the
        #: two staging buffers the copies land in, ``_read_slots`` the copies still in flight, and
        #: ``_read_delivered`` the newest completed ``(array, frame)``.  The memo above is *not*
        #: written from here: a one-frame-old array must never be handed to a caller as the frame
        #: now in the color target, which is what that key says.
        self._read_pool: List[Dict[str, Any]] = []
        self._read_slots: List[Dict[str, Any]] = []
        self._read_delivered: Optional[Tuple[np.ndarray, int]] = None
        #: Structural counters (contract 10.32). ``readback_submits`` is the number
        #: of GPU readbacks really issued and ``readback_hits`` the memo serves that
        #: would otherwise have issued, ``readback_buffer_creates`` counts staging
        #: allocations, ``draw_rebuilds``/``draw_rebuild_skips`` the draw set gate
        #: and ``params_group_creates`` the bind group cache.
        self._readback_submits = 0
        self._readback_hits = 0
        #: Pipelined-readback counters: copies handed back (``harvests``), ticks that found the
        #: outstanding copy not mapped yet (``waits``), ticks that wanted to issue a copy and had no
        #: free staging buffer (``stalls``) and copies retired with the target (``drops``).
        self._readback_harvests = 0
        self._readback_waits = 0
        self._readback_stalls = 0
        self._readback_drops = 0
        #: Readbacks that had to redraw because the last frame went elsewhere.
        self._readback_repaints = 0
        #: Whether the last frame landed in the target ``read_pixels`` can download.
        #: A canvas holds a frame the readable target never saw, and a readback that
        #: returns the frame before it is a stale answer rather than a slow one.
        self._frame_target = "internal"
        self._readback_buffer_creates = 0
        self._draw_rebuilds = 0
        self._draw_rebuild_skips = 0
        self._params_group_creates = 0
        self._material_syncs = 0
        self._material_sync_skips = 0
        #: Frames whose post-resolve pass (pass B) really recorded something. A gate
        #: counter in ``stats()["gates"]``: opening pass B is the renderer's own
        #: decision, so the number is checkable without reading the device.
        self._post_resolves = 0
        self._depth_cache: Dict[Tuple[int, int], Tuple[Any, Any]] = {}
        self._ensure_targets()

        self._last_frame_ms = 0.0
        self._last_submit_ms = 0.0
        self._last_background_ms = 0.0
        #: The honest GPU number: milliseconds from just before ``queue.submit`` until the
        #: frame's sentinel copy was readable, or ``None`` for every frame nobody waited on.
        #: Deliberately ``None`` and not ``0.0`` at construction (contract 9.5).
        self._last_gpu_wait_ms: Optional[float] = None
        #: Off until a caller asks: answering the question means blocking on the answer, so
        #: the paint path does not pay for it. See :meth:`set_gpu_wait_measurement`.
        self._gpu_wait_measure = False
        self._gpu_sentinel: Optional[gpu_time_module.CompletionSentinel] = None
        self._frames = 0
        self._disposed = False
        self._stats = RenderStats()

    # -- shader / pipeline setup -------------------------------------------

    def _module(self, name: str) -> Any:
        cached = self._modules.get(name)
        if cached is not None:
            return cached
        source = read_shader(name)
        try:
            module = self._device.create_shader_module(
                label="atree-%s" % name, code=source
            )
        except Exception as exc:
            raise ShaderCompileError(
                "shader module %s" % name, sanitize(str(exc))
            ) from exc
        self._modules[name] = module
        return module

    def _vertex_layout(self) -> List[Dict[str, Any]]:
        """Eight ``float32x4`` slots, every offset 16 byte aligned.

        Delegates to ``geometry.vertex_attributes`` so the offsets cannot
        drift from ``pack_vertices``. The alignment is not cosmetic: wgpu
        rejects a three component float attribute that does not start on a
        16 byte boundary, which is why position and normal each own a full
        slot.
        """
        return [
            {
                "array_stride": VERTEX_STRIDE,
                "step_mode": "vertex",
                "attributes": vertex_attributes(),
            }
        ]

    def _cull_mode(self, shader: str, two_sided: bool) -> Any:
        """Which faces of one draw the rasterizer is allowed to skip.

        ``two_sided`` is the source material's answer, and for a mesh draw it is the
        whole answer: a leaf card is a sheet, and the back of the sheet is on screen.
        A voxel draw does not carry the sheet, it carries a box -- ``voxel.py`` expands
        every unit into 12 triangles wound counter clockwise seen from outside, verified
        against ``box_template()`` by ``tests/test_render_voxel.py``, so a closed box
        shows an eye at most three of its six faces and the other three are the first
        thing the depth test rejects. Honouring ``two_sided`` there draws the inside of
        every box, and the shipped leaf material is literally named
        ``TwoSided_Material`` (docs/CONTRACT.md 10.61), so that is half of the frame's
        triangles on the default granularity: 28,038,708 of them for asset D's 146 LOD0
        leaves at 1280x720.

        A mirrored instance is the case this rule cannot see: an odd determinant turns
        every counter clockwise face clockwise, and the culled half becomes the visible
        half. The shipped bakes do not make one -- measured over asset D's 292 LOD0 voxel
        records, every ``_Draw.model`` has a determinant between 0.79 and 1.10 -- and a
        file that did would show it as a leaf drawn from the inside rather than a silent
        wrong pixel count. ``_voxel_cull_back`` is the single switch, and it exists
        because the backend pairing tests have to be able to ask for the old frame.
        """
        if shader == "background":
            return wgpu.CullMode.none
        if shader == "voxel" and self._voxel_cull_back:
            return wgpu.CullMode.back
        return wgpu.CullMode.none if two_sided else wgpu.CullMode.back

    def _pipeline(self, shader: str, fmt: str, two_sided: bool,
                  samples: Optional[int] = None) -> Any:
        """Build or fetch one render pipeline, keyed by its multisample count.

        ``samples`` defaults to the frame's effective MSAA count. The count belongs
        in the key because wgpu validates ``multisample.count`` against the pass a
        pipeline is bound in: the geometry pipelines live in the multisampled pass,
        the tint and the post-resolve passes are single-sample, and a cache that
        could answer both groups from one entry would hand a pass the wrong one.
        """
        if samples is None:
            samples = self._msaa_samples
        key = (shader, fmt, two_sided, int(samples))
        cached = self._pipelines.get(key)
        if cached is not None:
            return cached
        module = self._module(shader)
        if shader == "background":
            layout_entries = [self._frame_layout]
        else:
            layout_entries = [
                self._frame_layout,
                self._draw_layout,
                self._materials.bind_group_layout,
            ]
        layout = None
        try:
            layout = self._device.create_pipeline_layout(
                label="atree-layout-%s-%s" % (shader, fmt),
                bind_group_layouts=layout_entries,
            )
            if shader == "highlight":
                # The tint paints over whatever occludes the selected node, so it
                # reads no depth test and writes no depth of its own.
                depth_compare = wgpu.CompareFunction.always
                depth_write = False
            else:
                depth_compare = (
                    wgpu.CompareFunction.always
                    if shader == "background"
                    else wgpu.CompareFunction.less
                )
                depth_write = shader != "background"
            depth_state = {
                "format": self._depth_format,
                "depth_write_enabled": depth_write,
                "depth_compare": depth_compare,
            }
            if shader == "highlight":
                # First tint layer wins: the pass clears the stencil to 0 and tests every
                # pixel against that reference, so an untouched pixel passes and raises the
                # mark to 1, and the next surface crossing the same pixel fails and is
                # dropped. No other pipeline names a stencil state: the WebGPU defaults are
                # compare always with keep ops, so geometry, the resolve and the overlay
                # leave the plane exactly as the clear left it.
                depth_state.update(
                    {
                        "stencil_front": HIGHLIGHT_STENCIL_FACE,
                        "stencil_back": HIGHLIGHT_STENCIL_FACE,
                        "stencil_read_mask": HIGHLIGHT_STENCIL_BIT,
                        "stencil_write_mask": HIGHLIGHT_STENCIL_BIT,
                    }
                )
            targets: List[Dict[str, Any]] = [{"format": fmt}]
            if shader == "highlight":
                # The blend dict lives on the color target: wgpu-py forwards an
                # unknown create_render_pipeline keyword straight into the struct
                # check, same as debug_overlay.DebugOverlay._pipeline does.
                targets[0]["blend"] = {
                    "color": {
                        "src_factor": str(wgpu.BlendFactor.src_alpha),
                        "dst_factor": str(wgpu.BlendFactor.one_minus_src_alpha),
                        "operation": str(wgpu.BlendOperation.add),
                    },
                    "alpha": {
                        "src_factor": str(wgpu.BlendFactor.one),
                        "dst_factor": str(wgpu.BlendFactor.one_minus_src_alpha),
                        "operation": str(wgpu.BlendOperation.add),
                    },
                }
            pipeline = self._device.create_render_pipeline(
                # The suffix is appended, never folded into the existing prefix: the
                # pass-role tests match these labels by prefix, and the count is the one
                # part of this descriptor that a reviewer cannot read back off the device
                # (a wgpu pipeline exposes only ``label`` and ``uid``). Two MSAA bugs in
                # this file were a pipeline built at the wrong count, so a label that
                # states the count is what lets a frame trace answer "which pass did this
                # pipeline belong to" without a recorder.
                label="atree-pipeline-%s-%s-x%d" % (shader, fmt, int(samples)),
                layout=layout,
                vertex={
                    "module": module,
                    "entry_point": "vs_main",
                    # The background triangle reads only vertex_index, so it is
                    # the one pass with no vertex buffer at all.
                    "buffers": [] if shader == "background" else self._vertex_layout(),
                },
                fragment={
                    "module": module,
                    "entry_point": "fs_main",
                    "targets": targets,
                },
                primitive={
                    "topology": wgpu.PrimitiveTopology.triangle_list,
                    "front_face": wgpu.FrontFace.ccw,
                    "cull_mode": self._cull_mode(shader, two_sided),
                },
                depth_stencil=depth_state,
                multisample={
                    # The count of the pass this pipeline is bound in, from the key.
                    # ``alpha_to_coverage_enabled`` stays False on an MSAA frame on
                    # purpose: the leaf cutout resolves with ``discard`` in the
                    # fragment stage, and coverage-to-alpha would blend the discarded
                    # edge with the background instead of leaving the decision binary.
                    "count": int(samples),
                    "mask": 0xFFFFFFFF,
                    "alpha_to_coverage_enabled": False,
                },
            )
        except Exception as exc:
            # The layout exists even though the pipeline does not, and nothing else can
            # reach it: a failed build that leaves it behind is a leak on the one path
            # where the renderer is already short of device memory.
            if layout is not None:
                try:
                    layout._release()
                except Exception:
                    pass
            raise ShaderCompileError(
                "pipeline %s/%s" % (shader, fmt), sanitize(str(exc))
            ) from exc
        self._pipelines[key] = pipeline
        self._pipeline_layouts[key] = layout
        return pipeline

    def _release_pipelines(self) -> None:
        """Release and clear every cached render pipeline and its layout. Best effort.

        ``dispose`` and ``_build_pipelines`` are two callers of one rule: an entry this
        dictionary holds is a GPU object nothing else can reach, so dropping the entry
        without the release strands it until the device dies. Pipelines go first because
        a layout is still referenced by the pipeline built against it. The guard matches
        the one already around the ``dispose`` loop -- a recorder stand-in in a test
        device has no ``_release`` at all, and a release that fails says nothing about
        whether the replacement set is usable.
        """
        for table in (self._pipelines, self._pipeline_layouts):
            for resource in table.values():
                try:
                    resource._release()
                except Exception:
                    pass
            table.clear()

    def _build_pipelines(self) -> None:
        """Release the cached set, then build the pipelines a frame can bind.

        background/mesh/voxel carry ``self._msaa_samples`` because they are recorded
        in the multisampled pass; the highlight pipeline is pinned to 1 because the
        tint runs after the resolve, where "one layer per pixel" is only meaningful
        if a pixel is one sample. A target format switch reaches this method through
        ``set_target_format``, and a late MSAA fallback through the creation-failure
        paths in ``_ensure_targets``/``_render`` -- in both cases the count has to be
        right for the *new* decision, so the whole set is rebuilt here rather than
        patched entry by entry.

        Rebuilt, not merged, and the old set is released on the way in. ``_pipeline``
        keys on ``(shader, fmt, two_sided, samples)`` and inserts lazily, so simply
        returning here after a switch left the previous format's and the previous
        count's entries in the dictionary: nothing bound them any more, but each one
        stayed a live pipeline -- plus the layout it was built against, which by then
        nothing on the Python side could reach except the pipeline itself. Measured on
        the real device with six ``set_target_format`` calls over four formats, the old
        path ends with 28 pipelines and 28 layouts alive and neither kind ever released;
        the same run through this method ends at 7 of each live and 35 of each released.
        The trade is creation churn for residency -- seven rebuilt per switch instead of
        seven kept for the session -- which is the right way round because a compiled
        pipeline costs the driver memory either way, and only the residency compounds.
        """
        if self._pipelines:
            self._release_pipelines()
        fmt = self._sample_format
        self._pipeline("background", fmt, False)
        self._pipeline("mesh", fmt, False)
        self._pipeline("mesh", fmt, True)
        self._pipeline("voxel", fmt, False)
        self._pipeline("voxel", fmt, True)
        for two_sided in (False, True):
            self._pipeline("highlight", fmt, two_sided, 1)

    def set_target_format(self, sample_format: str) -> None:
        """Switch the color target format, rebuilding pipelines if needed.

        Use this when a canvas reports a surface format other than the default,
        for example ``bgra8unorm-srgb`` on a screen. The srgb flag is derived
        from the name so display authored colors stay correct either way.
        """
        fmt = str(sample_format)
        if fmt == self._sample_format:
            return
        self._sample_format = fmt
        self._srgb_target = 1 if srgb_target_is_linearizing(fmt) else 0
        # The multisample grant belongs to the format, not to the session: a device can
        # take rgba8unorm at 4x and refuse a canvas-reported format, and the old code kept
        # the pre-switch ``_msaa_samples``, so the refusal only surfaced when the next
        # resize failed inside ``_build_msaa_pair``. Re-probe with the new format before
        # the pipelines are rebuilt, so ``_build_pipelines`` and ``_ensure_targets`` below
        # settle against the count that the new attachments actually support. The guard
        # ``>= requested`` keeps the fallback one-way: a session that already lost 4x (by
        # this probe or by ``_enter_msaa_fallback``) never re-arms on a format switch.
        if self._msaa_requested > 1 and self._msaa_samples >= self._msaa_requested:
            self._probe_msaa()
        # Rebuilds the packed block because the srgb lane flag lives in it, and
        # defers the upload to the next frame like every other state change.
        self._write_frame()
        self._build_pipelines()
        # The resolve pipeline captures the target format at creation time, so the
        # compute backend is rebuilt rather than reused after a switch.
        self._dispose_raster()
        # Same reason for the overlay pipelines: their color target is the format
        # the canvas reports, so a switch invalidates them.
        self._dispose_overlay()
        # _ensure_targets caches by size: drop the key or the color texture keeps
        # the old format while the new pipelines expect the new one.
        self._target_size = None
        self._ensure_targets()

    # -- targets ------------------------------------------------------------

    def _release_textures(self, textures) -> None:
        """Best-effort ``_release`` of each texture that exists."""
        for texture in textures:
            if texture is not None:
                try:
                    texture._release()
                except Exception:
                    pass

    def _drop_msaa_targets(self) -> None:
        """Release the multisampled pair and every cached off-extent pair."""
        self._release_textures((self._msaa_color_texture, self._msaa_depth_texture))
        self._msaa_color_texture = None
        self._msaa_color_view = None
        self._msaa_depth_texture = None
        self._msaa_depth_view = None
        self._msaa_primary_size = None
        for entry in self._msaa_cache.values():
            self._release_textures((entry[0], entry[2]))
        self._msaa_cache.clear()

    def _build_msaa_pair(self, width: int, height: int) -> Tuple[Any, Any, Any, Any]:
        """Create the multisampled color+depth textures at an extent.

        Returns ``(color, color_view, depth, depth_view)`` and stores nothing: the
        caller decides whether the pair is the primary target (kept in the four
        ``_msaa_*`` fields) or an off-extent pair (kept in ``_msaa_cache``). Raises on
        refusal and on a silent downgrade of the sample count.

        ``RENDER_ATTACHMENT`` only, with no ``COPY_SRC``: the point of the pair is
        that ``read_pixels`` never reads it -- the resolved single-sample target is
        what gets copied -- so the extra usage would only ask the driver for a layout
        the resolve already forbids. Color and depth share the extent because wgpu
        requires every attachment of a pass to match, and the depth texture carries
        the stencil plane the post-resolve tint pass needs (that plane is rebuilt in
        pass B, so this stencil half goes unused).
        """
        color = self._device.create_texture(
            label="atree-msaa-color-%dx%d" % (width, height),
            size=(width, height, 1),
            sample_count=self._msaa_samples,
            dimension="2d",
            mip_level_count=1,
            format=self._sample_format,
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT),
        )
        try:
            depth = self._device.create_texture(
                label="atree-msaa-depth-%dx%d" % (width, height),
                size=(width, height, 1),
                sample_count=self._msaa_samples,
                dimension="2d",
                mip_level_count=1,
                format=self._depth_format,
                usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT),
            )
        except Exception:
            self._release_textures((color,))
            raise
        # A driver that ignores the request instead of refusing it hands back a
        # single-sample texture, and wgpu only notices at ``encoder.finish`` -- by then
        # the whole frame is encoded, so the session dies on submit rather than
        # degrading. Asking here is what routes it into the one-way fallback.
        want = int(self._msaa_samples)
        got = (int(color.sample_count), int(depth.sample_count))
        if got != (want, want):
            self._release_textures((color, depth))
            raise RuntimeError(
                "the device answered a %d sample request with %d/%d samples"
                % (want, got[0], got[1]))
        try:
            color_view = color.create_view(label="atree-msaa-color-view")
            depth_view = depth.create_view(label="atree-msaa-depth-view")
        except Exception:
            self._release_textures((color, depth))
            raise
        return color, color_view, depth, depth_view

    def _probe_msaa(self) -> None:
        """Set ``_msaa_samples`` for the current formats through the one device probe.

        This used to be an inline color-only texture-and-view probe, a second path beside
        ``device.msaa_sample_count``; the two disagreed because that function tests the
        color *and* depth attachment formats without building a view. Keeping them separate
        let ``stats()["msaa_samples"]`` and ``describe()["msaa_samples"]`` answer differently
        on one GPU. Now the renderer calls the same function, feeding it its own
        ``_sample_format``/``_depth_format`` so those are exactly the textures
        ``_build_msaa_pair`` will later attach, rather than the literals ``device.py``
        defaults to (which drift from ``OFFSCREEN_FORMAT``/``DEPTH_FORMAT`` if either moves).

        A refusal here is only the pre-flight answer; a device that silently downgrades a
        real 4x request to 1 is still caught by the ``_build_msaa_pair`` sample-count guard,
        so a recorder-style fake that accepts the create but hands back one sample routes
        through that path into the one-way fallback, exactly as before.
        """
        samples = msaa_sample_count(
            getattr(self._device, "adapter", None),
            self._device,
            self._sample_format,
            self._depth_format,
        )
        self._msaa_samples = samples
        if samples >= self._msaa_requested:
            self._msaa_fallback = ""
            return
        note = last_msaa_note() or "no note recorded"
        self._msaa_fallback = "device refused %dx samples (%s)" % (
            self._msaa_requested, sanitize(note))
        self._note("msaa unavailable: %s, rendering at 1x" % self._msaa_fallback)

    def _enter_msaa_fallback(self, reason: str) -> None:
        """One-way drop to 1x: set the count, rebuild pipelines, note it, keep the frame.

        The rebuild is what makes this correct -- the geometry pipelines were built at
        the refused count and would be rejected by the now-single-sample pass -- and it
        happens exactly once, because ``_msaa_samples`` is already 1 by the time any
        later ``_ensure_targets`` or ``_render`` consults it, so the guard that asks
        never re-enters. The compute raster follows the new pass count too.
        """
        self._msaa_samples = 1
        self._msaa_fallback = reason
        self._drop_msaa_targets()
        self._build_pipelines()
        if self._raster is not None:
            try:
                self._raster.set_sample_count(1)
            except Exception:
                pass
        self._note("msaa unavailable: %s, rendering at 1x" % reason)

    def _ensure_targets(self) -> None:
        width, height = self._width, self._height
        if self._color_texture is not None and getattr(self, "_target_size", None) == (width, height):
            return
        for texture in (self._color_texture, self._depth_texture):
            if texture is not None:
                try:
                    texture._release()
                except Exception:
                    pass
        for stale in self._depth_cache.values():
            try:
                stale[0]._release()
            except Exception:
                pass
        self._depth_cache.clear()
        # The MSAA pair is sized to the single-sample target exactly (it resolves
        # into it), so a resize is a recreate, never a reuse.
        self._drop_msaa_targets()
        self._color_texture = self._device.create_texture(
            label="atree-color",
            size=(width, height, 1),
            format=self._sample_format,
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT)
            | int(wgpu.TextureUsage.COPY_SRC),
        )
        self._color_view = self._color_texture.create_view(label="atree-color-view")
        self._depth_texture = self._device.create_texture(
            label="atree-depth",
            size=(width, height, 1),
            format=self._depth_format,
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT),
        )
        self._depth_view = self._depth_texture.create_view(label="atree-depth-view")
        if self._msaa_samples > 1:
            try:
                color, color_view, depth, depth_view = self._build_msaa_pair(
                    width, height)
                self._msaa_color_texture = color
                self._msaa_color_view = color_view
                self._msaa_depth_texture = depth
                self._msaa_depth_view = depth_view
                self._msaa_primary_size = (width, height)
            except Exception as exc:
                self._enter_msaa_fallback(
                    "multisampled target build refused at %dx%d (%s)"
                    % (width, height, sanitize(str(exc))))
        self._target_size = (width, height)
        self._read_stride = ((width * 4 + 255) // 256) * 256
        #: A new color target makes every copy of the old one meaningless, so the
        #: memo goes with it. The readback itself is synchronous (``map_sync``), so
        #: by the time a frame could be re-attached there is never an in flight
        #: command naming the buffer being retired here.
        #: The pipelined door's buffers are deliberately *not* retired below with it:
        #: those carry submissions that may still be walking the queue, so
        #: :meth:`read_pixels_pipelined` drops them by generation and :meth:`_pool_buffer`
        #: hands the size-mismatched ones back once nothing is writing to them.
        self._target_generation += 1
        self._read_cache = None
        if self._read_buffer is not None:
            try:
                self._read_buffer.destroy()
            except Exception:
                pass
        self._read_buffer = self._device.create_buffer(
            label="atree-readback",
            size=self._read_stride * height,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
        )
        self._readback_buffer_creates += 1

    @property
    def width(self) -> int:
        return self._width

    @property
    def height(self) -> int:
        return self._height

    @property
    def sample_count(self) -> int:
        """The multisample count actually in force: the request, or 1 after a refusal.

        Read-only on purpose -- there is no runtime switch. The request is the
        ``device.MSAA_SAMPLES`` constant, and the only way this ever answers less
        than that is a device that refused to build the pair, which is recorded in
        ``stats()["msaa_fallback"]``.
        """
        return int(self._msaa_samples)

    @property
    def sample_format(self) -> str:
        return self._sample_format

    @property
    def geometry_cache(self) -> GeometryCache:
        return self._cache

    @property
    def material_library(self) -> MaterialLibrary:
        return self._materials

    # -- contract setters ---------------------------------------------------

    def set_camera(self, view: np.ndarray, proj: np.ndarray, eye: np.ndarray) -> None:
        """Upload view, projection and eye position.

        All three use the column vector convention: ``clip = proj @ view @
        world`` and ``world = model @ local``. The matrices are transposed on
        the way to the GPU because WGSL reads a mat4x4 column first.
        """
        self._camera = {
            "view": np.ascontiguousarray(view, np.float32).reshape(4, 4),
            "proj": np.ascontiguousarray(proj, np.float32).reshape(4, 4),
            "eye": np.asarray(eye, np.float32).reshape(-1)[:3],
        }
        self._write_frame()

    def set_channel(self, name: str) -> None:
        """Select a visualization channel by public name.

        Callable before the first frame and before ``set_camera``: the code is
        stored here and uploaded when the next frame is encoded. An unknown name
        still raises ``KeyError`` with the list of valid channels.
        """
        self._channel_code = channels_module.channel_code(name)
        self._channel = name
        self._overlay_dirty = True
        self._write_frame()

    @property
    def channel(self) -> str:
        return self._channel

    def set_alpha_clip(self, value: float) -> None:
        """Global fallback alpha clip; materials may override it."""
        self._alpha_clip = float(value)
        self._write_frame()

    def set_background_enabled(self, enabled: bool) -> None:
        """Turn the gradient pass off. Discarded fragments then keep the clear
        value, which is how the alpha clip test counts clipped pixels.

        Off also changes the clear value to a transparent black, so a canvas that
        composites over a widget background still gets the colour it asked for.
        The on path costs one render pass record -- two binds and one triangle --
        and nothing else: no per-frame buffer, texture, bind group or pipeline is
        created or written, which is what ``stats()["last_background_ms"]`` and
        ``BackgroundRecordCostTest`` keep checked.
        """
        self._background_enabled = bool(enabled)
        self._clear_color = NO_BACKGROUND_CLEAR if not enabled else (0.0, 0.0, 0.0, 1.0)

    def set_two_sided(self, enabled: bool) -> None:
        """Global default for materials that do not declare two sided.

        Contract 9.5: a material whose table resolves ``double_sided`` keeps that
        answer, so this only reaches the rows the asset is silent about, plus the
        synthetic fallback entry used before any table is loaded.
        """
        self._two_sided_default = 1 if enabled else 0
        if self._materials.set_two_sided_default(bool(enabled)):
            # A packed record changed, and a record's two sided flag selects the
            # pipeline, so the draw list has to be resolved again. The records are
            # rewritten in place, which the item signature cannot see, so the
            # material revision moves with them.
            self._material_revision += 1
            self._scene_revision += 1
            self._content_revision = int(getattr(self, "_content_revision", 0)) + 1
            self._rebuild_draws()
        self._write_frame()

    def set_mip(self, level: int) -> None:
        """Explicit texture mip level used when sampling maps."""
        self._mip = max(0, int(level))
        self._overlay_dirty = True
        self._write_frame()

    def _frame_state_signature(self, block: np.ndarray) -> Tuple[bytes, str]:
        """The pair of facts that say what the next frame would put on the target.

        The packed uniform is the whole story for every setter that routes through
        ``_write_frame``: ``pack_frame_uniform`` holds the view, projection and eye, the
        channel code, the sRGB lane, the mip level, the two sided default, the alpha clip,
        the vertex colour mode and the three ARP light lanes. Two calls that produce equal
        bytes cannot make the GPU draw a different picture, whatever the Python state that
        produced them looked like -- a float32 truncation is part of that claim, so
        re-issuing an alpha clip that differs in the tenth decimal is a no-op for the
        shader and is reported as one.

        The format name rides along because it selects the attachment the frame is drawn
        into and is not a lane of the block; ``set_sample_format`` is the only caller that
        moves it, and it re-packs for the sRGB lane besides.
        """
        return (block.tobytes(), str(self._sample_format))

    def _write_frame(self) -> None:
        """Repack the frame uniform and record it as pending.

        Contract 10 follow up: every state setter routes through here, and a
        setter has to be callable before the first frame. Uploading here would
        make ``set_channel`` and friends depend on a live uniform buffer and a
        camera, which a UI that restores its menu state right after construction
        does not have yet. The pack is pure numpy, so the state is stored and only
        a renderer that has already submitted a frame writes through at once.
        ``_flush_frame`` is what actually touches the queue, and ``_render`` calls
        it before encoding, so the uniform is always current when a frame reads it.

        ``_scene_revision`` moves only when the repack changed the bytes the GPU would
        read, and that is what the name means: the ARP pipeline treats a moved revision as
        "the scene moved" and drops the TAA history, the Hi-Z pyramid and the shadow map for
        it (``advrender/pipeline.py`` ``_sync_state``). Bumping it on every call made a
        no-op ``set_channel`` -- the controller replays its menu state on each frame push --
        a repeated camera packet and a re-issued colour mode each cost a full history
        reset, so the picture could never accumulate. A setter whose state does reach the
        block still moves it, and the setters that change what is drawn without touching the
        block say so themselves: ``_build_draws``, ``set_materials``, ``set_two_sided``,
        ``set_selection_highlight`` and ``set_arp_enabled``.
        """
        if self._disposed:
            return
        self._frame_repacks += 1
        block = pack_frame_uniform(
            self._camera["view"],
            self._camera["proj"],
            self._camera["eye"],
            self._channel_code,
            self._srgb_target,
            self._alpha_clip,
            two_sided=self._two_sided_default,
            mip=self._mip,
            color_mode=self._color_mode,
            # Empty unless an ARP session set light.dir/light.color/light.ambient, so
            # the bytes this call produced before ARP exists are the bytes it produces
            # now. The layout and ABI_VERSION are untouched either way: these three
            # kwargs are the reserved lanes 36..47 the packer already defaulted.
            **self._arp_light_kwargs()
        )
        self._frame_block = block
        signature = self._frame_state_signature(block)
        if signature != self._frame_signature:
            self._frame_signature = signature
            self._scene_revision += 1
        content = _frame_content_signature(self, block)
        # A stand-in that never seeded the baseline starts from the frame it is handed, so
        # the first repack is a no-op for it rather than a spurious revision.
        if content != getattr(self, "_content_signature", content):
            self._content_signature = content
            self._content_revision = int(getattr(self, "_content_revision", 0)) + 1
        # The upload is not gated on the revision. A no-op setter leaves the same bytes
        # pending, which is what ``_flush_frame`` already tolerates, and keeping the write
        # unconditional keeps ``frame_flushes`` and the deferred-state contract of contract
        # 10 measured against one number rather than two.
        self._frame_dirty = True
        if self._frames:
            self._flush_frame()

    def _flush_frame(self) -> bool:
        """Upload the pending frame uniform. True when a write happened.

        Cheap by design: one buffer write per changed state, never one per setter,
        and no write at all while the renderer has not drawn a frame.
        """
        if self._disposed or not self._frame_dirty:
            return False
        self._queue.write_buffer(self._frame_buffer, 0, self._frame_block.tobytes())
        self._frame_dirty = False
        self._frame_flushes += 1
        return True

    def set_vertex_color_mode(self, mode: str) -> None:
        """Vertex color sub mode, ``"raw"`` or ``"semantic"``.

        ``raw`` shows the stored RGBA as is. ``semantic`` treats ``a`` as the NDF
        anisotropy the voxel builder writes and draws it in its own lane, so the
        two values are not confused. Anything else raises ``ValueError``.

        Callable before the first frame, see ``_write_frame``: the mode is stored
        and the uniform follows with the next frame, so a session that restores its
        menu state before it has a camera or a target still ends up with the same
        pixels as one that sets it afterwards.
        """
        name = str(mode).strip().lower()
        if name not in ("raw", "semantic"):
            raise ValueError("vertex color mode must be raw or semantic")
        self._color_mode = 0 if name == "raw" else 1
        self._write_frame()

    def vertex_color_mode(self) -> str:
        return "raw" if self._color_mode == 0 else "semantic"

    def set_materials(self, table: Any, roots: Optional[List[str]] = None) -> None:
        """Upload material parameters and maps, then rebuild the draw list.

        The current global two sided default is handed to the library so a table
        synced after ``set_two_sided`` still honours it, see contract 9.5.

        Contract 10.32: the controller pushes its table on every presented frame, so
        an unchanged table has to cost nothing. The dirty gate itself lives in
        ``MaterialLibrary.sync``, not here, because only the library knows which rows
        its bound bind groups were built from. It still resolves the map paths of a
        table it skips, so the texture cache evidence stays honest, but it creates no
        texture, no bind group and no parameter write. What this method watches is
        ``sync_generation``, which moves only when the bound entries really were
        replaced: a quiet call returns before the draw set is rebuilt, a call that
        moved it bumps the material and scene revisions and rebuilds.
        """
        before = self._materials.sync_generation
        self._materials.sync(table, roots, two_sided=bool(self._two_sided_default))
        entries = self._material_entries
        self._fallback_group = None
        if entries:
            self._fallback_group = entries[0].bind_group
        if self._materials.sync_generation == before:
            self._material_sync_skips += 1
            return
        self._material_syncs += 1
        self._material_revision += 1
        self._scene_revision += 1
        self._content_revision = int(getattr(self, "_content_revision", 0)) + 1
        self._rebuild_draws()

    @property
    def _material_entries(self) -> List[Any]:
        """The entries the material library currently has bound.

        Read through the library rather than kept as a copy here: contract 10.32 lets
        anyone sync the library directly, and a snapshot would keep pointing at bind
        groups the next sync released. See ``MaterialLibrary.entries``.
        """
        return self._materials.entries

    def set_items(self, items: List[RenderItem]) -> None:
        """Replace the visible representation list."""
        self._items = list(items)
        self._rebuild_draws()

    # -- draw list ----------------------------------------------------------

    def _material_for(self, index: int) -> Tuple[Any, Any, bool]:
        """Return ``(bind_group, packed_record, two_sided)`` for a material id.

        An id the table does not hold is named in a note rather than passed over in
        silence. Contract 10.12 rejected exactly this shape once already (a representation
        drawn entirely with material 0 while nothing said so), and the ``material_id``
        channel keeps painting the real index, so the two channels disagree unless the
        substitution is stated.
        """
        entries = self._material_entries
        if index >= 0 and index < len(entries):
            entry = entries[index]
            return entry.bind_group, entry.packed, entry.two_sided
        if entries:
            self._note(
                "material %d is not in the bound table of %d rows: its draws are given "
                "row 0, so the material channels and the material_id channel disagree"
                % (int(index), len(entries))
            )
            entry = entries[0]
            return entry.bind_group, entry.packed, entry.two_sided
        self._note(
            "material %d has no table at all: its draws are skipped" % int(index)
        )
        return None, None, False

    def _rebuild_draws(self) -> None:
        """Pack DrawParams for every (item, material range) and bind them.

        Runs when the selection or the material table changes, never per frame.
        Three ordered passes: collect records, ensure the shared storage buffer
        is large enough, then create one bind group per record. The order is not
        cosmetic: a bind group whose slice runs past the end of its buffer is a
        validation error at draw time, so capacity must be settled first.

        Contract 10.32 makes the first sentence true instead of aspirational. The
        controller pushes its item list on every presented frame and rebuilds the
        ``RenderItem`` wrappers each time, so the call arrives with fresh objects
        holding unchanged content; the gate below compares ``_draw_signature``
        against the signature of the draw list that is in place and returns without
        touching the device when they agree.
        """
        signature = self._draw_signature()
        if signature == self._draw_signature_value:
            self._draw_rebuild_skips += 1
            return
        pending: List[Tuple[Any, Any, bool, int, int, int]] = []
        records: List[np.ndarray] = []
        total_vertices = 0
        total_indices = 0
        notes: List[str] = []
        for item in self._items:
            geo = getattr(item, "geo", None)
            if geo is None or not geo.index_count:
                continue
            total_vertices += geo.vertex_count
            total_indices += geo.index_count
            notes.extend(geo.notes)
            for element_range in geo.ranges:
                group, packed, two_sided = self._material_for(element_range.material_index)
                if group is None:
                    # No material table yet. The pipeline layout requires a bound
                    # group 2, so the item is skipped rather than drawn with a
                    # half built bind set. set_materials() will pick it up.
                    continue
                color = (1.0, 1.0, 1.0, 1.0)
                if packed is not None and packed.size >= 4:
                    color = (
                        float(packed[0]),
                        float(packed[1]),
                        float(packed[2]),
                        float(packed[3]),
                    )
                records.append(
                    pack_draw_params(
                        geo.transform,
                        color=color,
                        lod_error=geo.lod_error,
                        space=geo.space,
                        two_sided=1 if two_sided else 0,
                        material_index=element_range.material_index,
                        has_tangent=1 if geo.has_tangent else 0,
                        has_color=1 if geo.has_color else 0,
                        vertex_count=geo.vertex_count,
                        index_count=geo.index_count,
                        node=int(getattr(item, "node", -1)),
                        representation_index=int(getattr(item, "representation_index", geo.representation_index)),
                        axis_normal=1 if geo.is_voxel else 0,
                        color_a_data=(
                            COLOR_A_ANISOTROPY if (geo.is_voxel and geo.voxel_ndf)
                            else COLOR_A_COVERAGE if geo.is_voxel
                            else COLOR_A_OPACITY
                        ),
                    )
                )
                pending.append(
                    (
                        geo,
                        group,
                        bool(two_sided),
                        int(element_range.count),
                        int(element_range.first_element),
                        int(element_range.material_index),
                        int(getattr(item, "node", -1)),
                        int(getattr(item, "representation_index", geo.representation_index)),
                        packed,
                    )
                )

        self._release_draw_groups()
        if records:
            needed = DRAW_PARAMS_SIZE * len(records)
            if needed > self._params_buffer.size:
                # Grow by retiring the old buffer, never by destroying it. A frame
                # submitted before this call still reads that buffer, and wgpu
                # aborts the process when a submitted command names a destroyed
                # buffer: measured in the phase 5 audit as a Rust panic inside
                # ``wgpuQueueSubmit`` and exit code 127, with no Python exception
                # to catch. Dropping the reference instead lets wgpu-py release
                # the native object after the device is done with it, the same
                # retirement ``GeometryCache`` eviction relies on. The bind groups
                # that wrapped it were released just above, so this attribute is
                # the last reference, and a failed allocation leaves the old
                # buffer in place and usable rather than destroyed.
                self._params_buffer = self._device.create_buffer(
                    label="atree-draw-params",
                    size=needed,
                    usage=int(wgpu.BufferUsage.STORAGE)
                    | int(wgpu.BufferUsage.COPY_DST),
                )
            packed_block = np.ascontiguousarray(np.concatenate(records), np.float32)
            self._queue.write_buffer(self._params_buffer, 0, packed_block.tobytes())

        draws: List[_Draw] = []
        for position, entry in enumerate(pending):
            (
                geo,
                material_group,
                two_sided,
                index_count,
                first_index,
                material_index,
                node,
                representation_index,
                material_row,
            ) = entry
            draws.append(
                _Draw(
                    voxel=geo.is_voxel,
                    two_sided=two_sided,
                    index_count=index_count,
                    first_index=first_index,
                    params_group=self._params_bind_group(position * DRAW_PARAMS_SIZE),
                    params_row=records[position],
                    material_row=material_row,
                    material_group=material_group,
                    node=node,
                    representation_index=representation_index,
                    material_index=material_index,
                    geo=geo,
                    bounds=geo.bounds,
                    box_bounds=geo.box_bounds,
                    voxel_unit=str(geo.unit),
                    model=geo.transform,
                    voxel_size=float(getattr(geo, "voxel_size", 0.0) or 0.0),
                )
            )
        self._draws = draws
        self._overlay_dirty = True
        self._draw_signature_value = signature
        # The signature is built from ``id(geo)``, and CPython recycles an address
        # as soon as the object dies, so the objects it names have to outlive it.
        # ``_draws`` already pins every geometry that made a record; this pins the
        # items whose record was dropped (no material table yet, empty index list)
        # for exactly as long as the signature is the reason not to rebuild.
        self._draw_signature_keep = tuple(self._items)
        self._draw_rebuilds += 1
        self._scene_revision += 1
        self._content_revision = int(getattr(self, "_content_revision", 0)) + 1
        self._stats = RenderStats(
            draws=len(draws),
            items=len(self._items),
            vertices=total_vertices,
            indices=total_indices,
            materials=len(self._material_entries),
            notes=notes,
        )

    def _draw_signature(self) -> Tuple[Any, ...]:
        """Content key of the draw list the current inputs would produce.

        One ``GpuGeometry`` is built once per (source geometry, transform) by
        ``GeometryCache.upload`` and never rewritten, so the identity of the entry
        plus the node and representation it is drawn for decides every field
        ``_rebuild_draws`` packs. The material side enters twice, as the revision
        and as the library's sync generation: a record's color, two sided flag and
        bind group come from the table, and the second counter also catches a
        ``MaterialLibrary.sync`` a caller ran without going through
        ``set_materials``, which is exactly when the old bind groups died.
        """
        key_items: List[Any] = [
            self._material_revision,
            int(getattr(self._materials, "sync_generation", 0)),
        ]
        for item in self._items:
            geo = getattr(item, "geo", None)
            representation_index = getattr(item, "representation_index", None)
            if representation_index is None and geo is not None:
                representation_index = getattr(geo, "representation_index", -1)
            try:
                node = int(getattr(item, "node", -1))
                representation_index = -1 if representation_index is None else int(representation_index)
            except (TypeError, ValueError):
                node = -1
                representation_index = -1
            key_items.append((id(geo), node, representation_index))
        return tuple(key_items)

    def _release_draw_groups(self) -> None:
        """Retire the draw records the renderer is about to replace.

        The params bind groups are not released here any more (contract 10.32):
        they are cached per slice offset in ``_params_groups`` and shared by every
        record that reads the same slice of the same buffer, so a rebuild of an
        unchanged selection recycles them. ``_params_bind_group`` retires the whole
        cache the moment ``_params_buffer`` changes identity, which is the only
        event that makes a cached group wrong. Releasing them here would also free
        groups the frames still queued for the device had already bound.
        """
        for draw in self._draws:
            # The compute job wraps the same groups, so it goes with the record.
            # Leaving it behind is how a later frame would bind a stale group.
            draw.voxel_job = None
            draw.voxel_fallback = False
        if self._raster is not None:
            self._raster.invalidate_jobs()
        self._draws = []

    def _params_bind_group(self, offset: int) -> Any:
        """Bind group for one ``DRAW_PARAMS_SIZE`` slice, created at most once.

        The offset addresses a slice of ``_params_buffer``, so a cached group is
        right for as long as that is the buffer the renderer writes its records
        into. Growth replaces the buffer (``_rebuild_draws`` retires the old one),
        and the first lookup after that drops the cache before re-creating, so no
        group is ever reused against a different allocation.
        """
        if self._params_group_owner is not self._params_buffer:
            self._release_params_groups()
        key = int(offset)
        group = self._params_groups.get(key)
        if group is None:
            group = self._device.create_bind_group(
                label="atree-draw-group-%d" % key,
                layout=self._draw_layout,
                entries=[
                    {
                        "binding": 0,
                        "resource": {
                            "buffer": self._params_buffer,
                            "offset": key,
                            "size": DRAW_PARAMS_SIZE,
                        },
                    }
                ],
            )
            self._params_groups[key] = group
            self._params_group_owner = self._params_buffer
            self._params_group_creates += 1
        return group

    def _release_params_groups(self) -> None:
        """Drop every cached params bind group. Idempotent."""
        groups = self._params_groups
        self._params_groups = {}
        self._params_group_owner = None
        for group in groups.values():
            try:
                group._release()
            except Exception:
                pass

    # -- rendering ----------------------------------------------------------

    def render(self) -> float:
        """Draw the current scene and return CPU milliseconds.

        Uses the view handed over by ``attach_target`` while it is valid,
        otherwise the internal offscreen target that ``read_pixels`` downloads.
        A view the canvas destroyed underneath the renderer is dropped and the
        frame is redrawn into the internal target, so ``render`` either draws or
        raises for a reason that is not a dangling attachment.
        """
        view, width, height = self._active_target()
        attached = self._attached is not None
        try:
            return self._render(view, width, height)
        except Exception as exc:
            if not attached:
                raise
            self._note(
                "attached target failed (%s), using the internal target"
                % sanitize(str(exc))
            )
            self.detach_target()
            self._ensure_targets()
            return self._render(self._color_view, self._width, self._height)

    def render_to_canvas(self, canvas: Any) -> float:
        """Draw into a rendercanvas wgpu backbuffer.

        Call this from the canvas draw handler; rendercanvas presents the
        texture itself once the handler returns, which is what keeps the last
        frame on screen while the camera is idle.
        """
        context = canvas.get_wgpu_context()
        config = context.get_configuration()
        if config is None:
            raise RuntimeError(
                "canvas wgpu context must be configured before render_to_canvas"
            )
        texture = context.get_current_texture()
        width, height = texture.width, texture.height
        fmt = str(texture.format)
        if fmt != self._sample_format:
            self.set_target_format(fmt)
        return self._render(texture.create_view(), width, height)

    # -- externally owned target (contract 9.2) ------------------------------

    def attach_target(self, view: Any, width: int, height: int,
                      pixel_format: str = "") -> None:
        """Remember a canvas view so ``render()`` can draw into it.

        The renderer keeps no GPU resource of its own for the attachment: only the
        view object and its size. ``detach_target`` drops the reference, which is
        what must happen before the canvas destroys the swapchain texture, and
        ``_render`` re-validates the cached view on every frame so a stale one can
        never be submitted.

        A destroyed wgpu view is not recoverable from Python: handing one to
        ``queue.submit`` aborts inside wgpu-native, so liveness is tracked here
        instead. ``mark_target_destroyed`` records that the caller took the
        texture back, and ``_active_target`` refuses to use a view marked that way.
        """
        if view is None:
            raise ValueError("attach_target needs a texture view")
        width = max(1, int(width))
        height = max(1, int(height))
        fmt = str(pixel_format or "")
        if fmt and fmt != self._sample_format:
            self.set_target_format(fmt)
        self._width, self._height = width, height
        entry = {"view": view, "width": width, "height": height,
                 "format": fmt or self._sample_format}
        if _same_object(self._destroyed_ref, view):
            # The caller handed back a view it had already announced as destroyed.
            # It stays dead as far as this renderer is concerned, so _active_target
            # falls back instead of submitting it and aborting the process.
            entry["destroyed"] = True
        self._attached = entry
        self._detached_ref = None
        self._ensure_targets()
        return None

    def detach_target(self) -> None:
        """Drop the attached canvas view and fall back to the internal target."""
        if self._attached is not None:
            # Only a weak reference is kept: the acceptance rule is that a detached
            # view may not stay alive because the renderer cached it.
            self._detached_ref = _weak_or_none(self._attached.get("view"))
        self._attached = None
        return None

    def mark_target_destroyed(self) -> None:
        """Record that the caller destroyed the texture behind the attached view.

        wgpu-native aborts the process when a submit references a destroyed
        texture, and a Python exception handler cannot catch that, so the renderer
        keeps its own liveness flag rather than probing the view. A canvas close
        or swapchain rebuild should call this, or ``detach_target`` when the whole
        surface goes away. The next ``render`` drops the entry and draws into the
        internal target instead.

        The mark is recorded against the view object, not only against the current
        entry, so it holds in either call order. The canvas teardown detaches first
        and marks afterwards, and a flag kept purely on ``_attached`` was a no-op in
        exactly that order: the entry was already gone, so a later submit of the dead
        view was never stopped.
        """
        view = None
        if self._attached is not None:
            self._attached["destroyed"] = True
            view = self._attached.get("view")
        if view is None and self._detached_ref is not None:
            view = self._detached_ref()
        if view is not None:
            self._destroyed_ref = _weak_or_none(view)
        return None

    @property
    def target_attached(self) -> bool:
        return self._attached is not None

    def _active_target(self):
        """Return ``(view, width, height)`` for the next frame.

        An attached view is only usable while the canvas is alive, so the entry is
        validated here rather than trusted: a swapchain that was resized or
        destroyed underneath us yields ``None`` and the internal target takes over.
        """
        attached = self._attached
        if attached is None:
            self._ensure_targets()
            return self._color_view, self._width, self._height
        try:
            view = attached["view"]
            if attached.get("destroyed") or _same_object(self._destroyed_ref, view):
                raise RuntimeError("attached target was marked destroyed")
            width = int(attached["width"])
            height = int(attached["height"])
            if view is None:
                raise RuntimeError("attached view is None")
            self._ensure_targets()
            return view, width, height
        except Exception as exc:
            self._note("attached target unusable (%s), using the internal target" % sanitize(str(exc)))
            # Keep the weak reference so a mark_target_destroyed that follows this
            # still names the view that failed, exactly like the detach path.
            self._detached_ref = _weak_or_none(attached.get("view"))
            self._attached = None
            self._ensure_targets()
            return self._color_view, self._width, self._height

    def render_to_view(self, view: Any, width: int, height: int, format: str = "") -> float:
        """Draw once into an external texture view (a canvas backbuffer).

        Per frame spelling of ``attach_target`` for callers written against phase
        one. It leaves no reference behind, which is exactly what a caller does not
        want when the canvas owns the swapchain.
        """
        if format:
            self.set_target_format(format)
        return self._render(view, int(width), int(height))

    # -- debug overlay -----------------------------------------------------------

    def set_debug_layers(self, layers: Any) -> None:
        """Turn overlay layers on and off; unknown names are ignored.

        Two accepted forms, because two kinds of caller exist:

        * a mapping ``{name: bool}`` patches the listed flags and leaves the other
          layers as they are, which is what a checkbox does;
        * an iterable of names is the complete enabled set, so every other layer is
          switched off. ``set_debug_layers([])`` therefore clears the overlay, which
          is what the CLI ``debug a b`` form needs. ``None`` clears it too: no names
          means no layers, which is what a detached UI state hands in.

        Only the names listed by ``channels.debug_layers()`` are stored so a typo
        cannot silently disable the whole overlay.

        Callable before the first frame: no overlay object is created and no buffer
        is written here, the flags are stored and the overlay is built by the first
        frame that actually needs it. ``stats()["overlay"]`` still reports the flags
        through ``idle_stats`` so a UI can paint its checkboxes immediately.
        """
        if layers is None:
            layers = ()
        known = list(channels_module.DEBUG_LAYER_NAMES)
        if isinstance(layers, dict):
            for name, value in layers.items():
                key = str(name).strip().lower()
                if key in self._debug_layers:
                    self._debug_layers[key] = bool(value)
        else:
            enabled = set(str(name).strip().lower() for name in layers)
            for key in known:
                self._debug_layers[key] = key in enabled
        self._sync_overlay()
        return None

    def debug_layers(self) -> Dict[str, bool]:
        """Return ``{layer_name: enabled}`` for every known layer."""
        return {name: bool(self._debug_layers.get(name)) for name in channels_module.DEBUG_LAYER_NAMES}

    def _sync_overlay(self) -> None:
        """Forward the layer flags and mark the overlay content stale.

        The overlay object itself is created on the first frame that needs it, so a
        UI that never enables a layer never pays for a pipeline. The flags are
        pushed even when everything is off: an overlay that was active and is now
        switched off has to stop drawing, which is the other half of the
        ``set_debug_layers`` semantics.
        """
        self._overlay_dirty = True
        if self._overlay is not None:
            self._overlay.set_layers(self._debug_layers)

    def set_debug_source(self, source: Any) -> None:
        """Attach the node table the ``bvh_box``/``lod_sphere``/``mip_label`` read.

        Accepts anything ``debug_overlay.nodes_of`` understands: a core
        ``Resource``, its ``.nodes`` structured array, or a plain dict of columns.
        ``None`` clears it. The draw list layers (``representation_bounds``,
        ``selection_hull``, ``voxel_grid_hint``) work without it; the node layers
        record a note in ``stats()["overlay"]["notes"]`` instead of guessing.
        """
        self._debug_source = source
        self._overlay_dirty = True

    def debug_source(self) -> Any:
        return self._debug_source

    def set_debug_selection(self, nodes: Any) -> None:
        """Record which node ids the UI selects, for the selection aware layers.

        ``selection_hull`` hulls those nodes and ``mip_label`` draws their text in
        the accent. The renderer owns no selection model of its own: contract 5
        keeps it in the UI, which forwards its ``selected_nodes`` list here. An
        empty list clears it, and anything that is not an integer is dropped. The
        same node ids feed the ``selection_hull``/``mip_label`` overlay layers and,
        when the switch is on, the selection highlight pass (see
        :meth:`set_selection_highlight`).
        """
        kept: List[int] = []
        for value in nodes or ():
            try:
                kept.append(int(value))
            except (TypeError, ValueError):
                continue
        self._debug_selection = kept
        self._overlay_dirty = True

    def debug_selection(self) -> List[int]:
        return list(self._debug_selection)

    def set_selection_highlight(self, enabled: bool) -> bool:
        """Switch the over-geometry tint on the selected representations.

        The tint is drawn by a second pass (``_encode_highlight``) after the main
        geometry: depth compare forced, depth write off, the accent colour at
        ``channels.HIGHLIGHT_ALPHA``, so the selected node's own representation is
        dyed even where other geometry occludes it. Reading no depth is also what lets
        several surfaces of that one node reach a single pixel -- the CPU expanded voxel
        boxes along a ray, a two sided material's front and back face -- so the tint
        pipeline marks each pixel it reaches in the stencil plane of the frame's
        depth attachment and every later surface landing on that pixel fails the test
        and is dropped. One layer per pixel however thick the node is along the ray,
        which is what makes the washed region read even instead of brightening where the
        geometry stacks. The switch stores the normalized
        bool and moves ``_scene_revision`` when the value actually moves, so the
        ``read_pixels`` memo cannot serve a copy of a target drawn under the other setting;
        it never rebuilds the draw records, because it changes only what the frame encodes.
        Re-issuing the value already in effect changes nothing the GPU would draw, so it
        claims no revision: the controller replays this switch on every frame push, and a
        bump per push would read to the ARP pipeline as the scene moving and drop its TAA
        history, Hi-Z pyramid and shadow map on a still viewport. Returns the value now in
        effect.
        """
        flag = bool(enabled)
        if flag == bool(self._selection_highlight_enabled):
            return self._selection_highlight_enabled
        self._selection_highlight_enabled = flag
        self._scene_revision += 1
        self._content_revision = int(getattr(self, "_content_revision", 0)) + 1
        return self._selection_highlight_enabled

    def selection_highlight_enabled(self) -> bool:
        return bool(self._selection_highlight_enabled)

    def selection_highlight_state(self) -> Dict[str, Any]:
        """Switch plus the last frame's highlight-pass counts.

        ``records`` is the number of draw records the pass scanned (0 when it did
        not run), ``matched`` those whose node id is selected, ``skipped`` the
        matched records dropped because their buffers are gone (the same
        ``_buffer_unusable`` test ``_encode_draws`` applies, renderer keeps it
        because naming a destroyed buffer aborts the process in the submit). The
        counts are frame claims: a frame that did not run the pass reports zeros.
        """
        return {
            "enabled": bool(self._selection_highlight_enabled),
            "records": int(self._highlight_records),
            "matched": int(self._highlight_matched),
            "skipped": int(self._highlight_skipped),
        }

    def _ensure_overlay(self) -> Any:
        """Create the overlay on first use, with the active target format."""
        if self._overlay is None:
            from .debug_overlay import DebugOverlay

            self._overlay = DebugOverlay(
                self._device,
                self._queue,
                self._sample_format,
                self._depth_format,
                self._frame_layout,
                # Pinned to 1 because the overlay is only ever recorded in the
                # post-resolve pass, even on an MSAA frame -- text drawn into a 4x
                # attachment would lose its edges to the resolve. wgpu validates the
                # pipeline count against the pass, so the number here and the pass
                # in ``_render`` cannot drift apart independently.
                sample_count=1,
            )
            self._overlay.set_layers(self._debug_layers)
        return self._overlay

    def _refresh_overlay(self) -> None:
        """Rebuild the overlay vertex content from the current renderer state."""
        overlay = self._ensure_overlay()
        try:
            atlas = overlay.atlas_metrics()
            lines, labels, notes = debug_overlay_module.build_scene(
                self._debug_layers,
                self._draws,
                source=self._debug_source,
                channel=self._channel,
                mip=self._mip,
                backend=self._voxel_backend,
                atlas_size=atlas[:2],
                cell=atlas[2:],
                world_aabb=world_aabb,
                selection=self._debug_selection,
            )
            overlay.set_content(lines, labels, notes)
        except Exception as exc:
            self._note("debug overlay unavailable (%s)" % sanitize(str(exc)))
            self._overlay_dirty = False
            return
        self._overlay_dirty = False

    def _dispose_overlay(self) -> None:
        """Release the overlay. Called on teardown and on a target format switch."""
        overlay = self._overlay
        self._overlay = None
        self._overlay_dirty = True
        if overlay is not None:
            try:
                overlay.dispose()
            except Exception:
                pass

    # -- voxel backend -------------------------------------------------------

    def set_voxel_backend(self, backend: str) -> None:
        """Select "hardware" or "compute" for voxel representations.

        The compute raster is created on first use at the current target size and
        follows every later ``resize``. A device that cannot build it keeps the
        previous backend and records why in ``stats()["notes"]``, so the UI can
        show the option as unavailable instead of crashing on the next frame.

        Callable before the first frame and before any camera, item list or target:
        the raster needs only the device and the bind group layouts the constructor
        created, and the uniform update is deferred like every other setter. The
        requested backend is what ``voxel_backend()`` reports once it is accepted.
        """
        name = str(backend).strip().lower()
        accepted = list(channels_module.voxel_backends())
        if name not in accepted:
            raise ValueError(
                "unknown voxel backend %r, expected one of: %s" % (backend, ", ".join(accepted))
            )
        if name == self._voxel_backend:
            return
        if name == "compute":
            try:
                self._ensure_raster()
            except Exception as exc:
                self._note("compute voxel backend unavailable (%s)" % sanitize(str(exc)))
                raise RuntimeError(
                    "compute voxel backend is unavailable: %s" % sanitize(str(exc))
                ) from exc
        self._voxel_backend = name
        # The status block of mip_label spells the active backend, so the glyph
        # vertices change even though no box moved.
        self._overlay_dirty = True
        return None

    def voxel_backend(self) -> str:
        return self._voxel_backend

    # -- voxel granularity ---------------------------------------------------

    def set_voxel_granularity(self, unit: str) -> None:
        """Select "voxel" or "voxel_brick" for what one drawn box stands for.

        The renderer holds the name so its own report and the CLI's frame reply can say
        what was drawn; the buffers come from ``geometry_cache.upload``, which takes the
        same string and keys its LRU by it, so a switch is an upload of the other shape
        rather than an edit of this one. Both names are always accepted: each is
        arithmetic over data the decoder already unpacks -- no device feature, no
        pipeline, no texture.

        Callable before the first frame like every other setter. No overlay state is
        invalidated, because nothing the overlay draws depends on the unit: 10.67 rules
        that ``voxel_grid_hint`` keeps the file's own cell pitch whatever a box stands
        for, and the status block does not name the granularity.
        """
        name = str(unit or "").strip().lower()
        accepted = list(channels_module.VOXEL_GRANULARITY_NAMES)
        if name not in accepted:
            raise ValueError(
                "unknown voxel granularity %r, expected one of: %s"
                % (unit, ", ".join(accepted))
            )
        if name == self._voxel_granularity:
            return
        self._voxel_granularity = name
        return None

    def voxel_granularity(self) -> str:
        return self._voxel_granularity

    def _ensure_raster(self):
        """Build the compute raster for the current size, or return the cached one."""
        raster = self._raster
        if raster is not None:
            if (raster.width, raster.height) != (self._width, self._height):
                raster.resize(self._width, self._height)
            # The resolve draws inside pass A, so its pipeline must name pass A's
            # count; the setter is a no-op when the count already agrees, which is
            # every steady frame, and it covers the frame where a late MSAA fallback
            # moved the count under a raster that was built at 4.
            raster.set_sample_count(self._msaa_samples)
            return raster
        from atreeviewer.render.voxel_compute import VoxelComputeRaster

        raster = VoxelComputeRaster(
            self._device,
            frame_layout=self._frame_layout,
            draw_layout=self._draw_layout,
            material_layout=self._materials.bind_group_layout,
            color_format=self._sample_format,
            depth_format=self._depth_format,
            width=self._width,
            height=self._height,
            sample_count=self._msaa_samples,
        )
        self._raster = raster
        return raster

    def _voxel_jobs(self):
        """Collect one job per voxel range, then frustum cull it.

        ``select`` is what records the per frame counts, so it always runs, even
        when the camera is degenerate; ``planes`` is ``None`` in that case and
        nothing is dropped. A job is one material range of one representation, mirroring
        the hardware path record for record.

        A range the raster will not take is marked ``voxel_fallback`` rather than
        dropped. ``job_for`` answers ``None`` for a destroyed record buffer, an empty
        range, a range that runs past its buffer and a draw with no packed rows, and
        its own docstring promises a reported fallback: leaving the record out of the
        job list is not a fallback, because the resolve replaces every voxel draw once
        any job survives, so the representation would render in neither path.

        The box the cull works on is the hull of the boxes being drawn, not the representation's
        stored bounds: a brick stands proud of the centre it was counted from by half its
        own extent, and a margin of half a cell does not cover that. See
        :func:`voxel_cull_bounds`.

        That box is also the same box every frame. A draw record copies the bounds, the drawn
        hull, the voxel pitch and the model matrix when it is built and nothing in the renderer
        writes them again, so the record caches what the cull asked for together with the two
        absence judgements that fed it; the batched transform below still runs per frame because
        the camera is what changes. Measured on asset D at 1280x720, LOD0 only, 292 voxel records,
        one process alternating the two arms and forcing the cache cold on one side: 4.728 ms a
        call down to 0.658 ms, which is 5.262 ms of host encode down to 1.400 ms. The box stack,
        the usable mask, the job count and the kept count came out bit identical between the two
        arms, which is what the cache's claim to sameness rests on: none of the four cached values
        depends on anything a frame can change.
        """
        raster = self._raster
        if raster is None:
            return []
        planes = frustum_planes_for(self._camera)
        jobs = []
        picked = []
        wanted = 0
        for draw in self._draws:
            if not draw.voxel:
                continue
            wanted += 1
            job = raster.job_for(draw)
            draw.voxel_fallback = job is None
            if job is None:
                continue
            jobs.append(job)
            picked.append(draw)
        if wanted and not jobs:
            # No range could even build a job, which is not the same as every range
            # being culled. ``[]`` must still resolve, so the frame publishes "nothing
            # is visible" rather than last frame's cells; ``None`` here hands the ranges
            # back to the hardware pipeline, which can draw them, and says why.
            #
            # Frame scope, not runtime scope: the sentence names ``this frame``, and a
            # session list would keep claiming the hardware path after a later frame put
            # the compute pass back to work. The count is the frame's too, so it stays in
            # the text rather than in a list that grows one entry per camera notch.
            self._note_frame(
                "compute pass built no job for %d voxel ranges, so this frame draws "
                "them through the hardware pipeline" % wanted
            )
            return None
        # One batched box pass for the frame rather than a corner expansion per
        # representation: the cull has to cost far less than the dispatch it protects.
        cull = []
        blind = 0
        cull_absent = []
        bounds_absent = []
        for draw in picked:
            cache = draw.cull_cache
            if cache is None:
                hull = draw.box_bounds
                box = voxel_cull_bounds(draw.bounds, draw.voxel_size, drawn=hull)
                cache = (
                    box,
                    _box_is_absent(box),
                    _box_is_absent(draw.bounds),
                    # A brick draw with no drawn hull falls back to the centre span grown by
                    # half a cell, and a brick reaches further than that, so the cull may drop
                    # boxes that are on screen. Say so instead of being quiet about the one
                    # case that margin was not derived for.
                    (hull is None or _box_is_absent(hull))
                    and draw.voxel_unit != "voxel",
                )
                draw.cull_cache = cache
            cull.append(cache[0])
            cull_absent.append(cache[1])
            bounds_absent.append(cache[2])
            blind += cache[3]
        if blind:
            # Fixed text for the same reason as the fallback note below: this list
            # deduplicates by sentence, and a count in it costs a line per change.
            self._note(
                "voxel cull fell back to a half cell margin on a brick draw, whose boxes "
                "reach past it, so a representation may be culled while still on screen"
            )
        boxes, usable = world_aabbs(cull, [draw.model for draw in picked],
                                    absent=cull_absent)
        # The margin must not buy an absent box a small one: ``world_aabbs`` cannot see
        # the difference any more once the row is padded, so re-apply the judgement to
        # the entry the draw actually carries.
        usable = usable & ~np.asarray(bounds_absent, bool)
        return raster.select(jobs, boxes, planes, usable,
                             view=eye_plane_for(self._camera))

    def _encode_voxel_compute(self, encoder, width, height):
        """Record the compute passes.

        Returns the jobs that survived culling, or ``None`` when this frame has no
        voxel pass at all: no voxel representation, no raster could be built, or no range
        could build a job. The caller must not draw the resolve in that case, and
        must fall back to the hardware pipeline, because the cell buffers then hold
        an older frame.

        An empty job list is a different answer from ``None`` and stays one: the
        resolve does run, publishes nothing, and every record the raster refused keeps
        its hardware draw through ``voxel_fallback``.
        """
        if not any(bool(d.voxel) for d in self._draws):
            return None
        try:
            raster = self._ensure_raster()
        except Exception as exc:
            self._note("compute raster unavailable (%s), drawing hardware" % sanitize(str(exc)))
            self._voxel_backend = "hardware"
            return None
        if (raster.width, raster.height) != (int(width), int(height)):
            raster.resize(int(width), int(height))
        jobs = self._voxel_jobs()
        refused = sum(1 for draw in self._draws if draw.voxel and draw.voxel_fallback)
        if refused:
            # Fixed text, and frame text: the per frame count belongs to the stats line
            # (``voxel_fallbacks``), while the sentence describes only the frame being
            # recorded, so it is put down again by the next one.
            self._note_frame("voxel ranges the compute raster refused drew hardware")
            self._voxel_fallback_ranges = refused
        if jobs is None:
            # ``_voxel_jobs`` named the reason already: no voxel range could build a
            # job, which is not the same claim as "the camera culled them all". The
            # caller keeps the hardware pipeline, and nothing reads the cells this
            # frame, so the stale contents cannot reach a pixel.
            return None
        # Clearing and finalizing happen even with zero visible jobs. Skipping the
        # reset would leave last frame's cells in the buffer, and a fully culled
        # frame would then resolve a stale image; the zero instance indirect draw
        # is the intended way to publish "nothing was rasterized", not an early
        # return that leaves the arguments of the previous frame in place.
        raster.begin_frame(encoder)
        # ``begin_frame`` settled whatever counter reads were in flight. If the last one
        # found a frame that took voxel jobs and published no colour, the compute path is
        # not trusted with those pixels this frame either: ``_render`` reads this flag and
        # keeps the whole frame on the hardware pipeline while the arm stands.
        self._voxel_witness_arm = bool(raster.witness_zero)
        if self._voxel_witness_arm and jobs:
            self._voxel_witness_fallbacks = len(jobs)
            # Fixed text, like the refused-range note: the numbers belong to the stats.
            self._note("voxel ranges the coverage witness found unwritten drew hardware")
        if jobs:
            raster.encode_raster(encoder, jobs, self._frame_group)
        raster.encode_finalize(encoder)
        raster.encode_witness(encoder, jobs or [])
        return jobs

    def _note(self, text: str) -> None:
        """Record a session level note, deduplicated and capped.

        Separate from ``RenderStats.notes``: that one is rebuilt by every
        ``set_items`` call, while these describe device level events that have to
        stay visible for the whole session.

        Scope is the only reason this list may be read long after the frame that
        wrote it, so it takes only sentences that stay true: a backend that was
        refused, a target that died, a pipeline that cannot be built. A sentence
        about one frame belongs in :meth:`_note_frame`, because a session list
        keeps saying "this frame" after the frame it meant is gone -- which is the
        reading contract 10.71 exists to forbid.
        """
        notes = self._runtime_notes
        if text not in notes and len(notes) < channels_module.NOTE_LIMIT:
            notes.append(text)

    def _note_frame(self, text: str) -> None:
        """Record a note about the frame being assembled right now.

        Read through ``fidelity_notes()["frame"]`` and ``stats()["notes"]``, and
        dropped by the next ``_render`` whether or not the condition returns: a
        frame that took the hardware path says so, and the frame after it that did
        not says nothing.
        """
        if text not in self._frame_notes:
            self._frame_notes.append(text)

    def _encode_draws(self, render_pass: Any, resolve: bool) -> int:
        """Record every geometry draw of one frame; return the records it skipped.

        Bind state elision.  Two material runs of one representation share the pipeline, the
        frame group and both vertex buffers, and differ only in the draw params slice
        and the material group, so repeating those calls cannot have changed anything.
        Every ``render_pass`` call is a Python to Rust transition, and the phase 7
        measurement says what that costs: two runs of 40 interleaved frames at 960x600
        over every sixth representation of the shipped asset D (98 records against 49 for a
        pixel identical frame) put the repeated binds at 25 to 26 percent of the per frame
        encode cost -- median encode 1.13 ms raw against 0.85 ms elided, and 0.76 against
        0.56 -- and the marginal CPU price of one extra draw at 6.5 to 9.3 microseconds
        raw against 4.2 to 5.0 microseconds elided.  The readback median, the only queue
        completion number this binding can get, moved by under two percent either way, so
        all of it is host side.  That is why the contract 10.12 material split stays
        affordable: the runs themselves are already minimal (one per material change,
        never one per brick), so the only lever left is the state around them.  A pipeline
        change does not reset bind groups or vertex buffers in WebGPU, so no invalidation
        is needed; the identity of the bound object is the whole test.  Binding slot 0 is
        seeded from the background pass that ``_render`` records immediately before this
        call, and only when that pass is enabled: with the background off nothing is bound
        yet, so the first draw binds the frame group itself.

        Kept as its own method because the guarantee is about the *call sequence*, which
        a timing assertion on shared hardware cannot pin down: ``tests`` drives it with a
        recording pass and counts the calls exactly.
        """
        bound_pipeline = None
        bound_frame = self._frame_group if self._background_enabled else None
        bound_params = None
        bound_material = None
        bound_vertex = None
        bound_index = None
        released = 0
        for draw in self._draws:
            if resolve and draw.voxel and not draw.voxel_fallback:
                # Replaced by the cell resolve. A record the raster refused is not
                # replaced by anything, so it keeps its hardware draw, and neither does
                # any record while the coverage witness says the last sampled frame wrote
                # no colour at all -- that case arrives as ``resolve`` already false, since
                # the resolve is the thing the witness disowned.
                #
                # The trade is per range, and the rasterizer's own rejects are per voxel,
                # so the two do not line up: a box ``setup_voxel`` declines -- one that
                # reaches the eye, or one with no extent -- is skipped here as well, and
                # lands in neither picture. That is the asymmetry ``VoxelComputeRaster
                # .select`` counts and names in its note, and the reason that note may not
                # claim the hardware path picks the boxes up.
                continue
            vertex_buffer = draw.vertex_buffer
            index_buffer = draw.index_buffer
            if _buffer_unusable(vertex_buffer) or _buffer_unusable(index_buffer):
                # The record names buffers that no longer exist: never uploaded, or
                # destroyed by a ``GeometryCache.release`` after the record was built.
                # Naming a destroyed buffer to the device is not a recoverable error --
                # wgpu aborts the process inside ``wgpuQueueSubmit`` with a Rust panic
                # and no Python exception, measured in phase 7 by the regression test
                # that first reached this case -- so the record is dropped here and the
                # loss is named once instead of silently shrinking the frame
                # (contract 10.3).
                released += 1
                continue
            shader = "voxel" if draw.voxel else "mesh"
            try:
                pipeline = self._pipeline(shader, self._sample_format, draw.two_sided)
            except ShaderCompileError as exc:
                if not draw.voxel:
                    raise
                # Dropping a voxel draw is the documented degradation (a device that
                # cannot compile the voxel pipeline still shows the mesh tree), but it
                # has to leave a trace: without the note the frame just looks empty.
                self._note("voxel pipeline unavailable (%s), skipping voxel draws"
                           % sanitize(str(exc)))
                continue
            if pipeline is not bound_pipeline:
                render_pass.set_pipeline(pipeline)
                bound_pipeline = pipeline
            if bound_frame is not self._frame_group:
                render_pass.set_bind_group(0, self._frame_group)
                bound_frame = self._frame_group
            if draw.params_group is not bound_params:
                render_pass.set_bind_group(1, draw.params_group)
                bound_params = draw.params_group
            if draw.material_group is not bound_material:
                render_pass.set_bind_group(2, draw.material_group)
                bound_material = draw.material_group
            if vertex_buffer is not bound_vertex:
                render_pass.set_vertex_buffer(0, vertex_buffer)
                bound_vertex = vertex_buffer
            if index_buffer is not bound_index:
                render_pass.set_index_buffer(index_buffer, "uint32", 0)
                bound_index = index_buffer
            render_pass.draw_indexed(
                draw.index_count,
                instance_count=1,
                first_index=draw.first_index,
                base_vertex=0,
            )
        if released:
            # ``are not in this frame`` is a frame claim: the count moves with the draw
            # set, and a session list would keep naming records the cache no longer holds
            # after a rebuild put real buffers back under them.
            self._note_frame(
                "geometry released by the caller: %d draw records have no buffers "
                "and are not in this frame" % released
            )
        return released

    def _encode_highlight(self, render_pass: Any) -> int:
        """Record the selection tint pass; return the draws it issued.

        On an MSAA frame the caller hands in the post-resolve pass, never the
        multisampled one: the stencil plane marks single-sample pixels there, so
        the one-layer invariant this pass exists for cannot be blurred by the
        resolve. The pipeline is built at count 1 for the same reason.

        Same bind-state elision as ``_encode_draws`` (see its docstring for what the
        elision is worth), narrowed to the records whose node id is selected and on
        the ``highlight`` pipeline whose depth comparison is forced -- the point of the
        pass is to tint the selected representation even where geometry occludes it.

        Three deliberate differences from the main loop. Slot 0 starts unbound: the
        background triangle that lets ``_encode_draws`` seed it is not the last thing
        this pass follows, the voxel resolve is, and that draw leaves its own bind group
        in the slot. There is no voxel/resolve skip:
        the compute backend drew the voxel boxes into the cell resolve, and the tint
        still has to reach them, so a voxel record is redrawn here as its CPU expanded
        triangles regardless of what the resolve replaced. The ``_buffer_unusable``
        test is *not* optional: naming a destroyed buffer aborts the process inside
        ``wgpuQueueSubmit`` with a Rust panic and no Python exception (measured in
        phase 7, recorded at the branch in ``_encode_draws``), so a matched record
        whose geometry the caller released is dropped and counted in ``skipped``.

        The three counts, and why a compile refusal stops the pass: see
        ``selection_highlight_state``. A frame that never calls this method keeps the
        zeros ``_render`` wrote, so the counts stay frame claims.
        """
        selected = set(int(node) for node in self._debug_selection)
        # WebGPU opens a render pass with the reference at 0, so this restates the value
        # the cleared plane and the ``equal`` test are written against instead of leaning
        # on an initial state the pass inherited.
        render_pass.set_stencil_reference(0)
        bound_pipeline = None
        # Unseeded for the reason the docstring gives: the resolve owns slot 0 here.
        bound_frame = None
        bound_params = None
        bound_material = None
        bound_vertex = None
        bound_index = None
        records = len(self._draws)
        matched = 0
        skipped = 0
        drawn = 0
        for draw in self._draws:
            if int(draw.node) not in selected:
                continue
            matched += 1
            vertex_buffer = draw.vertex_buffer
            index_buffer = draw.index_buffer
            if _buffer_unusable(vertex_buffer) or _buffer_unusable(index_buffer):
                # The hard requirement above: this record's buffers are destroyed,
                # and the main pass already counted and named that loss this frame.
                skipped += 1
                continue
            try:
                # Pinned to 1, not the default count: this pass binds in the resolved
                # single-sample pass even when the frame runs 4x geometry.
                pipeline = self._pipeline("highlight", self._sample_format,
                                          draw.two_sided, 1)
            except ShaderCompileError as exc:
                # The pipelines are built in the constructor, so this only fires on a
                # lazily rebuilt format switch; the frame continues untinted and the
                # reason is a session fact, not a frame one.
                self._note("highlight pipeline unavailable (%s), skipping selection "
                           "highlight draws" % sanitize(str(exc)))
                break
            if pipeline is not bound_pipeline:
                render_pass.set_pipeline(pipeline)
                bound_pipeline = pipeline
            if bound_frame is not self._frame_group:
                render_pass.set_bind_group(0, self._frame_group)
                bound_frame = self._frame_group
            if draw.params_group is not bound_params:
                render_pass.set_bind_group(1, draw.params_group)
                bound_params = draw.params_group
            if draw.material_group is not bound_material:
                render_pass.set_bind_group(2, draw.material_group)
                bound_material = draw.material_group
            if vertex_buffer is not bound_vertex:
                render_pass.set_vertex_buffer(0, vertex_buffer)
                bound_vertex = vertex_buffer
            if index_buffer is not bound_index:
                render_pass.set_index_buffer(index_buffer, "uint32", 0)
                bound_index = index_buffer
            render_pass.draw_indexed(
                draw.index_count,
                instance_count=1,
                first_index=draw.first_index,
                base_vertex=0,
            )
            drawn += 1
        self._highlight_records = records
        self._highlight_matched = matched
        self._highlight_skipped = skipped
        return drawn

    # ------------------------------------------------------------------
    # ARP seam (SPEC 7.1, owner dev8)
    #
    # Everything below is a side path. The regular pipeline is reached from here in
    # exactly one direction -- an ARP frame that cannot run falls back to it -- and no
    # line of the shipped path reads a field this section owns while ``_arp_enabled``
    # is false, which is the property the byte identity proof measures.
    # ------------------------------------------------------------------

    def set_arp_enabled(self, enabled: bool) -> None:
        """Ask for the ARP side path, on or off.

        ``True`` hands every following frame to ``_render_arp``. ``False`` puts them back
        where they were: no field of the shipped path is written by this switch, no ARP
        resource is released by it, and a frame after the flip is produced by the same
        lines that ran before ARP existed. The revision bump is the one thing the switch
        owes, because ``read_pixels`` memoed the frame the target holds and that frame is
        now the wrong answer (SPEC 7.1).

        Switching is also a history event: whatever the pipeline had accumulated is
        dropped, so re-enabling cannot resurrect a picture of a different setup.
        """
        flag = bool(enabled)
        if flag == bool(self._arp_enabled):
            return
        self._arp_enabled = flag
        self._arp_convergence = 0
        self._arp_frame_notes = []
        if flag:
            self._arp_seen = True
        else:
            self._arp_report = None
            self._arp_stage_view = None
            self._reset_arp_history("arp was switched off")
        # Stated rather than inherited from ``_write_frame``: the switch changes which
        # encoder draws the frame without changing the frame uniform, so the repack below
        # is a no-op and the guard in ``_write_frame`` correctly refuses to move the
        # revision for it. The switch still owes one, per its own docstring.
        self._scene_revision += 1
        self._content_revision = int(getattr(self, "_content_revision", 0)) + 1
        self._write_frame()

    def arp_enabled(self) -> bool:
        """Whether the viewport branch is armed. Not whether it found a pipeline."""
        return bool(self._arp_enabled)

    def arp_state(self) -> Dict[str, Any]:
        """The ARP state the renderer was last given, empty when it never was given one."""
        return dict(self._arp_state or {})

    def set_arp_params(self, state: Dict[str, Any]) -> None:
        """Publish a whole ARP state, validated against the owner table.

        The state is stored complete (``params.normalize`` fills the keys a partial dict
        left out) so a readback can never report a half table. A state that equals the one
        already held changes nothing at all -- no revision, no note -- which is what keeps
        ``_push_to_renderer`` replaying the same params on every frame push free.

        Raises ``ValueError`` with a single line message for an unknown key or a value the
        table refuses; the caller's contract is apply then record, so a refusal here leaves
        the renderer on the state it was on.
        """
        module, reason = arp_params_module()
        if module is None:
            raise ValueError("arp parameters are unavailable (%s)" % reason)
        if not isinstance(state, dict):
            raise ValueError("arp state must be a dict, got %s" % type(state).__name__)
        new = module.normalize(state)
        old = self._arp_state
        if old is not None and new == old:
            return
        moved = tuple(module.changed(old, new)) if old is not None else ()
        self._arp_state = new
        self._apply_arp_light(new, module)
        structural = [name for name in moved if name in ARP_HISTORY_KEYS]
        if structural:
            self._reset_arp_history("%s changed" % ",".join(structural))
        self._write_frame()

    def set_arp_param(self, name: str, value: Any) -> None:
        """One key of ``set_arp_params``, for a caller that has no full state to hand."""
        module, reason = arp_params_module()
        if module is None:
            raise ValueError("arp parameters are unavailable (%s)" % reason)
        if not isinstance(name, str):
            # ``state[str(name)]`` used to be the write, so the renderer normalised an
            # object that only prints a key into that key's parameter.  The state door
            # refuses a non-text key and so does this one.
            raise ValueError("arp keys must be text, got %s" % type(name).__name__)
        state = dict(self._arp_state or module.defaults())
        state[name] = value
        self.set_arp_params(state)

    def _apply_arp_light(self, state: Dict[str, Any], module: Any) -> None:
        """Route ``light.dir``/``light.color``/``light.ambient`` into the frame uniform.

        The three keyword arguments are the reserved lanes 36..47 of the frozen 56 lane
        block; their defaults in ``pack_frame_uniform`` are the same numbers this table
        defaults to, so a session that never touched a light key gets ``{}`` here and a
        byte identical pack to the one it got before ARP. Nothing about the layout, the
        size or ``ABI_VERSION`` moves (SPEC 7.1).
        """
        kwargs: Dict[str, Any] = {}
        defaults = module.defaults()
        for key, argument in ARP_LIGHT_KWARGS.items():
            value = state.get(key)
            if value is None:
                continue
            try:
                triple = tuple(float(part) for part in value)
            except (TypeError, ValueError):
                raise ValueError("arp %s wants three numbers, got %r" % (key, value))
            if len(triple) != 3:
                raise ValueError("arp %s wants exactly three numbers, got %d"
                                 % (key, len(triple)))
            if triple == tuple(float(part) for part in defaults.get(key)):
                continue
            kwargs[argument] = triple
        self._arp_light = kwargs

    def _arp_light_kwargs(self) -> Dict[str, Any]:
        """The keyword set ``_write_frame`` adds to ``pack_frame_uniform``.

        Empty for every session that never set an ARP light parameter, which is the claim
        the parity suite pins: the same call, the same bytes, the same 224 block.
        """
        return dict(self._arp_light or {})

    def _reset_arp_history(self, reason: str) -> None:
        """Tell the pipeline to drop what it accumulated, and count the frames again."""
        self._arp_history_frames = 0
        self._arp_convergence = 0
        door = getattr(self._arp, "reset", None)
        if not callable(door):
            return
        try:
            door(sanitize(str(reason)))
        except Exception as exc:  # pragma: no cover - a stage that cannot throw here
            self._arp_frame_notes.append(
                "arp history could not be dropped (%s)" % sanitize(str(exc)))

    def convergence_frames_needed(self) -> int:
        """Frames the ARP picture still wants before it is settled, ``0`` when done.

        The owner of the number is dev6's pipeline, which knows how full its TAA history
        is; the seam's own count is the floor, so a pipeline that does not answer yet
        still gets pumped to ``ARP_CONVERGENCE_FRAMES`` by the viewport instead of being
        read back at one sample. Always ``0`` while ARP is off, which is what lets the
        viewport ask unconditionally.
        """
        if not self._arp_enabled:
            return 0
        needed = int(self._arp_convergence)
        door = getattr(self._arp, "convergence_frames_needed", None)
        if callable(door):
            try:
                needed = max(needed, int(door()))
            except Exception:
                pass
        return max(0, needed)

    def arp_convergence_budget(self) -> int:
        """How many frames one readback may wait for, with room for the switch frame."""
        return int(self._arp_convergence_target) + 4

    def _arp_converge(self, limit: Optional[int] = None) -> int:
        """Draw the frames an offscreen read still needs, and report how many that was.

        ``ui/viewport_tab.py`` rides the convergence out across the pump, but a screenshot
        and a test have no pump: reading between the first frame and the settled one would
        hand back a half accumulated picture. So ``read_pixels`` calls this before it keys
        its memo, and the frames land in the same internal target the copy reads. Returns
        immediately, without touching a counter, while ARP is off.
        """
        if not self._arp_enabled or self._disposed:
            return 0
        budget = int(self.arp_convergence_budget() if limit is None else limit)
        drawn = 0
        while drawn < budget and self.convergence_frames_needed() > 0:
            before = int(self._frames)
            self._render(self._color_view, self._width, self._height)
            drawn += 1
            if int(self._frames) == before:
                break
        return drawn

    def _arp_disclose_unconverged(self) -> int:
        """Say, where a caller can read it, that this readback took a short history.

        The counterpart of ``read_pixels(converge=False)``. Skipping the catch-up is the
        right call for a paint that has a pump and will fill the history on the following
        ticks, and the wrong call to leave unreported for anything that reads the number:
        a one sample frame and a thirty-two sample frame are the same bytes only to a
        caller that never looks at the accumulation. So the read counts up, and the ``arp``
        note lane gains one line naming how many frames are still wanted. The line is
        written once per frame rather than once per read because the lane is the frame's,
        and with ARP off neither the counter nor the lane moves at all.
        """
        if not self._arp_enabled or self._disposed:
            return 0
        wanted = int(self.convergence_frames_needed())
        if wanted <= 0:
            return 0
        self._arp_readback_unconverged = int(getattr(self, "_arp_readback_unconverged", 0)) + 1
        line = "arp readback took an unconverged picture: %d frame(s) still wanted" % wanted
        notes = getattr(self, "_arp_frame_notes", None)
        if isinstance(notes, list) and not any(
                str(n).startswith("arp readback took an unconverged") for n in notes):
            notes.append(line)
        return wanted

    def _ensure_arp(self) -> Any:
        """Build the ARP pipeline once, or say for good why it cannot be built.

        Nothing is created while ARP is off: ``_render`` only calls this from its ARP
        branch, so an ARP-off session allocates no texture, no pipeline and no bind group
        here and its ``stats()["gates"]`` counts stay where they were (SPEC 7.1).

        The first refusal is final for the session. That is the same policy the MSAA
        fallback uses -- retrying per frame would put a failing import or a failing texture
        creation inside every drag frame -- and the sentence it writes names the member
        that was missing, so the integration phase can read the gap out of ``stats``.
        """
        if self._arp is not None or self._arp_failed:
            return self._arp
        modules: Dict[str, Any] = {}
        for name, _wanted in ARP_REQUIRED_MEMBERS:
            try:
                modules[name] = __import__(
                    "atreeviewer.render.advrender." + name, fromlist=["x"])
            except Exception as exc:
                self._arp_failed = True
                self._arp_error = "advrender/%s.py is not available (%s)" % (
                    name, sanitize(str(exc)))
                self._note("arp is unavailable: " + self._arp_error)
                return None
        gaps: List[str] = []
        for name, wanted in ARP_REQUIRED_MEMBERS:
            module = modules[name]
            for entry in wanted:
                # An entry is one required member, or the several names one module answers the
                # same call under. Nothing in a row can certify another: the door's whole purpose
                # is to name what the seam would otherwise trip over mid-frame.
                options = (entry,) if isinstance(entry, str) else tuple(entry)
                if not any(callable(getattr(module, member, None)) for member in options):
                    gaps.append("advrender/%s.%s" % (name, " or ".join(options)))
        if gaps:
            self._arp_failed = True
            self._arp_error = "missing arp members: %s" % ", ".join(gaps)
            self._note("arp is unavailable: " + self._arp_error)
            return None
        # ``sources`` is the one module the table lets answer under either name, and the
        # first name in the tuple is the one the context field documents.
        sources = modules["sources"]
        modules["sources_build"] = (
            getattr(sources, "build_arp_draws", None) or getattr(sources, "build", None))
        pipeline_module = modules["pipeline"]
        target = getattr(pipeline_module, "ARP_CONVERGENCE_FRAMES", None)
        if target is not None:
            try:
                self._arp_convergence_target = max(1, int(target))
            except (TypeError, ValueError):
                pass
        owner = pipeline_module.AdvRenderPipeline
        try:
            try:
                pipeline = owner(self._device)
            except TypeError:
                # dev6 may take the adapter as well; the device is the only argument the
                # seam is entitled to assume, so the wider door is tried before ARP gives up.
                pipeline = owner(self._device, getattr(self._device, "adapter", None))
        except Exception as exc:
            self._arp_failed = True
            self._arp_error = "AdvRenderPipeline refused to build (%s)" % sanitize(str(exc))
            self._note("arp is unavailable: " + self._arp_error)
            return None
        self._arp_modules = modules
        factory = getattr(modules["sources"], "ArpSourceCache", None)
        # Without the cache every ARP frame restages its buffers from the CPU; the draw set
        # still builds, so the factory's absence costs traffic and not correctness.
        self._arp_source_cache = factory() if callable(factory) else None
        self._arp = pipeline
        self._arp_history_frames = 0
        self._register_arp_stages(pipeline)
        return pipeline

    def _register_arp_stages(self, pipeline: Any) -> None:
        """Hand ``advrender/stages.py``'s table to the pipeline, or say why there is none.

        Without a table every one of the eleven slots answers ``"no stage registered"``, and a
        frame that encodes nothing while reporting every pass as "available" is the worst
        picture this side pipeline can produce. The module is imported here rather than at
        module scope for the same reason the parameter table is: a tree without that file must
        still import the renderer. A group that cannot build costs one note and not the frame,
        which is SPEC 6.2's rule about one failing pass applied to the assembly itself.
        """
        try:
            stages_module = __import__(
                "atreeviewer.render.advrender.stages", fromlist=["x"])
            table = stages_module.build_stages(
                self._device, getattr(self._device, "adapter", None))
        except Exception as exc:
            self._arp_stage_notes = [
                "arp stage assembly is unavailable (%s)" % sanitize(str(exc))]
            return
        notes = list(table.notes())
        try:
            pipeline.set_stages(dict(table))
        except Exception as exc:
            # Whatever the pipeline took stays its business to dispose; unwinding the rest
            # here would kill stages that are already registered against it.
            self._arp_stage_notes = notes + [
                "the arp pipeline refused the stage table (%s)" % sanitize(str(exc))]
            return
        self._arp_stage_notes = notes

    def _release_arp_objects(self) -> None:
        """Dispose the pipeline, then the draw cache the seam owns beside it.

        Reached by teardown and by the one strike path in ``_render_arp``, which used to drop
        the pipeline without disposing it: the stage objects it had been handed, and the merged
        draw buffers, then lived until the renderer itself went away. Every door is best effort,
        and reaching one twice is allowed -- the landed stages document their teardown as
        idempotent, and the pipeline disposes each stage object once.
        """
        pipeline = self._arp
        cache = self._arp_source_cache
        self._arp = None
        self._arp_modules = {}
        self._arp_source_cache = None
        # The stage lane memo quotes the disposed objects' own reports, so it goes with them.
        # The context memos quote the disposed cache's own draw set, and a memo that holds a
        # retired buffer is a leak that outlives the thing it was cached from.
        self._arp_stage_view = None
        self._arp_stage_notes = []
        self._arp_state_memo = None
        self._arp_hiz_memo = None
        self._arp_draws_memo = None
        for owner in (pipeline, cache):
            door = getattr(owner, "dispose", None)
            if not callable(door):
                continue
            try:
                door()
            except Exception:
                pass

    def _arp_sampling_phase(self, state: Dict[str, Any], width: int,
                            height: int) -> int:
        """The sequence position this frame's temporal sampling opens at.

        The pipeline owns the accumulation, so it owns the clock the sampling phase rides:
        ``AdvRenderPipeline.sampling_index`` answers where in the Halton jitter and AO
        rotation sequences this frame must take its sample -- the clock's current value
        when the frame continues an accumulation, and ``0`` when one of the pipeline's
        invalidation reasons is about to fire, because the frame that clears the history is
        also the first sample of the accumulation that replaces it. Feeding that phase to
        ``ids.temporal_sampling`` is what makes a re-applied, reopened, resized or
        camera-jumped entry open the sequences at their first term instead of at the term
        the renderer's global frame counter has reached: ``_frames`` only ever counts up,
        every entry after the first landed mid-sequence, and that entry was the defect
        behind dev1's re-apply delta, dev7's reopen canary and dev2's run-position pair.
        The global counter still answers ``ctx.frame_index`` -- the Hi-Z build key and the
        reset bookkeeping read it -- and it stays the answer here for a pipeline without
        the clock door, which keeps every seam stand-in meaning what it meant.

        Called AFTER ``_arp_prev_view_proj`` has run for this frame, never before: a camera
        move bumps ``_arp_camera_revision`` there, and the pipeline's reason computation
        must see the bumped counter, or a camera-move frame would be answered the
        continuing phase and the accumulation would restart one frame late.
        """
        frame = int(self._frames)
        door = getattr(self._arp, "sampling_index", None)
        if not callable(door):
            return frame
        try:
            return max(0, int(door(
                state=state,
                scene_revision=int(self._scene_revision),
                camera_revision=int(self._arp_camera_revision),
                content_revision=int(getattr(self, "_content_revision",
                                             self._scene_revision)),
                width=int(width), height=int(height))))
        except Exception:  # noqa: BLE001 - a clock that cannot answer must not fail the frame
            return frame

    def _arp_camera_block(self, width: int, height: int, frame: int,
                          jitter: Tuple[float, float],
                          prev_view_proj: Any = _ARP_PREV_UNSET) -> Any:
        """``abi.pack_camera`` for the frame being assembled, plus its revision.

        The jitter is applied to the matrices the ARP context carries and to nothing else:
        ``self._camera``, ``self._frame_block`` and the projection the shipped path packs
        are not written here, so an ARP frame cannot move the regular pipeline's pixels by
        half a texel (SPEC 7.1 iron rule).

        ``prev_view_proj`` exists because the sampling clock needs the camera revision
        settled BEFORE the block is packed -- ``_arp_prev_view_proj`` bumps it, and a frame
        whose camera moved must be answered phase 0, not the continuing one -- while
        calling it twice would hand the packer this frame's matrix as last frame's: the
        first call stores the new product, so a second call would answer it as "previous".
        The caller that hoisted the call passes what it got back; a caller that did not
        (the direct seam probes) leaves the marker in place and the call happens here, as
        it always did.
        """
        abi = self._arp_modules["abi"]
        from . import camera_util as camera_util_module
        camera = self._camera
        aabb, radius = self._arp_scene_bounds()
        centre = np.asarray(
            [(aabb[0][i] + aabb[1][i]) * 0.5 for i in range(3)], np.float32)
        eye = np.asarray(camera["eye"], np.float32).reshape(-1)[:3]
        gap = float(np.linalg.norm(centre - eye)) if eye.size == 3 else 0.0
        near, far = camera_util_module.depth_range(gap, radius)
        texel_world = (2.0 * max(radius, 1e-6)) / max(1, int(width))
        if prev_view_proj is _ARP_PREV_UNSET:
            prev_view_proj = self._arp_prev_view_proj(camera)
        block = abi.pack_camera(
            camera["view"], camera["proj"], camera["eye"], radius,
            int(width), int(height), jitter, int(frame),
            near, far, texel_world, prev_view_proj=prev_view_proj)
        # Read through ``getattr`` too: the seam tests drive this method on a plain
        # stand-in via an unbound call, and a stand-in that never renders has nothing
        # to disclose even when it does pack a block.
        sentencer = getattr(self, "_arp_camera_window_sentence", None)
        self._arp_camera_window_note = (
            sentencer(camera, near, far) if sentencer else None)
        return block, radius, aabb

    def _arp_camera_window_sentence(self, camera: Dict[str, Any],
                                    near: float, far: float) -> Optional[str]:
        """The sentence that says the block's window is not the projection's, or ``None``.

        ``near``/``far`` here come from ``camera_util.depth_range`` on ``_arp_scene_bounds``'s
        radius -- the draw box's half longest edge -- while the projection the shipped path
        and this block both carry was built by the controller from its own radius. The two
        radii are different numbers, so the two far planes are: measured at the tier D
        acceptance pose the block says 19.06 and the matrix clips at 27.47, a 30.6 per cent
        disagreement that every reader of ``cam.depth_range`` inherits. Nothing downstream is
        wrong as a result -- the rasteriser projects with the matrix, not with these lanes --
        but an accuracy claim made against ``cam.depth_range`` is made against this
        disagreement, so it is disclosed rather than carried silently. Measured inert on the
        ARP-off path: the block is built zero times there, and poisoning its bytes moves no
        shipped texel (``cache/successor/abimut.py``).
        """
        try:
            proj = np.asarray(camera["proj"], np.float64)
            m22, m23 = float(proj[2, 2]), float(proj[2, 3])
            if abs(m22) < 1.0e-9 or abs(1.0 + m22) < 1.0e-9:
                return None
            matrix_near = m23 / m22
            matrix_far = m22 * matrix_near / (1.0 + m22)
        except Exception:
            return None
        if matrix_near <= 0.0 or matrix_far <= matrix_near:
            return None
        if abs(matrix_far - far) <= 0.01 * matrix_far:
            return None
        return (
            "the ARP camera block's depth_range.y is %.4f while the projection it ships "
            "with clips at %.4f (%.1f per cent apart, two different scene radii feed the "
            "two), so a window depth inverted through cam.depth_range is not an eye "
            "distance to the matrix's own far plane; the rasteriser and every matrix reader "
            "are unaffected, and the shipped path never builds this block"
            % (far, matrix_far, abs(matrix_far - far) / matrix_far * 100.0))

    def _arp_prev_view_proj(self, camera: Dict[str, Any]) -> Optional[Any]:
        """Last frame's combined matrix, or ``None`` the first time round.

        Projection on the left, view on the right, because that is the only product a frame
        has ever projected with: ``abi.pack_camera`` derives ``base = mat4_mul(proj_m, view_m)``
        for ``view_proj`` itself, and ``post.unjittered_view_proj`` -- the reprojection grid the
        history image is addressed in -- states the same order and transposes twice to get it
        out of the block's column-major lanes.

        The operands are stored row major, which is what makes this a place a "fix" can invert
        twice and still look right: ``np.asarray(m).reshape(-1)`` and ``abi.mat4_flat`` agree on
        reading ``m[row * 4 + column]``, so swapping the multiplication here changes the matrix
        and nothing else, while transposing the arrays would have changed the same lane twice
        and hidden the defect again. ``tests/test_advrender_frame_truth.py`` pins the value
        against ``abi.mat4_mul`` and against ``post.unjittered_view_proj`` rather than against a
        literal, and pins the left factor of the expression in this file's own syntax tree.
        """
        stamp = (camera["view"].tobytes(), camera["proj"].tobytes(),
                 camera["eye"].tobytes())
        if stamp == self._arp_camera_stamp:
            return self._arp_prev_matrix
        self._arp_camera_revision += 1
        previous = getattr(self, "_arp_prev_matrix", None)
        self._arp_prev_matrix = np.asarray(camera["proj"]) @ np.asarray(camera["view"])
        self._arp_camera_stamp = stamp
        return previous

    def _arp_scene_bounds(self) -> Tuple[Any, float]:
        """World AABB of the current draw set, and its bounding radius.

        Cached against the draw signature, which is what ``_build_draws`` already uses to
        decide the set is the same set. A renderer with nothing loaded answers with the
        unit box rather than raising: an empty viewport is a legitimate ARP frame, and the
        note lane is where an absent scene belongs.
        """
        signature = (self._draw_signature_value, len(self._draws))
        if signature == getattr(self, "_arp_bounds_key", None):
            return self._arp_bounds_value
        boxes: List[Any] = []
        for draw in self._draws:
            box = world_aabb(draw.bounds, draw.model)
            if box is not None:
                boxes.append(box)
        if boxes:
            # ``world_aabb`` answers ``(2, 3)`` per draw, so the stack is ``(N, 2, 3)`` and the
            # corner axis has to be flattened as well as reduced. ``min(axis=0)`` alone keeps
            # the two corners apart and hands back one row per corner, which is neither an
            # AABB corner nor a scalar.
            stack = np.asarray(boxes, np.float32).reshape(-1, 3)
            aabb = (tuple(float(v) for v in stack.min(axis=0)),
                    tuple(float(v) for v in stack.max(axis=0)))
            center = (np.asarray(aabb[0], np.float32)
                      + np.asarray(aabb[1], np.float32)) * 0.5
            radius = float(np.max(np.abs(np.asarray(aabb[1], np.float32) - center)))
        else:
            aabb = ((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
            radius = 1.0
        self._arp_bounds_key = signature
        self._arp_bounds_value = (aabb, radius)
        return self._arp_bounds_value

    def _arp_context(self, view: Any, width: int, height: int) -> Any:
        """Assemble the ``ArpFrameContext`` the pipeline reads this frame.

        The field names are ``context.ArpFrameContext``'s own, and the table is built by
        keyword in one call so that a field the dataclass does not declare fails here instead
        of turning into a frame with no extent. Three entries are not in SPEC 6.1's list and
        are named anyway: ``color_view`` (the single sampled target this renderer owns and
        the composite writes, which the context table documents under that name), and
        ``width``/``height`` for a stage that sizes a pass from the request rather than from
        ``ArpTargets``.
        """
        modules = self._arp_modules
        abi = modules["abi"]
        ids = modules["ids"]
        # The table is the only owner of a default. ``normalize`` fills the whole state, so a
        # renderer driven without a controller -- an offscreen probe, a test seam -- draws the
        # picture the panel claims as its defaults instead of a second set of literals.
        #
        # Three of the context's fields do not depend on the frame at all: the normalised
        # state, the packed ``ArpParams`` block and the packed ``ArpHiZ`` block move only when
        # a parameter moves or the extent changes, so they are memoed on the two inputs that
        # decide them -- separately, because a resize must not re-pack 256 parameter bytes and
        # a parameter edit must not re-pack the extent block. The state half is safe because
        # ``set_arp_params`` replaces ``_arp_state`` with a NEW dict exactly when the values
        # differ and never edits it in place, so identity is the whole invalidation rule, the
        # same rule the ``stages`` lane uses against the report object; the memo holds that
        # dict alive, so a recycled address cannot pass for it. ``pack_params`` re-normalises
        # the dict it is handed, which is the second reason to keep one block per state rather
        # than one per frame: the seam was packing the same bytes twice a frame, for 0.09 ms
        # of a path a drag runs.
        owner = self._arp_state
        memo = getattr(self, "_arp_state_memo", None)
        if memo is not None and memo[0] is owner:
            state, params_block = memo[1]
        else:
            state = modules["params"].normalize(owner or {})
            params_block = abi.pack_params(state)
            self._arp_state_memo = (owner, (state, params_block))
        extent = (int(width), int(height))
        hmemo = getattr(self, "_arp_hiz_memo", None)
        if hmemo is not None and hmemo[0] == extent:
            hiz_block = hmemo[1]
        else:
            hiz_block = abi.pack_hiz(
                extent[0], extent[1],
                max(1, int(ids.mip_chain_size(extent[0], extent[1]))))
            self._arp_hiz_memo = (extent, hiz_block)
        frame = int(self._frames)
        # The jitter shear and the AO rotation index are temporal sampling inputs. They are
        # the only thing that makes two renders of one unchanged configuration differ, and
        # they earn their noise only while a temporal pass averages the samples they spread:
        # with ``taa.enable`` false the route holds the single-sample SMAA-lite pass, so
        # ``temporal_sampling`` returns a frozen phase and the frame is a still.
        #
        # The phase is the pipeline's per-accumulation clock, not this counter: a
        # re-applied, reopened, resized or camera-jumped entry must open the sequences at
        # their first term, and the global counter only ever counts up, so every entry
        # after the process's first opened mid-sequence. ``frame`` itself stays the real
        # counter for the context's cache and reset bookkeeping -- the Hi-Z build key
        # reads it -- and as the phase for a pipeline that predates the clock door, which
        # keeps every seam stand-in's answer what it was.
        previous = self._arp_prev_view_proj(self._camera)
        # Asked through the stand-in pattern, not by name: the seam doubles the tests
        # build seed exactly the methods they know, and a phase reader they predate must
        # fall back to the counter -- the same answer _arp_sampling_phase itself gives a
        # pipeline without the door -- rather than be the one attribute that explodes.
        phase_reader = getattr(self, "_arp_sampling_phase", None)
        phase = (phase_reader(state, width, height) if callable(phase_reader)
                 else int(self._frames))
        jitter, sample_frame = ids.temporal_sampling(state, phase)
        camera_block, radius, aabb = self._arp_camera_block(
            width, height, sample_frame, jitter, previous)
        draws = None
        builder = modules.get("sources_build")
        content_revision = int(getattr(self, "_content_revision",
                                       self._scene_revision))
        if builder is not None:
            # ``state`` travels with the call because ``ground.enable`` and the voxel
            # representation live in the parameter table, not in ``_draws``, and the cache is
            # ARP's own ``ArpSourceCache``: the shipped ``GeometryCache`` has no ``disposed``
            # flag and would be restaged byte for byte every frame.
            # Gated on the CONTENT revision, not on ``_scene_revision``: ``sources.build``
            # returns the cached set only while the revision it is handed matches, and the
            # renderer moves ``_scene_revision`` for a camera push because the camera shares
            # the frame uniform block. ``plan`` and ``draw_signature`` read the draw list and
            # the parameter table only, so that push made every orbit frame re-plan a draw
            # set whose bytes were identical. A real scene edit still moves this counter --
            # through the non-camera lanes of the block and through every explicit bump.
            #
            # The cache's own hit test is a per record walk (``sources.draw_signature`` reads
            # every geometry, params row and index count in the list), which for the 146 leaf
            # cherry tree costs 0.16 ms per frame to answer "nothing changed". The renderer
            # knows that answer without the walk: ``_rebuild_draws`` is the only code that
            # replaces ``_draws``, it bumps ``_draw_rebuilds`` when it does, and it recomputes
            # ``_draw_signature_value`` in the same breath, so the list's identity plus that
            # counter plus the content revision is the same statement the walk makes -- the
            # statement ``_arp_scene_bounds`` has been keyed on all along. The objects named by
            # the key are held by the memo, so none of them can die and be reborn at the same
            # address behind a stale answer, and a draw set released outside a rebuild
            # (``_release_draw_groups``) is a NEW list, which misses here and re-asks.
            rebuilds = getattr(self, "_draw_rebuilds", 0)
            dmemo = getattr(self, "_arp_draws_memo", None)
            if (dmemo is not None and dmemo[0] is builder and dmemo[1] is self._device
                    and dmemo[2] is self._arp_source_cache and dmemo[3] is state
                    and dmemo[4] == content_revision
                    and dmemo[5] is self._draws
                    and dmemo[6] == rebuilds):
                draws = dmemo[7]
            else:
                draws = builder(self._device, self._draws, self._arp_source_cache,
                                content_revision, state)
                self._arp_draws_memo = (builder, self._device, self._arp_source_cache,
                                        state, content_revision, self._draws,
                                        rebuilds, draws)
        # ``ArpShadow`` is a claim about a map: it says where the light's depth lives, and it
        # says it in the light basis the map was painted with. Two Python builders of that
        # transform were measured against each other (``cache/arp_probe/light_parity.py``) and
        # they disagree off the depth row: the seam's old ``ids.ortho_light_view_proj`` took
        # world Y as up with a fallback only for a near vertical light, while ``shadow.py``'s
        # ``light_basis`` takes the axis least aligned with the light. Same volume, different
        # roll about the light axis, so the map is written with one uv basis and read with
        # another -- wrong occlusion, no failing pass. That is contract 10.101's failure class,
        # so the transform has exactly one owner now: the stage. The seam publishes the bytes
        # the stage answers with and nothing else.
        #
        # With nothing registered in the shadow slot no pass writes that depth, and an
        # untouched depth texture reads as "closer than everything", so every receiver comes
        # back occluded and the frame goes black with zero failing passes. The library's answer
        # for a transform nobody packed is full light (the ``clip.w`` guard in
        # ``arp_shadow_visibility``), and ``None`` here is what makes the shading pass pack
        # that transform; it also earns the note "frame context carries no shadow block,
        # shaded with none" (SPEC 5 step 1, contract 10.71's "null not zero"). A stage that
        # cannot answer -- no such door, or one that has painted no volume yet -- is the same
        # absence, and there is deliberately no fallback to the old formula.
        shadow_block = None
        stage_door = getattr(self._arp, "stage", None)
        if callable(stage_door):
            try:
                shadow_stage = stage_door("shadow")
            except Exception:  # noqa: BLE001
                shadow_stage = None
            answer = getattr(shadow_stage, "shadow_block", None)
            if callable(answer):
                try:
                    shadow_block = answer()
                except Exception:  # noqa: BLE001
                    shadow_block = None
        fields = {
            "camera": camera_block,
            "params": params_block,
            "shadow": shadow_block,
            "hiz": hiz_block,
            "state": state,
            "draws": draws,
            "scene_revision": int(self._scene_revision),
            "camera_revision": int(self._arp_camera_revision),
            # The third counter of the pair ``_write_frame`` derives from one repack, handed
            # over so the frame can say which of its two invalidation actions a revision
            # change earns: ``_scene_revision`` moves for a camera push because the camera
            # owns lanes 0..35 of the block, and this one does not. A stand-in that never
            # seeded it reports the scene counter, which is the pre-split shape and keeps
            # every cache dropping exactly as it did before (``context.cache_revision_of``).
            "content_revision": content_revision,
            "frame_index": frame,
            "jitter": jitter,
            "scene_aabb": aabb,
            "scene_radius": radius,
            "srgb_target": int(self._srgb_target),
            "target_format": str(self._sample_format),
            "color_view": view,
            "frame_group": self._frame_group,
            # The shipped clear, not a local literal: ``set_background_enabled`` owns it and the
            # post chain is the only writer of this target, so a frame that dropped the value
            # here would answer the switch with an opaque black no caller asked for.
            "clear_color": tuple(getattr(self, "_clear_color", (0.0, 0.0, 0.0, 1.0))),
            "width": int(width),
            "height": int(height),
        }
        return modules["context"].ArpFrameContext(**fields)

    def _arp_frame_notes_for(self) -> List[str]:
        """What this ARP frame must disclose: inert switches first, then the stages.

        Pass A, the resolve and pass B never run here, so three shipped switches lose their
        effect for the duration. Contract 10.3 says a switch that does nothing has to say
        why, and the honest list is longer than "channel and overlay": the selection tint
        is drawn by pass B too.

        ``voxel_granularity`` is the fourth: it is never inert -- brick boxes really are what
        an ARP frame rasterises -- but at a close framing one brick is wider than the viewport,
        so the picture it makes is a handful of flat shades rather than the shaded leaves a
        caller is looking for. That is the switch's definition and not a stage failing, and the
        lane is the only place a reader can be told so, so the branch carries the sentence.
        It is the developer's reading of the stored ranges; ``voxel`` is the shipped picture.

        ``set_background_enabled`` is the shipped switch whose two halves this branch has to
        describe rather than confess to. Off is two things: no gradient, and a transparent
        clear whose alpha a widget behind the canvas can show through. The shipped path gets
        both from a fragment that never runs, but an ARP frame has one writer of the target,
        so no fragment is ever discarded and the clear could not survive on its own. The post
        chain therefore carries both halves by name: ``cs_composite_sky`` hands the empty
        texels the clear's alpha, and ``fs_tone_bg`` paints contract 4.3's ramp where the
        frame is asked to have a background. The note is what is left to say -- that the
        gradient arrives from the tone pass and not from the background pass, so a caller
        reading the pass list finds no ``background`` slot there.
        """
        notes: List[str] = []
        if self._channel != channels_module.DEFAULT_CHANNEL:
            notes.append(
                "arp draws the shaded colour, so the channel selection '%s' is not applied "
                "to this frame (pass A, which reads the channels, did not run)"
                % sanitize(str(self._channel)))
        if any(self._debug_layers.values()):
            notes.append(
                "arp does not run the post resolve pass, so the debug overlay layers %s are "
                "not drawn on this frame"
                % ", ".join(sorted(name for name, on in self._debug_layers.items() if on)))
        if self._selection_highlight_enabled:
            notes.append(
                "arp does not run the post resolve pass, so the selection highlight is not "
                "drawn on this frame")
        if self._voxel_backend == "compute":
            notes.append(
                "arp shades from the geometry draw set, so the compute voxel backend does "
                "not decide this frame's pixels")
        # The other voxel lever, and the one whose effect a viewer misreads. Read through
        # ``getattr`` for the same reason as the background branch below it: a seam stand-in
        # that carries only the shipped defaults must still be asked. Nothing here is a fault
        # -- the box lattice is what ``voxel_brick`` was defined to draw -- so the sentence is
        # a description of the picture, not a refusal of it.
        if getattr(self, "_voxel_granularity",
                   channels_module.DEFAULT_VOXEL_GRANULARITY) == UNIT_BRICK:
            notes.append(
                "voxel granularity voxel_brick draws one box per stored brick with that "
                "brick's normal, colour and uv averaged into one row, so a box as wide as "
                "the view paints a single flat shade and the frame collapses to a handful "
                "of colours; this is the developer's view of the ranges the builder culls "
                "and LODs with, not the picture the pipeline ships")
        if not getattr(self, "_background_enabled", True):
            notes.append(
                "arp has no background pass of its own and draws the gradient from its tone "
                "pass, so with the background off an empty texel keeps this frame's clear "
                "value -- the transparent black set_background_enabled(False) asks for")
        # A disclosure of this assembly's own, recorded when the camera block was packed and
        # cleared with the frame's other notes. Read through ``getattr`` so a seam stand-in
        # that never packed a block has nothing to disclose, which keeps the inert-switch
        # sentence counts of the seam contract byte identical. It sits with the other
        # renderer disclosures, before the stages', which is the order the docstring promises.
        sentence = getattr(self, "_arp_camera_window_note", None)
        if sentence:
            notes.append(sentence)
        door = getattr(self._arp, "notes", None)
        if callable(door):
            try:
                for text in door() or ():
                    line = sanitize(str(text))
                    if line and line not in notes:
                        notes.append(line)
            except Exception as exc:
                notes.append("arp stage notes were unavailable (%s)" % sanitize(str(exc)))
        # After the pipeline's own notes: a slot the pipeline reports as having no stage says
        # nothing about why, and only the assembly knows that. Read through ``getattr`` so a
        # seam object carrying only the shipped defaults can still be asked.
        for text in getattr(self, "_arp_stage_notes", ()) or ():
            line = sanitize(str(text))
            if line and line not in notes:
                notes.append(line)
        return notes

    def _render_arp(self, view: Any, width: int, height: int) -> float:
        """One ARP frame: this encoder, this target, the shipped passes never opened.

        The encoder is opened here and handed to ``AdvRenderPipeline.render``, which owns
        the SPEC 5 stage order and the per stage error handling; the seam owns the submit,
        the frame counters and the fallback. A frame whose pipeline raised is submitted
        nowhere, reported, and then drawn again by the shipped path, so a broken side path
        costs one frame instead of a viewport.

        The same treatment is given to a frame that completed and drew nothing. "Raised" and
        "completed" are not the two states an ARP frame has: a stage the driver refused keeps
        its own latch and returns from ``encode`` without raising, so a frame can arrive at the
        submit with every pass counted and an attachment full of texels from a scene the viewer
        is no longer looking at. Such a frame is not presentable, ``frame_defect`` says so in
        one line, and this seam refuses the submit through the one strike path above -- which
        means the pixels on screen are the shipped path's, and the note lane, ``stats()["arp"]``
        and ``stats()["arp"]["stages"]`` all carry the reason the ARP frame was withheld.
        """
        started = time.perf_counter()
        self._arp_report = None
        self._arp_stage_view = None
        self._arp_convergence = 0
        self._arp_seen = True
        encoder = self._device.create_command_encoder(label="atree-arp-frame")
        ok = True
        detail = ""
        error_text = ""
        verdict_note = ""
        frame_stats = None
        try:
            context = self._arp_context(view, width, height)
            encode_start = time.perf_counter()
            self._arp.render(encoder, context)
            self._arp_encode_ms = (time.perf_counter() - encode_start) * 1000.0
        except Exception as exc:
            ok = False
            detail = sanitize(str(exc)) or exc.__class__.__name__
            error_text = "arp frame failed (%s)" % detail
            try:
                encoder.finish()
            except Exception:
                pass
        else:
            # The pipeline reached the end of the frame without raising, which is a weaker claim
            # than it looks. A raster stage the driver refused latches itself down and answers
            # the next ``encode`` by returning at once, so the pass is counted, nothing is drawn,
            # and the attachment it owns still holds an earlier frame's texels -- including the
            # ones the tone map then presents. ``frame_defect`` is the pipeline saying whether
            # this frame drew the picture it is about to show; a frame that says no has its
            # encoder finished into the fire rather than submitted.
            defect, verdict_note = self._arp_frame_verdict()
            frame_stats = self._arp_pipeline_stats()
            if defect:
                ok = False
                error_text = "the arp frame is not presentable: " + defect
                try:
                    encoder.finish()
                except Exception:
                    pass
        if not ok:
            # One strike: the session stops trying and says what it saw. ``_render``
            # re-enters, finds no pipeline and draws the frame the shipped way, so the picture
            # the viewer gets is one somebody drew for the scene that is actually loaded.
            self._arp = None
            self._arp_modules = {}
            self._release_arp_objects()
            self._arp_failed = True
            self._arp_error = error_text
            self._note("arp is unavailable: " + self._arp_error)
            drawn = self._render(view, width, height)
            if frame_stats is not None:
                # The refused frame is not an ARP frame and raises no count, but the stage
                # reports are the only place the sentence above is evidenced: ``reason`` quotes
                # them and a panel that shows the note has to be able to show which pass said
                # it stopped drawing. Taken after the fallback so the note lane is the one the
                # viewer of this frame actually got, and through the snapshot because the objects
                # that report described were disposed two lines above it.
                self._arp_report = {
                    "frames": int(self._arp_frames),
                    "pipeline": self._arp_frame_snapshot(frame_stats),
                    "notes": list(self._arp_frame_notes),
                }
            return drawn
        pipeline_stats = frame_stats
        self._arp_frame_notes = self._arp_frame_notes_for()
        if verdict_note:
            self._arp_frame_notes.append(verdict_note)
        self._arp_frames += 1
        self._arp_history_frames += 1
        # The last command of this encoder, so its completion is the ARP frame's completion.
        sentinel = self._arm_gpu_sentinel(encoder)
        submitted = time.perf_counter()
        self._queue.submit([encoder.finish()])
        done = time.perf_counter()
        self._last_submit_ms = (done - submitted) * 1000.0
        self._last_frame_ms = (done - started) * 1000.0
        self._collect_gpu_sentinel(sentinel, submitted)
        self._arp_frame_ms = self._last_frame_ms
        self._frames += 1
        self._frame_scene_revision = self._scene_revision
        self._arp_report = {
            "frames": int(self._arp_frames),
            "last_frame_ms": round(float(self._last_frame_ms), 3),
            "last_submit_ms": round(float(self._last_submit_ms), 3),
            "last_encode_ms": round(float(self._arp_encode_ms), 3),
            # ``None`` when the caller never asked to be waited on: an ARP frame that was
            # not measured has no GPU number, which is not the same as a zero one.
            "last_gpu_wait_ms": (None if self._last_gpu_wait_ms is None
                                 else round(float(self._last_gpu_wait_ms), 3)),
            "pipeline": pipeline_stats,
            "notes": list(self._arp_frame_notes),
        }
        self._arp_convergence = self._arp_convergence_after()
        return self._last_frame_ms

    def _arp_frame_verdict(self) -> Tuple[str, str]:
        """``(defect, note)`` for the ARP frame that just finished encoding.

        ``frame_defect`` is the pipeline's own claim about its frame, and it is read here
        rather than inferred from the pass table because only the pipeline asked the stages
        whether they drew anything this frame; a caller comparing ``encoded`` counters cannot
        tell a pass that drew from a pass that returned.

        Two ways the question does not reach the frame. A pipeline that has no such door is a
        pipeline that predates it: no defect, no note, the frame is submitted as it always was,
        because an absent report is not evidence of staleness. A door that raises is a reporting
        fault and gets the second string as this frame's note -- the frame still goes out, since
        a verdict that cannot be read has condemned nothing, and the note says which of the two
        the viewer is looking at.
        """
        door = getattr(self._arp, "frame_defect", None)
        if not callable(door):
            return "", ""
        try:
            text = sanitize(str(door() or ""))
        except Exception as exc:  # noqa: BLE001 - a report that fails must not fail the frame
            why = sanitize(str(exc)) or exc.__class__.__name__
            return "", ("arp: the pipeline's verdict on this frame could not be read (%s), "
                        "so the frame was presented unchecked" % why)
        return text, ""

    def _arp_convergence_after(self) -> int:
        """Frames left to settle, once the frame that just ran is counted."""
        needed = 0
        door = getattr(self._arp, "convergence_frames_needed", None)
        if callable(door):
            try:
                needed = max(0, int(door()))
            except Exception:
                needed = 0
        state = self._arp_state or {}
        if state.get("enable", True) and state.get("taa.enable", True):
            needed = max(needed, max(
                0, int(self._arp_convergence_target) - int(self._arp_history_frames)))
        return needed

    def _arp_pipeline_stats(self) -> Dict[str, Any]:
        """The pipeline's own report of the frame that just ran.

        ``arp_stats`` is the shipped door and holds the per pass truth SPEC 10 asks for: which
        slots are registered, which were in this frame's route, how often each encoded, how
        often it was skipped and the one ASCII line saying why, plus the CPU milliseconds of
        each. ``stage_stats`` and ``stats`` are the narrower names, kept as fallbacks so an
        owner that reports only per stage still reaches ``stats()``. Every timing in here is a
        CPU side number: each lane is clocked with ``perf_counter`` around its own encode call,
        which is what the ``cpu_ms`` key says, so a "pass time" bounds the GPU span rather
        than being it. ``render/gpu_time.py`` does put a device counter on an ARP frame -- the
        ARP path arms a ``CompletionSentinel`` on the encoder -- but that is one span for the
        whole submission, not one per lane, so this table cannot read it.

        ``arp_frame_report`` is tried first and is not a second measurement: ``render`` built
        this very table as the last act of the frame the caller is about to submit, so asking
        ``arp_stats`` again rebuilds eleven pass rows and the stage census for the same
        contents -- a measured 0.18 ms of thread time inside a path a drag runs every frame.
        The door answers ``None`` before the first frame and after a dispose, and a ``None``
        falls through to the names below exactly as an absent door does, so a pipeline that
        reports only per stage, or a stand-in in a test, is served as it always was. The copy
        this method makes is what keeps the caller holding a dict of its own either way.
        """
        for name in ("arp_frame_report", "arp_stats", "stage_stats", "stats"):
            door = getattr(self._arp, name, None)
            if not callable(door):
                continue
            try:
                value = door()
            except Exception as exc:
                return {"error": "arp pipeline stats failed (%s)" % sanitize(str(exc))}
            if isinstance(value, dict):
                return {str(key): item for key, item in value.items()}
        return {"reported": False}

    def _arp_frame_snapshot(self, stats: Any) -> Dict[str, Any]:
        """``stats`` of a refused frame, as a report this renderer is allowed to keep.

        A refused frame's snapshot outlives the pipeline it describes: ``_render_arp`` takes it
        before the one strike and stores it after ``_release_arp_objects`` has disposed the
        stages, so a raw copy would be a report naming buffers the session has already destroyed --
        ``shadow.shadow_painted_for`` is exactly such a table -- and would hold their wrappers alive
        for the rest of the session. ``arp_plain_fields`` is the seam's own rule for that, the one
        ``_build_arp_stage_lane`` applies field by field to the same reports, reused here instead of
        inventing a second filter.

        Nothing readable is dropped: ``core``, ``passes``, ``displayable``, ``defect`` and the notes
        are numbers, flags and sentences, which is everything the refusal is evidenced by, and a
        stage keeps its counters when only another key of that stage named an object. ``held`` lists
        the dotted paths left out, so a reader tells a withheld table from an absent one.
        """
        held: List[str] = []
        field = arp_plain_fields(stats, path="", held=held)
        if isinstance(field, dict):
            out = field
        else:
            out = {"value": None if field is ARP_UNPLAIN else field}
        if held:
            out["held"] = sorted(held)
        return out

    def _arp_section(self) -> Dict[str, Any]:
        """``stats()["arp"]`` in the MSAA three field style: asked, actual, why.

        ``asked`` is what the caller wants, ``active`` is what this renderer is doing, and
        ``reason`` is the sentence that tells the two apart. An ARP off session gets the
        block with both flags false and an empty reason, which is the shape SPEC 10 accepts
        for "this lane did not run".

        Two lanes ride with those three, both always present so a caller can read a missing
        answer as an answer: ``stages`` is what each stage measured, in the stage's own key
        names, and ``notes`` is the ``fidelity_notes()["arp"]`` lane beside the numbers it
        explains. The rule they serve is the project rule -- a switch that did nothing has to
        say what limited it, and the caller who asks for stats is the caller who has to be
        able to read that without a second door.
        """
        running = bool(self._arp_enabled and self._arp is not None)
        reason = "" if running else str(self._arp_error)
        if self._arp_enabled and not running and not reason:
            reason = "no arp frame has run yet"
        section: Dict[str, Any] = {
            "enabled": bool(self._arp_enabled),
            "asked": bool(self._arp_enabled),
            "active": running,
            "reason": reason,
            "samples": ARP_TARGET_SAMPLES,
            "frames": int(self._arp_frames),
            # Reads that took the picture as it stood instead of drawing the rest of the
            # history first: the count behind the note lane, and the number a caller checks
            # to learn that a 3.5 frame rate came from a paint, not from the renderer.
            "readback_unconverged": int(getattr(self, "_arp_readback_unconverged", 0)),
            # The keys the caller moved away from the table's defaults, never all 49: the
            # full state is the ``arp`` verb's answer, and a stats block that carried it
            # per frame would bury the frame evidence in a table nobody changed.
            "changed": self._arp_changed_view(),
            # ``convergence_frames`` is the COUNTDOWN -- frames still wanted -- and not the
            # number of samples the history holds. A countdown of zero has two unrelated
            # causes, "the accumulation is full" and "there is no accumulation to fill", and
            # the target alone cannot tell them apart: read against ``convergence_target``
            # this key said "0 of 32" while the TAA-off route was wobbling 17.6% of its
            # texels per frame, which is the sentence that made the frame look settled.
            # ``accumulating`` and ``accumulated_frames`` are what make the two readable.
            "convergence_frames": int(self.convergence_frames_needed()),
            "convergence_target": int(self._arp_convergence_target),
            "accumulating": bool(((self._arp_report or {}).get("pipeline") or {})
                                 .get("accumulating", False)),
            "accumulated_frames": int(
                ((self._arp_report or {}).get("pipeline") or {})
                .get("history_frames", 0) or 0),
            # The sampling phase the NEXT frame of the current accumulation samples at: the
            # position in the jitter and AO-rotation sequences, restarted wherever the
            # history above restarts. It is the pipeline's own clock, surfaced here for the
            # same reason the sample count is -- a caller that can read how many samples
            # the picture holds can also read which terms of the sequences they spent.
            "sampling_index": int(
                ((self._arp_report or {}).get("pipeline") or {})
                .get("sampling_index", 0) or 0),
            "last_frame_ms": round(float(self._arp_frame_ms), 3),
            "last_encode_ms": round(float(self._arp_encode_ms), 3),
            "last_gpu_wait_ms": (None if self._last_gpu_wait_ms is None
                                 else round(float(self._last_gpu_wait_ms), 3)),
            # What the numbers above are measured in. ``cpu`` is the honest label for a
            # frame nobody waited on; the completion wait is a second, GPU side reading.
            "timing": "cpu+gpu_wait" if self._last_gpu_wait_ms is not None else "cpu",
            # The per stage measurements and the sentences, both under this block rather than
            # only inside ``pipeline``: a caller reading stats wants the box census and the
            # bias with the frame timings, not one dict deeper and three levels down.
            "stages": self._arp_stage_lane(),
            "notes": self._arp_note_lane(),
        }
        if self._arp_report:
            # One key for the whole pipeline report: ``passes[name]`` is where a switch that
            # did nothing says why, and nothing else in this block can answer that question.
            section["pipeline"] = self._arp_report.get("pipeline")
        return section

    def _arp_stage_lane(self) -> Dict[str, Any]:
        """``stats()["arp"]["stages"]``: each ARP stage's own report, as a reply can carry it.

        Gathered from the live stage objects by the frame that produced the picture on screen
        (``advrender/pipeline.py`` calls ``stats()`` on every registered stage inside
        ``arp_stats``, and this copies that snapshot), keyed by pass slot in SPEC 5 order. The
        shadow stage's ``shadow_bias_*`` sizes and the AO stage's ``boxes_*`` census are what a
        caller needs to answer "the switch moved and the picture did not", and until this lane
        existed both were reachable only through ``pipeline.stages``, whose reports also name
        live buffers and so cannot leave the process.

        Three answers, and the difference between them is the point:

        * ``{"reported": False}`` -- no ARP frame has reported, so nothing was measured. This
          is ``_arp_pipeline_stats``'s own spelling of the same claim, reused rather than
          reinvented: a zero here would be a measurement nobody took (10.71).
        * ``{slot: {"reported": False, "encodes": 0}}`` -- the slot is registered and has
          never encoded, so the fields its object would answer with are construction values.
          The lane's own ``last_reason`` is passed through when the pipeline holds one.
        * ``{slot: {"reported": True, ...the stage's fields}}`` -- measured, in the stage's
          key names, with nothing added.

        Nothing is rebuilt per frame: the lane is memoised against the report object, which
        one ARP frame replaces, so ``stats()`` pays for a copy and not for a walk.

        A frame the seam withheld also leaves a report, and it is the exception to the sentence
        above about producing the picture: those stages measured the frame that was thrown away,
        kept on purpose because the reason line quotes them and a withheld frame with no stage
        lane would be an accusation with nothing under it.
        """
        report = self._arp_report
        if not report:
            # Clearing the memo here is the release: the report holds the stage objects'
            # reports, and those name textures and buffers this session may be tearing down.
            self._arp_stage_view = None
            return {"reported": False}
        memo = self._arp_stage_view
        if memo is not None and memo[0] is report:
            return memo[1]
        lane = self._build_arp_stage_lane(report)
        self._arp_stage_view = (report, lane)
        return lane

    def _build_arp_stage_lane(self, report: Dict[str, Any]) -> Dict[str, Any]:
        """The one copy of the frame's stage reports that reaches ``stats()["arp"]``."""
        pipeline = report.get("pipeline")
        if not isinstance(pipeline, dict):
            return {"reported": False}
        stages = pipeline.get("stages")
        if not isinstance(stages, dict) or not stages:
            # ``arp_stats`` adds the key only once a stage exists, so its absence is the
            # pipeline's own statement that nothing is registered to have measured anything.
            return {"reported": False}
        passes = pipeline.get("passes")
        passes = passes if isinstance(passes, dict) else {}
        lane: Dict[str, Any] = {"reported": True}
        for name, measured in stages.items():
            if not isinstance(name, str) or not isinstance(measured, dict):
                continue
            lane_pass = passes.get(name)
            lane_pass = lane_pass if isinstance(lane_pass, dict) else {}
            encodes = lane_pass.get("encodes")
            entry: Dict[str, Any] = {}
            if isinstance(encodes, int) and encodes <= 0:
                entry["reported"] = False
                entry["encodes"] = 0
                reason = str(lane_pass.get("last_reason") or "")
                if reason:
                    entry["reason"] = reason
                lane[name] = entry
                continue
            for key, value in measured.items():
                if not isinstance(key, str):
                    continue
                field = arp_wire_field(value)
                if field is ARP_UNPLAIN:
                    continue
                entry[key] = field
            # Written after the stage's own fields, and reserved: no stage reports a pass
            # count, and if one ever does the pipeline's number is the one the reply means.
            entry["reported"] = True
            if isinstance(encodes, int):
                entry["encodes"] = int(encodes)
            lane[name] = entry
        return lane

    def _arp_changed_view(self) -> Dict[str, Any]:
        """Only the ARP keys this session moved off their defaults, in table order."""
        state = self._arp_state
        if not state:
            return {}
        module, _reason = arp_params_module()
        if module is None:
            return {str(key): value for key, value in sorted(state.items())}
        defaults = module.defaults()
        return {name: state[name] for name in module.ARP_PARAM_NAMES
                if name in state and state[name] != defaults[name]}

    def _arp_note_lane(self) -> Optional[List[str]]:
        """The ``fidelity_notes()["arp"]`` lane: ``None`` when ARP never ran a frame."""
        if not self._arp_enabled and not self._arp_seen:
            return None
        if not self._arp_enabled:
            return []
        return list(self._arp_frame_notes)

    def _dispose_arp(self) -> None:
        """Release the side pipeline. Never reached by a session that never enabled it."""
        self._release_arp_objects()

    def _render(self, view: Any, width: int, height: int) -> float:
        if self._disposed:
            raise RuntimeError("ViewerRenderer was disposed")
        # Publish any state a setter stored since the last frame. This is the only
        # place the frame uniform is guaranteed to reach the GPU, which is what lets
        # the setters run before a camera or a target exists.
        self._flush_frame()
        # Recorded before anything can fail: ``read_pixels`` reads this to decide whether
        # the target it can download is the one that holds the frame the caller is asking
        # about. Identity against the internal view is enough, because ``_active_target``
        # hands that very object back whenever nothing is attached.
        self._frame_target = (
            "internal" if view is self._color_view else "external")
        started = time.perf_counter()
        compute = self._voxel_backend == "compute"
        # Per frame bookkeeping: a frame that records no compute pass refused nothing,
        # so the count of the previous compute frame must not outlive it in ``stats``.
        self._voxel_fallback_ranges = 0
        self._voxel_witness_fallbacks = 0
        self._voxel_witness_arm = False
        self._highlight_records = 0
        self._highlight_matched = 0
        self._highlight_skipped = 0
        # Same rule as the counters above: a frame that dies before its submit was not
        # waited on, and the previous frame's completion is not an answer about this one.
        self._last_gpu_wait_ms = None
        self._frame_notes = []
        if self._raster is not None:
            # The same rule one layer down, for the numbers the raster measures inside
            # ``select``: a frame that never reaches it -- hardware backend, no voxel
            # representation, no job built -- measured nothing, and the previous compute
            # frame's counts are not that answer.
            self._raster.clear_frame_report()
        if self._arp_enabled:
            # SPEC 7.1: an ARP frame is a side path, so it takes the frame over from
            # here and never reaches a line below -- pass A, the resolve and pass B stay
            # exactly as they were. ``_ensure_arp`` answers ``None`` when the ARP modules
            # are missing or a previous ARP frame failed, and then this frame is drawn by
            # the shipped path with a sentence in the ``arp`` note lane saying so. That
            # is the honest degradation, not a silent one, and it is why the byte identity
            # of an ARP-off session does not depend on the ARP modules being present.
            #
            # Below the reset block, not above it: the lines this branch skips are the
            # frame-scoped counters -- ``_voxel_fallback_ranges``, the witness pair, the
            # three highlight tallies, ``_frame_notes``, the raster's frame report -- and an
            # ARP frame that left them holding the last shipped frame's numbers would be
            # reporting a measurement it never took. The shipped path is unchanged either
            # way, so this costs the ARP-off byte identity nothing and keeps ``stats`` honest.
            self._arp_frame_notes = []
            if self._ensure_arp() is not None:
                return self._render_arp(view, width, height)
            self._arp_seen = True
            self._arp_convergence = 0
            self._arp_frame_notes.append(
                "arp is on but unavailable (%s), so the shipped path drew this frame"
                % (self._arp_error or "no arp pipeline was built"))
        encoder = self._device.create_command_encoder(label="atree-frame")
        jobs: Optional[List[Any]] = None
        if compute:
            # The compute passes are recorded before the render pass so the cell
            # buffers are complete when the resolve reads them, and the finalize
            # pass is what publishes the indirect arguments. A ``None`` result means
            # there is no voxel pass this frame, so the hardware pipeline stays in use.
            jobs = self._encode_voxel_compute(encoder, width, height)
        # A frame the coverage witness armed belongs to the hardware pipeline entirely.
        # The witness answer is aggregate, so what it says is that no colour landed anywhere:
        # recording the resolve then would write cell depths whose colour lane nobody filled,
        # straight over the hardware pixels the arm just gave back. The raster passes are
        # still recorded, because the next witness sample has to come from a real dispatch --
        # dropping the work would also drop the evidence that ends the arm.
        resolve = jobs is not None and not self._voxel_witness_arm
        # The load op is always clear. Skipping render() entirely is what keeps
        # the previous frame visible; clearing inside render() is what stops
        # geometry from accumulating across redraws of the same target.
        clear = getattr(self, "_clear_color", (0.0, 0.0, 0.0, 1.0))
        # A frame that can pay for MSAA renders pass A into the multisampled pair
        # and resolves it into the single-sample ``view`` the caller handed over.
        # A 1x frame keeps the pre-MSAA structure untouched -- one pass, the view
        # itself attached, ``resolve_target`` None -- which is what lets the
        # fallback be pixel-identical to the old renderer instead of the two-pass
        # shape drawn at count 1.
        msaa: Optional[Tuple[Any, Any]] = None
        if self._msaa_samples > 1:
            try:
                msaa = self._msaa_views_for(width, height)
            except Exception as exc:
                # A size the internal target never met can still refuse a 4x pair
                # (memory, driver limits), and the honest answer is 1x for the rest
                # of the session: retrying per resize would put a failing texture
                # creation inside every drag frame.
                self._enter_msaa_fallback(
                    "multisampled target refused at %dx%d (%s)"
                    % (width, height, sanitize(str(exc))))
        # Every pass this frame opens goes on this list and comes off it when the
        # code that opened it closes it, so the ``finally`` below can see exactly
        # which ones are still live. Without it, a raise between ``begin`` and
        # ``end`` -- the mesh ``ShaderCompileError`` that ``_encode_draws``
        # re-raises, or the overlay construction that ran unguarded here -- leaves a
        # wgpu render pass open on an encoder that is never finished, and the
        # ``post_resolves`` gate already counted a second pass for a frame that
        # never reached a submit.
        open_passes: List[Any] = []
        # Both names are read by the ``finally`` below, so both are bound before the ``try``
        # they belong to. ``post`` is the one that bites: pass A is opened and tracked before
        # the line that binds it, so a raise in between (``_encode_draws``, the overlay) makes
        # ``if dying is post`` an unbound local -- the cleanup then fails on its own way and
        # replaces the frame's real error.
        post: Optional[Any] = None
        post_end_failed = False
        try:
            if msaa is not None:
                render_pass = encoder.begin_render_pass(
                    color_attachments=[
                        {
                            "view": msaa[0],
                            # WebGPU resolves color attachments only -- there is no
                            # resolved depth to read behind this pass. That is the hard
                            # reason ``_encode_draws`` and ``draw_resolve`` stay here:
                            # the voxel resolve compares against real geometry depth
                            # with a normal less test, and a post-resolve pass has no
                            # scene depth left to compare with.
                            "resolve_target": view,
                            "load_op": wgpu.LoadOp.clear,
                            # Discard, not store. Pass finalization resolves a color
                            # attachment that names a resolve target before it looks at
                            # the store op, so the discard throws away the multisampled
                            # image after the resolve has already been written -- which is
                            # why this reads as a measurement rather than a deduction: on
                            # this device a bare pass A (4x attachments, 8x8 extent, red
                            # triangle on a clear quad) put 15 of 64 pixels in the resolve
                            # target with store and the same 15 with discard, and a full
                            # frame of the diagonal-edge scene read back byte identical
                            # across the two. What the multisampled image itself is worth
                            # after the pass is nothing: ``read_pixels`` copies the single
                            # sample target, pass B attaches its own depth, and the voxel
                            # resolve's depth compare runs inside this pass. Storing an
                            # extra 4x color image per frame buys a texture nobody reads.
                            "store_op": wgpu.StoreOp.discard,
                            "clear_value": clear,
                        }
                    ],
                    depth_stencil_attachment={
                        "view": msaa[1],
                        "depth_load_op": wgpu.LoadOp.clear,
                        # Same argument as the colour lane one level up, and it was already
                        # the answer for the stencil plane beside it: no later pass attaches
                        # this texture, so the write-back is pure traffic.
                        "depth_store_op": wgpu.StoreOp.discard,
                        "depth_clear_value": 1.0,
                        "stencil_load_op": wgpu.LoadOp.clear,
                        "stencil_store_op": wgpu.StoreOp.discard,
                        "stencil_clear_value": 0,
                    },
                )
                open_passes.append(render_pass)
            else:
                render_pass = encoder.begin_render_pass(
                    color_attachments=[
                        {
                            "view": view,
                            "resolve_target": None,
                            "load_op": wgpu.LoadOp.clear,
                            "store_op": wgpu.StoreOp.store,
                            "clear_value": clear,
                        }
                    ],
                    depth_stencil_attachment={
                        "view": self._depth_view_for(width, height),
                        "depth_load_op": wgpu.LoadOp.clear,
                        "depth_store_op": wgpu.StoreOp.store,
                        "depth_clear_value": 1.0,
                        # Cleared every frame, not only when the tint runs: wgpu-py reads these
                        # keys whenever the attached format carries a stencil aspect, so leaving
                        # them out raises KeyError, and a mark left over from the previous frame
                        # would veto this one's tint. Nothing reads the plane once the pass ends,
                        # so it is discarded rather than written back.
                        "stencil_load_op": wgpu.LoadOp.clear,
                        "stencil_store_op": wgpu.StoreOp.discard,
                        "stencil_clear_value": 0,
                    },
                )
                open_passes.append(render_pass)
            if self._background_enabled:
                # Costed on its own so a regression between this record and the next
                # one is attributable. Three render pass calls are what this is: no
                # buffer, texture, bind group or pipeline is created or written here,
                # and the pipeline and the frame bind group are built once in
                # __init__. Measured (stats()["last_background_ms"], 15 frames per
                # cell): 0.0031 to 0.0066 ms median at 800x500 and 1280x800, empty
                # draw list and a 50 draw asset selection, while the whole frame moves
                # by 0.004 to 0.037 ms on or off. Checked by BackgroundRecordCostTest.
                background_started = time.perf_counter()
                render_pass.set_pipeline(
                    self._pipelines[("background", self._sample_format, False,
                                    self._msaa_samples)])
                render_pass.set_bind_group(0, self._frame_group)
                render_pass.draw(3, 1)
                self._last_background_ms = (time.perf_counter() - background_started) * 1000.0
            else:
                self._last_background_ms = 0.0
            self._encode_draws(render_pass, resolve)
            if resolve:
                # Drawn last: the resolve writes voxel colour and depth with a normal
                # less comparison, so mesh geometry recorded above still occludes a
                # farther voxel and the voxels cover whatever is behind them. The draw
                # is unconditional because the finalize pass already published zero
                # instances for a frame whose representations were all culled.
                self._raster.draw_resolve(render_pass)
            self._last_jobs = jobs or []
            # -- pass B, the post-resolve single-sample pass (MSAA frames) ------
            # The tint moves behind the resolve on purpose. In a multisampled
            # attachment the stencil plane is per sample too, so two shells crossing
            # one pixel could each raise the mark on different samples and resolve to
            # a blend of layers -- exactly the failure HIGHLIGHT_STENCIL_FACE was built
            # to veto. After the resolve a pixel is one sample again and the
            # single-layer invariant keeps the meaning the tests freeze. The overlay
            # follows for legibility: a 4x resolve averages 1-pixel glyph stems toward
            # the frame behind them.
            #
            # Pass B needs no scene depth, and the pipelines it binds prove that: the
            # tint and the overlay both compare always and write no depth, so the only
            # per-pixel memory traffic here is the stencil, cleared fresh. The depth
            # plane gets a clear op for the same reason -- it is attached because wgpu
            # wants an op for it, not because anything reads it. The attachment sizes
            # match pass A's color target extent -- the single-sample view -- which is
            # what ``_depth_view_for`` was built for.
            post: Optional[Any] = None
            if msaa is not None:
                # Pass A closes before pass B opens -- wgpu takes one pass at a time per
                # encoder -- so it leaves the tracker here and the ``finally`` below is
                # left holding only pass B, or only pass A on a 1x frame.
                render_pass.end()
                open_passes.pop()
                tint_on = self._selection_highlight_enabled and self._debug_selection
                overlay_on = any(self._debug_layers.values())
                if tint_on or overlay_on:
                    post = encoder.begin_render_pass(
                        color_attachments=[
                            {
                                "view": view,
                                # Named, not omitted, exactly as the 1x pass names it: a single
                                # sample attachment cannot resolve, and the key being present
                                # says the pass was written that way on purpose.
                                "resolve_target": None,
                                # Load, not clear: pass A resolved the frame this pass
                                # blends on top of, and clearing would discard it. Store:
                                # this is the image the caller presents or read_pixels
                                # downloads.
                                "load_op": wgpu.LoadOp.load,
                                "store_op": wgpu.StoreOp.store,
                            }
                        ],
                        depth_stencil_attachment={
                            "view": self._depth_view_for(width, height),
                            # Cleared, not loaded. The two pipelines this pass can bind --
                            # the tint and the overlay -- both compare ``always`` and write
                            # no depth, so nothing here reads the plane, and the comment this
                            # line used to carry ("wgpu wants an op for the attachment those
                            # pipelines ignore") was right about the need and wrong about the
                            # choice: ``clear`` is just as much an op, and it skips reading
                            # back a depth image pass A already finished with. Measured byte
                            # identical to ``load`` on the diagonal edge scene, tint and
                            # overlay layers on.
                            "depth_load_op": wgpu.LoadOp.clear,
                            # Not optional any more: wgpu-py reads ``depth_clear_value``
                            # whenever the load op is clear and raises KeyError when the
                            # key is absent, which is the other half of what "wgpu wants an
                            # op" meant. The value matches pass A's and the 1x pass's.
                            "depth_clear_value": 1.0,
                            "depth_store_op": wgpu.StoreOp.discard,
                            # The tint marks from 0 here even on an MSAA frame: the plane
                            # pass A attached is a different texture, and the invariant
                            # counts layers within one pass regardless.
                            "stencil_load_op": wgpu.LoadOp.clear,
                            "stencil_store_op": wgpu.StoreOp.discard,
                            "stencil_clear_value": 0,
                        },
                    )
                    open_passes.append(post)
                    # Gate semantics: pass B is only opened when this frame records into
                    # it, so ``post_resolves`` counts frames that really resolved into a
                    # second pass, not every MSAA frame. The increment itself waits for
                    # the pass to close, below, because a frame that raised half way
                    # through pass B recorded nothing.
            else:
                post = render_pass
            if self._selection_highlight_enabled:
                if self._debug_selection:
                    self._encode_highlight(post)
                    if not self._highlight_matched:
                        # Contract 10.3: a switch that does nothing visible has to say
                        # why. Here it is on, nodes are selected, and no record on
                        # screen belongs to one of them.
                        self._note_frame(
                            "selection highlight is on and %d node ids are selected, but "
                            "no draw record of this frame names one of them"
                            % len(self._debug_selection)
                        )
                else:
                    self._note_frame(
                        "selection highlight is on but nothing is selected, so nothing "
                        "is tinted"
                    )
            if any(self._debug_layers.values()):
                # Recorded last: depth writes are off and the comparison is forced, so a
                # debug box stays visible while it is inside geometry. The vertex content
                # is static in world space, so only a state change rebuilds it, and the
                # projection happens in the vertex shader from the frame uniform. That is
                # why set_camera does not mark the overlay dirty.
                try:
                    overlay = self._ensure_overlay()
                except Exception as exc:
                    # Construction is the half that was unguarded here. The draw below it
                    # has always been guarded "because a frame may not be lost to" the
                    # overlay, and a device that refuses the overlay's module, buffer or
                    # pipeline loses the frame just as dead -- the layers are a
                    # diagnostic, not the scene. Same note text ``_refresh_overlay`` uses
                    # for the same failure inside its own try.
                    self._note("debug overlay unavailable (%s)" % sanitize(str(exc)))
                    overlay = None
                if overlay is not None:
                    if self._overlay_dirty:
                        self._refresh_overlay()
                    try:
                        overlay.draw(post, self._frame_group, width, height)
                    except Exception as exc:
                        self._note("debug overlay draw failed (%s)" % sanitize(str(exc)))
            elif self._overlay is not None and self._overlay_dirty:
                # The overlay's own note list is written by ``set_content``, and
                # ``_refresh_overlay`` is its only caller. Left inside the branch above, the
                # list survived every layer being switched off: the sentences of the last lit
                # frame replayed in ``fidelity_notes()["overlay"]`` forever, and the status
                # line repainted them as the state of a frame that draws no overlay at all.
                # So the empty content goes down once, on the same edge that would have
                # rebuilt it. Not through ``_refresh_overlay``: with every layer off that call
                # would allocate the font atlas to learn there is nothing to label.  Guarded
                # like the draw above it, because a frame may not be lost to the call that
                # only meant to tidy a note list -- and it says so when the tidy fails, since
                # the stale lane is then exactly what is still on screen.
                try:
                    self._overlay.set_content((), (), ())
                except Exception as exc:
                    self._note("debug overlay clear failed (%s)" % sanitize(str(exc)))
                self._overlay_dirty = False
        finally:
            # Normal path this closes pass B (or pass A on a 1x frame); on a raise it
            # closes whatever is still open, innermost first, so no pass outlives the
            # frame that opened it. Each end is guarded: an exception is already in
            # flight and must not be replaced by the cleanup, and a pass wgpu already
            # took down on its own has nothing left to close.
            while open_passes:
                dying = open_passes.pop()
                try:
                    dying.end()
                except Exception as exc:
                    # One pass of one frame, so the frame lane: the session lane keeps
                    # only sentences that stay true, and this one stops being true the
                    # moment the next frame closes cleanly (10.71).
                    self._note_frame(
                        "render pass end failed (%s)" % sanitize(str(exc)))
                    if dying is post:
                        # wgpu keeps the encoder locked to the pass that never closed,
                        # so the submit below fails with a validation error about the
                        # lock rather than this cause. Counting the frame here would
                        # bill the very thing the gate exists to rule out.
                        post_end_failed = True
        if (post is not None and post is not render_pass
                and not post_end_failed):
            # Only a frame that got here recorded a second pass end to end. Counting it
            # at the ``begin`` said a post-resolve pass happened for a frame whose draw
            # raised, which is the one thing this gate is supposed to rule out.
            self._post_resolves += 1
        # Appended after every pass, so the map that follows can only resolve once the frame
        # above it has retired. See ``CompletionSentinel``.
        sentinel = self._arm_gpu_sentinel(encoder)
        submitted = time.perf_counter()
        self._queue.submit([encoder.finish()])
        submit_done = time.perf_counter()
        self._last_submit_ms = (submit_done - submitted) * 1000.0
        self._last_frame_ms = (submit_done - started) * 1000.0
        self._collect_gpu_sentinel(sentinel, submitted)
        self._frames += 1
        # The target now holds this scene, so this is the revision a readback of it
        # describes. See read_pixels: the memo is keyed on the frame that was drawn,
        # not on whatever state a setter moved afterwards.
        self._frame_scene_revision = self._scene_revision
        return self._last_frame_ms

    def _touch(self, cache: Dict[Any, Any], key: Any) -> None:
        """Move one cache entry to the young end, making the order recency based.

        A plain dict is already insertion ordered, so popping and re-inserting is the
        whole LRU operation. Without this the two caches below are FIFO: they evict the
        oldest *created* texture, and a size that is being used every frame still ages
        out. Measured on the real device with 41 requests over 21 distinct extents, a
        hot extent interleaved with a stream of one-shot sizes: the FIFO order built 26
        depth textures and 52 multisampled ones (26 pairs) where 21 of each is the whole
        working set, so the size the caller kept returning to was allocated five times
        over. The promotion bounds builds at that working set: measured across the same
        run each cache peaks at four textures resident -- the cap is what holds residency
        down, not the working set -- and 21 is how many it builds in total. A 4x pair is
        the more expensive of the two to rebuild twice.
        """
        cache[key] = cache.pop(key)

    def _evict_views(self, cache: Dict[Any, Any], keep: Sequence[Any],
                     release: Any) -> None:
        """Retire least recently used view entries until the cache fits the cap.

        ``keep`` names the entries the current frame still needs -- the extent just built
        and the extent the frame is drawing to -- so a hot size cannot be evicted in favour
        of a one-shot one. Those two are also the only keys that can be unreachable here:
        each caller returns from its primary fast path before the cache is consulted, so an
        entry under the internal extent is a leftover rather than a live hit. ``release``
        takes the cached value and owns the error handling; both callers hand it
        ``_release_textures``, which is best effort by design. Eviction stops when nothing
        but protected keys is left, so the cap is a floor of ``VIEW_CACHE_LIMIT`` plus the
        protected entries, not a ceiling the cache is guaranteed to sit under.
        """
        while len(cache) > VIEW_CACHE_LIMIT:
            for stale_key in list(cache.keys()):
                if stale_key in keep:
                    continue
                release(cache.pop(stale_key))
                break
            else:
                return

    def _depth_view_for(self, width: int, height: int) -> Any:
        """Return a depth view matching the active color attachment size.

        wgpu requires the depth and color attachments of one render pass to have
        the same dimensions, so drawing into a canvas backbuffer whose size the
        caller did not push through ``resize()`` still needs its own depth
        texture. Small LRU so a live window resize cannot leak one per frame: a hit
        promotes the key (``_touch``) and eviction takes the least recently used entry
        that is neither the size being created nor the internal one.
        """
        if (width, height) == (self._width, self._height) and self._depth_view is not None:
            return self._depth_view
        key = (int(width), int(height))
        cached = self._depth_cache.get(key)
        if cached is not None:
            self._touch(self._depth_cache, key)
            return cached[1]
        texture = self._device.create_texture(
            label="atree-depth-%dx%d" % key,
            size=(key[0], key[1], 1),
            format=self._depth_format,
            usage=int(wgpu.TextureUsage.RENDER_ATTACHMENT),
        )
        view = texture.create_view(label="atree-depth-view-%dx%d" % key)
        self._depth_cache[key] = (texture, view)
        self._evict_views(
            self._depth_cache,
            (key, (self._width, self._height)),
            lambda stale: self._release_textures((stale[0],)),
        )
        return view

    def _msaa_views_for(self, width: int, height: int) -> Tuple[Any, Any]:
        """Return the multisampled color and depth views for one render extent.

        The same extent rule ``_depth_view_for`` documents for a single-sample pass:
        wgpu matches every attachment of a pass against the others, so a canvas
        backbuffer that never went through ``resize`` needs its own MSAA pair, not
        the internal-extent one. Same LRU rule for the same reason -- a live window
        drag must not leave one 4x pair per intermediate size, and a hit promotes the
        key so the extents a session keeps returning to are the ones that survive.
        Creation failures raise to ``_render``, which decides the one-way fallback there.
        """
        if (width, height) == self._msaa_primary_size and self._msaa_color_view is not None:
            return self._msaa_color_view, self._msaa_depth_view
        key = (int(width), int(height))
        cached = self._msaa_cache.get(key)
        if cached is not None:
            self._touch(self._msaa_cache, key)
            return cached[1], cached[3]
        pair = self._build_msaa_pair(*key)
        self._msaa_cache[key] = pair
        self._evict_views(
            self._msaa_cache,
            (key, self._msaa_primary_size),
            lambda stale: self._release_textures((stale[0], stale[2])),
        )
        return pair[1], pair[3]

    def last_frame_ms(self) -> float:
        """CPU wall clock milliseconds of the last frame: encode plus the ``submit`` call.

        Not a GPU number. The work this frame submitted is still in flight when this
        returns unless :meth:`set_gpu_wait_measurement` is on, in which case
        :meth:`last_gpu_wait_ms` is the one that talks about the device.
        """
        return float(self._last_frame_ms)

    def last_submit_ms(self) -> float:
        """CPU milliseconds spent inside ``queue.submit`` for the last frame."""
        return float(self._last_submit_ms)

    # -- gpu completion measurement -----------------------------------------

    def set_gpu_wait_measurement(self, enabled: bool) -> bool:
        """Ask for the completion-waiting number on every following frame.

        Turning it on makes ``_render`` append a four byte sentinel copy to the frame's own
        encoder and block on mapping it after the submit, which is the only way to know when
        the GPU finished with wgpu's Python API on a feature-free device. The block is the
        point and the cost: an interactive paint path must not pay it, so the default stays
        off and a caller that is measuring a frame -- the CLI frame door, an acceptance run,
        :mod:`tools.gpu_wait_baseline` -- turns it on. Returns the settled state, so a caller
        that handed in a renderer without this door can tell.
        """
        self._gpu_wait_measure = bool(enabled)
        if not self._gpu_wait_measure:
            # The number a caller is not asking for must not survive as the number this
            # frame produced: the frame after a switch off measured no completion.
            self._last_gpu_wait_ms = None
        return self._gpu_wait_measure

    def gpu_wait_measurement(self) -> bool:
        """Whether the next frame will be waited on."""
        return bool(self._gpu_wait_measure)

    def last_gpu_wait_ms(self) -> Optional[float]:
        """Milliseconds from just before the last submit until the device was known done.

        ``None`` for a frame that was not waited on, for a probe the device refused, and for
        a renderer that never drew: contract 9.5 keeps "the GPU was instant" and "nobody
        looked" apart, and 0.0 is a claim about the first one.
        """
        return None if self._last_gpu_wait_ms is None else float(self._last_gpu_wait_ms)

    def _arm_gpu_sentinel(self, encoder: Any) -> Optional[Any]:
        """Append the completion sentinel to ``encoder``; the handle to wait on, or ``None``."""
        self._last_gpu_wait_ms = None
        if not self._gpu_wait_measure or self._disposed:
            return None
        if self._gpu_sentinel is None:
            self._gpu_sentinel = gpu_time_module.CompletionSentinel(self._device)
        if not self._gpu_sentinel.arm(encoder):
            self._note_frame(
                "gpu completion probe refused (%s)" % self._gpu_sentinel.error)
            return None
        return self._gpu_sentinel

    def _collect_gpu_sentinel(self, sentinel: Optional[Any], started: float) -> None:
        """Block on the armed sentinel and publish the wait, or say that nothing was measured."""
        if sentinel is None:
            return
        self._last_gpu_wait_ms = sentinel.collect(started)
        if self._last_gpu_wait_ms is None:
            self._note_frame(
                "gpu completion probe refused (%s)" % sentinel.error)

    @property
    def frame_count(self) -> int:
        return self._frames

    def resize(self, width: int, height: int) -> None:
        """Resize the internal color, depth and readback targets."""
        width = max(1, int(width))
        height = max(1, int(height))
        if (width, height) == (self._width, self._height):
            return
        self._width = width
        self._height = height
        self._target_size = None
        self._ensure_targets()
        # One cell per pixel: the buffer only changes size here, never per frame.
        if self._raster is not None:
            self._raster.resize(width, height)
        if self._attached is not None:
            self._attached["width"] = width
            self._attached["height"] = height
        if self._overlay is not None:
            # Screen anchored labels and the pixel space of the line list both
            # depend on the extent, so the viewport uniform has to be rewritten.
            self._overlay.resize(width, height)

    # -- readback -----------------------------------------------------------

    def read_pixels(self, refresh: bool = False, converge: bool = True) -> np.ndarray:
        """Copy the internal color target back as a contiguous ``(H, W, 4)`` uint8.

        ``bytes_per_row`` must be a multiple of 256, so the download buffer is
        padded and the padding is sliced off after mapping. Only the internal
        target is readable: a canvas backbuffer is presented by rendercanvas and
        reading it every frame would stall the swapchain. Call ``render()`` (or
        ``offscreen.render_to_array``) first. A frame that went to an attached view is
        not in the readable target either, so a readback after one redraws the scene into
        it rather than returning the frame that preceded the attachment;
        ``stats()["gates"]["readback_repaints"]`` counts those redraws.

        Contract 10.32 makes one readback serve a frame. The viewer downloads the
        same target twice per presented frame -- the controller computes its pixel
        evidence, the viewport builds its bitmap -- and a second copy of a target
        nobody redrew between the two calls can only return the same bytes. So the
        result is memoed against the thing that decides those bytes: the color
        target generation, the size, and the scene revision ``_render`` recorded for
        the frame now in the target. A new frame, a new target or a new size is a
        new key and takes the full path; ``refresh`` skips the memo for a caller
        that wants a read of the device rather than of the cache.

        The array is the memo, so within one frame both callers get the same object
        and neither may write into it (nothing in this repository does; the pixel
        evidence path only reduces it). ``read_mapped`` hands back its own copy of
        the mapped range, which is what makes it safe to reuse the one persistent
        staging buffer for the next frame instead of allocating ten megabytes per
        read.

        ``converge`` is the ARP catch-up switch, and it exists because the sentence above
        about a caller having no pump is only true of some callers. ``True`` -- the default,
        so a caller that does not name it keeps the picture it always got -- draws the frames
        the accumulation still wants before the copy. ``False`` is for a caller that has a
        pump and is using it: ``ui/viewport_tab.py`` rides the same accumulation out across
        its own ticks (``_pump_arp_convergence``), so a blit that also caught up inline paid
        for the frames twice. Paying twice is not a small tax. The figures below were read off a
        live window with ``tools/window_frame_time.py --arp on --arm mesh --seconds 6 --settle 4``
        -- the shipped ``MainWindow`` on the native Qt platform, 1280x720 LOGICAL. Its device
        extent is whatever the platform ratio makes of that: 2240x1124 on this box at its 1.75
        device pixel ratio, and 1280x642 at ratio 1.0. This renderer never sees a pixel ratio --
        the one door that applies it is ``ui/viewport_tab.py:physical_size``, which is the whole
        reason the window can be bigger than the surface the ceiling was certified on.
        ``tools/gpu_frame_time.py`` certifies the ceiling on DEVICE pixels (its ``ACCEPTANCE_SIZES``
        are 1280x720 and 1920x1080), so at ratio 1.75 the window paints 2.73 the texels of the
        smaller target and 1.21 of the larger; the same arm's GPU span measured 2.1 ms at
        1280x720 against 6.2 ms at 2240x1124 while its host encode barely moved. That is said out
        loud rather than fixed: rendering at logical size and letting Qt upscale is a visible
        quality change and the owner's call, not a merge's. Both instruments now name the extent
        they measured and the window record carries the texel ratio beside it. The node set is the
        one the acceptance run is shot at: the 146 leaf nodes of the tier D cherry tree and only
        those, each on the arm it asks for, so every row the mesh arm puts on the frame is a mesh
        row. ``tools/gpu_frame_time.py`` certifies the GPU ceiling on that same node set and the
        window instrument refuses a draw set that contradicts its own arm label, which is what makes
        the two sets of figures comparable. Six seconds of continuous orbit, the card warm, and
        stated rather than hidden: other lanes were live on this GPU throughout, with utilisation
        samples of 25 to 51 percent and clock samples of 1830 to 2730 MHz across these runs, so the
        numbers below carry the ratio between the arms, not a certified rate.

        * presentation read taking the inline catch-up: 21 frames on screen in 6 s, 3.5 a second,
          307 ms median between presented frames, ``stats()["arp"]["frames"]`` advancing 32 per
          presented frame (31 of them inside the one readback).
        * presentation read declining it, which is what this branch does: 216 to 226 frames,
          36 to 38 a second, 26 to 28 ms between presented frames, and exactly 1 accumulation
          frame per presented one. Of that span about 11 ms is the ARP encode, and about 10 ms is
          this read -- ``map_sync`` and ``read_mapped`` below, the lane the GPU wait lands in
          because a bitmap presentation has no swapchain to pace it, and the lane that grows with
          the device extent (4.8 to 9.2 ms at a million texels against 9.8 to 12.6 ms at 2.5
          million).
        * ARP off on the same route: 359 frames, 60 a second, 16.6 ms each -- and 16.6 ms is the
          16 ms pump interval, not the price of the frame. Per tick of work an ARP-off frame needs
          about 10 ms at that extent, and the same arm handed a 6 ms interval presents 88 frames a
          second on 8.3 ms of work, so the idle baseline is timer-paced with room inside it. The
          sentence that follows is therefore not "ARP costs 11 ms more than a 16.6 ms baseline"; it
          is "ARP needs about 24 ms of the 16 ms interval, the pump stopped being what sets the
          cadence, and 16.6 ms is the best rate the timer can still hand a 10 ms frame."

        The card's ``RENDER`` row tracks that wall clock rather than the encode: 20 to 27 ms on the
        declining arm against 325 ms on the inline one, while ``last_frame_ms`` -- the bracket round
        one encode -- reads 8 to 12 ms on both. That is the shape of the complaint that a laggy
        window keeps reporting 9 ms, and the row is fed from the tab's presentation clock now, so
        it moves with the tick that delivers the frame instead of with the draw inside it. What the
        eye gets is one step slower again: the widget repainted every 53 to 56 ms on the declining
        arm against every 614 ms inline, because two presented frames share one paint.
        A readback that declines the catch-up says so where a caller can
        read it: the ``arp`` note lane gains the line and
        ``stats()["arp"]["readback_unconverged"]`` counts them, so an unsettled picture is
        never mistaken for a settled one.
        """
        if self._color_texture is None:
            raise RuntimeError("renderer has no color target, call render() first")
        width, height = self._width, self._height
        if self._frame_target != "internal":
            # The frame the caller means is the one that went to the canvas, and the
            # readable target never saw it: it holds whatever offscreen frame came before.
            # So draw it where it can be read. Only a presentation that drew into an
            # attached canvas leaves an external target behind for a later read; the
            # Windows route in ``ui/viewport_tab.py`` draws offscreen and blits a read of
            # that same internal target, so its per-frame blit takes no repaint here at all
            # (``_readback_repaints`` stays 0 across a live orbit).
            self._readback_repaints += 1
            self._render(self._color_view, width, height)
        # An ARP picture is accumulated over frames, and a caller that downloads it has no
        # pump to wait on, so the frames it still wants are drawn here first. Returns
        # without touching a counter when ARP is off (SPEC 7.1).
        if converge:
            self._arp_converge()
        else:
            self._arp_disclose_unconverged()
        key = (
            int(self._target_generation),
            int(width),
            int(height),
            int(self._frame_scene_revision),
            int(self._frames),
        )
        cached = self._read_cache
        if not refresh and cached is not None and cached["key"] == key:
            self._readback_hits += 1
            return cached["array"]
        stride = ((width * 4 + 255) // 256) * 256
        buffer, owns_buffer = self._readback_buffer(stride, height)
        encoder = self._device.create_command_encoder(label="atree-readback")
        encoder.copy_texture_to_buffer(
            {
                "texture": self._color_texture,
                "mip_level": 0,
                "origin": (0, 0, 0),
            },
            {
                "buffer": buffer,
                "offset": 0,
                "bytes_per_row": stride,
                "rows_per_image": height,
            },
            (width, height, 1),
        )
        self._queue.submit([encoder.finish()])
        self._readback_submits += 1
        try:
            buffer.map_sync(wgpu.MapMode.READ)
            raw = buffer.read_mapped()
            array = np.frombuffer(raw, np.uint8).reshape(height, stride // 4, 4)
            array = np.ascontiguousarray(array[:, :width, :])
        finally:
            # The unmap stays swallowed: a map that failed has to report the map
            # failure, not the cleanup (see the readback teardown contract).
            try:
                buffer.unmap()
            except Exception:
                pass
            if owns_buffer:
                # Only a buffer this call allocated, never the persistent target
                # sized one: that one is retired by ``_ensure_targets`` after the
                # synchronous readback above has completed, so nothing submitted can
                # still name it here.
                try:
                    buffer.destroy()
                except Exception:
                    pass
        self._read_cache = {"key": key, "array": array}
        return array

    def invalidate_readback(self) -> None:
        """Drop the ``read_pixels`` memo without touching the device.

        Every path the renderer itself takes already moves the key: a frame
        records a new scene revision, ``_ensure_targets`` reallocates the target and
        clears the memo, ``dispose`` drops it. This exists for a caller that writes
        into the color texture behind the renderer's back and needs the next read to
        come from the device.
        """
        self._read_cache = None

    def read_pixels_pipelined(self, converge: bool = False) -> Optional[Tuple[np.ndarray, int]]:
        """``(pixels, frame)`` copied one encode ago, or ``None``; this call never blocks.

        The window pays for a synchronous read twice over: ``map_sync`` sits on the GPU until the
        copy lands (2.109 ms median, 4.095 ms worst over a 3 s orbit at the window's own
        1280x642 extent, inside a 19.58 ms tick), and the binding adds a defensive empty submission
        before a ``READ`` map because wgpu-native can otherwise hand back zeros. Neither wait buys
        the presentation anything it uses on that tick -- the pixels go to a bitmap the widget
        paints some milliseconds later anyway. So the copy is issued on this encode and harvested
        on the next: the wait moves off the interaction path and into the gap between ticks, where
        the device is already done with it, and the price is one frame of latency -- the frame of
        latency a swapchain gives for free, which is the route the platform ruling closed.

        The returned array carries the frame number it was copied from, because "which frame is
        this" stops being answerable from the counter the caller last drew. A frame number is the
        only thing that can invalidate it, and it is the same reason the picture is *not* written
        into :attr:`_read_cache`: that memo promises "the frame now in the color target", and a
        pipelined array promises one frame less.

        ``converge`` is refused here rather than honoured: pumping the accumulation from a second
        door is exactly the second call site ``tests.test_advrender_seam`` audits
        ``_arp_converge`` against -- a screenshot flowing through both would draw the same frames
        twice. It also contradicts this method's own promise, since a pump blocks by definition.
        A caller that needs the settled picture now names :meth:`read_pixels`, the audited single
        site; a pipelined caller rides its pump and the door only discloses a short history
        (:meth:`_arp_disclose_unconverged`), the same sentence the synchronous decline writes.

        ``None`` means the door has nothing to offer -- no frame drawn yet, the last frame went to
        an attached canvas rather than the readable target, or the first ticks before any copy
        completes. A caller that needs a picture now uses :meth:`read_pixels`; a caller that rides a
        pump keeps the bitmap it is holding and takes the next one.
        """
        if converge:
            raise ValueError("read_pixels_pipelined never pumps: a settled picture is "
                             "read_pixels' job, not this door's")
        if self._color_texture is None or self._frame_target != "internal":
            # Repainting a frame that went to a canvas is read_pixels' job, not this one: the
            # pipelined door only copies the target it was told about when it issued the copy.
            return None
        width, height = self._width, self._height
        stride = ((width * 4 + 255) // 256) * 256
        generation = int(self._target_generation)
        harvested = False
        live: List[Dict[str, Any]] = []
        for slot in self._read_slots:
            if int(slot["generation"]) != generation:
                # The texture that buffer was copied from is gone; the bytes would describe a frame
                # no caller can name, so the copy is retired with it rather than delivered stale.
                self._retire_slot(slot)
                self._readback_drops += 1
                continue
            state = str(getattr(slot["buffer"], "map_state", ""))
            if state != "mapped":
                promise = slot.get("promise")
                if not _map_promise_done(promise):
                    # Still walking the queue: the copy lives on the tick's other side.
                    live.append(slot)
                    continue
                # The promise input has arrived on the device's poll thread, but the
                # handler that flips ``map_state`` runs on this thread and only when the
                # promise is resolved -- and with no asyncio loop in this process nothing
                # resolves it by itself. The door does, and it does not block: waiting on
                # an arrived promise is a flag check (measured 0.047 ms).
                try:
                    promise.sync_wait()
                except Exception:
                    self._retire_slot(slot)
                    self._readback_drops += 1
                    continue
                state = str(getattr(slot["buffer"], "map_state", ""))
            if state == "mapped":
                array = self._harvest_slot(slot)
                self._retire_slot(slot)
                if array is not None:
                    self._read_delivered = (array, int(slot["frames"]))
                    self._readback_harvests += 1
                    harvested = True
                continue
            if state in ("pending", "unmapped"):
                live.append(slot)
                continue
            self._retire_slot(slot)
            self._readback_drops += 1
        self._read_slots = live
        if not harvested and live:
            self._readback_waits += 1
        # The catch-up disclosure runs on every pipelined read: the door never pumps, so a
        # caller riding a pump still gets the sentence when the picture it just took is one
        # the accumulation had not finished with.
        self._arp_disclose_unconverged()
        self._issue_copy(stride, height, generation)
        return self._read_delivered

    def drain_readback(self) -> Optional[Tuple[np.ndarray, int]]:
        """Wait once for the copy still in flight and hand back its pixels, or ``None``.

        This is the pipelined door's other half. One frame of latency is only honest while ticks
        keep coming: the tick that stops an idle pump would otherwise leave the newest frame sitting
        in a staging buffer nobody harvests, and a window that has stopped moving would go on showing
        a picture one accumulation frame short of the one it drew -- which is exactly the settled
        frame a still camera or an export needs. Blocking is cheap here and expensive on a live tick,
        so it is paid here, once, on the tick that has no successor.
        """
        if not self._read_slots:
            return None
        generation = int(self._target_generation)
        for slot in list(self._read_slots):
            self._read_slots.remove(slot)
            if int(slot["generation"]) != generation:
                self._retire_slot(slot)
                self._readback_drops += 1
                continue
            try:
                state = str(getattr(slot["buffer"], "map_state", ""))
                if state == "pending":
                    # Wait on the promise this door made. The binding completes the map on the
                    # device's poll thread, and a pending buffer cannot take a fresh ``map_sync``
                    # (the binding rejects a map on anything not unmapped), so the promise is the
                    # only honest wait for a copy a live tick left in flight -- which is precisely
                    # the frame this method exists to deliver.
                    promise = slot.get("promise")
                    if promise is not None:
                        promise.sync_wait()
                    state = str(getattr(slot["buffer"], "map_state", ""))
                if state != "mapped":
                    slot["buffer"].map_sync(wgpu.MapMode.READ)
            except Exception:
                # A map that will not complete leaves the previous picture in place; the caller has
                # a bitmap on screen and losing it is not what a failed wait is for.
                self._retire_slot(slot)
                self._readback_drops += 1
                continue
            array = self._harvest_slot(slot)
            self._retire_slot(slot)
            if array is not None:
                self._read_delivered = (array, int(slot["frames"]))
                self._readback_harvests += 1
        return self._read_delivered

    def _issue_copy(self, stride: int, height: int, generation: int) -> None:
        """Submit this frame's ``color -> buffer`` copy and start its map without waiting on it."""
        buffer = self._pool_buffer(stride, height)
        if buffer is None:
            self._readback_stalls += 1
            return
        try:
            encoder = self._device.create_command_encoder(label="atree-readback-pipe")
            encoder.copy_texture_to_buffer(
                {"texture": self._color_texture, "mip_level": 0, "origin": (0, 0, 0)},
                {"buffer": buffer, "offset": 0, "bytes_per_row": int(stride),
                 "rows_per_image": int(height)},
                (self._width, self._height, 1),
            )
            self._queue.submit([encoder.finish()])
        except Exception:
            # A refused submission leaves the buffer free for the next tick; the caller keeps the
            # pixels it already has instead of being handed a buffer nothing wrote.
            return
        self._readback_submits += 1
        try:
            # ``READ_NOSYNC`` is the mode that skips the binding's defensive empty submit; the
            # submission above is the sync this copy needs and it is already in the queue.
            # The binding completes the map from the device's poll thread, so the promise is
            # kept with the slot: a buffer already ``pending`` cannot take a second map (the
            # binding answers "Can only map a buffer if its currently unmapped"), which makes
            # this promise the only honest way :meth:`drain_readback` can wait for a copy a
            # live tick left pending.
            promise = buffer.map_async("READ_NOSYNC")
        except Exception:
            return
        self._read_slots.append({"buffer": buffer, "frames": int(self._frames),
                                 "stride": int(stride), "height": int(height),
                                 "generation": int(generation), "promise": promise})

    def _pool_buffer(self, stride: int, height: int) -> Optional[Any]:
        """A free staging buffer for a ``stride * height`` copy, two of them at most."""
        needed = int(stride) * int(height)
        busy = {id(entry["buffer"]) for entry in self._read_slots}
        keep: List[Dict[str, Any]] = []
        for entry in self._read_pool:
            if id(entry["buffer"]) in busy or (int(entry["stride"]), int(entry["height"])) == (
                    int(stride), int(height)):
                keep.append(entry)
                continue
            # A buffer sized for a target that is gone cannot carry this copy's row stride, so it
            # goes back to the device instead of squatting in the pool and blocking the door.
            try:
                entry["buffer"].destroy()
            except Exception:
                pass
        self._read_pool = keep
        for entry in self._read_pool:
            if int(entry["stride"]) == int(stride) and id(entry["buffer"]) not in busy:
                return entry["buffer"]
        if len(self._read_pool) >= 2:
            return None
        buffer = self._device.create_buffer(
            label="atree-readback-pipe", size=needed,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
        )
        self._readback_buffer_creates += 1
        self._read_pool.append({"stride": int(stride), "height": int(height), "buffer": buffer})
        return buffer

    def _harvest_slot(self, slot: Dict[str, Any]) -> Optional[np.ndarray]:
        """Copy a mapped slot out as ``(H, W, 4)`` uint8; ``None`` when the map says nothing."""
        stride = int(slot["stride"])
        height = int(slot["height"])
        if stride <= 0 or height <= 0:
            return None
        try:
            raw = slot["buffer"].read_mapped()
        except Exception:
            return None
        try:
            array = np.frombuffer(raw, np.uint8).reshape(height, stride // 4, 4)
            return np.ascontiguousarray(array[:, : self._width, :])
        except Exception:
            return None

    def _retire_slot(self, slot: Dict[str, Any]) -> None:
        """Unmap a slot so its buffer is free for the next copy."""
        try:
            slot["buffer"].unmap()
        except Exception:
            pass

    def reset_read_pipeline(self) -> None:
        """Drop every in-flight copy and the buffers that held them.

        Called when the color target is rebuilt or the device goes away: the textures those copies
        name are gone, so their bytes would describe a frame nobody can point at.
        """
        for slot in list(self._read_slots):
            self._retire_slot(slot)
        self._read_slots = []
        for entry in self._read_pool:
            try:
                entry["buffer"].destroy()
            except Exception:
                pass
        self._read_pool = []
        self._read_delivered = None

    def _readback_buffer(self, stride: int, height: int) -> Tuple[Any, bool]:
        """Return ``(buffer, allocated_here)`` for one ``stride * height`` readback.

        ``_ensure_targets`` already keeps one COPY_DST | MAP_READ buffer sized to
        the internal target, and it is the buffer the contract has always intended
        for the download; until now ``read_pixels`` ignored it and allocated a fresh
        one per call. The persistent buffer is returned whenever it still matches
        the target, and a caller that gets a temporary one (a size the targets have
        not been rebuilt for yet) is told to destroy it, which is the pre 10.32
        shape. Either way the caller maps, copies and unmaps, so the buffer is only
        ever held by one readback at a time.
        """
        needed = int(stride) * int(height)
        buffer = self._read_buffer
        if (
            buffer is not None
            and int(self._read_stride) == int(stride)
            and int(getattr(buffer, "size", 0)) >= needed
        ):
            return buffer, False
        allocated = self._device.create_buffer(
            label="atree-readback-temp",
            size=needed,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
        )
        self._readback_buffer_creates += 1
        return allocated, True

    # -- diagnostics / teardown --------------------------------------------

    def fidelity_notes(self) -> Dict[str, Any]:
        """Every substitution this renderer recorded, keyed by the lane that made it.

        ``_note``, the material table, the voxel compute pass and the overlay each keep a
        list for a condition that still leaves a frame on screen: a draw given row 0 of a
        table, a voxel range the compute pass declined to clip, a texture bound at a
        fraction of its stored size, a node list cut at its ceiling.  None of them is an
        error, and all of them are the difference between a picture of the asset and a
        picture of a fallback, so they have to be readable in one call by the CLI reply
        and the status panel alike.

        Two answers, not one.  An empty list means that lane answered for itself and found
        nothing; ``None`` means the lane does not exist, so nothing was ever collected --
        the distinction contract 10.71 says an empty answer may not be read as.  A clean
        frame of a loaded asset reports five empty lists, and that is the contract's
        requirement, not a defect; a session that never selected the compute backend
        reports ``voxel_compute: None``, because there is no raster to have stayed quiet.

        Scopes differ per lane, and the lane name is the scope: ``frame`` is the frame now
        in the target (its draw set plus the pipeline decisions of the pass that recorded
        it, both dropped by the next frame), ``runtime`` and ``material`` outlive frames,
        ``voxel_compute`` and ``overlay`` are their sub-reporters' current state. The
        tint pass has no lane here: ``selection_highlight_state()`` is counts, not
        sentences, so it rides in ``stats()`` and the sentences it provokes (switch on
        and nothing tinted) are ``frame`` lane entries.
        """
        notes: Dict[str, Any] = {
            "frame": self._frame_lane(),
            "runtime": list(self._runtime_notes),
            "material": list(self._materials.notes),
            "voxel_compute": (
                list(self._raster.notes) if self._raster is not None else None),
            "overlay": (
                list(self._overlay.notes) if self._overlay is not None else None),
            # The ARP lane: ``None`` while no ARP frame has ever run in this session,
            # ``[]`` once the switch has been tried and the current picture left nothing
            # to disclose, and one sentence per inert switch or degraded stage while an
            # ARP frame is what is on screen. SPEC 7.1 froze the three answers.
            "arp": self._arp_note_lane(),
        }
        return notes

    def _frame_lane(self) -> List[str]:
        """The ``frame`` lane: the draw set's substitutions plus this frame's own.

        ``RenderStats.notes`` is rebuilt by ``set_items``, so it describes the records on
        screen; ``_frame_notes`` is rebuilt by ``_render``, so it describes the pass that
        recorded them. Both answer for the frame a reader is looking at, and neither is a
        session claim, so one lane carries both -- and ``stats()["notes"]`` carries the
        same list, so the two routes into this block cannot disagree.
        """
        return list(self._stats.notes) + list(self._frame_notes)

    def stats(self) -> Dict[str, Any]:
        data = self._stats.as_dict()
        # The merged frame lane, so a reader that only has ``stats`` sees the same list
        # ``fidelity_notes`` hands the CLI reply instead of a second, narrower shape.
        data["notes"] = self._frame_lane()
        if self._raster is not None:
            data["voxel_compute"] = self._raster.stats()
        data["overlay"] = (
            self._overlay.stats()
            if self._overlay is not None
            else debug_overlay_module.idle_stats(self._debug_layers)
        )
        data.update(
            {
                "frames": self._frames,
                "frame_pending": bool(self._frame_dirty),
                "frame_flushes": int(self._frame_flushes),
                "last_frame_ms": round(self._last_frame_ms, 3),
                "last_submit_ms": round(self._last_submit_ms, 3),
                # The GPU side reading, ``None`` whenever nobody waited on the frame. Not
                # rounded to 0.0 in that case: contract 9.5.
                "last_gpu_wait_ms": (None if self._last_gpu_wait_ms is None
                                     else round(self._last_gpu_wait_ms, 3)),
                "gpu_wait_measured": bool(self._gpu_wait_measure),
                "gpu_wait_probe": (self._gpu_sentinel.error if self._gpu_sentinel is not None
                                   and self._gpu_sentinel.error else ""),
                # Four decimals, not three: this record is tens of microseconds, and
                # rounding it to milliseconds would report 0.0 for every frame.
                "last_background_ms": round(self._last_background_ms, 4),
                "channel": self._channel,
                "channel_code": self._channel_code,
                "voxel_fallbacks": int(self._voxel_fallback_ranges)
                + int(self._voxel_witness_fallbacks),
                # Which half of that total came from where. A witness fallback is a range
                # the raster took and, per the last settled sample, did not write: it is a
                # loss the compute path named itself rather than one it declined.
                "voxel_refused_ranges": int(self._voxel_fallback_ranges),
                "voxel_witness_ranges": int(self._voxel_witness_fallbacks),
                "voxel_witness_armed": bool(self._voxel_witness_arm),
                "vertex_color_mode": self.vertex_color_mode(),
                "sample_format": self._sample_format,
                "srgb_target": bool(self._srgb_target),
                # The MSAA answer in three fields: what was asked (the constant),
                # what runs, and why anything else would have. A reader that sees
                # ``msaa_samples`` below ``msaa_requested`` must find the reason in
                # ``msaa_fallback``; the empty string is the claim that nothing
                # fell back, so it is never load-bearing on its own.
                "msaa_requested": int(self._msaa_requested),
                "msaa_samples": int(self._msaa_samples),
                "msaa_fallback": str(self._msaa_fallback),
                # The ARP answer in the same three field shape: what was asked, what is
                # running, and the sentence that explains a difference. Always present, so
                # a reader that only has ``stats`` can tell "off" from "on but missing".
                "arp": self._arp_section(),
                "alpha_clip": self._alpha_clip,
                "size": [self._width, self._height],
                "voxel_backend": self._voxel_backend,
                "voxel_granularity": self._voxel_granularity,
                "debug_layers": self.debug_layers(),
                "selection_highlight": self.selection_highlight_state(),
                "attached": bool(self._attached is not None),
                "runtime_notes": list(self._runtime_notes),
                "geometry": self._cache.stats(),
                "materials": self._materials.stats(),
                "material_notes": self._materials.notes,
                # Contract 10.32 structural counters. These are what the readback,
                # draw set and bind group gates are judged on: an absolute frame
                # time on shared hardware is a report, a device call count is an
                # assertion. ``render_to_target`` style callers diff them around a
                # frame instead of timing one.
                "gates": {
                    "readbacks": int(self._readback_submits),
                    "readback_hits": int(self._readback_hits),
                    "readback_repaints": int(self._readback_repaints),
                    "readback_buffers": int(self._readback_buffer_creates),
                    # The pipelined presentation door's four counters
                    # (``read_pixels_pipelined``): copies handed back to a caller, ticks that
                    # found the outstanding copy not mapped yet, ticks that wanted to issue a
                    # copy with no free staging buffer, and copies retired with a target that
                    # no longer exists. An instrument nobody can read is not an instrument.
                    "readback_harvests": int(self._readback_harvests),
                    "readback_waits": int(self._readback_waits),
                    "readback_stalls": int(self._readback_stalls),
                    "readback_drops": int(self._readback_drops),
                    "draw_rebuilds": int(self._draw_rebuilds),
                    "draw_rebuild_skips": int(self._draw_rebuild_skips),
                    "params_groups": int(self._params_group_creates),
                    "material_syncs": int(self._material_syncs),
                    "material_sync_skips": int(self._material_sync_skips),
                    "post_resolves": int(self._post_resolves),
                    "scene_revision": int(self._scene_revision),
                    "frame_scene_revision": int(self._frame_scene_revision),
                    "frame_repacks": int(self._frame_repacks),
                },
            }
        )
        return data

    def _dispose_raster(self) -> None:
        """Release the compute backend. Safe when it was never built."""
        raster = self._raster
        self._raster = None
        if raster is not None:
            try:
                raster.dispose()
            except Exception:
                pass

    def dispose(self) -> None:
        """Release every GPU object owned by the renderer. Idempotent."""
        if self._disposed:
            return
        self._disposed = True
        self._draws = []
        self._items = []
        # Cached before the buffers they point at go away below.
        self._release_params_groups()
        self._draw_signature_value = None
        self._draw_signature_keep = ()
        self._read_cache = None
        self._attached = None
        self._last_jobs = []
        self._frame_notes = []
        self._debug_source = None
        self._debug_selection = []
        self._highlight_records = 0
        self._highlight_matched = 0
        self._highlight_skipped = 0
        self._dispose_overlay()
        # The ARP side path owns its own textures, buffers and pipelines (SPEC 5.2), and
        # an ARP-off session has nothing to release here: ``_ensure_arp`` never ran, so
        # ``self._arp`` is still ``None`` and this call is a field write.
        self._dispose_arp()
        self._dispose_raster()
        self._cache.clear()
        if self._owns_materials:
            self._materials.dispose()
        for texture in (self._color_texture, self._depth_texture,
                        self._msaa_color_texture, self._msaa_depth_texture):
            if texture is not None:
                try:
                    texture._release()
                except Exception:
                    pass
        # The off-extent multisampled pairs and the single-sample depth LRU are the
        # other textures this class owns; a resize-heavy session that disposes must
        # not strand them.
        for entry in self._msaa_cache.values():
            self._release_textures((entry[0], entry[2]))
        self._msaa_cache.clear()
        self._msaa_color_texture = None
        self._msaa_color_view = None
        self._msaa_depth_texture = None
        self._msaa_depth_view = None
        self._msaa_primary_size = None
        for stale in self._depth_cache.values():
            self._release_textures((stale[0],))
        self._depth_cache.clear()
        self._color_texture = None
        self._color_view = None
        self._depth_texture = None
        self._depth_view = None
        for buffer in (self._read_buffer, self._frame_buffer, self._params_buffer):
            if buffer is not None:
                try:
                    buffer.destroy()
                except Exception:
                    pass
        self._read_buffer = None
        # The pipelined staging buffers leave with the rest of the device objects. Their copies
        # were issued before the target they name, so they are unmapped and destroyed here rather
        # than left for the garbage collector to release after the device is gone.
        self.reset_read_pipeline()
        # The completion probe's two buffers go with the rest of the device objects; the
        # handle is dropped rather than left holding a released device's buffers.
        if self._gpu_sentinel is not None:
            self._gpu_sentinel.dispose()
            self._gpu_sentinel = None
        self._last_gpu_wait_ms = None
        self._release_pipelines()
        for module in self._modules.values():
            try:
                module._release()
            except Exception:
                pass
        self._modules.clear()
        for resource in (self._frame_group, self._frame_layout, self._draw_layout):
            if resource is not None:
                try:
                    resource._release()
                except Exception:
                    pass
