"""The ARP frame: pass order, switches, failure policy and reporting (owner dev6).

This module knows no shader, no binding and no algorithm. It owns the *order* SPEC 5
fixes and the consequences of a switch being off, which is the only place both can be
stated once. A stage is anything with SPEC 6.2's six methods -- ``ensure``, ``encode``,
``notes``, ``stats``, ``reset``, ``dispose`` -- and the pipeline calls those and nothing
else on it, so dev3, dev4 and dev5 can ship, rename or rewrite their internals without
touching this file.

The frame, in the order SPEC 5 fixes (SPEC 5.1's formats, nothing sampled more than once):

1. ``shadow``    -- light-depth pass and, for ``shadow.mode == vsm``, the moment blur
2. ``visibility`` -- the raster that writes ``rgba32uint`` + ``depth32float``, ground
                    plane included; ARP's own single-sample depth, never the MSAA pair
3. ``hiz``       -- the min-max pyramid the AO marches read, only when something marches
4. ``shading``   -- the per-draw scissored fragment pass that writes linear ``hdr``
5. ``dfao``      -- the 3D field build (asset-keyed, so it usually does not re-run)
6. ``gtao``      -- ``ao.r``/``ao.g``
7. ``contact``   -- ``ao.b``
8. ``composite`` -- SPEC 5.4's fixed AO multiply: ``hdr`` in, ``resolved`` out
9. ``taa`` or ``smaa`` -- one temporal or edge pass: ``resolved`` in, ``hdr`` out
10. ``tonemap``  -- the last written buffer, displayed into the renderer's existing
                    single-sample color view

Buffer flow is why there are two full-size ``rgba16float`` targets. A pass may not read and
write one texture through two bindings, so the colour chain alternates between ``hdr`` and
``resolved`` and the tone map reads whichever the last pass that ran wrote. ``ctx.produced``
is what tells it: the tuple of slots that encoded, in order, up to and excluding the stage
being asked. A stage never has to guess whether the pass before it ran.

Four rules hold that rule:

*An invalidation is two actions, not one.* SPEC 5.2 asks a frame to stop reading a history
that no longer describes it, and a stage to stop serving a product that no longer describes
the scene. They are different claims and they have different causes, so ``_sync_state``
classifies every reason it finds into one of the two and acts on each separately (the table
is :data:`RESET_ACTIONS`). A camera push is the case the split exists for: it moves
``scene_revision`` because the camera owns the first 36 lanes of the frame uniform, and an
orbit genuinely invalidates the accumulated image -- the texels are in different places --
while it invalidates no shadow map painted in the light basis and no bind group whose only
content is a buffer id. Dropping those for a camera move was a cost the reason string did
not earn. Both actions are counted, so a frame that cleared the history while keeping its
caches reads differently from one that dropped everything, in ``stats()["arp"]`` and in the
stage notes: contract 10.3's "an ineffective switch must explain why" cuts both ways, and a
reset that was never needed owes an explanation too.

*Every switch removes a pass from the frame.* A disabled effect is not encoded, so nothing
it writes is read, and the downstream chain runs the shorter multiply sequence rather than
the same sequence times a neutral value. SPEC 5.4 requires the result to be identical to
"that pass never ran", and an absent pass is the only way to guarantee that without each
stage re-deriving the switch table. Because the route is a pure function of the merged
state, the same switch state walks the same passes every frame -- no frame-dependendent
route, and no re-ordering after a failure inside one frame.

*One failed pass costs that pass, not the frame.* ``encode`` and ``ensure`` are each
wrapped; a raising stage is dropped from the route, the rest of the frame is encoded and
submitted, and a single line of ASCII in ``notes()`` says which pass and why (SPEC 6.2). The
surviving chain treats the dropped pass exactly as a switched-off one, so a failure
degrades the picture instead of blanking it.

*Nothing here reads a channel or an overlay.* The shipped path's channel code and debug
layers live in ``FrameUniform.channel`` and pass B, and ARP binds neither: shading copies
the frame block with ``channel = 0`` (SPEC 4), and pass B is not part of an ARP frame. Both
are reported as notes rather than ignored silently, per contract 10.3.

Timing is CPU-side throughout, and that is a fact about what these stages measure, not
about what the library can do. A timestamp path does exist -- ``render/gpu_time.py`` builds
one with ``create_query_set`` and ``resolve_query_set`` -- but it runs on a device of its
own, requested with ``required_features=("timestamp-query",)``, while the shared device this
pipeline draws on asks only for ``device.PREFERRED_FEATURES`` and so carries no
``timestamp-query``. No lane of this report can hold a device-side number, so every
``cpu_ms`` here is "milliseconds the thread spent encoding this pass", measured with
``time.perf_counter``: not GPU duration, not queue aware. The renderer's own ARP block does
add one device-side reading, the completion wait at
``stats()["arp"]["last_gpu_wait_ms"]``, and taking it flips ``stats()["arp"]["timing"]`` from
``cpu`` to ``cpu+gpu_wait``. This module's report lives one level down at
``stats()["arp"]["pipeline"]``, and its own ``timing`` stays ``cpu`` whatever the renderer
waited on. See ``renderer.py`` (Timing) and ``gpu_time.py``.

Not imported here, on purpose: ``atreeviewer.ui`` (layer rule), ``atreeviewer.core``
(``render/__init__.py`` contract), ``atreeviewer.render.channels`` and
``atreeviewer.render.debug_overlay`` (the two features ARP does not have), and
``atreeviewer.render.device`` (the MSAA probe -- ARP is single sample and must not be a
second caller that could disagree with the one cached answer).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import params as arp_params
from .context import (VIEW_CACHE_LIMIT, ArpFrameContext, ArpTargetPool,
                     cache_revision_of)

__all__ = [
    "ARP_CONVERGENCE_FRAMES",
    "PASS_SLOTS",
    "CORE_SLOTS",
    "RESET_ACTIONS",
    "reset_drops_caches",
    "AdvRenderPipeline",
    "ArpPipeline",
    "ArpPipelineError",
    "stage_names",
]

#: What each invalidation reason of ``_sync_state`` is allowed to throw away: ``True`` drops
#: the caches a stage keeps across frames -- a painted shadow map, a built bind group, a
#: filled DFAO volume -- and ``False`` clears only the temporal history.
#:
#: The classification is by *what the product reads*, not by how the reason is named:
#:
#: * ``"camera revision"`` -- the only one that does not drop a cache. The view, the
#:   projection and the eye moved. Nothing a stage keeps across a frame is a function of
#:   where the viewer stands: a shadow map is painted along the light axis from the caster
#:   set, a bind group names buffers and views whose identity a camera write does not
#:   change, and a DFAO volume is a function of the box table, the field edge and the scene
#:   radius. What an orbit does invalidate is the *image* the accumulation holds, because
#:   its texels move with the view -- so the history goes, and the products stay.
#: * ``"content revision"`` and ``"scene revision"`` -- the frame uniform's non-camera lanes
#:   (light, channel, sRGB, mip, alpha clip, colour mode) or the drawn streams keyed on
#:   them moved, and every stage product reads at least one of those.
#: * ``"parameter change"`` -- the merged switch table is the recipe for the products
#:   themselves: ``shadow.resolution`` and ``shadow.mode`` size and repaint a map,
#:   ``dfao.resolution`` is the volume, ``ground.enable`` moves the shadow fit. A key change
#:   cannot be traced to one stage, so no stage may keep anything.
#: * ``"resize"`` -- an extent is a texture, and a texture is inside every bind group and
#:   every attachment a stage holds.
#: * ``"caller request"`` -- ``ctx.reset_history`` exists for the changes the counters
#:   cannot see (an asset swap, a representation change), and a caller that sees more than
#:   the counters gets the wider action, not the narrower one.
#:
#: A reason missing from this table drops caches. An unclassified invalidation has to fail
#: on the side of a correct picture rather than of a fast one.
RESET_ACTIONS = {
    "camera revision": False,
    "content revision": True,
    "scene revision": True,
    "parameter change": True,
    "resize": True,
    "caller request": True,
}


def reset_drops_caches(reason: str) -> bool:
    """One reason's action, defaulting to the wider one for an unlisted name."""
    return bool(RESET_ACTIONS.get(str(reason), True))

