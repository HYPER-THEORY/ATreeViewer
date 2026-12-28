"""The ARP min-max Hi-Z pyramid stage (owner dev4).

What this module owns
---------------------

The two r32float mip chains that make a screen space march cheap, the block that
describes them to a shader, and the compute passes that fill them: level 0 straight out of
the visibility pass's depth attachment, one reduce per coarser level, a clear pass for
:meth:`HizStage.reset`, and a march probe that exists so the pyramid can be *tested* rather
than trusted. ``shaders/arp_hiz.wgsl`` is the GPU half; ``shaders/arp_lib_hiz_build.wgsl`` is
the build library it compiles against, and the CPU mirrors in this module are how a test
knows the two agree. ``shaders/arp_lib_hiz.wgsl`` is the read side dev5's ``arp_ao.wgsl``
includes, and both hold WebGPU window depths -- the depth attachment's own ``[0, 1]`` values,
which is what ``leaf()`` and :meth:`HizStage.readback` compare against -- so a march that
works in eye depth converts them with its own camera.

Who the pyramid is for
----------------------

dev6's target pool allocates ``targets.hiz`` (SPEC section 6.1) and dev5's AO stage samples
``targets.hiz_view``, so the chain only has to be *built into that texture* -- which is what
:meth:`HizStage._handoff` does by adopting it in :meth:`ensure` and :meth:`encode`. This used
to be the gap: :meth:`_adopt` had no caller, the stage wrote ``arp-hiz-min``, ``views()``
published a dictionary with no reader, and the texture the march sampled held nothing but
the pool's zero clear. The frame still reported a clean route, because nothing was *failing*
-- a step that read an empty chain simply asked no questions.

Two chains, not one two channel chain. SPEC section 5.1 names one ``hiz`` texture whose mip
chain carries min-max, and naga will not accept an ``rg16float`` storage texture (SPEC
section 0), so a compute pass cannot write a pair into a single format. The library hides
the split behind one logical ``vec2(nearest, farthest)`` per texel and this module owns both
halves of it: ``views()`` publishes the min chain under the 5.1 ``hiz`` key and the max chain
beside it, and a caller that reads the pair through the library never learns about the split.

One compute pass per level, and why
------------------------------------

WebGPU forbids binding a texture subresource as a sampled read and a storage write in the
same pass, and a reduce does exactly that to the chain: it reads level ``L - 1`` and writes
level ``L``. The build therefore records one pass per level and binds *single mip* views on
both sides, so the two ranges the pass touches never overlap. ``arp_hiz_reduce_pair`` in the
library is the same arithmetic with the source level pinned to 0, which is what makes a
single mip view the right thing to hand it. A march, by contrast, samples the whole chain and
writes none of it, so dev5's AO pass binds one full-chain view and needs no such separation
-- the view it binds is ``targets.hiz_view``, which is why the handoff above is the difference
between a pyramid and a pile of zeros.

Lazy by construction
--------------------

Nothing is allocated by the constructor. The first texture appears when :meth:`ensure` learns
the viewport size, and a frame in which neither ``gtao.enable`` nor ``contact.enable`` is set
builds nothing at all -- SPEC section 5 puts this pass behind both of them, and a pyramid
nobody marches is four bytes per texel per level of bandwidth for nothing. That is also what
makes "off costs nothing" an assertion in tests/test_advrender_shadow.py rather than a claim.

CPU timings
-----------

Every millisecond in :meth:`stats` brackets Python calls with ``time.perf_counter``: there is
no GPU timestamp in this build, the same convention ``renderer.py`` documents for
``last_frame_ms`` and ``shadow.py`` follows.
"""

from __future__ import annotations

import math
import os
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

import wgpu

from . import ids as arp_ids

#: The ArpHiZ block is 8 float lanes / 32 bytes: ``size`` (width, height, mip count, 0) and
#: ``texel`` (1/width, 1/height, 0, 0), in that order, per arp_abi.wgsl.
ARP_HIZ_LANES = 8
ARP_HIZ_BLOCK_SIZE = ARP_HIZ_LANES * 4

#: The compute workgroup edge, mirroring ``@workgroup_size(8, 8, 1)`` in arp_hiz.wgsl. The
#: dispatch counts here and the guard in the shader both come from this number, so a change
#: that moves one without the other silently drops the edge of every level.
HIZ_WORKGROUP = 8

#: The chain format, from SPEC section 5.1: r32float is the smallest format naga accepts for a
#: compute write here, and it survives COPY_SRC, which is how a level can be read back and
#: compared against the CPU mirror in a test.
CHAIN_FORMAT = str(wgpu.TextureFormat.r32float)
DEPTH_FORMAT = str(wgpu.TextureFormat.depth32float)

SHADER_NAME = "arp_hiz"
SHADER_INCLUDES = ("arp_lib_hiz_build",)
SHADER_ENTRY_BASE = "cs_hiz_base"
SHADER_ENTRY_REDUCE = "cs_hiz_reduce"
SHADER_ENTRY_CLEAR = "cs_hiz_clear"
SHADER_ENTRY_PROBE = "cs_hiz_probe"

#: The scratch row that holds the probe's four float bit patterns sits after the level rows.
#: Rows rather than one rewritten row, because queue writes to the same bytes before a single
#: submit leave only the last of them in the buffer.
HIZ_PROBE_ROW = 1

#: The empty marker, as arp_lib_hiz_build.wgsl spells it: a min of 1 over a max of 0, which is inert
#: against a real pair and reads as "no geometry here" to ``arp_hiz_is_empty()``.
EMPTY_LAYER = (1.0, 0.0)

#: The three verdicts of ``arp_hiz_span`` in arp_lib_hiz_build.wgsl, mirrored under the same names so
#: a CPU consumer of :meth:`HizStage.readback` classifies a block the way the march does: an
#: inverted layer (the empty marker) is SKIP, a segment in front of the near surface is SKIP, a
#: segment entirely behind the far surface is FULL, anything that straddles is MAYBE.
ARP_HIZ_SKIP = 0
ARP_HIZ_MAYBE = 1
ARP_HIZ_FULL = 2


#: How many notes a stage keeps. Long sessions rebuild on every resize, and a list that only
#: grows is a leak dressed as a diagnostic.
NOTE_LIMIT = 32

_SHADER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "shaders")
)

#: Field order of ``ArpHiZ`` in arp_abi.wgsl; a test parses the shader and compares.
ARP_HIZ_FIELDS = ("size", "texel")


class HizStageError(RuntimeError):
    """A Hi-Z request that cannot be honoured, in one ASCII line."""


def one_line(message: Any) -> str:
    """``message`` as a single printable ASCII line (SPEC section 6.2 rule)."""
    text = str(message)
    kept = []
    for char in text:
        if char in "\r\n\t":
            kept.append(" ")
        elif 0x20 <= ord(char) <= 0x7E:
            kept.append(char)
    return " ".join("".join(kept).split())


# ---------------------------------------------------------------------------
# Extent arithmetic
# ---------------------------------------------------------------------------


def mip_chain_size(width: int, height: int) -> int:
    """How many levels a ``width`` by ``height`` base has -- ``ids.mip_chain_size``, no more.

    This is a delegation, not a re-derivation, and it has to stay one. Three other places count
    the chain and all three read :func:`atreeviewer.render.advrender.ids.mip_chain_size`:
    ``context.py`` allocates ``targets.hiz`` with that many mips and builds exactly that many
    mip views, ``ao.py`` packs the ``ArpHiZ`` block's mip lane from ``targets.hiz_mips``, and
    ``renderer.py`` does the same through ``abi.pack_hiz``. A second, differently rounded copy
    here broke the pyramid three ways: :meth:`HizStage._adopt` matches the attachment on the
    mip count, so a ceil count silently refused dev6's texture and the stage wrote its own chain
    that nobody sampled; the block could describe more levels than the texture it names holds,
    which is an out of range ``textureLoad`` rather than an error; and ``level_size`` floors the
    halving (it mirrors ``arp_hiz_level_size``), so the ceil count stops one level short of the
    1x1 top -- for a 64x64 base it ended at (2, 1) and the march began from a cell that was
    never the whole screen.
    """
    return arp_ids.mip_chain_size(max(int(width), 1), max(int(height), 1))


