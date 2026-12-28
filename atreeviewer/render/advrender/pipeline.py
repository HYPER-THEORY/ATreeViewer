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

Three rules hold that rule:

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

Timing is CPU-side throughout. This repository has no timestamp query wrapper
(``renderer.py`` module docstring, Timing), so every ``cpu_ms`` here is "milliseconds the
thread spent encoding this pass", measured with ``time.perf_counter``. It is not GPU
duration, it is not a queue-aware measurement, and ``stats()["arp"]["timing"]`` says so in
the payload rather than leaving the reader to guess.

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
from .context import VIEW_CACHE_LIMIT, ArpFrameContext, ArpTargetPool

__all__ = [
    "ARP_CONVERGENCE_FRAMES",
    "PASS_SLOTS",
    "CORE_SLOTS",
    "AdvRenderPipeline",
    "ArpPipeline",
    "ArpPipelineError",
    "stage_names",
]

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
CORE_SLOTS: Tuple[str, ...] = ("visibility", "shading", "tonemap")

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
    reported and routed around, so this class is usable -- and testable -- before dev3,
    dev4 and dev5 land, and a session that only shipped the shadow stage still gets a
    frame out of it.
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
        self._notes: List[str] = []
        self._resets: Dict[str, int] = {}
        self._frames = 0
        self._history_frames = 0
        self._history_valid = False
        self._accumulating = False
        self._disposed = False
        self._cpu_ms = 0.0
        self._cpu_ms_total = 0.0
        self._encode_ms_total = 0.0
        self._last_state: Dict[str, Any] = {}
        self._last_scene_revision = -1
        self._last_camera_revision = -1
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
        return self.arp_stats()

    # -- one stage --------------------------------------------------------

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
        """Apply SPEC 5.2's history rules: size change, switch change, camera jump.

        Clearing is a flag plus a ``reset`` call on every stage that keeps reusable state:
        the shadow map's "painted for this signature", the DFAO field, the accumulation
        count. A stage's ``reset`` is the only way the pipeline can ask for that without
        knowing what is cached, and the reason string is what the stage records in its own
        ``stats`` so the two reports can be reconciled.
        """
        reasons: List[str] = []
        first = self._frames == 0
        key = _state_key(ctx.state or {})
        if not first:
            if key != self._state_key:
                reasons.append("parameter change")
            if ctx.scene_revision != self._last_scene_revision:
                reasons.append("scene revision")
            if ctx.camera_revision != self._last_camera_revision:
                reasons.append("camera revision")
            if self._pool is not None:
                targets = self._pool.live_targets()
                width, height = self._extent(ctx)
                if targets is not None and targets.width and width and height:
                    if (int(targets.width), int(targets.height)) != (width, height):
                        reasons.append("resize")
        if ctx.reset_history:
            # Consumed, not remembered: the flag means "the next frame starts alone", and a
            # caller that left it set would keep the accumulation from ever converging.
            ctx.reset_history = False
            reasons.append("caller request")
        for reason in reasons:
            self._resets[reason] = self._resets.get(reason, 0) + 1
        if reasons:
            self._history_frames = 0
            self._history_valid = False
            if self._pool is not None:
                self._pool.invalidate_history("+".join(reasons))
            self._call_all("reset", "+".join(reasons))
        self._state_key = key
        self._last_state = dict(ctx.state or {})
        self._last_scene_revision = int(ctx.scene_revision)
        self._last_camera_revision = int(ctx.camera_revision)
        self._last_frame_index = int(ctx.frame_index)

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
            targets.swap_history()
            self._history_valid = True
            return
        self._history_frames = 0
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
        self._resets["resize"] = self._resets.get("resize", 0) + 1
        self._history_frames = 0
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
        """
        if self._disposed:
            return list(self._notes)
        out = [
            "arp: channel selection has no effect here; ARP shades from the visibility "
            "buffer and binds the frame block with channel forced to 0 (SPEC 4)",
            "arp: debug overlays are not drawn; ARP replaces the shipped pass B that "
            "records them, so the layer switches report their shipped state unchanged",
        ]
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

    def arp_stats(self) -> Dict[str, Any]:
        """The ``stats()["arp"]`` section, without the outer key.

        ``timing`` is part of the payload because every millisecond in it is a thread-side
        measurement: this repository has no timestamp query wrapper, so a per-pass number
        is CPU time and the shape of the report has to carry that claim rather than leave
        it implied.
        """
        passes: Dict[str, Any] = {}
        for name in PASS_SLOTS:
            lane = self._lanes[name]
            record = next((r for r in self._records if r.name == name), None)
            passes[name] = {
                "registered": name in self._stages,
                "in_route": bool(record.in_route) if record is not None else False,
                "encoded": bool(record.encoded) if record is not None else False,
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
            "cpu_ms": round(float(self._cpu_ms), 4),
            "cpu_ms_total": round(float(self._cpu_ms_total), 4),
            "convergence_frames": int(self._convergence_frames),
            "convergence_frames_needed": int(self.convergence_frames_needed()),
            # Whether a temporal pass is in this frame's route at all. Without it a reader
            # cannot tell "the countdown reached zero" from "nothing was ever counting", and
            # the two look identical in the two keys above.
            "accumulating": bool(self._accumulating),
            "history_frames": int(self._history_frames),
            "history_valid": bool(self._history_valid),
            "extent": [int(self._width), int(self._height)],
            "resets": dict(self._resets),
            "notes": self.notes(),
        }
        if self._pool is not None:
            data["targets"] = self._pool.stats()
        else:
            data["targets"] = {"resident": 0, "texture_creates": 0}
        stage_stats: Dict[str, Any] = {}
        for name, stage in self._stages.items():
            try:
                stage_stats[name] = stage.stats()
            except Exception as exc:
                stage_stats[name] = {"error": _reason(exc)}
        if stage_stats:
            data["stages"] = stage_stats
        return data

    def stage_stats(self) -> Dict[str, Any]:
        """Each stage's own ``stats()`` report, keyed by slot."""
        out: Dict[str, Any] = {}
        for name, stage in self._stages.items():
            try:
                out[name] = stage.stats()
            except Exception as exc:
                out[name] = {"error": _reason(exc)}
        return out

    # -- teardown ---------------------------------------------------------

    def reset(self, reason: str = "manual") -> None:
        """Throw away every stage's reusable state and restart the accumulation."""
        self._require_live()
        reason = str(reason) or "manual"
        self._resets[reason] = self._resets.get(reason, 0) + 1
        self._history_frames = 0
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
        self._route = ()
        self._records = []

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