#: Frames a converged TAA image needs, SPEC 7.1. Lives here rather than in ``params``
#: because it is a property of the accumulation schedule, not a user-facing knob: the panel
#: has no key that moves it, and ``renderer.convergence_frames_needed`` reports the
#: countdown it drives.
ARP_CONVERGENCE_FRAMES = 32

#: The pass slots, in the order SPEC 5 fixes them. The names are the contract with
#: dev3/dev4/dev5: a stage is registered under one of these, and the order is the frame.
PASS_SLOTS: Tuple[str, ...] = (
    "shadow",
    "visibility",
    "hiz",
    "shading",
    "dfao",
    "gtao",
    "contact",
    "composite",
    "taa",
    "smaa",
    "tonemap",
)

#: Slots no switch can remove. A frame that loses one of these has no picture to report,
#: so their failures are noted and the chain still runs, but nothing downstream pretends
#: the result is complete.
#:
#: "Nothing downstream pretends it" is now enforced rather than hoped: ``render`` asks each
#: of these three whether it put anything in this frame, ``frame_defect`` states the answer
#: as one line, and ``renderer._render_arp`` refuses to submit a frame the verdict condemns.
#: ``tonemap`` is in the list because it is the only writer of the surface the caller
#: presents, and ``visibility`` and ``shading`` because they are the only writers of the
#: attachments it reads. Lose any one of the three and the texels that reach the screen are
#: the ones an earlier frame left there -- a picture of a scene that is no longer being
#: drawn, which is what a viewer cannot tell from looking at it.
CORE_SLOTS: Tuple[str, ...] = ("visibility", "shading", "tonemap")

#: How much of one stage's reason line reaches the defect sentence. The full line stays in
#: ``arp_stats()["core"][slot]["why"]`` and in the stage's own report; a note has to survive
#: one trip through a status bar.
REASON_LIMIT = 160

#: The key a stage uses to say whether it is still drawing anything.
#: ``advrender/raster.py`` latches itself down on the first refusal the driver makes and its
#: ``encode`` returns at once from then on: nothing raises, the pass is counted as encoded,
#: and the attachment it owns keeps the previous frame's contents. ``stats()["active"]`` is
#: the only place that claim is written, and a frame cannot be judged without it. A stage
#: that reports no such key is not accused of anything -- ``post.py``, ``ao.py``, ``hiz.py``
#: and ``shadow.py`` report timings and counters and no liveness claim, and they are asked
#: for one only if they ever start making it.
_LIVENESS_KEY = "active"

#: Slots that write an AO term into ``ao``, which is what decides whether ``composite`` has
#: a reason to run at all.
AO_SLOTS: Tuple[str, ...] = ("gtao", "contact")

#: Slot -> the merged-state key that switches it, ``None`` for "always in the frame".
_SWITCHES: Dict[str, Optional[str]] = {
    "shadow": "shadow.enable",
    "visibility": None,
    "hiz": None,           # gated below: only the passes that march need the pyramid
    "shading": None,
    "dfao": "dfao.enable",
    "gtao": "gtao.enable",
    "contact": "contact.enable",
    "composite": None,     # gated below: no AO term means nothing to multiply
    "taa": "taa.enable",
    "smaa": None,          # runs only when taa does not
    "tonemap": None,
}

#: What each slot is allowed to be missing before the frame is called partial. A stage that
#: was never registered is a wiring gap, not a failure, and says so once rather than every
#: frame; a stage that raised is the same note with the reason.
_ABSENT = "no stage registered"


class ArpPipelineError(RuntimeError):
    """ARP was driven outside the window in which it is usable (disposed, no device)."""


@dataclass
class _Record:
    """One frame's accounting for one slot."""

    name: str
    stage: Any = None
    in_route: bool = False
    encoded: bool = False
    cpu_ms: float = 0.0
    reason: str = ""


@dataclass
class _Lane:
    """Persistent per-slot counters, so ``stats`` can show more than the last frame."""

    #: The slot this lane accounts for. Carried on the lane so a note or a stats row can name
    #: it without the caller having to remember which of the eleven it was reading.
    name: str = ""
    encodes: int = 0
    skips: int = 0
    failures: int = 0
    cpu_ms_total: float = 0.0
    cpu_ms_last: float = 0.0
    last_reason: str = ""
    notes: List[str] = field(default_factory=list)


def stage_names() -> Tuple[str, ...]:
    """The slot names a stage may be registered under, in frame order."""
    return PASS_SLOTS