def level_size(base: Sequence[float], level: int) -> Tuple[int, int]:
    """Mirror of ``arp_hiz_level_size``: the texel extent of one level, floored at 1."""
    div = float(1 << max(int(level), 0))
    return (
        max(int(math.floor(float(base[0]) / div)), 1),
        max(int(math.floor(float(base[1]) / div)), 1),
    )


def level_texel(base: Sequence[float], level: int, coord: Sequence[float]) -> Tuple[int, int]:
    """Mirror of ``arp_hiz_level_texel``: which texel of ``level`` a base coord falls in."""
    div = float(1 << max(int(level), 0))
    wide, high = level_size(base, level)
    x = min(max(int(math.floor(float(coord[0]) / div)), 0), max(wide - 1, 0))
    y = min(max(int(math.floor(float(coord[1]) / div)), 0), max(high - 1, 0))
    return (x, y)


def pack_hiz(width: int, height: int, mip_count: int) -> np.ndarray:
    """The 8 lane ArpHiZ block, in the lane order arp_abi.wgsl documents.

    Mirrors ``abi.pack_hiz(width, height, mip_count)`` (dev1) lane for lane, and the test pins
    that by comparing against the struct text in ``arp_abi.wgsl``: two packers that disagree by
    one lane put the mip count where the shader reads the height, which reads as a pyramid one
    texel tall rather than as an error.
    """
    w = max(int(width), 1)
    h = max(int(height), 1)
    block = np.zeros(ARP_HIZ_LANES, np.float32)
    block[0] = float(w)
    block[1] = float(h)
    block[2] = float(max(int(mip_count), 1))
    block[4] = 1.0 / float(w)
    block[5] = 1.0 / float(h)
    return block


# ---------------------------------------------------------------------------
# CPU mirror of the reduction, for assertions
# ---------------------------------------------------------------------------


def leaf(depth: Any) -> Tuple[float, float]:
    """Mirror of ``arp_hiz_leaf``: one depth texel as a ``(nearest, farthest)`` pair.

    A texel still holding the clear value is the far plane, not a surface, and becomes the
    empty marker; the same 1e-6 tolerance is used because that is the tolerance the pyramid's
    own emptiness test works against.
    """
    value = min(max(float(depth), 0.0), 1.0)
    if value >= 1.0 - 1.0e-6:
        return EMPTY_LAYER
    return (value, value)


def merge_layers(a: Sequence[float], b: Sequence[float]) -> Tuple[float, float]:
    """Mirror of ``arp_hiz_merge``: the exact bound of two blocks' union.

    An inverted pair means "empty", and when only one side is empty the other side's bounds
    survive rather than a merged (1, 0): a half filled tail block must still describe the
    geometry it holds, or a non power of two viewport loses its right column from the march.
    """
    lo = min(float(a[0]), float(b[0]))
    hi = max(float(a[1]), float(b[1]))
    if lo > hi:
        if float(a[0]) > float(a[1]):
            return (float(b[0]), float(b[1]))
        if float(b[0]) > float(b[1]):
            return (float(a[0]), float(a[1]))
    return (lo, hi)


