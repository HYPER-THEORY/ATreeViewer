"""ARP's own render targets and the per-frame context object (owner dev6).

Two things live here and they are the only two places ARP keeps GPU state outside a
stage:

``ArpTargetPool``
    Every intermediate texture the Advanced Render Pipeline needs, allocated under a
    size key and retired under the same rules ``render/renderer.py`` uses for its own
    targets: an extent change is a rebuild (``_ensure_targets``), an LRU cap bounds how
    many off-extent sets stay resident (``_touch`` plus ``_evict_views``), a hidden or
    minimised window drops its views (``release_views``), and ``dispose()`` releases
    everything this pool created and refuses to hand out anything afterwards.

``ArpFrameContext``
    What one frame knows about itself: the packed camera / params / shadow / Hi-Z
    blocks, the merged ARP state, the draw set, the revision counters the history rules
    read, and the existing single-sample color target the final tone map writes into.

Contracts kept here

* ARP is single sample. Every texture in this module is built with no ``sample_count``
  keyword at all -- wgpu's default is 1 -- and nothing here ever asks the device whether
  it takes 4x. ``render/device.msaa_sample_count`` stays the only MSAA probe in the
  repository, and this module does not import it.
* The textures are ARP's. The color target the frame ends on is the renderer's own
  ``_color_view``; this module never creates, wraps or resizes it.
* Formats are SPEC 5.1 and nothing may "improve" them: ``rgba32uint`` visibility,
  ``depth32float`` for both ARP depths, ``rgba16float`` for the linear HDR chain and the
  AO and history buffers, an ``r32float`` mip chain for the Hi-Z pyramid, an ``r8unorm``
  3D DFAO field, ``rgba8unorm`` SMAA intermediates.
* ``rgba16float`` is used because the machine fact table says the format is attachable,
  storable and sampleable at once; the ``ao`` buffer in particular is written by a
  raster/compute pass and read by the composite, so it needs all three usages.
* History lives with the extent it was drawn at. ``history_a``/``history_b`` are one
  double buffer per set and the flip state is carried on the set, so a resize cannot
  read a previous frame that was a different shape.

Additions beyond the SPEC 6.1 field list, each one here because a texture has to be
owned by somebody to be released: ``resolved``, the second full-size ``rgba16float``
buffer, because no compute pass may read and write one texture twice and the chain in
SPEC 5 needs three such passes in a row; the backing fields for the entries the table
lists as views only (``smaa_edge``, ``smaa_weights``); the blurred moment map behind
``shadow_blurred_view`` (``shadow_blurred``); and the per-mip views of the Hi-Z chain
(``hiz_mip_views``), which a min-max pyramid build has to attach one mip at a time.

This module must not import ``atreeviewer.ui`` and must not import ``atreeviewer.core``
at runtime (``render/__init__.py`` contract).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import wgpu

from . import ids as arp_ids
from . import params as arp_params

__all__ = [
    "VIEW_CACHE_LIMIT",
    "ArpTargets",
    "ArpFrameContext",
    "ArpTargetPool",
    "ArpContextError",
    "cache_revision_of",
    "hiz_mip_count",
    "screen_textures_for",
    "shadow_textures_for",
    "dfao_textures_for",
]

#: How many distinct extents the pool keeps resident. Shared constant with the renderer's
#: own view caches by value, not by object: ARP has its own table (SPEC 5.2 says so
#: explicitly) and the two retire independently, so a session that drags a window keeps at
#: most this many ARP sets and this many renderer MSAA pairs, not this many of both
#: divided between them.
VIEW_CACHE_LIMIT = 4

#: The one DF field edge count the pool builds when ``dfao.resolution`` is missing from a
#: hand-made state dict. A default, not a second source of truth: the real value is read
#: from ``params`` whenever the key is present.
_DFAO_FALLBACK = 64

# Usage masks, spelled out per format because the sets differ and a storage binding that
# is not on the texture fails at ``encoder.finish``, i.e. after the whole frame is encoded.
# The two SPEC 5.1 flags below, and no ``COPY_SRC``: a decision rather than a gap. Nothing in
# the tree copies from a texture under this mask, and the one target of it that is read at all
# is read by sampling -- the visibility texels are counted by a compute pass over
# ``visibility_view``, in ``tests/test_advrender_stages.py::_occupied_texels``, which is written
# that way because a straight copy of this target is refused. ``smaa_edge``, ``smaa_weights``
# and the two shadow moment maps are per-frame intermediates no caller downloads. Measured on
# wgpu-py 0.33.0, that refusal raises ``GPUValidationError`` out of ``wgpuCommandEncoderFinish``
# -- loud, and scoped to the encoder rather than the device. A debug channel wanting raw texels
# adds the bit here, and knows it is adding it to five textures at once; narrowing the mask to
# ``visibility`` alone is the cheaper change and belongs to the slice that has a reader.
_USAGE_VISIBILITY = int(wgpu.TextureUsage.RENDER_ATTACHMENT) | int(
    wgpu.TextureUsage.TEXTURE_BINDING)
# Same two flags, and this is the mask where the bit costs the most to ask for: it lands on
# both ``depth32float`` attachments of a set -- ``depth`` here and ``arp-shadow-depth`` in
# ``_build`` -- and a depth attachment is the shape a driver is likeliest to price for a copy.
# The shipped renderer draws the same line on its own pair: the target ``read_pixels``
# downloads carries ``COPY_SRC`` (``renderer.py:1621``) and ``atree-depth`` does not
# (``renderer.py:1633``). This device does take the bit -- ``depth32float`` with
# ``COPY_SRC`` was created and copied back without complaint on wgpu-native -- so asking
# for it here would be a widening and not a fix. It is declined because nothing needs it:
# the depth values already reach the host twice over without a texel download, through the
# hi-z chain, whose level 0 is written from ``targets.depth_view``
# (``HizStage.encode``) and which carries ``COPY_SRC`` for it just below, and through the
# shadow stage, which paints its depth map into an ``r32float`` field for exactly this reason
# (``shadow.FIELD_FORMAT``). Both sample or paste; neither copies the attachment.
_USAGE_DEPTH = int(wgpu.TextureUsage.RENDER_ATTACHMENT) | int(
    wgpu.TextureUsage.TEXTURE_BINDING)
_USAGE_HDR = int(wgpu.TextureUsage.RENDER_ATTACHMENT) | int(
    wgpu.TextureUsage.STORAGE_BINDING) | int(wgpu.TextureUsage.TEXTURE_BINDING)
#: COPY_SRC joins the two SPEC 5.1 flags because this is the one attachment the hi-z stage hands
#: its own chain over for (``HizStage._handoff``), and a pool texture without the bit leaves the
#: pyramid readable before that handoff and unreadable after it -- backwards for a texture whose
#: job is to be sampled by a march and compared against the CPU mirror by a test.
_USAGE_HIZ = int(wgpu.TextureUsage.STORAGE_BINDING) | int(
    wgpu.TextureUsage.TEXTURE_BINDING) | int(wgpu.TextureUsage.COPY_SRC)
#: The DFAO field is sampled, and it is filled from the host side. SPEC 5.1 fixes the format
#: as ``r8unorm``, and wgpu refuses ``STORAGE_BINDING`` on that format outright (a storage
#: texture needs an ``r32*``/``rgba32*``/``*8unorm``-quad format), so the field cannot be
#: written by a compute pass in this format. It is created copy-able instead, which is the
#: route that works for a baked or readback-then-refilled field: fill a buffer,
#: ``copy_buffer_to_texture``, sample it. A dev5 that generates the field on the GPU has to
#: ask for ``r32float`` or ``rgba32float`` here, and that change belongs to that slice, not
#: to this one -- it is recorded in the handoff rather than pre-empted.
_USAGE_FIELD = int(wgpu.TextureUsage.TEXTURE_BINDING) | int(wgpu.TextureUsage.COPY_DST)


class ArpContextError(RuntimeError):
    """An ARP context or target pool was used outside the window in which it is valid."""


def cache_revision_of(ctx: Any) -> int:
    """The revision a cache that outlives one frame may be keyed on.

    A stage's reusable product -- a shadow map, a bind group, a DFAO volume -- is a
    function of what it *reads*, and the camera is not among those inputs for a map painted
    in the light basis or a group that names buffers and views. ``scene_revision`` cannot
    answer that question because the camera shares the frame uniform block it is derived
    from; ``content_revision`` is the same block with the camera's lanes cut out, and it is
    what this function hands back.

    ``-1`` -- the field's default -- means the caller reports no content counter at all, and
    the answer falls back to ``scene_revision``. That direction matters: a hand-made or
    pre-split context then keys a cache on every change it can see, exactly as it did before
    the two counters existed, rather than loosening a cache nobody audited. A caller that
    DOES report the field and leaves it unchanged is making a positive claim -- nothing
    outside the camera lanes moved -- and the cache is allowed to act on it.
    """
    value = int(getattr(ctx, "content_revision", -1))
    if value < 0:
        return int(getattr(ctx, "scene_revision", 0) or 0)
    return value


def hiz_mip_count(width: int, height: int) -> int:
    """Levels in the Hi-Z pyramid for one extent: ``ids.mip_chain_size``.

    That is ``floor(log2(max(w, h))) + 1``, the number of mips WebGPU will actually
    allocate for the extent, so the pyramid's top level is the 1x1 reduction and the
    build loop can iterate every level without a clamp. Spec section 5.1 wrote this as
    ``ceil(log2(max(w, h)))``, which agrees everywhere except an exact power of two, where
    it is one level short of the allocation.
    """
    return arp_ids.mip_chain_size(width, height)


#: The screen-space textures one extent owns: ``name -> (format, usages)``.
_SCREEN_TEXTURES: Tuple[Tuple[str, str, int], ...] = (
    ("visibility", "rgba32uint", _USAGE_VISIBILITY),
    ("depth", "depth32float", _USAGE_DEPTH),
    ("hdr", "rgba16float", _USAGE_HDR),
    ("resolved", "rgba16float", _USAGE_HDR),
    ("ao", "rgba16float", _USAGE_HDR),
    ("history_a", "rgba16float", _USAGE_HDR),
    ("history_b", "rgba16float", _USAGE_HDR),
    ("smaa_edge", "rgba8unorm", _USAGE_VISIBILITY),
    ("smaa_weights", "rgba8unorm", _USAGE_VISIBILITY),
)

#: The texture fields of one set, in creation order, as one table: ``ArpTargets.textures``,
#: ``_clear_fields`` and the pool's release pairing all read it, so a new intermediate is
#: counted the moment it is allocated rather than after a leak is noticed.
_TEXTURE_FIELDS: Tuple[str, ...] = tuple(name for name, _fmt, _usage in _SCREEN_TEXTURES) \
    + ("hiz", "shadow_depth", "shadow_moments", "shadow_blurred", "dfao_field")

#: The view fields, in the same order. ``hiz_mip_views`` is handled apart because it is a
#: list, one view per pyramid level.
_VIEW_FIELDS: Tuple[str, ...] = tuple(name + "_view" for name in _TEXTURE_FIELDS)

#: The depth pyramid is its own entry because its texture carries a mip chain.
_HIZ_FORMAT = "r32float"


@dataclass
class ArpTargets:
    """Every ARP intermediate for one (extent, shadow edge, field edge) triple.

    Field names and formats are SPEC 5.1's table. A field is ``None`` only when the pool
    has released that resource (see ``release_views``) or the set has been disposed; a
    stage that needs a resource it finds as ``None`` has a wiring bug, not a fallback.
    """

    width: int = 0
    height: int = 0
    #: The key the pool caches this set under: ``(width, height, shadow, field)``.
    key: Tuple[int, int, int, int] = (0, 0, 0, 0)

    visibility: Any = None
    visibility_view: Any = None
    depth: Any = None
    depth_view: Any = None
    hdr: Any = None
    hdr_view: Any = None
    #: The second full-size linear buffer, and the one deliberate addition to SPEC 5.1's
    #: table. A compute pass may not read and write the same texture through two bindings,
    #: so the chain needs somewhere for the AO composite to put its result while ``hdr``
    #: still holds the shading output, and for TAA or SMAA to put theirs while ``resolved``
    #: still holds the input. Two buffers are enough for every route SPEC 5 lays out:
    #: shade -> ``hdr``, composite -> ``resolved``, temporal/spatial -> back to ``hdr``,
    #: tone map reads whichever the last pass wrote (``ctx.produced`` says which).
    resolved: Any = None
    resolved_view: Any = None
    ao: Any = None
    ao_view: Any = None
    hiz: Any = None
    hiz_view: Any = None
    hiz_mips: int = 1
    #: One view per pyramid level, level 0 first. A min-max build writes level ``n`` from
    #: level ``n - 1``, so it needs a storage view restricted to one mip.
    hiz_mip_views: List[Any] = field(default_factory=list)
    shadow_depth: Any = None
    shadow_depth_view: Any = None
    shadow_moments: Any = None
    shadow_moments_view: Any = None
    shadow_blurred: Any = None
    shadow_blurred_view: Any = None
    history_a: Any = None
    history_a_view: Any = None
    history_b: Any = None
    history_b_view: Any = None
    smaa_edge: Any = None
    smaa_edge_view: Any = None
    smaa_weights: Any = None
    smaa_weights_view: Any = None
    dfao_field: Any = None
    dfao_field_view: Any = None

    # -- history ----------------------------------------------------------

    #: Whether the history buffers still describe the frame the previous pass drew.
    #: False after an allocation, a resize, a switch change, a camera jump or an explicit
    #: clear, and the first frame of a fresh sequence reads no history at all.
    history_valid: bool = False
    #: Which of the two buffers the next frame writes: 0 means ``history_a`` is current.
    history_flip: bool = False
    #: Why the history was dropped last time, for ``stats()`` and the fidelity lane.
    history_reason: str = ""

    def history_pair(self) -> Tuple[Tuple[Any, Any], Tuple[Any, Any]]:
        """``((write_texture, write_view), (read_texture, read_view))`` for this frame.

        The read half is only meaningful while ``history_valid`` is set; it is handed back
        anyway so a temporal stage can size its inputs without branching, and the branch
        it has to honour is ``history_valid``.
        """
        if self.history_flip:
            current = (self.history_b, self.history_b_view)
            previous = (self.history_a, self.history_a_view)
        else:
            current = (self.history_a, self.history_a_view)
            previous = (self.history_b, self.history_b_view)
        return current, previous

    def swap_history(self) -> None:
        """Accept the frame just written as history: flip the buffers and mark valid."""
        self.history_flip = not self.history_flip
        self.history_valid = True
        self.history_reason = ""

    def invalidate_history(self, reason: str) -> None:
        """Say the history no longer describes the scene, so the next frame starts alone."""
        self.history_valid = False
        self.history_reason = str(reason)

    # -- teardown ---------------------------------------------------------

    def textures(self) -> List[Any]:
        """Every texture this set owns, creation order first, views never duplicated."""
        out: List[Any] = []
        for name in _TEXTURE_FIELDS:
            value = getattr(self, name, None)
            if value is not None:
                out.append(value)
        return out

    def views(self) -> List[Any]:
        """Every view this set owns, including the per-mip Hi-Z views."""
        out: List[Any] = []
        for name in _VIEW_FIELDS:
            value = getattr(self, name, None)
            if value is not None:
                out.append(value)
        out.extend(v for v in self.hiz_mip_views if v is not None)
        return out


@dataclass
class ArpFrameContext:
    """One frame's inputs to the ARP chain (SPEC 6.1).

    The packed blocks are what ``render/advrender/abi.py`` produces, and the pipeline
    passes them to the stages untouched: a stage binds ``ctx.camera`` / ``ctx.params`` /
    ``ctx.shadow`` / ``ctx.hiz`` into group 0 bindings 0..3 and never repacks a lane.

    Fields past SPEC 6.1, all of them needed by a caller that has to say *which* surface
    the frame ends on or *which* pass is being spoken to right now:

    ``color_view`` / ``color_texture``
        The renderer's existing single-sample color attachment (SPEC 7.1: ``_render_arp``
        uses ``self._color_view``), plus the format and display-space flag already named.
    ``slot``
        The pipeline slot name the stage is being asked about, set immediately before
        ``ensure`` and ``encode``. One object may hold several slots -- dev5's ``post``
        module covers the AO composite, TAA, SMAA and tone map -- and the slot is how it
        learns which of them is being run without the pipeline knowing anything about any
        of them. ``reset`` and ``dispose`` are called once per stage object, without a
        slot, because both throw the whole object away rather than one pass of it.
    ``produced``
        Every slot that encoded so far this frame, in frame order, up to and excluding the
        stage being asked. SPEC 5.4's "the result must be identical to that pass having
        never run" is only checkable if the composite can see absence as a fact rather than
        as a neutral value, and a pass that raised mid-frame is absent in exactly the same
        way a switched-off pass is. It also says which of the two ``rgba16float`` buffers
        holds the frame, which is the other thing a colour pass cannot derive on its own.
    ``reset_history``
        A caller's request to drop the history for this frame, whatever the revision
        counters say. Used for the cases only the caller can see: an asset swap, a
        representation change, a camera the utility layer reports as a jump.
    ``content_revision``
        The third of the three revision counters, and the only one a cross-frame *cache*
        may gate on. ``scene_revision`` moves when any byte of the renderer's frame uniform
        moves, and the camera owns the first 36 lanes of that block, so an orbit moves it;
        this one moves when a byte outside them does. ``-1`` means the caller reports no
        separate counter, which is the pre-split shape and resolves to ``scene_revision``
        through :func:`cache_revision_of`. See ``pipeline._sync_state`` for what each
        counter is allowed to throw away.
    ``targets``
        Filled by the pipeline during ``render``; a stage reads its textures off it.
    """

    camera: Any = None
    params: Any = None
    shadow: Any = None
    hiz: Any = None
    state: Dict[str, Any] = field(default_factory=dict)
    draws: Any = None
    #: The frame extent. Not in SPEC 6.1 -- the renderer knows it and an ARP frame must not
    #: guess it, so ``ViewerRenderer._render_arp`` passes ``self._width``/``self._height``
    #: here. Left at zero, the pool falls back to the color texture's own size.
    width: int = 0
    height: int = 0
    scene_revision: int = 0
    camera_revision: int = 0
    #: ``renderer._content_revision``: the frame uniform with the camera's 36 lanes cut out
    #: of the signature. ``-1`` = not reported, so a cache falls back to ``scene_revision``.
    content_revision: int = -1
    frame_index: int = 0
    jitter: Tuple[float, float] = (0.0, 0.0)
    scene_aabb: Tuple[Any, Any] = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    scene_radius: float = 1.0
    srgb_target: int = 0
    target_format: str = ""
    color_view: Any = None
    color_texture: Any = None
    #: ``renderer._clear_color``, handed over by the seam. The post chain is the only writer of
    #: the single-sample target in an ARP frame, so without the value the tone attachment would
    #: have to carry a literal and ``set_background_enabled(False)`` -- whose whole point is a
    #: transparent clear the widget behind the canvas can show through -- would reach nothing.
    clear_color: Any = (0.0, 0.0, 0.0, 1.0)
    #: ``renderer._frame_group``, handed over by the seam. ``arp_shade.wgsl`` reads the
    #: shipped ``FrameUniform`` at group 1, so the shading pass refuses a frame whose
    #: context cannot name the bind group the picture was built from (SPEC 4) rather than
    #: shading against whatever the last pass happened to leave bound.
    frame_group: Any = None
    slot: str = ""
    produced: Tuple[str, ...] = ()
    reset_history: bool = False
    targets: Optional[ArpTargets] = None

    # -- helpers ----------------------------------------------------------

    def flag(self, name: str, default: Optional[bool] = None) -> bool:
        """A switch from the merged state, falling back to ``params`` then ``default``."""
        value = self.state.get(name)
        if value is None:
            if default is not None:
                return bool(default)
            try:
                return bool(arp_params.default(name))
            except Exception:
                return False
        return bool(value)

    def value(self, name: str, default: Any = None) -> Any:
        """A non-switch parameter from the merged state, falling back to ``params``."""
        value = self.state.get(name)
        if value is not None:
            return value
        if default is not None:
            return default
        try:
            return arp_params.default(name)
        except Exception:
            return default

    def extent(self) -> Tuple[int, int]:
        """The frame extent: declared size, else the color target, else the bound set."""
        if int(self.width) > 0 and int(self.height) > 0:
            return (int(self.width), int(self.height))
        texture = self.color_texture
        if texture is None:
            texture = getattr(self.color_view, "texture", None)
        size = getattr(texture, "size", None)
        if size:
            try:
                return (max(1, int(size[0])), max(1, int(size[1])))
            except (TypeError, ValueError, IndexError):
                pass
        if self.targets is not None and self.targets.width:
            return (int(self.targets.width), int(self.targets.height))
        return (0, 0)


def _new_texture(device: Any, label: str, size: Sequence[int], fmt: str, usage: int,
                 mips: int = 1, dimension: str = "2d") -> Any:
    """One ARP texture. No ``sample_count`` keyword anywhere: ARP is single sample.

    The keyword is deliberately absent rather than written as ``1`` so the pool cannot
    accidentally ask a driver for a multisampled intermediate; wgpu's default is one
    sample, which is the only shape SPEC 5.2 allows ARP to allocate.
    """
    return device.create_texture(
        label=label,
        size=(int(size[0]), int(size[1]), int(size[2]) if len(size) > 2 else 1),
        dimension=dimension,
        mip_level_count=int(mips),
        format=fmt,
        usage=int(usage),
    )


def _release(resource: Any) -> bool:
    """Best-effort release of one wgpu object. Returns whether a call was made.

    Mirrors ``ViewerRenderer._release_textures``: a resource whose driver object is
    already gone must not turn a teardown into an exception, because teardown runs from
    ``dispose()`` on the way out of a session.
    """
    if resource is None:
        return False
    for name in ("_release", "destroy"):
        method = getattr(resource, name, None)
        if callable(method):
            try:
                method()
            except Exception:
                pass
            return True
    return False


def screen_textures_for(width: int, height: int) -> Tuple[str, ...]:
    """Labels of every screen-space texture an extent allocates, in creation order.

    Exposed so a test can state the expected allocation count without re-listing the
    format table (the table is the contract; a second copy in a test would drift).
    """
    out = [name for name, _fmt, _usage in _SCREEN_TEXTURES]
    out.append("hiz")
    return tuple(out)


def shadow_textures_for() -> Tuple[str, ...]:
    """Labels of the three shadow-map textures (depth, moments, blurred moments)."""
    return ("shadow_depth", "shadow_moments", "shadow_blurred")


def dfao_textures_for() -> Tuple[str, ...]:
    """The one DFAO field texture."""
    return ("dfao_field",)


class _Set:
    """Pool-side owner of one ``ArpTargets``: the set plus the resources it holds.

    The pool needs to know what to release when a key is retired, and a
    ``release_views`` pass needs to null the view fields without touching the textures.
    Keeping that bookkeeping beside the data keeps ``ArpTargets`` a plain record.
    """

    __slots__ = ("targets", "views", "valid")

    def __init__(self, targets: ArpTargets) -> None:
        self.targets = targets
        self.views = targets.views()
        self.valid = True

    def drop_views(self) -> None:
        for view in self.views:
            _release(view)
        self.views = []
        self.valid = False


class ArpTargetPool:
    """Size-keyed allocator for every intermediate ARP owns.

    Usage: ``pool = ArpTargetPool(device)`` allocates nothing. ``pool.acquire(w, h,
    shadow_edge, field_edge)`` returns the live ``ArpTargets`` for that triple, building
    it the first time and promoting it on every hit; a triple that changes is a new key,
    so a resize, a ``shadow.resolution`` change and a ``dfao.resolution`` change each
    rebuild exactly the part they touch and leave the shadow map alone when only the
    window moved. ``release_views()`` is what a hidden or minimised window asks for,
    ``dispose()`` is terminal.
    """

    def __init__(self, device: Any, limit: int = VIEW_CACHE_LIMIT) -> None:
        if device is None:
            raise ArpContextError("the ARP target pool needs a device")
        self._device = device
        self._limit = max(1, int(limit))
        self._sets: Dict[Tuple[int, int, int, int], _Set] = {}
        self._live: Optional[Tuple[int, int, int, int]] = None
        self._disposed = False
        #: Structural counters, the ARP analogue of ``stats()["gates"]``: an absolute
        #: allocation count is assertable, a wall clock is not.
        self.texture_creates = 0
        self.view_creates = 0
        self.set_creates = 0
        self.set_evictions = 0
        self.view_releases = 0
        self.texture_releases = 0
        self.history_clears = 0

    # -- queries ----------------------------------------------------------

    @property
    def disposed(self) -> bool:
        return bool(self._disposed)

    def resident(self) -> int:
        """How many target sets are allocated right now."""
        return len(self._sets)

    def live_targets(self) -> Optional[ArpTargets]:
        """The set the last ``acquire`` returned, or ``None`` after ``release_views``."""
        entry = self._sets.get(self._live) if self._live is not None else None
        return entry.targets if entry is not None else None

    def key_for(self, width: int, height: int, shadow_edge: Optional[int] = None,
                field_edge: Optional[int] = None) -> Tuple[int, int, int, int]:
        """The cache key for one frame, with the two auxiliary edges resolved from state.

        The shadow and field edges are part of the key because a map built for 1024
        texels cannot describe a frame that asks for 2048: including them is what makes
        "size changed, rebuild" cover ``shadow.resolution`` and ``dfao.resolution``
        without a second cache.
        """
        w = max(1, int(width))
        h = max(1, int(height))
        if shadow_edge is None:
            shadow_edge = int(arp_params.default("shadow.resolution"))
        if field_edge is None:
            field_edge = int(_DFAO_FALLBACK)
        return (w, h, max(1, int(shadow_edge)), max(1, int(field_edge)))

    # -- allocation -------------------------------------------------------

    def acquire(self, width: int, height: int, shadow_edge: Optional[int] = None,
                field_edge: Optional[int] = None,
                state: Optional[Dict[str, Any]] = None) -> ArpTargets:
        """Return the live target set for one extent, building it when it is new."""
        if self._disposed:
            raise ArpContextError("the ARP target pool is disposed")
        if state is not None:
            shadow_edge = int(state.get("shadow.resolution") or shadow_edge or
                              arp_params.default("shadow.resolution"))
            field_edge = int(state.get("dfao.resolution") or field_edge or _DFAO_FALLBACK)
        key = self.key_for(width, height, shadow_edge, field_edge)
        entry = self._sets.get(key)
        if entry is not None and entry.valid:
            self._touch(key)
            self._live = key
            return entry.targets
        if entry is not None:
            # Views were dropped but the textures are still ours: rebuild the views only.
            targets = entry.targets
            self._build_views(key, targets)
            entry.views = targets.views()
            entry.valid = True
            self._touch(key)
            self._live = key
            return targets
        targets = self._build(key)
        self._sets[key] = _Set(targets)
        self.set_creates += 1
        self._live = key
        self._evict()
        return targets

    def _touch(self, key: Tuple[int, int, int, int]) -> None:
        """Move one entry to the young end, exactly like ``ViewerRenderer._touch``."""
        self._sets[key] = self._sets.pop(key)

    def _evict(self) -> None:
        """Retire least recently used sets until the table fits ``VIEW_CACHE_LIMIT``.

        The live key is protected (``_evict_views``' ``keep`` argument): a hot extent must
        not age out in favour of a one-shot size the session will never see again.
        """
        while len(self._sets) > self._limit:
            for stale in list(self._sets.keys()):
                if stale == self._live:
                    continue
                self._retire(stale)
                break
            else:
                return

    def _retire(self, key: Tuple[int, int, int, int]) -> None:
        entry = self._sets.pop(key, None)
        if entry is None:
            return
        if entry.valid:
            released = len(entry.views)
            entry.drop_views()
            self.view_releases += released
        for texture in entry.targets.textures():
            if _release(texture):
                self.texture_releases += 1
        self._clear_fields(entry.targets)
        self.set_evictions += 1

    @staticmethod
    def _clear_views(targets: ArpTargets) -> None:
        """Null every view field, keep every texture: the pair ``release_views`` needs."""
        for name in _VIEW_FIELDS:
            setattr(targets, name, None)
        targets.hiz_mip_views = []

    @staticmethod
    def _clear_fields(targets: ArpTargets) -> None:
        for name in _TEXTURE_FIELDS + _VIEW_FIELDS:
            setattr(targets, name, None)
        targets.hiz_mip_views = []
        targets.history_valid = False

    def _build(self, key: Tuple[int, int, int, int]) -> ArpTargets:
        width, height, shadow_edge, field_edge = key
        targets = ArpTargets(width=width, height=height, key=key,
                             hiz_mips=hiz_mip_count(width, height))
        for name, fmt, usage in _SCREEN_TEXTURES:
            texture = self._create(
                "arp-%s-%dx%d" % (name, width, height), (width, height, 1), fmt, usage)
            setattr(targets, name, texture)
        targets.hiz = self._create(
            "arp-hiz-%dx%d" % (width, height), (width, height, 1), _HIZ_FORMAT,
            _USAGE_HIZ, mips=targets.hiz_mips)
        targets.shadow_depth = self._create(
            "arp-shadow-depth-%d" % shadow_edge, (shadow_edge, shadow_edge, 1),
            "depth32float", _USAGE_DEPTH)
        targets.shadow_moments = self._create(
            "arp-shadow-moments-%d" % shadow_edge, (shadow_edge, shadow_edge, 1),
            "rg16float", _USAGE_VISIBILITY)
        targets.shadow_blurred = self._create(
            "arp-shadow-blurred-%d" % shadow_edge, (shadow_edge, shadow_edge, 1),
            "rg16float", _USAGE_VISIBILITY)
        targets.dfao_field = self._create(
            "arp-dfao-field-%d" % field_edge, (field_edge, field_edge, field_edge),
            "r8unorm", _USAGE_FIELD, dimension="3d")
        self._build_views(key, targets)
        return targets

    def _create(self, label: str, size: Sequence[int], fmt: str, usage: int,
                mips: int = 1, dimension: str = "2d") -> Any:
        texture = _new_texture(self._device, label, size, fmt, usage, mips=mips,
                               dimension=dimension)
        self.texture_creates += 1
        return texture

    def _view(self, texture: Any, label: str, **kwargs: Any) -> Any:
        view = texture.create_view(label=label, **kwargs)
        self.view_creates += 1
        return view

    def _build_views(self, key: Tuple[int, int, int, int], targets: ArpTargets) -> None:
        """Attach a view to every texture in the set. Split out so ``release_views`` has
        one rebuild path instead of a second copy of the allocation table."""
        _w, _h, shadow_edge, field_edge = key
        targets.visibility_view = self._view(targets.visibility, "arp-visibility-view")
        targets.depth_view = self._view(targets.depth, "arp-depth-view")
        targets.hdr_view = self._view(targets.hdr, "arp-hdr-view")
        targets.resolved_view = self._view(targets.resolved, "arp-resolved-view")
        targets.ao_view = self._view(targets.ao, "arp-ao-view")
        targets.hiz_view = self._view(targets.hiz, "arp-hiz-view")
        targets.hiz_mip_views = [
            self._view(targets.hiz, "arp-hiz-view-mip%d" % level,
                       base_mip_level=level, mip_level_count=1)
            for level in range(max(1, int(targets.hiz_mips)))
        ]
        targets.shadow_depth_view = self._view(
            targets.shadow_depth, "arp-shadow-depth-view-%d" % shadow_edge)
        targets.shadow_moments_view = self._view(
            targets.shadow_moments, "arp-shadow-moments-view-%d" % shadow_edge)
        targets.shadow_blurred_view = self._view(
            targets.shadow_blurred, "arp-shadow-blurred-view-%d" % shadow_edge)
        targets.history_a_view = self._view(targets.history_a, "arp-history-a-view")
        targets.history_b_view = self._view(targets.history_b, "arp-history-b-view")
        targets.smaa_edge_view = self._view(targets.smaa_edge, "arp-smaa-edge-view")
        targets.smaa_weights_view = self._view(
            targets.smaa_weights, "arp-smaa-weights-view")
        targets.dfao_field_view = self._view(
            targets.dfao_field, "arp-dfao-field-view-%d" % field_edge,
            dimension="3d")

    # -- lifecycle --------------------------------------------------------

    def invalidate_history(self, reason: str) -> None:
        """Clear the history of every resident set, and count it.

        Clearing all of them rather than only the live one is deliberate: the sets for the
        other extents come back as soon as the window is dragged to a size that was in the
        cache, and a set that survived a switch change would resume accumulating behind an
        image from before it. SPEC 5.2 defines clearing as "the next frame takes the
        current frame alone", which a stale buffer cannot do.
        """
        self.history_clears += 1
        for entry in self._sets.values():
            entry.targets.invalidate_history(reason)

    def release_views(self) -> None:
        """Drop every view, keep every texture: the window is hidden or minimised.

        The renderer's own targets go the same way when the surface disappears, and for the
        same reason -- a view is what a pass names, so nothing can encode while the window
        is away, and holding view objects across a hide buys nothing. The textures stay so
        that a restore does not reallocate the whole chain, and the next ``acquire``
        rebuilds the views from them (``_build_views``).
        """
        for key, entry in list(self._sets.items()):
            if not entry.valid:
                continue
            before = len(entry.views)
            entry.drop_views()
            self.view_releases += before
            self._clear_views(entry.targets)
            entry.valid = False
        self._live = None

    def dispose(self) -> None:
        """Release everything this pool created. Idempotent and terminal."""
        if self._disposed:
            return
        self._disposed = True
        for key in list(self._sets.keys()):
            self._retire(key)
        self._sets.clear()
        self._live = None

    def stats(self) -> Dict[str, Any]:
        return {
            "limit": int(self._limit),
            "resident": len(self._sets),
            "live": list(self._live) if self._live is not None else None,
            "views_valid": bool(self._live is not None),
            "texture_creates": int(self.texture_creates),
            "texture_releases": int(self.texture_releases),
            "view_creates": int(self.view_creates),
            "view_releases": int(self.view_releases),
            "set_creates": int(self.set_creates),
            "set_evictions": int(self.set_evictions),
            "history_clears": int(self.history_clears),
            "disposed": bool(self._disposed),
        }