class AdvRenderPipeline:
    """ARP's frame orchestrator.

    Construction allocates nothing on the GPU: the target pool and every stage are built on
    the first ``render`` (SPEC 7.1 asks that an ARP-off session create no ARP resource at
    all, and a pipeline that was constructed but never run must satisfy that on its own).

    ``stages`` maps a slot name to an object with SPEC 6.2's methods. Missing slots are
    reported and routed around, so this class stays usable -- and testable -- with any subset
    of the stages, which is how it was built and proved before dev3, dev4 and dev5 had landed.
    A session that only shipped the shadow stage still gets a frame out of it.
    """

    def __init__(self, device: Any, stages: Optional[Dict[str, Any]] = None,
                 width: int = 0, height: int = 0,
                 view_cache_limit: int = VIEW_CACHE_LIMIT,
                 convergence_frames: int = ARP_CONVERGENCE_FRAMES) -> None:
        if device is None:
            raise ArpPipelineError("the ARP pipeline needs a device")
        self._device = device
        self._pool: Optional[ArpTargetPool] = None
        self._pool_limit = max(1, int(view_cache_limit))
        self._width = max(0, int(width))
        self._height = max(0, int(height))
        self._convergence_frames = max(1, int(convergence_frames))
        self._stages: Dict[str, Any] = {}
        self._lanes: Dict[str, _Lane] = dict((n, _Lane(n)) for n in PASS_SLOTS)
        self._records: List[_Record] = []
        self._route: Tuple[str, ...] = ()
        self._produced: Tuple[str, ...] = ()
        #: Per-slot "this frame put texels in the chain", computed by ``_tally_contribution``.
        self._contrib: Dict[str, bool] = {}
        #: ``CORE_SLOTS`` only: ``{"ran": bool, "why": str}`` for the last frame.
        self._core: Dict[str, Dict[str, Any]] = {}
        self._displayable = True
        self._defect = ""
        #: The optional half of a pair that stopped drawing: a note, never a verdict.
        self._soft: List[str] = []
        self._notes: List[str] = []
        self._resets: Dict[str, int] = {}
        # The two actions of SPEC 5.2, counted apart so a reader can tell a frame that
        # cleared the temporal history from one that also dropped the caches. Every frame
        # that appears in ``_cache_drops`` also appears in ``_history_clears``; the reverse
        # is the whole point of the split.
        self._history_clears = 0
        self._cache_drops = 0
        self._last_reset = ""
        self._last_cache_reset = ""
        self._frames = 0
        self._history_frames = 0
        #: The sampling phase: the position in the jitter and AO rotation sequences the
        #: NEXT frame of the current accumulation samples at. It counts accepted
        #: accumulation samples and restarts wherever ``_history_frames`` does, so every
        #: accumulation opens on the sequences' first term instead of on the term the
        #: renderer's global frame counter happens to have reached. The seam reads it
        #: through :meth:`sampling_index` before the frame's camera block is packed,
        #: because the jitter is sheared into ``view_proj`` and the rotation index rides
        #: ``jitter.z`` inside that block and neither can be corrected after the fact.
        self._sampling_index = 0
        self._history_valid = False
        self._accumulating = False
        self._disposed = False
        self._cpu_ms = 0.0
        self._cpu_ms_total = 0.0
        self._encode_ms_total = 0.0
        self._last_state: Dict[str, Any] = {}
        #: The report the last ``render`` built, kept so the caller that owns the submit does
        #: not ask for it a second time. Cleared by ``dispose``, which is the one event that
        #: makes the frame it describes no longer the frame a reader is entitled to.
        self._frame_report: Optional[Dict[str, Any]] = None
        self._last_scene_revision = -1
        self._last_camera_revision = -1
        self._last_cache_revision = -1
        self._last_frame_index = -1
        self._state_key: Tuple[Any, ...] = ()
        self.set_stages(stages or {})

    # -- registration -----------------------------------------------------

    def set_stage(self, name: str, stage: Any) -> None:
        """Register one stage under one slot. ``None`` unregisters it."""
        self._require_live()
        if name not in self._lanes:
            raise ArpPipelineError(
                "unknown ARP pass slot %s" % _ascii(name))
        if stage is None:
            self._stages.pop(name, None)
            return
        for method in ("ensure", "encode", "notes", "stats", "reset", "dispose"):
            if not callable(getattr(stage, method, None)):
                raise ArpPipelineError(
                    "ARP stage %s has no callable %s" % (name, method))
        self._stages[name] = stage

    def set_stages(self, stages: Dict[str, Any]) -> None:
        for name, stage in dict(stages).items():
            self.set_stage(name, stage)

    def stage(self, name: str) -> Any:
        return self._stages.get(name)

    @property
    def target_pool(self) -> ArpTargetPool:
        """The ARP-owned target allocator, built on first use."""
        if self._pool is None:
            self._pool = ArpTargetPool(self._device, limit=self._pool_limit)
        return self._pool

    @property
    def targets(self) -> Optional[Any]:
        """The live ``ArpTargets``, or ``None`` before the first frame."""
        return None if self._pool is None else self._pool.live_targets()

    @property
    def disposed(self) -> bool:
        return bool(self._disposed)

    @property
    def route(self) -> Tuple[str, ...]:
        """The slots the last frame actually encoded, in frame order."""
        return tuple(self._route)

    # -- the frame --------------------------------------------------------

    def plan(self, ctx: ArpFrameContext) -> List[_Record]:
        """Decide this frame's route from the merged state. Encodes nothing.

        Pure in ``ctx.state``: the same switch values give the same list, every frame, in
        the same order. That is what makes a disabled effect reproducible rather than
        accidentally neutral.
        """
        state = ctx.state or {}
        flags = dict((n, state.get(n)) for n in _SWITCHES.values() if n)
        def on(name: str) -> bool:
            key = _SWITCHES.get(name)
            if key is None:
                return True
            value = flags.get(key)
            if value is None:
                try:
                    return bool(arp_params.default(key))
                except Exception:
                    return False
            return bool(value)

        marching = on("gtao") or on("contact")
        taa = on("taa")
        records: List[_Record] = []
        for name in PASS_SLOTS:
            stage = self._stages.get(name)
            record = _Record(name=name, stage=stage)
            if stage is None:
                record.reason = _ABSENT
            elif name == "hiz":
                record.in_route = bool(marching)
                if not record.in_route:
                    record.reason = "off: nothing marches the depth buffer"
            elif name == "composite":
                record.in_route = bool(marching or on("dfao"))
                if not record.in_route:
                    record.reason = "off: no AO term to multiply"
            elif name == "smaa":
                record.in_route = not taa
                if record.in_route is False:
                    record.reason = "off: taa owns the temporal pass"
            elif name == "taa":
                record.in_route = bool(taa)
                if not record.in_route:
                    record.reason = "off: taa.enable is false"
            else:
                record.in_route = on(name)
                if not record.in_route:
                    record.reason = "off: %s is false" % str(_SWITCHES.get(name))
            records.append(record)
        return records

    def render(self, encoder: Any, ctx: ArpFrameContext) -> Dict[str, Any]:
        """Encode one ARP frame in SPEC 5 order. Returns ``stats()["arp"]``-shaped data.

        The caller owns ``encoder`` and the submit, exactly as ``ViewerRenderer._render``
        owns them today: this method only records passes into the encoder it is handed, so
        the readback, the canvas and the screenshot keep working off the same submit.

        It also decides whether the frame it just encoded is worth submitting. Encoding
        completing without an exception is not that decision: a stage can answer ``encode``
        by returning at once -- see ``_LIVENESS_KEY`` -- and leave the attachment it owns
        holding the previous frame's texels. ``_tally_contribution`` runs at the end of every
        frame and ``frame_defect`` states the outcome, so the caller can refuse a frame whose
        picture is somebody else's.
        """
        self._require_live()
        if encoder is None:
            raise ArpPipelineError("an ARP frame needs an encoder")
        if ctx is None:
            raise ArpPipelineError("an ARP frame needs a context")
        started = time.perf_counter()
        self._extent(ctx)
        self._sync_state(ctx)
        targets = self._resolve_targets(ctx)
        ctx.targets = targets
        ctx.produced = ()
        records = self.plan(ctx)
        notes: List[str] = []
        produced: List[str] = []
        encoded: List[str] = []
        for record in records:
            if not record.in_route:
                self._lanes[record.name].skips += 1
                self._lanes[record.name].last_reason = record.reason
                continue
            ctx.slot = record.name
            ctx.produced = tuple(produced)
            ok, why = self._run_stage(record, encoder, ctx, targets)
            if not ok:
                record.reason = why
                self._lanes[record.name].failures += 1
                self._lanes[record.name].last_reason = why
                notes.append("arp: pass %s skipped after a failure: %s"
                             % (record.name, why))
                continue
            record.encoded = True
            encoded.append(record.name)
            self._lanes[record.name].encodes += 1
            self._lanes[record.name].cpu_ms_last = record.cpu_ms
            self._lanes[record.name].cpu_ms_total += record.cpu_ms
            produced.append(record.name)
        ctx.produced = tuple(produced)
        ctx.slot = ""
        self._tally_contribution(records)
        taa_record = next((r for r in records if r.name == "taa"), None)
        self._accumulating = bool(taa_record is not None and taa_record.in_route)
        self._records = records
        self._route = tuple(encoded)
        self._produced = tuple(produced)
        self._advance_history(ctx, encoded)
        self._frames += 1
        self._notes = self._collect_notes(notes, records, _table_notes(ctx))
        self._cpu_ms = (time.perf_counter() - started) * 1000.0
        self._cpu_ms_total += self._cpu_ms
        report = self.arp_stats()
        self._frame_report = report
        return report

    # -- one stage --------------------------------------------------------

    def _tally_contribution(self, records: Sequence[_Record]) -> None:
        """Say, per slot, whether this frame put anything in the chain it just encoded.

        Three ways a pass can end a frame without a texel of its own, and each needs its own
        sentence because the reader's next action differs: the slot has no stage (a wiring
        gap -- fix the assembly), the stage refused this frame (an exception -- the reason is
        this frame's), and the stage ran and drew nothing (a latched failure -- the reason is
        an older frame's, and the counters kept climbing while the picture went stale).

        Only the third is invisible without asking the stage, which is why the question is
        asked here rather than left to the caller: a frame that never asks it cannot answer
        later either.
        """
        contrib: Dict[str, bool] = {}
        core: Dict[str, Dict[str, Any]] = {}
        parts: List[str] = []
        self._soft = []
        for record in records:
            name = record.name
            if record.encoded and name not in CORE_SLOTS:
                contrib[name] = True
                continue
            if not record.encoded:
                contrib[name] = False
                if name not in CORE_SLOTS:
                    continue
                why = str(record.reason or "")
                if record.stage is None:
                    parts.append("%s has no stage" % name)
                elif why in ("", _ABSENT):
                    parts.append("%s left the frame (%s)" % (name, _ABSENT))
                else:
                    parts.append("%s failed (%s)" % (name, _clip(why)))
                core[name] = {"ran": False, "why": why or _ABSENT}
                continue
            active, why, soft = _liveness(record.stage)
            contrib[name] = bool(active)
            core[name] = {"ran": bool(active), "why": why}
            if not active:
                parts.append("%s drew nothing (%s)" % (name, _clip(why)))
            for label, text in soft:
                self._soft.append("arp: pass %s is not drawing (%s): %s"
                                  % (name, label, _clip(text)))
        for name in CORE_SLOTS:
            if name not in core:
                core[name] = {"ran": False, "why": _ABSENT}
                parts.append("%s has no stage" % name)
            contrib[name] = bool(core[name]["ran"])
        # For a frame that ran, ``displayable`` is exactly "every required slot says it drew", so
        # a reader can hold the boolean and the per-slot rows against each other and never find
        # them disagree. A disposed pipeline has no rows and is never displayable.
        self._contrib = contrib
        self._core = core
        self._defect = "; ".join(parts)
        self._displayable = not parts

    def frame_defect(self) -> str:
        """Why the last frame cannot be shown as a frame, or ``""`` when it can.

        One printable ASCII line naming each ``CORE_SLOTS`` pass that contributed nothing and
        what it said about itself, sized for a status bar. ``arp_stats()["core"]`` carries the
        same verdict one row per slot and the stages' own reports keep the full text; this
        method exists so the caller that owns the submit has one thing to read.

        The value describes the last ``render`` call only. A frame that drew everything
        retracts it, and a caller that never renders cannot be told anything by it.
        """
        return self._defect

    def _run_stage(self, record: _Record, encoder: Any, ctx: ArpFrameContext,
                   targets: Any) -> Tuple[bool, str]:
        """``ensure`` then ``encode`` one stage. Returns (usable, single line reason).

        Both calls are guarded. A stage that cannot build its pipeline is exactly as absent
        as one whose switch is off -- SPEC 6.2 -- and the frame continues, because the
        alternative to a degraded frame is no frame.
        """
        started = time.perf_counter()
        try:
            record.stage.ensure(ctx)
        except Exception as exc:
            record.cpu_ms = (time.perf_counter() - started) * 1000.0
            return False, _reason(exc)
        try:
            record.stage.encode(encoder, ctx, targets)
        except Exception as exc:
            record.cpu_ms = (time.perf_counter() - started) * 1000.0
            return False, _reason(exc)
        record.cpu_ms = (time.perf_counter() - started) * 1000.0
        return True, ""

    # -- history ----------------------------------------------------------

    def _sync_state(self, ctx: ArpFrameContext) -> None:
        """Apply SPEC 5.2's invalidation rules, as the two actions they actually are.

        One pass collects every reason this frame is invalid, and then *two* things happen,
        independently:

        *the history clears* -- the accumulation counters go to zero and the target pool is
        told to make its history pair unreadable. Any reason at all earns this, because the
        accumulated image is a function of the view, the parameters and the extent together.

        *the caches drop* -- ``reset`` on every stage that keeps a product across frames.
        Only the reasons in :data:`RESET_ACTIONS` marked ``True`` earn this. A camera push
        is the reason that does not: an orbit moves ``scene_revision`` (the camera is 36 of
        the frame uniform's lanes) and moves no shadow map, no bind group and no DFAO
        volume, so the frame that used to lump the two together was paying a full repaint of
        products the camera provably cannot invalidate.

        A stage's ``reset`` is still the only way the pipeline can ask for a product to be
        dropped without knowing what is cached, and the reason string is what the stage
        records in its own ``stats``/``notes`` so the two reports reconcile. The string a
        stage now receives names only the cache-dropping reasons, so a stage note reading
        "shadow map cache dropped: resize" cannot be a frame that merely orbited -- and a
        frame that orbited leaves no such note, which is the honest record of a cache that
        survived. ``stats()["arp"]`` counts the two actions apart
        (``history_clears``/``cache_drops``) and reports the last frame's strings.

        A cleared history is also a restarted sampling phase: the frame that fires the
        reasons is the first sample of the accumulation that replaces the cleared one, so
        ``_sampling_index`` goes to zero with ``_history_frames`` and the sequences the
        camera block carries open at their first term. The reasons themselves are
        :meth:`_invalidation_reasons`' answer, computed against the same stored memory the
        seam's pre-flight read -- nothing between the two calls moves a counter, so the
        phase the seam packed is the phase this frame actually keeps.
        """
        width, height = self._extent(ctx)
        reasons = self._invalidation_reasons(
            state=ctx.state, scene_revision=int(ctx.scene_revision),
            camera_revision=int(ctx.camera_revision),
            content_revision=int(getattr(ctx, "content_revision", -1)),
            width=width, height=height,
            reset_history=bool(ctx.reset_history))
        if ctx.reset_history:
            # Consumed, not remembered: the flag means "the next frame starts alone", and a
            # caller that left it set would keep the accumulation from ever converging.
            ctx.reset_history = False
        key = _state_key(ctx.state or {})
        content = cache_revision_of(ctx)
        for reason in reasons:
            self._resets[reason] = self._resets.get(reason, 0) + 1
        # ``"+".join`` of each half, and the halves are what make the two strings tell a
        # history-only frame from a full drop apart: "camera revision" alone can only mean
        # the first, and any cache-dropping name in a string means the second ran.
        caches = [name for name in reasons if reset_drops_caches(name)]
        self._last_reset = "+".join(reasons)
        self._last_cache_reset = "+".join(caches)
        if reasons:
            self._history_clears += 1
            self._history_frames = 0
            self._sampling_index = 0
            self._history_valid = False
            if self._pool is not None:
                self._pool.invalidate_history("+".join(reasons))
        if caches:
            self._cache_drops += 1
            self._call_all("reset", "+".join(caches))
        self._state_key = key
        self._last_state = dict(ctx.state or {})
        self._last_scene_revision = int(ctx.scene_revision)
        self._last_camera_revision = int(ctx.camera_revision)
        self._last_cache_revision = content
        self._last_frame_index = int(ctx.frame_index)

    def _invalidation_reasons(self, *, state, scene_revision, camera_revision,
                              content_revision, width, height,
                              reset_history=False) -> List[str]:
        """Every reason the frame these inputs describe must restart the accumulation.

        The one decision ``_sync_state`` makes, stated against raw frame inputs instead of
        a built context, and read-only against the stored per-frame memory (``_state_key``,
        the ``_last_*`` revisions, the pool's resident extent): it writes nothing, which is
        what lets two callers ask the same question about the same frame. ``_sync_state``
        asks it inside ``render`` and applies the answer; :meth:`sampling_index` asks it
        from the seam, before the frame's camera block is packed, because the sampling
        phase has to be settled while the block can still be built with it.

        The reasons and their order are SPEC 5.2's, verbatim from the body this method was
        cut from: parameter change, content revision, scene revision, camera revision,
        resize, caller request. The first frame of a live pipeline names none of them --
        there is nothing accumulated to invalidate -- which is also why the phase answers
        the clock's own value for it: the clock starts at zero with the pipeline itself.
        """
        reasons: List[str] = []
        first = self._frames == 0
        key = _state_key(state or {})
        content_value = int(content_revision)
        # Whether the caller reports a content counter at all. ``-1`` is the pre-split shape:
        # ``content`` resolved to ``scene_revision`` below, so a scene move cannot be
        # attributed to the camera and every revision reason keeps dropping caches.
        reported = content_value >= 0
        content = content_value if reported else (int(scene_revision) or 0)
        if not first:
            if key != self._state_key:
                reasons.append("parameter change")
            scene_moved = int(scene_revision) != self._last_scene_revision
            camera_moved = int(camera_revision) != self._last_camera_revision
            content_moved = content != self._last_cache_revision
            if reported and content_moved:
                reasons.append("content revision")
            if scene_moved and not (reported and camera_moved and not content_moved):
                # A camera push moves the whole-block counter on its way to the lanes the
                # caches cannot read. Once the content counter says "outside the camera,
                # nothing moved", naming the scene move as well would claim a cache drop the
                # counters do not support. A scene move the camera does not explain is still
                # a scene move, and it drops.
                reasons.append("scene revision")
            if camera_moved:
                reasons.append("camera revision")
            if self._pool is not None:
                targets = self._pool.live_targets()
                if targets is not None and targets.width and width and height:
                    if (int(targets.width), int(targets.height)) != (int(width),
                                                                     int(height)):
                        reasons.append("resize")
        if reset_history:
            reasons.append("caller request")
        return reasons

    def sampling_index(self, *, state, scene_revision, camera_revision,
                       content_revision, width, height,
                       reset_history=False) -> int:
        # type: (...) -> int
        """The sequence position the frame these inputs describe must sample at.

        The seam asks this BEFORE it packs the frame's camera block: ``abi.pack_camera``
        shears the jitter pair into ``view_proj`` and packs the rotation index into
        ``jitter.z``, and both travel to the passes inside those bytes, so a phase that is
        wrong at pack time is wrong for the whole frame. The answer is the per-accumulation
        clock (``_sampling_index``) when the frame continues an accumulation, and ``0``
        when one of :meth:`_invalidation_reasons`' reasons will fire -- the frame that
        clears the history is also the first sample of the accumulation that replaces it,
        and that sample opens the sequences at their first term. ``_sync_state`` recomputes
        the same reasons inside ``render`` against the same stored memory and nothing the
        seam does between the two calls moves a counter, so the two answers agree by
        construction.

        ``taa.enable`` false never reads the answer for its picture: the seam's
        ``ids.temporal_sampling`` freezes the phase on that switch alone, before the index
        is looked at. The clock only shapes frames a temporal pass actually consumes.

        A disposed pipeline answers ``0``: the caller is on its way out either way, and a
        refusal here would be a second error where ``render`` already has the first.
        """
        if self._disposed:
            return 0
        reasons = self._invalidation_reasons(
            state=state, scene_revision=int(scene_revision),
            camera_revision=int(camera_revision),
            content_revision=int(content_revision),
            width=int(width), height=int(height),
            reset_history=bool(reset_history))
        if reasons:
            return 0
        return int(self._sampling_index)

    def _advance_history(self, ctx: ArpFrameContext, encoded: Sequence[str]) -> None:
        """Accept the frame as a history sample, or restart the sequence.

        The counter only moves when the temporal pass the switch asked for actually ran: an
        ``smaa`` frame, or a TAA frame whose temporal pass failed, is not one more sample of
        the same accumulation, and counting it would report convergence on an image that
        never accumulated anything.
        """
        targets = ctx.targets
        temporal = self._accumulating and "taa" in encoded
        if targets is not None and temporal:
            if self._history_frames <= 0:
                targets.invalidate_history("accumulation restarted")
            self._history_frames = min(self._history_frames + 1,
                                       self._convergence_frames)
            # An accepted sample is one more term the sequences have spent: the next
            # frame of this accumulation takes the following one. The zero half below is
            # the restart the docstring names, and it moves the sampling clock with the
            # history so the accumulation that follows opens at the first term.
            self._sampling_index += 1
            targets.swap_history()
            self._history_valid = True
            return
        self._history_frames = 0
        self._sampling_index = 0
        self._history_valid = False
        if targets is not None and not self._accumulating:
            targets.invalidate_history("no temporal pass in the frame")

    def convergence_frames_needed(self) -> int:
        """Frames still wanted before the accumulated image is called converged, SPEC 7.1.

        Zero means "stop asking for frames": either no accumulation is running -- TAA off,
        or no stage registered for the slot -- or the sample budget is full. A frame whose
        temporal pass *failed* still reports a countdown: the pump should keep trying rather
        than freeze on the half-accumulated image, and the failure note in ``notes()`` is what
        tells a reader why the number is not going down.
        """
        if self._disposed or not self._accumulating:
            return 0
        return max(0, self._convergence_frames - int(self._history_frames))

    # -- targets ----------------------------------------------------------

    def _resolve_targets(self, ctx: ArpFrameContext) -> Any:
        """The ARP-owned intermediate set for this frame's extent, built on demand."""
        width, height = self._extent(ctx)
        if width < 1 or height < 1:
            raise ArpPipelineError(
                "an ARP frame needs a positive extent, got %dx%d" % (width, height))
        if ctx.color_view is None:
            raise ArpPipelineError(
                "an ARP frame needs the existing color target view to write into")
        return self.target_pool.acquire(width, height, state=ctx.state or None)

    def _extent(self, ctx: ArpFrameContext) -> Tuple[int, int]:
        """This frame's extent, and the reason ``set_extent`` exists as a fallback.

        Declared on the context first (the renderer knows the size it resized to), then the
        color target's own texture, then the last size this pipeline drew at. A frame that
        answers none of the three is refused in ``_resolve_targets`` rather than guessed at,
        because a wrong extent means an attachment mismatch inside somebody else's pass.
        """
        width, height = ctx.extent()
        if width and height:
            self._width, self._height = int(width), int(height)
            return (self._width, self._height)
        return (int(self._width), int(self._height))

    def set_extent(self, width: int, height: int) -> None:
        """Record the viewport size, for a frame whose context carries none.

        A resize reaches ARP the same way it reaches the shipped path: through
        ``ViewerRenderer.resize``, which knows the new size before it has a camera block.
        Storing it here means an ARP frame can be built from a context that only carries
        revisions, which is what the parity harness does.
        """
        self._require_live()
        width = max(1, int(width))
        height = max(1, int(height))
        if (width, height) == (self._width, self._height):
            return
        self._width, self._height = width, height
        # An extent is a texture and a texture is inside every bind group a stage holds, so
        # a resize is the wider of the two actions: history *and* caches. Both counters move
        # for exactly that reason -- see ``_sync_state``.
        self._resets["resize"] = self._resets.get("resize", 0) + 1
        self._history_clears += 1
        self._cache_drops += 1
        self._last_reset = "resize"
        self._last_cache_reset = "resize"
        self._history_frames = 0
        self._sampling_index = 0
        self._history_valid = False
        if self._pool is not None:
            self._pool.invalidate_history("resize")
        self._call_all("reset", "resize")

    def release_views(self) -> None:
        """Drop ARP's attachment views while the window is hidden or minimised.

        ARP's textures stay; the next frame rebuilds views from them. The renderer's own
        color target is not touched, so the image already on screen is unaffected.
        """
        self._require_live()
        if self._pool is not None:
            self._pool.release_views()

    # -- reporting --------------------------------------------------------

    def notes(self) -> List[str]:
        """Every ARP substitution for the frame now in the target, one ASCII line each.

        Two entries are always present for a live pipeline, and they are the two features
        the shipped viewport has that an ARP frame does not: channel selection and the
        debug overlay. Saying so is the requirement (contract 10.3: a switch that does
        nothing must say why) -- silently drawing them as if they were honoured would make
        the panel and the picture disagree.

        A frame the verdict condemns puts one more line in front of those, because it is the
        only entry that changes what the picture on screen means: see ``frame_defect``.
        """
        if self._disposed:
            return list(self._notes)
        out: List[str] = []
        if self._defect:
            # The headline, and the only line of this method that a panel has to show. The
            # two always-present sentences below explain what ARP does not draw; this one
            # explains why the picture on screen is not the picture this frame produced,
            # which is the difference between a dim frame and a frame that is a lie.
            out.append("arp: frame is not presentable: " + self._defect)
        out.extend((
            "arp: channel selection has no effect here; ARP shades from the visibility "
            "buffer and binds the frame block with channel forced to 0 (SPEC 4)",
            "arp: debug overlays are not drawn; ARP replaces the shipped pass B that "
            "records them, so the layer switches report their shipped state unchanged",
        ))
        for line in self._soft:
            if line not in out:
                out.append(line)
        for record in self._records:
            if record.in_route and not record.encoded and record.reason:
                out.append("arp: pass %s left the frame: %s"
                           % (record.name, record.reason))
            elif not record.in_route and record.reason == _ABSENT:
                out.append("arp: pass %s is not available: %s"
                           % (record.name, record.reason))
        for name in PASS_SLOTS:
            for note in self._lanes[name].notes:
                if note not in out:
                    out.append(note)
        for note in self._notes:
            if note not in out:
                out.append(note)
        return out

    def arp_frame_report(self) -> Optional[Dict[str, Any]]:
        """The report ``render`` returned for the frame that is in the target, or ``None``.

        ``render`` builds the whole table as its own last act, so a seam that asks for it
        again after the frame rebuilds eleven pass rows, the stage census and the note list to
        arrive at the same contents -- a measured 0.18 ms of the caller's thread per frame, in
        the path a drag runs. This door is how the seam takes the report once instead.

        ``None`` before the first frame and after ``dispose``, which sends the caller back to
        ``arp_stats``: a disposed pipeline has a report to make (the disposal itself), and a
        stand-in that has this door and not ``arp_stats`` is not a pipeline that ever ran a
        frame here.
        """
        if self._disposed:
            return None
        return self._frame_report

    def arp_stats(self) -> Dict[str, Any]:
        """The ``stats()["arp"]`` section, without the outer key.

        ``timing`` is part of the payload because every millisecond in it is a thread-side
        measurement: this block brackets the ``ensure`` and ``encode`` calls on the caller's
        thread, so a per-pass number is CPU time and the shape of the report has to carry
        that claim rather than leave it implied. It stays ``cpu`` even on a frame that has a
        device-side number somewhere in ``stats()``, because neither device-side reading is
        produced here: the renderer publishes its completion wait one level up, at
        ``stats()["arp"]["last_gpu_wait_ms"]``, and ``render/gpu_time.py`` runs its query set on
        the probe device it builds for itself.

        ``displayable`` and ``core`` are the frame's own verdict on whether it is its own
        picture, and ``passes[slot]["contributed"]`` is the same claim one row per slot. They
        describe the last frame; before the first one nothing contributed and the verdict is
        the empty string rather than an accusation.
        """
        passes: Dict[str, Any] = {}
        contrib = self._contrib
        for name in PASS_SLOTS:
            lane = self._lanes[name]
            record = next((r for r in self._records if r.name == name), None)
            passes[name] = {
                "registered": name in self._stages,
                "in_route": bool(record.in_route) if record is not None else False,
                "encoded": bool(record.encoded) if record is not None else False,
                # Whether the slot put texels in this frame, which ``encoded`` cannot say on
                # its own: a stage that returns at once because it latched itself down was
                # encoded and empty at the same time. See ``_tally_contribution``.
                "contributed": bool(contrib.get(name, False)),
                "cpu_ms": round(float(lane.cpu_ms_last), 4),
                "cpu_ms_total": round(float(lane.cpu_ms_total), 4),
                "encodes": int(lane.encodes),
                "skips": int(lane.skips),
                "failures": int(lane.failures),
                "last_reason": str(lane.last_reason),
            }
        data: Dict[str, Any] = {
            "enabled": True,
            "timing": "cpu",
            "frames": int(self._frames),
            "route": list(self._route),
            "produced": list(self._produced),
            "passes": passes,
            # The verdict, in the two shapes a caller wants it in: one boolean for a panel
            # that only decides what to draw, and one row per required slot with the stage's
            # own words for a panel that has to say why.
            "displayable": bool(self._displayable),
            "defect": str(self._defect),
            "core": dict((name, dict(row)) for name, row in self._core.items()),
            "cpu_ms": round(float(self._cpu_ms), 4),
            "cpu_ms_total": round(float(self._cpu_ms_total), 4),
            "convergence_frames": int(self._convergence_frames),
            "convergence_frames_needed": int(self.convergence_frames_needed()),
            # Whether a temporal pass is in this frame's route at all. Without it a reader
            # cannot tell "the countdown reached zero" from "nothing was ever counting", and
            # the two look identical in the two keys above.
            "accumulating": bool(self._accumulating),
            "history_frames": int(self._history_frames),
            # The sampling phase the NEXT frame of the current accumulation takes: zero
            # beside a zero ``history_frames`` (or beside a restart reason), counting up
            # by one per accepted sample otherwise. The seam packs this into the camera
            # block's jitter lanes; see ``sampling_index``.
            "sampling_index": int(self._sampling_index),
            "history_valid": bool(self._history_valid),
            "extent": [int(self._width), int(self._height)],
            "resets": dict(self._resets),
            # SPEC 5.2's two actions, counted apart. ``_resets`` says *why* a frame
            # invalidated; these two say *how much* it threw away, which is the question a
            # reader of an orbit has to be able to ask. A frame is in ``cache_drops`` only
            # if it also cleared the history, never the other way round.
            "history_clears": int(self._history_clears),
            "cache_drops": int(self._cache_drops),
            # The last frame's own strings: every reason it saw, and the subset of them that
            # dropped caches. An empty ``caches`` beside a non-empty ``reasons`` is the split
            # doing its work, and the only way to see it after the fact.
            "last_reset": {"reasons": str(self._last_reset),
                           "caches": str(self._last_cache_reset)},
            "notes": self.notes(),
        }
        if self._pool is not None:
            data["targets"] = self._pool.stats()
        else:
            data["targets"] = {"resident": 0, "texture_creates": 0}
        stage_stats: Dict[str, Any] = {}
        # Built from :meth:`_route_rows`, the same two fields an explicit ``stage_stats()``
        # read hands over, so a stage cannot answer one frame to the pipeline and another to
        # a caller. The ``passes`` block above is the wider claim and stays the only place it
        # lives: a stage report needs the route verdict, not the lane's millisecond rows.
        rows = self._route_rows()
        for name, stage in self._stages.items():
            try:
                stage_stats[name] = self._stage_report(stage, rows.get(name))
            except Exception as exc:
                stage_stats[name] = {"error": _reason(exc)}
        if stage_stats:
            data["stages"] = stage_stats
        return data

    def stage_stats(self) -> Dict[str, Any]:
        """Each stage's own ``stats()`` report, keyed by slot.

        Keying one object's report under four slot names is only honest if the report can say
        which of its numbers belong to the slot it is filed under, so the frame's own route row
        goes with it -- see :meth:`_stage_report`. An explicit read and the frame report answer
        the same question from the same rows, because both call this method.
        """
        rows = self._route_rows()
        out: Dict[str, Any] = {}
        for name, stage in self._stages.items():
            try:
                out[name] = self._stage_report(stage, rows.get(name))
            except Exception as exc:
                out[name] = {"error": _reason(exc)}
        return out

    def _stage_report(self, stage: Any, row: Any) -> Dict[str, Any]:
        """One stage's report, with this slot's route row handed over when it takes one.

        A slot covered by several registrations (``stages.SharedStage``) cannot see its own
        frame from inside the object: the chain ran once, under whichever sibling led, and the
        decision to leave this slot out of the route was made here and nowhere else. The row is
        what lets that report separate the counters the slot produced from the ones it merely
        shares a dict with. A stage with no ``slot_stats`` door is called exactly as before.
        """
        door = getattr(stage, "slot_stats", None)
        if callable(door):
            return door(row if isinstance(row, dict) else None)
        return stage.stats()

    def _route_rows(self) -> Dict[str, Any]:
        """The two per-slot facts a shared stage has no other way to learn, for the last frame.

        The same source the ``passes`` block of ``arp_stats`` reads -- ``plan``'s verdict on the
        route and the lane's last stated reason -- so a stage report and the pipeline row it is
        filed beside can never disagree about whether this slot was in this frame.
        """
        rows: Dict[str, Any] = {}
        for record in self._records:
            lane = self._lanes.get(record.name)
            rows[record.name] = {"in_route": bool(record.in_route),
                                 "last_reason": str(getattr(lane, "last_reason", "") or "")}
        return rows

    # -- teardown ---------------------------------------------------------

    def reset(self, reason: str = "manual") -> None:
        """Throw away every stage's reusable state and restart the accumulation."""
        self._require_live()
        reason = str(reason) or "manual"
        self._resets[reason] = self._resets.get(reason, 0) + 1
        self._history_clears += 1
        self._cache_drops += 1
        self._last_reset = reason
        self._last_cache_reset = reason
        self._history_frames = 0
        self._sampling_index = 0
        self._history_valid = False
        if self._pool is not None:
            self._pool.invalidate_history(reason)
        self._call_all("reset", reason)

    def dispose(self) -> None:
        """Release every ARP object this pipeline owns. Idempotent and terminal."""
        if self._disposed:
            return
        self._disposed = True
        self._call_all("dispose")
        self._stages.clear()
        if self._pool is not None:
            self._pool.dispose()
        self._notes = ["arp: pipeline disposed; no further ARP frame may be encoded"]
        self._frame_report = None
        self._route = ()
        self._records = []
        self._contrib = {}
        self._core = {}
        self._soft = []
        self._displayable = False
        self._defect = "the arp pipeline is disposed"

    # -- internals --------------------------------------------------------

    def _require_live(self) -> None:
        if self._disposed:
            raise ArpPipelineError(
                "the ARP pipeline is disposed and cannot encode another frame")

    def _call_all(self, method: str, *args: Any) -> None:
        """Call one lifecycle method on every registered stage, once per object.

        Once per *object*, not once per slot: dev5's post module is expected to hold the
        composite, TAA/SMAA and tone-map slots, and a ``dispose`` that reaches it three
        times either double-frees a pipeline or has to be written defensively. The identity
        guard is also what keeps ``notes`` collection free of triplicate lines.
        """
        seen: List[int] = []
        for name in PASS_SLOTS:
            stage = self._stages.get(name)
            if stage is None or id(stage) in seen:
                continue
            seen.append(id(stage))
            try:
                getattr(stage, method)(*args)
            except Exception as exc:
                self._lanes[name].notes.append(
                    "arp: stage %s raised in %s: %s" % (name, method, _reason(exc)))

    def _collect_notes(self, notes, records, table_notes=()):
        # type: (Sequence[str], Sequence[_Record], Sequence[str]) -> List[str]
        """Failure notes for this frame plus whatever the stages chose to report.

        Collected from every registered stage, routed or not: SPEC 6.2 makes ``notes()`` the
        stage's own channel, and a stage can have something to say on a frame where its switch
        was off (a filter the asset cannot support is worth reporting even while the shadow map
        is disabled). A repeated line is dropped, because the composite and the tone map can
        both legitimately complain about the same missing shadow map and the reader needs the
        fact once.

        ``table_notes`` is the draw table's own account of the frame, and it is the reason the
        list is not assembled from stages alone. A record that never reached the table costs
        every pass the same texels -- an empty visibility buffer is a frame of sky -- and no
        stage can see it, because each one is handed the table it is expected to draw. Without
        these lines the only evidence that the geometry was refused is that the picture is
        empty, which is contract 10.71's "null read as zero" with the roles changed.
        """
        out = list(notes)
        for note in table_notes:
            text = str(note).strip()
            if text:
                line = "arp: draw table: %s" % text
                if line not in out:
                    out.append(line)
        for record in records:
            if record.stage is None:
                continue
            try:
                lane_notes = list(record.stage.notes() or ())
            except Exception as exc:
                lane_notes = ["arp: pass %s could not report its notes: %s"
                              % (record.name, _reason(exc))]
            self._lanes[record.name].notes = [str(n) for n in lane_notes]
            for note in lane_notes:
                text = str(note)
                if text and text not in out:
                    out.append(text)
        return out