def reduce_block_cpu(min_field: np.ndarray, max_field: np.ndarray, level: int) -> np.ndarray:
    """The CPU mirror of the reduce for a whole level at once.

    Returns a ``(height, width, 2)`` float32 array of ``(nearest, farthest)`` pairs. ``level``
    is the level being *written*, so the fields handed in must be ``level - 1``'s. Outside the
    source extent the layer is the empty marker, which is what makes a non power of two tail
    come out the way the GPU's four loads do. This is the oracle in
    tests/test_advrender_shadow.py: a reduce that quietly averaged instead of taking bounds
    fails here rather than in a shadow.
    """
    if int(level) < 1:
        raise HizStageError("reduce_block_cpu needs a level above zero")
    source_h, source_w = int(min_field.shape[0]), int(min_field.shape[1])
    wide, high = (max(source_w // 2, 1), max(source_h // 2, 1))
    out = np.zeros((high, wide, 2), np.float32)
    for y in range(high):
        for x in range(wide):
            acc = EMPTY_LAYER
            for dy in (0, 1):
                for dx in (0, 1):
                    sx = x * 2 + dx
                    sy = y * 2 + dy
                    if sx >= source_w or sy >= source_h:
                        continue
                    acc = merge_layers(acc, (min_field[sy, sx], max_field[sy, sx]))
            out[y, x, 0] = acc[0]
            out[y, x, 1] = acc[1]
    return out


def expected_pyramid(field: np.ndarray, levels: Optional[int] = None) -> List[np.ndarray]:
    """Every level of the pair pyramid implied by a ``(h, w)`` depth field.

    Index 0 is the leaf layer from :func:`leaf`, index ``i`` is level ``i`` from
    :func:`reduce_block_cpu`. A test builds a depth buffer it chose by hand, runs this over it,
    and compares the result against :meth:`HizStage.readback` level by level, which is the
    difference between "the pyramid has the right number of mips" and "the pyramid says what
    the depth buffer says".
    """
    depth = np.asarray(field, np.float32)
    if depth.ndim != 2:
        raise HizStageError("expected_pyramid needs a 2d depth field")
    high, wide = depth.shape
    count = mip_chain_size(wide, high) if levels is None else max(int(levels), 1)
    leaf_pair = np.zeros((high, wide, 2), np.float32)
    for y in range(high):
        for x in range(wide):
            leaf_pair[y, x] = leaf(depth[y, x])
    out = [leaf_pair]
    for level in range(1, count):
        out.append(reduce_block_cpu(out[level - 1][:, :, 0], out[level - 1][:, :, 1], level))
    return out


# ---------------------------------------------------------------------------
# Source and device helpers
# ---------------------------------------------------------------------------


def read_source(name: str = SHADER_NAME, includes: Sequence[str] = SHADER_INCLUDES) -> str:
    """``arp_abi.wgsl`` + ``includes`` + ``<name>.wgsl``, in SPEC section 14's order.

    Same arrangement as ``shadow.read_source``: dev1's ``advrender.loader`` owns the job and
    its cache when that module exists, and the local concatenation is the fallback that keeps
    this stage buildable before it lands.
    """
    try:
        from . import loader as loader_module
    except ImportError:
        loader_module = None
    if loader_module is not None and hasattr(loader_module, "read_arp_source"):
        try:
            return str(loader_module.read_arp_source(name, tuple(includes)))
        except Exception as exc:
            # Wrapped rather than propagated. ``HizStageError`` is this stage's whole error
            # surface -- the compile and pipeline paths below already say so -- and letting
            # dev1's own class escape only when the loader happens to be importable means a
            # caller that catches what the module documents gets a different type depending on
            # which route ran. The loader's message is kept; only its class is translated.
            raise HizStageError("hi-z source assembly refused: %s" % one_line(exc)) from exc
    chunks = [_read_file("arp_abi")]
    seen = set()
    for include in includes:
        if include in seen:
            raise HizStageError("arp shader %s includes %s twice" % (name, include))
        seen.add(include)
        chunks.append(_read_file(include))
    chunks.append(_read_file(name))
    return "\n".join(chunks)


def _read_file(name: str) -> str:
    path = os.path.join(_SHADER_DIR, "%s.wgsl" % name)
    if not os.path.isfile(path):
        raise HizStageError("arp shader source missing: %s" % name)
    with open(path, "rb") as handle:
        raw = handle.read()
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise HizStageError(
            "arp shader %s is not pure ASCII at byte %d" % (name, int(exc.start))
        ) from exc


def _align_of(device: Any, key: str, fallback: int) -> int:
    """One device limit, read defensively; see ``shadow._align_of`` for why both spellings."""
    for name in (key, key.replace("-", "_")):
        try:
            value = device.limits[name]
        except Exception:
            value = getattr(device, name, None)
        if value:
            try:
                return max(1, int(value))
            except (TypeError, ValueError):
                pass
    return int(fallback)


def _destroy(resource: Any) -> None:
    """Release one wgpu object, tolerating a second release."""
    if resource is None:
        return
    try:
        resource.destroy()
    except Exception:
        pass


def _f32_bits(value: float) -> int:
    return int(np.float32(value).view(np.uint32))


def _row_stride(width: int) -> int:
    """WebGPU's 256 byte ``bytes_per_row`` alignment for ``width`` float32 texels."""
    return ((max(int(width), 1) * 4 + 255) // 256) * 256


def _map_and_read(buffer: Any, timeout_s: float) -> None:
    """Block until ``buffer`` is mapped; the polling form is ``shadow._map_and_read``'s."""
    if hasattr(buffer, "map_sync"):
        buffer.map_sync(int(wgpu.MapMode.READ))
        return
    promise = buffer.map_async(int(wgpu.MapMode.READ))
    device = getattr(buffer, "_device", None)
    deadline = time.perf_counter() + max(0.1, float(timeout_s))
    while time.perf_counter() < deadline:
        try:
            if device is not None and hasattr(device, "poll"):
                device.poll()
        except Exception:
            pass
        try:
            promise.sync_wait()
        except Exception:
            time.sleep(0.001)
            continue
        return
    raise HizStageError("hi-z readback did not map within %.1f s" % timeout_s)


def _viewport(ctx: Any, targets: Any) -> Tuple[int, int]:
    """The pyramid's base extent, from whichever of the two section 6.1 objects names it.

    ``ArpTargets`` owns the size the depth attachment actually is, and that is the one that
    matters: a pyramid built for a stale extent would be addressed with the wrong texel stride.
    ``ctx`` is consulted only when the targets do not say, and the texture's own ``size`` is the
    last resort, because a depth attachment that exists defines the answer even if nobody
    filled in the width field.
    """
    for holder in (targets, ctx):
        w = int(getattr(holder, "width", 0) or 0)
        h = int(getattr(holder, "height", 0) or 0)
        if w > 0 and h > 0:
            return (w, h)
    for holder in (targets, ctx):
        depth = getattr(holder, "depth", None)
        size = getattr(depth, "size", None)
        if size:
            try:
                if int(size[0]) > 0 and int(size[1]) > 0:
                    return (int(size[0]), int(size[1]))
            except (TypeError, ValueError, IndexError):
                pass
    return (0, 0)


def _ao_requested(ctx: Any) -> bool:
    """Whether this frame needs a pyramid at all, per SPEC section 5's pass 4 gate.

    ``gtao.enable`` or ``contact.enable``. A context with no state asks for it, because the
    callers that have no state are the direct validation entries, and those want the pyramid by
    definition.
    """
    state = getattr(ctx, "state", None)
    if not state:
        return True
    try:
        return bool(state.get("gtao.enable", False)) or bool(state.get("contact.enable", False))
    except AttributeError:
        return bool(getattr(state, "gtao.enable", False)) or bool(
            getattr(state, "contact.enable", False)
        )


# ---------------------------------------------------------------------------
# The stage
# ---------------------------------------------------------------------------


class HizStage:
    """The min-max pyramid build, its clear, and its march probe.

    The contract shape is SPEC section 6.2. Two things beyond the shape are here for dev5:
    :meth:`bindings`, which hands over the objects an AO pass needs in its own bind group, and
    :meth:`bind_group_for`, which builds that group against a layout dev5 already declared, so
    the pyramid is shared by reference instead of rebuilt per consumer.
    """

    def __init__(self, device: Any, adapter: Any = None) -> None:
        if device is None:
            raise HizStageError("HizStage needs a wgpu device")
        self._device = device
        self._adapter = adapter
        self._queue = getattr(device, "queue", None)

        # -- pyramid geometry --
        self._width = 0
        self._height = 0
        self._levels = 0
        self._block = pack_hiz(1, 1, 1)

        # -- attachments --
        self._min_tex: Optional[Any] = None
        self._max_tex: Optional[Any] = None
        self._probe_tex: Optional[Any] = None
        self._min_view: Optional[Any] = None
        self._max_view: Optional[Any] = None
        self._probe_view: Optional[Any] = None
        self._min_levels: List[Any] = []
        self._max_levels: List[Any] = []
        self._adopted_min = False

        # -- stand ins for the bindings a layout declares and a pass does not read --
        self._depth_dummy: Optional[Any] = None
        self._depth_dummy_view: Optional[Any] = None
        self._float_dummy: Optional[Any] = None
        self._float_dummy_view: Optional[Any] = None
        self._sink_tex: Optional[Any] = None
        self._sink_view: Optional[Any] = None
        self._depth_view: Optional[Any] = None

        # -- uniforms --
        self._block_buffer: Optional[Any] = None
        self._scratch_buffer: Optional[Any] = None
        self._scratch_stride = 0
        self._scratch_rows = 0

        # -- compiled state --
        self._module: Optional[Any] = None
        self._pipelines: Dict[str, Any] = {}
        self._layouts: Dict[str, Any] = {}
        self._groups: Dict[str, Any] = {}
        self._group_owner: Tuple[Any, ...] = ()

        # -- accounting --
        self._built_for: Optional[Tuple[Any, ...]] = None
        self._readable = True
        self._handed_off = 0
        self._refusals = 0
        self._refused_for: Optional[Tuple[Any, ...]] = None
        self._builds = 0
        self._rebuilds = 0
        self._released = 0
        self._skipped = 0
        self._cleared_levels = 0
        self._probes = 0
        self._texture_creations = 0
        self._passes = 0
        self._dispatches = 0
        self._ensure_ms = 0.0
        self._encode_ms = 0.0
        self._clear_ms = 0.0
        self._probe_ms = 0.0
        self._notes: List[str] = []
        self._disposed = False

    # -- read only surface ------------------------------------------------

    @property
    def device(self) -> Any:
        return self._device

    @property
    def width(self) -> int:
        return int(self._width)

    @property
    def height(self) -> int:
        return int(self._height)

    @property
    def mips(self) -> int:
        """Levels built, 0 before the first allocation."""
        return int(self._levels)

    @property
    def extent(self) -> Tuple[int, int]:
        return (int(self._width), int(self._height))

    @property
    def built_for(self) -> Optional[Tuple[Any, ...]]:
        """The frame the current contents came from, ``None`` when nothing is built."""
        return self._built_for

    def hiz_block(self) -> np.ndarray:
        """The ArpHiZ block as float32 lanes, for dev6 to publish as ``ctx.hiz``."""
        return np.array(self._block, np.float32)

    def level_view(self, which: str, level: int) -> Any:
        """One mip's storage view of one chain, or ``None`` past the end of the chain."""
        table = self._min_levels if str(which).startswith("min") else self._max_levels
        index = int(level)
        if index < 0 or index >= len(table):
            return None
        return table[index]

    def views(self) -> Dict[str, Any]:
        """The pyramid keys of SPEC section 6.1 plus the second chain and the per level views.

        ``hiz`` is the min chain, because 6.1 names one texture and a reader that samples
        ``hiz`` and ``hiz_max`` together gets the pair the library describes. Once
        :meth:`_handoff` has taken dev6's attachment, ``views()["hiz"] is targets.hiz``: the
        dictionary and the texture the AO stage binds are then the same chain, which is the
        only way a consumer of ``targets.hiz_view`` sees anything this pass wrote. A key is
        present with ``None`` when the chain does not exist yet rather than being left out, so
        a frame cannot mistake a stale dictionary for a fresh one.
        """
        return {
            "hiz": self._min_tex,
            "hiz_view": self._min_view,
            "hiz_mips": self._levels,
            "hiz_max": self._max_tex,
            "hiz_max_view": self._max_view,
            "hiz_min_level_views": list(self._min_levels),
            "hiz_max_level_views": list(self._max_levels),
            "hiz_width": self._width,
            "hiz_height": self._height,
        }

    def bindings(self, level: int = 0) -> Dict[str, Any]:
        """What an AO pass needs to march the pyramid, by role instead of by binding number.

        The full chain views are what a march samples, since it changes level per step; a per
        level view is only for a pass that writes one level, which is this stage's job and not
        dev5's. ``block_bytes`` is the ArpHiZ payload, so a consumer that packs its own group
        can write the block into its own uniform instead of binding this stage's buffer.
        """
        index = max(int(level), 0)
        return {
            "min": self._min_view,
            "max": self._max_view,
            "mips": self._levels,
            "size": (self._width, self._height),
            "level": index,
            "level_views": (self.level_view("min", index), self.level_view("max", index)),
            "block": self._block_buffer,
            "block_bytes": self._block.tobytes(),
        }

    def bind_group_for(
        self,
        layout: Any,
        *,
        min_binding: int = 1,
        max_binding: int = 2,
        block_binding: Optional[int] = None,
    ) -> Any:
        """One bind group for a consumer's own layout, holding the two sampled chains.

        The escape hatch SPEC section 14 asks for: a pass that wants the pyramid in its group
        3 declares the binding numbers it uses and calls this, rather than reaching into
        ``views()`` and guessing which entries its layout wants. The numbers are arguments and
        not sniffed out of the layout because a bind group is defined by the *shader* that reads
        it, and this stage cannot see that shader. Cached per layout and per pyramid, since a
        rebuild changes the views inside.
        """
        if layout is None:
            raise HizStageError("bind_group_for needs a bind group layout")
        if self._min_view is None or self._max_view is None:
            raise HizStageError("the pyramid is not built; call ensure() first")
        key = ("consumer", id(layout), int(min_binding), int(max_binding), block_binding)
        cached = self._layouts.get(key)
        if cached is not None:
            return cached
        entries = []
        for binding, resource in (
            (int(min_binding), self._min_view),
            (int(max_binding), self._max_view),
        ):
            entries.append({"binding": binding, "resource": resource})
        if block_binding is not None:
            if self._block_buffer is None:
                raise HizStageError("bind_group_for asked for a block buffer that is not there")
            entries.append({"binding": int(block_binding), "resource": self._block_buffer})
        group = self._device.create_bind_group(
            label="arp-hiz-consumer", layout=layout, entries=entries
        )
        self._layouts[key] = group
        return group

    # -- stage contract ---------------------------------------------------

    def ensure(self, ctx: Any) -> None:
        """Learn the viewport from ``ctx``/``targets`` and make the chains fit it.

        A size change releases the old chains: a pyramid whose level 0 is not the depth
        attachment's size would be addressed with the wrong texel stride by every march, and
        half a frame of stale bounds is worse than a rebuild.

        Allocation is followed by :meth:`_handoff`, so a consumer that binds ``targets.hiz_view``
        after this call and before :meth:`encode` already names the texture this pass will fill.
        """
        started = time.perf_counter()
        try:
            if self._disposed:
                raise HizStageError("hi-z stage is disposed")
            width, height = _viewport(ctx, getattr(ctx, "targets", None))
            if width <= 0 or height <= 0:
                self._note("hi-z has no viewport size yet; nothing allocated")
                return
            if not _ao_requested(ctx):
                self._skipped += 1
                return
            self._allocate(width, height)
            self._handoff(getattr(ctx, "targets", None))
        finally:
            self._ensure_ms += (time.perf_counter() - started) * 1000.0

    def encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        """Record the build: level 0 from ``targets.depth_view``, then one pass per level.

        A frame already built into this pyramid is not rebuilt. The key carries the frame index
        because the visibility pass runs immediately before this one and rewrites its depth
        attachment every frame it runs, so "same frame" is the only reuse that is safe to take.
        """
        started = time.perf_counter()
        try:
            if self._disposed or encoder is None:
                return
            width, height = _viewport(ctx, targets)
            if width <= 0 or height <= 0:
                self._note("hi-z encode skipped: no viewport size")
                return
            if not _ao_requested(ctx):
                self._skipped += 1
                return
            depth_view = getattr(targets, "depth_view", None)
            if depth_view is None:
                self._note("hi-z encode skipped: no ARP depth attachment to read")
                return
            self._allocate(width, height)
            self._handoff(targets)
            key = (
                int(getattr(ctx, "frame_index", 0) or 0),
                int(getattr(ctx, "camera_revision", -1) or 0),
                int(width),
                int(height),
                id(depth_view),
            )
            if key == self._built_for:
                return
            self._depth_view = depth_view
            self._write_block()
            self._build(encoder, depth_view)
            self._built_for = key
            self._builds += 1
        finally:
            self._encode_ms += (time.perf_counter() - started) * 1000.0

    def notes(self) -> List[str]:
        """Degrade notes given this round, oldest first. Read, not consumed."""
        return list(self._notes)

    def stats(self) -> Dict[str, Any]:
        """Counts and CPU milliseconds; this module's docstring says what the timings mean."""
        return {
            "width": self._width,
            "height": self._height,
            "hiz_mips": self._levels,
            "hiz_builds": self._builds,
            "hiz_rebuilds": self._rebuilds,
            "hiz_skipped": self._skipped,
            "hiz_cleared_levels": self._cleared_levels,
            "hiz_probes": self._probes,
            "hiz_released": self._released,
            # The handoff counters are what tells a reader whether the AO march sampled the
            # chain this pass built: ``hiz_adopted`` is the state, ``hiz_handoffs`` counts the
            # frames that took an attachment, ``hiz_refusals`` the attachments it could not.
            "hiz_adopted": bool(self._adopted_min),
            "hiz_handoffs": self._handed_off,
            "hiz_refusals": self._refusals,
            "hiz_readable": bool(self._readable),
            "hiz_textures": self._texture_creations,
            "hiz_scratch_rows": self._scratch_rows,
            "hiz_passes": self._passes,
            "hiz_dispatches": self._dispatches,
            "hiz_ensure_ms": round(self._ensure_ms, 4),
            "hiz_encode_ms": round(self._encode_ms, 4),
            "hiz_clear_ms": round(self._clear_ms, 4),
            "hiz_probe_ms": round(self._probe_ms, 4),
            "hiz_cpu_only": True,
        }

    def reset(self, reason: str) -> None:
        """Clear every level to the empty marker and forget that anything was built.

        The contents are cleared, not only the cache key: an AO pass that runs before the next
        build would otherwise march through the previous asset's depths and get a confident
        wrong answer. The levels are cleared coarse first so a reader that peeks between submits
        sees a chain that is empty above it rather than one that is half new.

        The camera audit, since this is the one stage whose product IS the view: a pyramid is
        a reduction of the depth buffer of the frame that wrote it, so it can never be reused
        across a view change -- and it does not have to be *told* so. :meth:`encode` keys
        ``_built_for`` on ``camera_revision`` (and ``frame_index``, and the depth view's
        identity) beside the extent, so the frame after an orbit misses the cache on its own
        and rebuilds. That is why this stage surviving a camera-only frame -- which is what
        the two-action split of ``pipeline._sync_state`` does to it, by not calling ``reset``
        at all -- serves nothing stale: the answer it holds is already the answer for a
        revision that no frame carries. What ``reset`` is for, and still the only reason it
        runs, is the case the key cannot see: depths from a scene that is gone, which no
        ``camera_revision`` will ever distinguish from depths of this one.
        """
        if self._levels <= 0:
            self._built_for = None
            return
        started = time.perf_counter()
        try:
            groups = self._bind_groups(None)
            self._write_block()
            encoder = self._device.create_command_encoder(label="arp-hiz-clear")
            pass_obj = encoder.begin_compute_pass(label="arp-hiz-reset")
            try:
                pass_obj.set_pipeline(self._pipeline("clear"))
                self._bind_frameless(pass_obj)
                pass_obj.set_bind_group(3, groups["g3_clear"], ())
                for level in range(self._levels - 1, -1, -1):
                    pass_obj.set_bind_group(0, groups["g0"], (self._scratch_stride * level,))
                    pass_obj.set_bind_group(4, self._level_group(level, groups), ())
                    cells = self._cells(level)
                    pass_obj.dispatch_workgroups(cells[0], cells[1], 1)
                    self._dispatches += 1
                    self._cleared_levels += 1
            finally:
                pass_obj.end()
            self._passes += 1
            if self._queue is not None:
                self._queue.submit([encoder.finish()])
            self._built_for = None
            self._note("hi-z pyramid cleared: %s" % one_line(reason)[:96])
        except Exception as exc:
            # A clear that cannot run must not leave the key pointing at contents that may or
            # may not be there. Dropping the key costs one rebuild; keeping it could serve
            # stale bounds to a march.
            self._built_for = None
            self._note("hi-z clear failed: %s" % one_line(exc))
        finally:
            self._clear_ms += (time.perf_counter() - started) * 1000.0

    def dispose(self) -> None:
        """Release every texture, buffer, layout, bind group and pipeline made here."""
        if self._disposed:
            return
        self._disposed = True
        self._release()
        for name in ("_depth_dummy", "_float_dummy", "_sink_tex", "_block_buffer", "_scratch_buffer"):
            resource = getattr(self, name, None)
            if resource is not None:
                _destroy(resource)
                self._released += 1
            setattr(self, name, None)
        self._depth_dummy_view = None
        self._float_dummy_view = None
        self._sink_view = None
        self._block_buffer = None
        self._scratch_buffer = None
        self._scratch_rows = 0
        self._scratch_stride = 0
        for key in [k for k in self._layouts if not isinstance(k, str)]:
            self._layouts.pop(key, None)
        for key in ("g0", "g3", "g4", "pipeline"):
            self._layouts.pop(key, None)
        self._pipelines.clear()
        self._groups.clear()
        self._group_owner = ()
        self._module = None
        self._built_for = None
        self._depth_view = None
        # The description goes with the textures. ``_release`` dropped the chains, so leaving
        # ``_levels`` at the old count made :meth:`mips` and ``views()["hiz_mips"]`` report a
        # seven level pyramid beside ``views()["hiz"] is None``, and the packed block still
        # named that count to any AO pass that read it -- an out of range ``textureLoad`` at
        # worst, a silently empty pyramid at best. Back to the constructor's state, which is
        # the one state a stage with no chain may be in.
        self._levels = 0
        self._block = pack_hiz(1, 1, 1)

    # -- allocation -------------------------------------------------------

    def _allocate(self, width: int, height: int) -> int:
        """Make the chains exist for a ``width`` by ``height`` base; returns the level count.

        Idempotent at the same extent. The mip count comes from :func:`mip_chain_size`, which
        is the same formula the shader's level arithmetic is fed through the block, so a caller
        that computes a level's extent from ``ctx.hiz`` and one that reads it off a texture view
        cannot disagree.
        """
        w = max(int(width), 1)
        h = max(int(height), 1)
        levels = mip_chain_size(w, h)
        if (w, h, levels) == (self._width, self._height, self._levels) and self._min_tex is not None:
            return levels
        if self._levels:
            self._note(
                "hi-z pyramid rebuilt for %dx%d (was %dx%d, %d levels)"
                % (w, h, self._width, self._height, self._levels)
            )
            self._release()
        self._width = w
        self._height = h
        self._levels = levels
        self._rebuilds += 1
        self._built_for = None
        self._block = pack_hiz(w, h, levels)
        self._ensure_dummies()
        self._ensure_textures(levels)
        self._ensure_block_buffer()
        self._ensure_scratch(levels)
        return levels

    def _adopt(self, targets: Any) -> bool:
        """Take ``targets.hiz`` as the min chain when it is already the pyramid we want.

        SPEC section 6.1 lets dev6 own the attachment; this stage must then not fight it for
        the object. The match is exact -- format, extent and mip count -- because adopting a
        chain of the right size but the wrong depth would write levels into mips nobody bound,
        and a mismatch simply falls back to the stage's own texture. Returns whether the
        adoption happened, which is only ever true once per attachment.
        """
        texture = getattr(targets, "hiz", None)
        if texture is None or self._min_tex is texture:
            return self._min_tex is not None
        size = getattr(texture, "size", None)
        mips = int(getattr(texture, "mip_level_count", 0) or 0)
        fmt = str(getattr(texture, "format", ""))
        if not size or mips <= 0 or fmt != CHAIN_FORMAT:
            return False
        if int(size[0]) != self._width or int(size[1]) != self._height or mips != self._levels:
            return False
        usage = int(getattr(texture, "usage", 0) or 0)
        needed = int(wgpu.TextureUsage.STORAGE_BINDING) | int(wgpu.TextureUsage.TEXTURE_BINDING)
        if usage & needed != needed:
            self._note("targets.hiz lacks the storage or sampling usage; the stage keeps its own")
            return False
        self._release()
        self._min_tex = texture
        self._min_view = texture.create_view(label="arp-hiz-min-chain")
        self._min_levels = self._level_views(texture, self._levels, "arp-hiz-min-l")
        self._adopted_min = True
        if not usage & int(wgpu.TextureUsage.COPY_SRC):
            # section 5.1 does not ask for COPY_SRC, so an adopted chain may be uncopyable. Say
            # so once rather than letting readback() fail with a wgpu usage error.
            self._readable = False
            self._note("adopted targets.hiz has no COPY_SRC; readback is unavailable")
        return True

    def _handoff(self, targets: Any) -> bool:
        """Build into the chain an AO pass will actually sample, and name it when not.

        ``advrender/ao.py`` binds ``targets.hiz_view`` -- dev6's pool texture -- so this stage
        has to be the thing that writes that texture. :meth:`_adopt` was written for it and
        nothing ever called it: the stage built ``arp-hiz-min`` of its own, published it in
        :meth:`views`, and no consumer in the tree reads that dictionary, so the chain the
        march sampled held only the pool's own zero clear. ``ao.py`` then read 0.0 at every
        step, ``arp_hiz_mip_depth`` in ``arp_lib_hiz.wgsl`` answered ``ARP_HIZ_NONE`` for it,
        and both marches
        reported "no occluder" for a box standing on a floor.

        A refusal is the interesting case, so it is a note and not a silent fallback: if the
        attachment does not match, the stage keeps its own readable chain and the AO lanes
        keep the identity value, which is exactly the kind of switch that reports no effect
        and must say why (CONTRACT ruling 10.101).
        """
        if targets is None or self._levels <= 0:
            return False
        pool = getattr(targets, "hiz", None)
        if pool is None:
            return False
        if self._min_tex is pool:
            return True
        if not self._adopt(targets):
            key = (self._width, self._height, self._levels, id(pool))
            if key != self._refused_for:
                self._refused_for = key
                self._refusals += 1
                self._note(
                    "hi-z could not take targets.hiz (%dx%d, %d mips); gtao.enable and"
                    " contact.enable read a chain this stage never wrote"
                    % (self._width, self._height, self._levels)
                )
            return False
        # ``_adopt`` released the chains it owned, so the max half and both level view
        # tables are gone with them; the build binds those, not the adopted min alone.
        self._ensure_textures(self._levels)
        # A chain that was adopted a moment ago is empty, so the frame that adopted it may not
        # be served from the built cache: the key says "this depth is already in the pyramid",
        # and after a handoff that sentence is about a different texture than the one now bound.
        self._built_for = None
        self._handed_off += 1
        return True

    def _ensure_textures(self, levels: int) -> None:
        # COPY_SRC beside the two section 5.1 flags because readback() is how a test compares a
        # level against the CPU mirror; a pyramid nobody can read is a pyramid nobody can trust.
        # A stage owned texture is always readable, so this usage is what makes the probe
        # assertions in tests/test_advrender_shadow.py possible at all.
        usage = (
            int(wgpu.TextureUsage.STORAGE_BINDING)
            | int(wgpu.TextureUsage.TEXTURE_BINDING)
            | int(wgpu.TextureUsage.COPY_SRC)
        )
        # A stage owned texture always carries the COPY_SRC above, so this is the point where
        # the chain becomes readable again. An adopted one carries whatever dev6 gave it and
        # ``_adopt`` sets the flag from those bits, so it must not be overwritten here --
        # readback() would then fail with a raw wgpu usage error instead of its own sentence.
        if not self._adopted_min:
            self._readable = True
        if self._min_tex is None:
            self._min_tex = self._make_texture(
                "arp-hiz-min", (self._width, self._height, 1), levels, usage
            )
            self._min_view = self._min_tex.create_view(label="arp-hiz-min-chain")
        if self._max_tex is None:
            self._max_tex = self._make_texture(
                "arp-hiz-max", (self._width, self._height, 1), levels, usage
            )
            self._max_view = self._max_tex.create_view(label="arp-hiz-max-chain")
        if self._probe_tex is None:
            # The probe's output is its own texture because a pass may not sample a subresource
            # it writes: writing the march result into a level of the chain being marched would
            # be exactly that conflict.
            self._probe_tex = self._make_texture(
                "arp-hiz-probe", (self._width, self._height, 1), 1, usage
            )
            self._probe_view = self._probe_tex.create_view(label="arp-hiz-probe-view")
        # Two guards and not one: an adopted min chain arrives with its level views (from
        # ``_adopt``) while the release that made room for it dropped the max chain's. Testing
        # ``_min_levels`` alone left ``_max_levels`` empty after a handoff, and the build binds
        # both, so the first reduce raised "hi-z level 1 is beyond the chain".
        if not self._min_levels:
            self._min_levels = self._level_views(self._min_tex, levels, "arp-hiz-min-l")
        if not self._max_levels:
            self._max_levels = self._level_views(self._max_tex, levels, "arp-hiz-max-l")

    def _level_views(self, texture: Any, levels: int, prefix: str) -> List[Any]:
        """One single mip view per level.

        These do double duty: as the storage destination of the level a dispatch writes, and as
        the sampled source of the level above. The full chain view stays for sampling by a
        march, so a texture carries two kinds of view at once; views are cheap, and wgpu-py does
        not destroy them separately.
        """
        views = []
        for level in range(levels):
            views.append(
                texture.create_view(
                    label="%s%d" % (prefix, level), base_mip_level=level, mip_level_count=1
                )
            )
        return views

    def _make_texture(self, label: str, size: Tuple[int, int, int], mips: int, usage: int) -> Any:
        texture = self._device.create_texture(
            label=label,
            size=size,
            usage=usage,
            dimension=str(wgpu.TextureDimension.d2),
            format=CHAIN_FORMAT,
            mip_level_count=int(mips),
            # Single sample by contract, and no second MSAA probe: device.msaa_sample_count() is
            # the shipped path's one answer and this stage has no reason to ask again.
            sample_count=1,
        )
        self._texture_creations += 1
        return texture

    def _ensure_dummies(self) -> None:
        """The three stand ins a shared layout needs, made once and never rebuilt.

        Every pass binds group 3 and group 4 in full, even where an entry point reads nothing
        there: a depth entry for the base and clear passes, a sampled float for them, and a
        storage sink for the probe pass. Without them a single pipeline layout would have to
        become four, and the point of one layout is that a bind group built for the build is
        already right for the probe. None of these is ever sampled by a real pass, so none can
        turn a "no conflict" claim into a false one.
        """
        if self._depth_dummy is None:
            self._depth_dummy = self._device.create_texture(
                label="arp-hiz-dummy-depth",
                size=(1, 1, 1),
                usage=int(wgpu.TextureUsage.TEXTURE_BINDING),
                dimension=str(wgpu.TextureDimension.d2),
                format=DEPTH_FORMAT,
                sample_count=1,
            )
            self._texture_creations += 1
            self._depth_dummy_view = self._depth_dummy.create_view(label="arp-hiz-dummy-depth-view")
        if self._float_dummy is None:
            self._float_dummy = self._make_texture(
                "arp-hiz-dummy-float",
                (1, 1, 1),
                1,
                int(wgpu.TextureUsage.TEXTURE_BINDING),
            )
            self._float_dummy_view = self._float_dummy.create_view(label="arp-hiz-dummy-float-view")
        if self._sink_tex is None:
            self._sink_tex = self._make_texture(
                "arp-hiz-sink",
                (8, 8, 1),
                1,
                int(wgpu.TextureUsage.STORAGE_BINDING) | int(wgpu.TextureUsage.TEXTURE_BINDING),
            )
            self._sink_view = self._sink_tex.create_view(label="arp-hiz-sink-view")

    def _release(self) -> None:
        """Drop the chains this stage owns and every group that named them."""
        for name in ("min", "max", "probe"):
            texture = getattr(self, "_%s_tex" % name)
            if texture is None:
                continue
            if name == "min" and self._adopted_min:
                # dev6 made it; this stage may stop using it but not unmake it.
                self._adopted_min = False
            else:
                _destroy(texture)
                self._released += 1
            setattr(self, "_%s_tex" % name, None)
            setattr(self, "_%s_view" % name, None)
        self._min_levels = []
        self._max_levels = []
        self._groups.clear()
        self._group_owner = ()
        for key in [k for k in self._layouts if isinstance(k, tuple) and k[0] == "consumer"]:
            _destroy(self._layouts.pop(key))
            self._released += 1

    def _ensure_block_buffer(self) -> None:
        if self._block_buffer is not None:
            return
        self._block_buffer = self._device.create_buffer(
            label="arp-hiz-block",
            size=ARP_HIZ_BLOCK_SIZE,
            usage=int(wgpu.BufferUsage.UNIFORM) | int(wgpu.BufferUsage.COPY_DST),
        )

    def _write_block(self) -> None:
        if self._block_buffer is None or self._queue is None:
            return
        self._queue.write_buffer(self._block_buffer, 0, self._block.tobytes())

    def _ensure_scratch(self, rows: int) -> int:
        """One row per level plus the probe row, each level row carrying its own number.

        ``cs_hiz_reduce`` and ``cs_hiz_clear`` read lane 0 as the level to write, which is how
        one pipeline serves the whole chain: the level arrives as a dynamic offset rather than
        as a recompiled module or a bind group per level. Row 0 holds 0, so the level 1 reduce
        is unaffected by the ``max(scratch.x, 1u)`` the shader applies to it.
        """
        stride = max(16, _align_of(self._device, "min-uniform-buffer-offset-alignment", 256))
        need = max(int(rows), 1) + HIZ_PROBE_ROW
        if (
            self._scratch_buffer is not None
            and self._scratch_rows >= need
            and stride == self._scratch_stride
        ):
            return stride
        if self._scratch_buffer is not None:
            _destroy(self._scratch_buffer)
            self._released += 1
            self._scratch_buffer = None
        lanes = max(4, stride // 4)
        data = np.zeros((need, lanes), np.uint32)
        data[:, 0] = np.arange(need, dtype=np.uint32)
        self._scratch_buffer = self._device.create_buffer(
            label="arp-hiz-scratch",
            size=stride * need,
            usage=int(wgpu.BufferUsage.UNIFORM) | int(wgpu.BufferUsage.COPY_DST),
        )
        self._queue.write_buffer(self._scratch_buffer, 0, data.reshape(-1).tobytes())
        self._scratch_stride = stride
        self._scratch_rows = need
        self._groups.pop("g0", None)
        self._group_owner = ()
        return stride

    def _cells(self, level: int) -> Tuple[int, int]:
        """Workgroup counts for one level, rounded up so a partial edge is still covered."""
        wide, high = level_size((self._width, self._height), level)
        return (
            (wide + HIZ_WORKGROUP - 1) // HIZ_WORKGROUP,
            (high + HIZ_WORKGROUP - 1) // HIZ_WORKGROUP,
        )

    def _note(self, message: str) -> None:
        """Keep the last ``NOTE_LIMIT`` notes; see the constant for why the list is bounded."""
        self._notes.append(one_line(message))
        if len(self._notes) > NOTE_LIMIT:
            del self._notes[: len(self._notes) - NOTE_LIMIT]

    # -- pipelines --------------------------------------------------------

    def _shader_module(self) -> Any:
        if self._module is not None:
            return self._module
        try:
            self._module = self._device.create_shader_module(label="arp-hiz", code=read_source())
        except Exception as exc:
            raise HizStageError("hi-z shader failed to compile: %s" % one_line(exc)) from exc
        return self._module

    def _layout(self, which: str) -> Any:
        """The stage's three real layouts, plus the two empty holes.

        One layout per group rather than one per pass: the entries a pass does not read are
        filled by the dummies in :meth:`_ensure_dummies`, which is cheaper than four pipeline
        layouts and keeps a bind group interchangeable between passes.
        """
        cached = self._layouts.get(which)
        if cached is not None:
            return cached
        compute = int(wgpu.ShaderStage.COMPUTE)
        unfilterable = str(wgpu.TextureSampleType.unfilterable_float)
        d2 = str(wgpu.TextureViewDimension.d2)
        if which == "g0":
            entries = [
                {
                    "binding": 3,
                    "visibility": compute,
                    "buffer": {
                        "type": str(wgpu.BufferBindingType.uniform),
                        "has_dynamic_offset": False,
                        "min_binding_size": ARP_HIZ_BLOCK_SIZE,
                    },
                },
                {
                    "binding": 5,
                    "visibility": compute,
                    "buffer": {
                        "type": str(wgpu.BufferBindingType.uniform),
                        # The level number arrives here, one row per level.
                        "has_dynamic_offset": True,
                        "min_binding_size": 16,
                    },
                },
            ]
        elif which == "g3":
            entries = [
                {
                    "binding": 0,
                    "visibility": compute,
                    "texture": {
                        "sample_type": str(wgpu.TextureSampleType.depth),
                        "view_dimension": d2,
                        "multisampled": False,
                    },
                },
                {
                    "binding": 1,
                    "visibility": compute,
                    "texture": {"sample_type": unfilterable, "view_dimension": d2},
                },
                {
                    "binding": 2,
                    "visibility": compute,
                    "texture": {"sample_type": unfilterable, "view_dimension": d2},
                },
            ]
        elif which == "g4":
            entries = [
                {
                    "binding": number,
                    "visibility": compute,
                    "storage_texture": {
                        "format": str(wgpu.TextureFormat.r32float),
                        "view_dimension": d2,
                        "access": str(wgpu.StorageTextureAccess.write_only),
                    },
                }
                for number in (0, 1, 2)
            ]
        elif which in ("empty1", "empty2"):
            entries = []
        else:
            raise HizStageError("unknown hi-z bind group layout %s" % which)
        layout = self._device.create_bind_group_layout(
            label="arp-hiz-%s-layout" % which, entries=entries
        )
        self._layouts[which] = layout
        return layout

    def _pipeline_layout(self) -> Any:
        cached = self._layouts.get("pipeline")
        if cached is not None:
            return cached
        layout = self._device.create_pipeline_layout(
            label="arp-hiz-layout",
            # Groups 1 and 2 are the shading pass's frame and material groups. A pipeline
            # layout is indexed by group, so naming group 3 means naming them, and wgpu wants
            # an empty bind group at every index it names.
            bind_group_layouts=[
                self._layout("g0"),
                self._layout("empty1"),
                self._layout("empty2"),
                self._layout("g3"),
                self._layout("g4"),
            ],
        )
        self._layouts["pipeline"] = layout
        return layout

    def _pipeline(self, role: str) -> Any:
        cached = self._pipelines.get(role)
        if cached is not None:
            return cached
        entry = {
            "base": SHADER_ENTRY_BASE,
            "reduce": SHADER_ENTRY_REDUCE,
            "clear": SHADER_ENTRY_CLEAR,
            "probe": SHADER_ENTRY_PROBE,
        }.get(role)
        if entry is None:
            raise HizStageError("unknown hi-z pass role %s" % role)
        try:
            pipeline = self._device.create_compute_pipeline(
                label="arp-hiz-%s" % role,
                layout=self._pipeline_layout(),
                compute={"module": self._shader_module(), "entry_point": entry},
            )
        except Exception as exc:
            raise HizStageError("hi-z pipeline %s failed: %s" % (role, one_line(exc))) from exc
        self._pipelines[role] = pipeline
        return pipeline

    # -- bind groups ------------------------------------------------------

    def _empty_group(self, which: str) -> Any:
        cached = self._layouts.get("group_" + which)
        if cached is not None:
            return cached
        group = self._device.create_bind_group(
            label="arp-hiz-%s" % which, layout=self._layout(which), entries=[]
        )
        self._layouts["group_" + which] = group
        return group

    def _bind_frameless(self, pass_obj: Any) -> None:
        """Bind the two holes this stage does not own. See ``shadow._bind_holes``."""
        pass_obj.set_bind_group(1, self._empty_group("empty1"), ())
        pass_obj.set_bind_group(2, self._empty_group("empty2"), ())

    def _bind_groups(self, depth_view: Any) -> Dict[str, Any]:
        """The stage's groups, rebuilt whenever a texture inside them changes.

        The owner tuple holds the objects rather than their ids for the reason ``shadow.py``
        gives: a freed texture's address can come back, and holding the reference is what keeps
        it from doing so.
        """
        depth = depth_view if depth_view is not None else self._depth_dummy_view
        owner = (
            self._min_tex,
            self._max_tex,
            self._probe_tex,
            self._sink_tex,
            self._block_buffer,
            self._scratch_buffer,
            depth,
        )
        if self._groups and owner == self._group_owner:
            return self._groups
        groups = {
            "g0": self._device.create_bind_group(
                label="arp-hiz-g0",
                layout=self._layout("g0"),
                entries=[
                    {"binding": 3, "resource": self._block_buffer},
                    # One row, not the whole buffer: wgpu sizes a dynamic binding as "buffer
                    # size minus bound size", so binding everything would allow offset 0 only.
                    {
                        "binding": 5,
                        "resource": {
                            "buffer": self._scratch_buffer,
                            "offset": 0,
                            "size": self._scratch_stride,
                        },
                    },
                ],
            ),
            # The base and clear passes read only the depth attachment, so both chain slots are
            # the float dummy: binding a chain here while writing a level of it would be a
            # sampled plus storage overlap on the same subresource.
            "g3_clear": self._device.create_bind_group(
                label="arp-hiz-g3-clear",
                layout=self._layout("g3"),
                entries=[
                    {"binding": 0, "resource": self._depth_dummy_view},
                    {"binding": 1, "resource": self._float_dummy_view},
                    {"binding": 2, "resource": self._float_dummy_view},
                ],
            ),
            # The probe samples the whole chain and writes its own texture; the two storage
            # slots it does not use get the sink, which no pass samples.
            "g4_probe": self._device.create_bind_group(
                label="arp-hiz-g4-probe",
                layout=self._layout("g4"),
                entries=[
                    {"binding": 0, "resource": self._sink_view},
                    {"binding": 1, "resource": self._sink_view},
                    {"binding": 2, "resource": self._probe_view},
                ],
            ),
        }
        if depth_view is not None:
            groups["g3_depth"] = self._device.create_bind_group(
                label="arp-hiz-g3-depth",
                layout=self._layout("g3"),
                entries=[
                    {"binding": 0, "resource": depth_view},
                    {"binding": 1, "resource": self._float_dummy_view},
                    {"binding": 2, "resource": self._float_dummy_view},
                ],
            )
            groups["g3_probe"] = self._device.create_bind_group(
                label="arp-hiz-g3-probe",
                layout=self._layout("g3"),
                entries=[
                    {"binding": 0, "resource": depth_view},
                    {"binding": 1, "resource": self._min_view},
                    {"binding": 2, "resource": self._max_view},
                ],
            )
        for level in range(self._levels):
            key = "g3_src%d" % level
            if key not in groups:
                entries = [
                    {"binding": 0, "resource": depth_view or self._depth_dummy_view},
                    {"binding": 1, "resource": self._min_levels[level]},
                    {"binding": 2, "resource": self._max_levels[level]},
                ]
                groups[key] = self._device.create_bind_group(
                    label="arp-hiz-g3-src%d" % level, layout=self._layout("g3"), entries=entries
                )
        self._groups = groups
        self._group_owner = owner
        return groups

    def _level_group(self, level: int, groups: Dict[str, Any]) -> Any:
        """Group 4 for one level: the two chain texels this dispatch writes.

        Cached in ``groups`` beside the rest, because a ten level pyramid would otherwise build
        ten storage groups per encode and throw them away each frame.
        """
        key = "g4_level%d" % level
        cached = groups.get(key)
        if cached is not None:
            return cached
        if level >= len(self._min_levels) or level >= len(self._max_levels):
            raise HizStageError("hi-z level %d is beyond the chain" % level)
        group = self._device.create_bind_group(
            label="arp-hiz-g4-%d" % level,
            layout=self._layout("g4"),
            entries=[
                {"binding": 0, "resource": self._min_levels[level]},
                {"binding": 1, "resource": self._max_levels[level]},
                {"binding": 2, "resource": self._probe_view},
            ],
        )
        groups[key] = group
        return group

    # -- building ---------------------------------------------------------

    def _build(self, encoder: Any, depth_view: Any) -> None:
        """Level 0, then every coarser level, each in its own compute pass.

        Separate passes are the requirement, not a style choice: see this module's docstring.
        Within the build the source level of pass ``L`` is written by pass ``L - 1``, so the
        ordering that WebGPU guarantees between passes in one encoder is what makes level 2 see
        finished level 1 texels.
        """
        groups = self._bind_groups(depth_view)
        stride = self._scratch_stride
        base_pass = encoder.begin_compute_pass(label="arp-hiz-base")
        try:
            base_pass.set_pipeline(self._pipeline("base"))
            self._bind_frameless(base_pass)
            base_pass.set_bind_group(3, groups["g3_depth"], ())
            base_pass.set_bind_group(0, groups["g0"], (0,))
            base_pass.set_bind_group(4, self._level_group(0, groups), ())
            cells = self._cells(0)
            base_pass.dispatch_workgroups(cells[0], cells[1], 1)
            self._dispatches += 1
        finally:
            base_pass.end()
        self._passes += 1
        if self._levels <= 1:
            return
        reduce_pipeline = self._pipeline("reduce")
        for level in range(1, self._levels):
            pass_obj = encoder.begin_compute_pass(label="arp-hiz-reduce%d" % level)
            try:
                pass_obj.set_pipeline(reduce_pipeline)
                self._bind_frameless(pass_obj)
                # The source is the level below, bound as single mip views so the range this
                # pass reads cannot overlap the range it writes.
                pass_obj.set_bind_group(3, groups["g3_src%d" % (level - 1)], ())
                pass_obj.set_bind_group(0, groups["g0"], (stride * level,))
                pass_obj.set_bind_group(4, self._level_group(level, groups), ())
                cells = self._cells(level)
                pass_obj.dispatch_workgroups(cells[0], cells[1], 1)
                self._dispatches += 1
            finally:
                pass_obj.end()
            self._passes += 1

    def set_depth_view(self, depth_view: Any, *, submit: bool = True) -> Any:
        """Build the pyramid from an explicit depth view, outside a frame context.

        The route the tests and dev5's validation use: a depth attachment this stage made, or
        one from a renderer that has no ``ArpFrameContext`` yet, in exchange for one call. The
        submit is immediate because a readback has nothing to wait on otherwise; a caller that
        supplies its own encoder is a caller that will submit it.
        """
        if depth_view is None:
            raise HizStageError("set_depth_view needs a depth texture view")
        texture = getattr(depth_view, "_texture", None)
        size = getattr(texture, "size", None) or (self._width, self._height, 1)
        try:
            width, height = int(size[0]), int(size[1])
        except (TypeError, ValueError, IndexError) as exc:
            raise HizStageError("set_depth_view cannot read the texture extent") from exc
        encoder = self._device.create_command_encoder(label="arp-hiz-direct")
        self._allocate(width, height)
        self._depth_view = depth_view
        self._write_block()
        self._build(encoder, depth_view)
        if submit and self._queue is not None:
            self._queue.submit([encoder.finish()])
            self._built_for = ("direct", width, height, id(depth_view))
            self._builds += 1
            return None
        return encoder

    # -- readback and probe ----------------------------------------------

    def readback(self, level: int = 0, timeout_s: float = 5.0) -> Optional[np.ndarray]:
        """Copy one level of both chains to the CPU as a ``(h, w, 2)`` float32 array.

        Not part of a frame. r32float has COPY_SRC, so the pyramid needs no compute proxy the
        shadow map needs: what a test reads here is what a march samples. ``None`` means the
        chain does not exist. Rows are padded to WebGPU's 256 byte alignment and the padding is
        dropped here rather than leaking into an assertion.
        """
        if self._min_tex is None or self._max_tex is None:
            return None
        level = int(level)
        if level < 0 or level >= self._levels:
            raise HizStageError("hi-z level %d is outside the chain" % level)
        if not self._readable:
            raise HizStageError("the adopted pyramid cannot be copied back; it lacks COPY_SRC")
        wide, high = level_size((self._width, self._height), level)
        pair = np.zeros((high, wide, 2), np.float32)
        for slot, texture in enumerate((self._min_tex, self._max_tex)):
            stride = _row_stride(wide)
            buffer = self._device.create_buffer(
                label="arp-hiz-read-l%d-%d" % (level, slot),
                size=stride * high,
                usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
            )
            encoder = self._device.create_command_encoder(label="arp-hiz-readback")
            encoder.copy_texture_to_buffer(
                {"texture": texture, "mip_level": level, "origin": (0, 0, 0)},
                {
                    "buffer": buffer,
                    "offset": 0,
                    "bytes_per_row": stride,
                    "rows_per_image": high,
                },
                (wide, high, 1),
            )
            self._queue.submit([encoder.finish()])
            try:
                _map_and_read(buffer, timeout_s)
                raw = buffer.read_mapped()[: stride * high]
                values = np.frombuffer(raw, np.uint8).reshape(high, stride // 4, 4)
                values = values.view(np.float32)[:, :wide, 0]
                pair[:, :, slot] = np.ascontiguousarray(values)
            finally:
                try:
                    buffer.unmap()
                except Exception:
                    pass
                _destroy(buffer)
                self._released += 1
        return pair

    def probe(
        self,
        step: Sequence[float] = (0.0, 0.0, 0.01),
        limit: float = 128.0,
        *,
        timeout_s: float = 5.0,
    ) -> Optional[np.ndarray]:
        """March one screen space ray per texel and copy the crossing parameters out.

        ``step`` is the ray's travel per unit of the march parameter in texel x, texel y and
        window depth; ``limit`` caps the parameter. Every ray starts at its own texel's stored
        depth, so the field says "how far along a ray from the visible surface this frame's
        depth buffer stays clear", which is the property a march is for and the one a texel by
        texel march of the same depth buffer can replicate. Returns ``None`` when there is no
        chain or no depth attachment to march from.
        """
        if self._min_tex is None or self._probe_tex is None:
            return None
        if self._depth_view is None:
            raise HizStageError("hi-z probe needs a depth attachment; call encode() first")
        started = time.perf_counter()
        stride = self._scratch_stride
        row = self._scratch_rows - 1
        payload = np.zeros(4, np.uint32)
        values = list(step)[:3]
        while len(values) < 3:
            values.append(0.0)
        for index, value in enumerate(values):
            payload[index] = _f32_bits(float(value))
        payload[3] = _f32_bits(float(limit))
        self._queue.write_buffer(self._scratch_buffer, stride * row, payload.tobytes())
        groups = self._bind_groups(self._depth_view)
        encoder = self._device.create_command_encoder(label="arp-hiz-probe")
        pass_obj = encoder.begin_compute_pass(label="arp-hiz-probe-pass")
        try:
            pass_obj.set_pipeline(self._pipeline("probe"))
            self._bind_frameless(pass_obj)
            pass_obj.set_bind_group(3, groups["g3_probe"], ())
            pass_obj.set_bind_group(0, groups["g0"], (stride * row,))
            pass_obj.set_bind_group(4, groups["g4_probe"], ())
            cells = self._cells(0)
            pass_obj.dispatch_workgroups(cells[0], cells[1], 1)
            self._dispatches += 1
        finally:
            pass_obj.end()
        self._passes += 1
        self._queue.submit([encoder.finish()])
        self._probes += 1
        wide, high = self._width, self._height
        row_stride = _row_stride(wide)
        buffer = self._device.create_buffer(
            label="arp-hiz-probe-read",
            size=row_stride * high,
            usage=int(wgpu.BufferUsage.COPY_DST) | int(wgpu.BufferUsage.MAP_READ),
        )
        encoder = self._device.create_command_encoder(label="arp-hiz-probe-copy")
        encoder.copy_texture_to_buffer(
            {"texture": self._probe_tex, "mip_level": 0, "origin": (0, 0, 0)},
            {
                "buffer": buffer,
                "offset": 0,
                "bytes_per_row": row_stride,
                "rows_per_image": high,
            },
            (wide, high, 1),
        )
        self._queue.submit([encoder.finish()])
        try:
            _map_and_read(buffer, timeout_s)
            raw = np.frombuffer(buffer.read_mapped()[: row_stride * high], np.uint8)
            field = raw.reshape(high, row_stride // 4, 4).view(np.float32)[:, :wide, 0].copy()
        finally:
            try:
                buffer.unmap()
            except Exception:
                pass
            _destroy(buffer)
            self._released += 1
        self._probe_ms += (time.perf_counter() - started) * 1000.0
        return field