def _table_notes(ctx):
    # type: (Any) -> List[str]
    """What the frame's draw set said about itself, refusing to guess when it cannot read it.

    ``ArpDrawSet.notes`` is a list the builder fills while it merges; a context from a caller
    that hands over something else gets nothing rather than an exception, because a report
    path that raises takes the frame with it and SPEC 6.2 forbids exactly that.
    """
    notes = getattr(getattr(ctx, "draws", None), "notes", None)
    if not notes:
        return []
    try:
        return [str(note) for note in notes]
    except TypeError:
        return []


def _state_key(state: Dict[str, Any]) -> Tuple[Any, ...]:
    """The switch-shaped part of a merged state, as something comparable.

    Only the keys that can change which pass runs, or which texel a pass reads, are in the
    key: the algorithm switches, the two counts that size a texture, and the tone/AO values
    that decide whether a term exists. A slider that only changes a radius inside one pass
    is deliberately absent, because restarting the accumulation for that would throw away a
    converged image for a change the accumulation is designed to average.
    """
    names = (
        "shadow.enable", "shadow.resolution", "shadow.mode",
        "contact.enable", "gtao.enable", "dfao.enable", "dfao.resolution",
        "taa.enable", "ground.enable",
    )
    out: List[Any] = []
    for name in names:
        value = state.get(name)
        if value is None:
            try:
                value = arp_params.default(name)
            except Exception:
                value = None
        if isinstance(value, (list, tuple)):
            value = tuple(round(float(v), 6) for v in value)
        out.append((name, value))
    return tuple(out)


def _liveness(stage):
    # type: (Any) -> Tuple[bool, str, List[Tuple[str, str]]]
    """``(still_drawing, its_own_reason, non_mandatory_deaths)`` for one registered stage.

    The pipeline's only window into a stage that stopped drawing, which is why it is generous
    in the direction that matters: a stage that makes no liveness claim, or whose report cannot
    be read, or whose report is not a mapping, is taken at its word that it drew. Condemning a
    frame on silence would trade a real ARP picture for a shipped one, and the rule has to earn
    that; the repro this exists for does make the claim, and it is made by ``advrender/raster.py``,
    the one module in the assembly that latches itself down instead of raising again.

    A ``stages.StagePair`` reports ``{"slot", "members": {...}}`` with the mandatory half first,
    so its claim is read from that entry; a member after it can die without voiding the slot,
    and comes back in the third element for the note lane.
    """
    try:
        report = stage.stats()
    except Exception:  # noqa: BLE001  - a reporting fault costs the claim, not the frame
        return True, "", []
    return _report_liveness(report)


def _report_liveness(report):
    # type: (Any) -> Tuple[bool, str, List[Tuple[str, str]]]
    if not isinstance(report, dict):
        return True, "", []
    if _LIVENESS_KEY in report:
        if report[_LIVENESS_KEY]:
            return True, "", []
        return False, _claim_reason(report), []
    members = report.get("members")
    if isinstance(members, dict) and members:
        labels = list(members)
        active, why, _unused = _report_liveness(members.get(labels[0]))
        if why:
            why = "%s: %s" % (labels[0], why)
        soft: List[Tuple[str, str]] = []
        for label in labels[1:]:
            ok, text, _ = _report_liveness(members.get(label))
            if not ok:
                soft.append((str(label), text or "reported itself inactive"))
        return active, why, soft
    return True, "", []


def _claim_reason(report):
    # type: (Dict[str, Any]) -> str
    """The stage's own explanation for a dead claim, or a sentence that says it gave none."""
    for key in ("error", "last_error", "reason", "note"):
        text = report.get(key)
        if text:
            return _ascii(text)
    return "reported itself inactive"


def _clip(value, limit=REASON_LIMIT):
    # type: (Any, int) -> str
    """A stage's reason squeezed into the defect sentence's budget, one printable ASCII run.

    The mark at the end is what makes the truncation honest: a clipped driver message reads
    like a complete one otherwise, and the whole line is still available in
    ``arp_stats()["core"][slot]["why"]`` and in the stage's own report.
    """
    text = _ascii(value)
    if text == "?":
        text = ""
    if not text:
        return "no reason given"
    if len(text) <= int(limit):
        return text
    return text[:max(1, int(limit) - 3)].rstrip() + "..."


def _ascii(value: Any) -> str:
    """A value squeezed into one printable ASCII run, for use inside an error message.

    Slot names come from a caller's dict, so they are external data; an error that embeds a
    newline would break the one-line reply envelope the CLI and the status bar both read.
    """
    text = str(value)
    out: List[str] = []
    for ch in text:
        code = ord(ch)
        if ch in "\r\n\t":
            out.append(" ")
        elif 0x20 <= code <= 0x7E:
            out.append(ch)
    return " ".join("".join(out).split()) or "?"


def _reason(exc: BaseException) -> str:
    """One ASCII line naming a failure, safe for a CLI reply and a status bar.

    The message is squeezed through the same rules the renderer uses for its own notes: no
    newlines (a note is one line by contract), no non-printable byte (the reply envelope is
    JSON), and the exception type kept in front so two stages that both raise
    ``ValueError("")`` are still tellable apart.
    """
    text = "%s: %s" % (type(exc).__name__, str(exc))
    out: List[str] = []
    for ch in text:
        code = ord(ch)
        if ch in "\r\n\t":
            out.append(" ")
        elif 0x20 <= code <= 0x7E:
            out.append(ch)
    line = " ".join("".join(out).split())
    return line or type(exc).__name__


#: Both names are offered. SPEC 5 calls the class ``AdvRenderPipeline`` and the package
#: docstring imports that name; the shorter ``ArpPipeline`` is the same object under the
#: name the class-prefix convention in SPEC 1 reads as, so a caller can use either without
#: the contract and the code drifting.
ArpPipeline = AdvRenderPipeline
