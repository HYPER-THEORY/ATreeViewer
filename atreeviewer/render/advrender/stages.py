"""ARP stage assembly: which object is registered under which pass slot.

``AdvRenderPipeline.set_stage`` wants one object per slot, and it checks SPEC 6.2's six
methods on it -- ``ensure``, ``encode``, ``notes``, ``stats``, ``reset``, ``dispose``.
The landed stage modules do not divide that way, so this module is where the mismatch is
settled. ``SLOT_MAP`` is the decision as data; the paragraph beside each row is the reason
for it, and the reason is the thing to argue with, not the code.

``visibility`` -> ``raster.ArpVisibilityStage`` + ``raster.ArpGroundStage``, as one
    ``StagePair``. SPEC 5 has exactly one visibility pass: the mesh raster and the ground
    plane write the same ``rgba32uint`` id buffer and the same ``depth32float``
    attachment, and ``arp_ground.wgsl`` is only correct because it raster *into* the mesh
    result with a ``less_equal`` compare. There is no second slot to hold the plane and no
    way to order two registrations inside one slot, so the pair is one object that ensures
    and encodes its members in that order. The plane is the optional member:
    ``ArpGroundStage`` no-ops while ``ground.enable`` is off, and a ground that cannot
    build costs a note rather than the visibility pass the frame needs to have any picture.

``shading`` -> ``raster.ArpShadeStage``, registered directly.
    One pass, one object, nothing shared: it reads the visibility attachment and writes
    the HDR buffer, and it is the only raster whose shader does not also serve another
    slot.

``dfao`` / ``gtao`` / ``contact`` -> three ``SharedStage`` shims over one ``ao.AoStage``.
    ``AoStage.encode`` is documented as the call that runs the enabled blocks: one call
    encodes GTAO, the contact pass and the DFAO build, and it publishes ``lane_mask`` plus
    the per-lane views afterwards. Three registrations of that one object would be three
    GTAO dispatches into the same texture, so the shims elect one leader per frame (see
    below) and the other two report the group's work as their own -- which is the truth,
    because the slot's pixels were produced this frame by the object registered under it.

``composite`` / ``taa`` / ``smaa`` / ``tonemap`` -> four shims over one ``post.PostStage``.
    Same shape, and the same reason: ``PostStage._encode_inner`` runs the composite
    multiply, then the temporal *or* the spatial pass, then the tone map, in one call, and
    the tone map's display encode is the frame's only one (SPEC 13). A frame whose AO
    switches are all off still pays the composite multiply, because dev5's chain has no
    switch for it; the published lane mask of zero makes that multiply by one everywhere,
    which is SPEC 5.4's "absent term" rather than a different picture.

``shadow`` -> ``advrender/shadow.py``'s ``ShadowStage``, ``hiz`` -> ``advrender/hiz.py``'s
    Hi-Z stage, both attached by name from the candidate list below and neither invented
    here. SPEC 5.3 names ``ShadowStage``; the module file names are dev4's row of SPEC 2.
    Both files are in the tree now, so both slots are registered and the ``shadow`` block
    the frame carries is the one ``ShadowStage`` painted its map with -- the stage owns ARP
    light space, and a second builder of the transform in the seam would be a second roll
    about the light axis (contract 10.101). A tree that loses one of the two modules is
    still handled the old way: ``build_stages`` records the fact, leaves the slot out of the
    table, and ``plan()`` answers "no stage registered" rather than encoding a placeholder
    that looks like a pass.

The leader rule (``SharedStage.leads``)

    The leader of a group is the first slot of that group the frame has reached: if an
    earlier member is already in ``ctx.produced`` the work is done, and if this shim's own
    slot is the earliest unreached member then this shim does it. ``ctx.produced`` is
    dev6's frame-scoped tuple, documented for exactly this, so the rule holds no state
    between frames and cannot go stale on a resize, a reset or a skipped frame. It also
    survives a failed leader: a slot that raised is not added to ``produced``, so the next
    member of the group takes a turn and reports its own reason instead of the group
    vanishing from the route quietly. Lifecycle is different -- ``reset`` and ``dispose``
    are called outside any frame -- so only the group's first registration forwards them.

Nothing here is constructed at import time and nothing here imports ``wgpu``:
``stage_module`` is the single import door, which is also what lets a test feed the
assembly stand-in stages. A constructor that raises leaves the other groups alone and
records one ASCII line in ``StageTable.failures``.
"""

from __future__ import annotations

import importlib
import inspect
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

__all__ = ["AO_LANES", "AO_SLOTS", "ArpStagesError", "GROUPS", "SLOT_MAP",
           "SharedStage", "StagePair", "StageTable", "build_stages", "slot_plan",
           "stage_module"]

#: The slot names in SPEC 5 frame order. ``pipeline.PASS_SLOTS`` is the authority; this
#: copy exists so that ordering this table needs costs no import of a module that pulls
#: ``wgpu`` in, and ``tests/test_advrender_stages.py`` asserts the two agree.
_FRAME_ORDER: Tuple[str, ...] = (
    "shadow", "visibility", "hiz", "shading", "dfao", "gtao", "contact",
    "composite", "taa", "smaa", "tonemap",
)

#: The AO slots, in frame order. Used by the post group to answer "did this frame produce
#: an AO term at all", which is the one question ``post.py`` cannot ask its own inputs.
AO_SLOTS: Tuple[str, ...] = ("dfao", "gtao", "contact")

#: ``AoStage`` lane keys, i.e. the ``targets.ao_<key>_view`` attributes it publishes.
AO_LANES: Tuple[str, ...] = ("gtao", "dfao", "contact")


class ArpStagesError(RuntimeError):
    """The assembly was asked for something it cannot answer. Single line ASCII."""


class _Group:
    """One assembly unit: a module, the slots it serves, the classes to look for there.

    ``kind`` is how the slots are covered: ``"single"`` registers the object itself,
    ``"shared"`` registers one ``SharedStage`` shim per slot, ``"pair"`` registers the
    members in order inside one ``StagePair`` for the single slot. ``names`` is a
    preference list, so a module that renames its class is still found; for a pair the
    first name is required and the rest are optional.
    """

    __slots__ = ("key", "module", "kind", "slots", "names")

    def __init__(self, key: str, module: str, kind: str, slots: Tuple[str, ...],
                 names: Tuple[str, ...]) -> None:
        self.key = key
        self.module = module
        self.kind = kind
        self.slots = slots
        self.names = names


#: The map, as data. Row order is construction order, not frame order; ``SLOT_MAP`` below
#: is the frame-ordered view a reader and a test should check.
GROUPS: Tuple[_Group, ...] = (
    _Group("visibility", "raster", "pair", ("visibility",),
           ("ArpVisibilityStage", "ArpGroundStage")),
    _Group("shading", "raster", "single", ("shading",), ("ArpShadeStage",)),
    _Group("ao", "ao", "shared", AO_SLOTS, ("AoStage",)),
    _Group("post", "post", "shared", ("composite", "taa", "smaa", "tonemap"),
           ("PostStage",)),
    _Group("shadow", "shadow", "single", ("shadow",),
           ("ShadowStage", "ArpShadowStage")),
    _Group("hiz", "hiz", "single", ("hiz",),
           ("HizStage", "ArpHizStage", "HiZStage", "ArpHiZStage")),
)

_OWNERS: Dict[str, _Group] = dict((slot, group)
                                 for group in GROUPS for slot in group.slots)

#: ``slot -> (module, kind, group key)`` in SPEC 5 frame order. Every slot the table can
#: fill is a key; a slot whose group could not be built is simply absent from the table
#: ``build_stages`` returns, and this is the intent it was built against.
SLOT_MAP: Dict[str, Tuple[str, str, str]] = dict(
    (slot, (_OWNERS[slot].module, _OWNERS[slot].kind, _OWNERS[slot].key))
    for slot in _FRAME_ORDER if slot in _OWNERS)


def slot_plan() -> List[Tuple[str, str, str, str]]:
    """``(slot, module, kind, group)`` for every slot the assembly knows about, in order."""
    return [(slot, module, kind, key) for slot, (module, kind, key) in SLOT_MAP.items()]


def stage_module(name: str) -> Any:
    """Import one ``advrender`` stage module by its short name.

    A function rather than a module level import for three reasons: this module has to be
    importable on a tree where ``shadow.py`` and ``hiz.py`` do not exist, the stage modules
    take ``wgpu`` with them at import time and the assembly itself should not, and one
    named door is what a test patches to hand ``build_stages`` stand-in stages.
    """
    return importlib.import_module("%s.%s" % (__package__, name))


def _one_line(value: Any, limit: int = 220) -> str:
    """``value`` as one printable ASCII line, the way ``core.errors`` would.

    Local on purpose: reaching into ``atreeviewer.core`` from here would put a product
    package behind a module the renderer imports before it owns a device.
    """
    text = "".join(ch if 32 <= ord(ch) < 127 else " " for ch in str(value))
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + "."
    return text or "unknown failure"


def _label(obj: Any, fallback: str) -> str:
    """What to call one stage in a note: its own label, else its class name."""
    for key in ("LABEL", "label"):
        value = getattr(obj, key, None)
        if isinstance(value, str) and value:
            return value
    name = getattr(type(obj), "__name__", "") or ""
    return str(name or fallback)


def _release(obj: Any, method: str = "dispose") -> None:
    """Best effort lifecycle call; teardown is allowed to be reached twice."""
    door = getattr(obj, method, None)
    if not callable(door):
        return
    try:
        door()
    except Exception:  # noqa: BLE001
        pass


# -- the post/AO handoffs -------------------------------------------------

def _publish_ao(ctx: Any, targets: Any, inner: Any) -> None:
    """Record which AO lanes this frame really produced, for the composite to believe.

    ``AoStage`` publishes ``targets.ao_<lane>_view`` and never clears them, so a lane that
    ran last frame and is off this one would still read as an AO term to ``post.py``'s
    fallback. The explicit mask is what that module says it prefers, so it is written on
    every frame the AO group encodes, and cleared by ``_prepare_post`` on every frame it
    does not.
    """
    mask = getattr(inner, "lane_mask", None)
    if mask is None:
        return
    try:
        ctx.ao_lane_mask = int(mask)
    except (TypeError, ValueError):
        return


def _prepare_post(ctx: Any, targets: Any, inner: Any) -> None:
    """Hand the post chain the two things it reads from the seam instead of a module.

    ``post.py`` takes its single-sample display target off the *targets* holder
    (``color_view``/``final_view``/``target_view``) and its format off ``ctx.target_format``
    first, while dev6's ``ArpTargetPool`` only knows the ARP-owned intermediates and
    ``ArpTargets`` has no colour field. Without this the tone map has nowhere to write and
    says so as "no single-sample color target view" on every frame. The second half is the
    stale AO mask rule from ``_publish_ao``.
    """
    if targets is not None:
        view = getattr(ctx, "color_view", None)
        if view is None:
            view = getattr(targets, "color_view", None)
        if view is not None:
            targets.color_view = view
        fmt = str(getattr(ctx, "target_format", "") or "")
        if fmt:
            targets.color_format = fmt
    produced = set(getattr(ctx, "produced", ()) or ())
    if produced.intersection(AO_SLOTS):
        return
    ctx.ao_lane_mask = 0
    if targets is None:
        return
    for lane in AO_LANES:
        attr = "ao_%s_view" % lane
        if getattr(targets, attr, None) is not None:
            setattr(targets, attr, None)


# -- the composites ------------------------------------------------------

class StagePair:
    """One slot served by two stage objects that share its attachments.

    The first member is the mandatory one and its failures reach the pipeline, which is
    what turns the slot into a note. The rest are optional: a member that cannot ensure or
    encode is reported through ``notes()`` under its own label and does not void the pass
    the frame cannot do without.
    """

    def __init__(self, slot: str, members: Sequence[Tuple[str, Any]]) -> None:
        self.slot = str(slot)
        self.members: Tuple[Tuple[str, Any], ...] = tuple(members)
        self._reasons: List[str] = []
        if not self.members:
            raise ArpStagesError("a stage pair needs at least one member")

    def __repr__(self) -> str:
        return "<StagePair %s of %s>" % (
            self.slot, ", ".join(label for label, _obj in self.members))

    def _call(self, method: str, args: Sequence[Any], optional_from: int = 1) -> None:
        for index, (label, inner) in enumerate(self.members):
            door = getattr(inner, method, None)
            if not callable(door):
                continue
            try:
                door(*args)
            except Exception as exc:  # noqa: BLE001
                if index < optional_from:
                    raise
                self._reasons.append("%s skipped: %s" % (label, _one_line(exc)))

    def ensure(self, ctx: Any) -> None:
        self._reasons = []
        self._call("ensure", (ctx,))

    def encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        self._call("encode", (encoder, ctx, targets))

    def notes(self) -> List[str]:
        out: List[str] = []
        for label, inner in self.members:
            door = getattr(inner, "notes", None)
            if not callable(door):
                continue
            try:
                texts = list(door() or ())
            except Exception as exc:  # noqa: BLE001
                texts = ["could not report its notes: %s" % _one_line(exc)]
            for text in texts:
                line = "%s: %s" % (label, text)
                if line not in out:
                    out.append(line)
        for line in self._reasons:
            if line not in out:
                out.append(line)
        return out

    def stats(self) -> Dict[str, Any]:
        members: Dict[str, Any] = {}
        for label, inner in self.members:
            door = getattr(inner, "stats", None)
            if not callable(door):
                continue
            try:
                members[label] = door()
            except Exception as exc:  # noqa: BLE001
                members[label] = {"error": _one_line(exc)}
        out: Dict[str, Any] = {"slot": self.slot, "members": members}
        if self._reasons:
            out["reasons"] = list(self._reasons)
        return out

    def reset(self, reason: str) -> None:
        self._call("reset", (reason,))

    def dispose(self) -> None:
        for _label, inner in self.members:
            _release(inner, "dispose")


class SharedStage:
    """One registration of a stage object that covers several slots in one frame.

    Only the elected leader touches the inner stage's ``ensure``/``encode``; the other
    registrations of the same object answer ``notes`` and ``stats`` from it, because what
    they have to report is genuinely that object's report, and stay silent for
    ``reset``/``dispose`` unless they are the group's first slot. See the module docstring
    for why the leader is chosen from ``ctx.produced`` rather than from remembered state.
    """

    def __init__(self, slot: str, inner: Any, group: Sequence[str],
                 before: Optional[Callable[[Any, Any, Any], None]] = None,
                 after: Optional[Callable[[Any, Any, Any], None]] = None) -> None:
        self.slot = str(slot)
        self.inner = inner
        self.group: Tuple[str, ...] = tuple(group)
        self.label = _label(inner, self.slot)
        #: Whether this registration owns the object's lifecycle calls.
        self.primary = bool(self.group) and self.group[0] == self.slot
        self._before = before
        self._after = after

    def __repr__(self) -> str:
        return "<SharedStage %s of %s for %s>" % (
            self.slot, self.label, "+".join(self.group))

    def leads(self, ctx: Any) -> bool:
        """Whether this slot is the one that has to do the group's work this frame."""
        produced = set(getattr(ctx, "produced", ()) or ())
        for name in self.group:
            if name in produced:
                return False
            if name == self.slot:
                return True
        return True

    def ensure(self, ctx: Any) -> None:
        if self.leads(ctx):
            self.inner.ensure(ctx)

    def encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        if not self.leads(ctx):
            return
        if self._before is not None:
            self._before(ctx, targets, self.inner)
        self.inner.encode(encoder, ctx, targets)
        if self._after is not None:
            self._after(ctx, targets, self.inner)

    def notes(self) -> List[str]:
        return list(getattr(self.inner, "notes", lambda: [])() or ())

    def stats(self) -> Dict[str, Any]:
        try:
            out = dict(getattr(self.inner, "stats", lambda: {})() or {})
        except Exception as exc:  # noqa: BLE001
            out = {"error": _one_line(exc)}
        out["shared"] = {"slot": self.slot, "group": list(self.group),
                         "inner": self.label, "primary": bool(self.primary)}
        return out

    def reset(self, reason: str) -> None:
        if self.primary:
            self.inner.reset(reason)

    def dispose(self) -> None:
        if self.primary:
            _release(self.inner, "dispose")


# -- the table -----------------------------------------------------------

class StageTable(Dict[str, Any]):
    """``{slot: registered object}`` plus what could not be built and why.

    ``failures`` is keyed by group (``"ao"``, ``"shadow"``, ``"visibility"`` ...) or by
    ``group/class`` for one optional member of a pair. ``notes()`` is the same information
    as single lines for the caller to put in its own note lane; the table never raises on
    somebody else's behalf.
    """

    def __init__(self, *args: Any) -> None:
        dict.__init__(self, *args)
        self.failures: Dict[str, str] = {}
        #: Every inner stage object, in construction order, for a caller that has to
        #: unwind a half-assembled renderer without going through the pipeline.
        self.inners: List[Any] = []

    def reason(self, key: str, text: Any) -> None:
        self.failures[str(key)] = _one_line(text)

    def notes(self) -> List[str]:
        return ["arp stage %s: %s" % (key, why)
                for key, why in sorted(self.failures.items())]

    def missing_slots(self) -> List[str]:
        """Slots this assembly intends but did not deliver, in SPEC 5 frame order.

        A group can be missing whole (no module, no class, or its mandatory constructor
        raised) or down to its optional member, which leaves the slot registered; only the
        first case belongs here.
        """
        out: List[str] = []
        for slot, (_module, _kind, key) in SLOT_MAP.items():
            if slot in self:
                continue
            named = [name for name in self.failures
                     if name == key or name.startswith(key + "/")]
            if named:
                out.append(slot)
        return out

    def dispose(self) -> None:
        """Dispose every inner object once. Safe to reach twice."""
        seen: List[int] = []
        for obj in self.inners:
            if id(obj) in seen:
                continue
            seen.append(id(obj))
            _release(obj, "dispose")
        self.inners = []
        self.clear()


def _accepts(target: Any, name: str) -> bool:
    """Whether one constructor can be handed ``name`` as a keyword argument."""
    try:
        params = inspect.signature(target).parameters
    except (TypeError, ValueError):
        return True
    if name in params:
        return True
    return any(p.kind == p.VAR_KEYWORD for p in params.values())


def _construct(cls: Any, device: Any, adapter: Any,
               module_provider: Optional[Callable[..., Any]]) -> Any:
    """Build one stage with only the arguments it declares, so the caller passes none.

    ``raster.py`` takes ``(device, adapter)``, ``ao.py`` and ``post.py`` also take
    ``module_provider``, and a dev4 class may take less again. The device is the only
    argument the assembly is entitled to assume.
    """
    kwargs: Dict[str, Any] = {}
    if _accepts(cls, "adapter"):
        kwargs["adapter"] = adapter
    if module_provider is not None and _accepts(cls, "module_provider"):
        kwargs["module_provider"] = module_provider
    return cls(device, **kwargs)


def _resolve(module: Any,
             group: _Group) -> Tuple[List[Tuple[str, Any]], List[Tuple[str, str]]]:
    """``([(name, class)], [(key, reason)])`` for one group inside an imported module.

    The first entry is the member the slot cannot do without; for the visibility pair the
    second is the ground plane, which may be absent. A ``"single"`` group is the
    attach-by-name case of SPEC 5.3's ``ShadowStage``: the first candidate the module
    answers wins, and nothing is invented for a module that answers none of them. A reason
    key names the half of the group that went missing, so a note never implies the whole
    slot disappeared when only the optional member did.
    """
    if group.kind != "pair":
        for name in group.names:
            cls = getattr(module, name, None)
            if callable(cls):
                return [(name, cls)], []
        return [], [(group.key, "no callable %s in advrender/%s.py"
                     % (" or ".join(group.names), group.module))]
    head_name = group.names[0]
    tail_name = group.names[1] if len(group.names) > 1 else ""
    head = getattr(module, head_name, None)
    if not callable(head):
        return [], [(group.key, "no callable %s in advrender/%s.py"
                     % (head_name, group.module))]
    found: List[Tuple[str, Any]] = [(head_name, head)]
    reasons: List[Tuple[str, str]] = []
    tail = getattr(module, tail_name, None) if tail_name else None
    if callable(tail):
        found.append((tail_name, tail))
    elif tail_name:
        reasons.append(("%s/%s" % (group.key, tail_name),
                        "advrender/%s.py has no %s, so the slot carries the mandatory "
                        "member alone" % (group.module, tail_name)))
    return found, reasons


def build_stages(device: Any, adapter: Any = None,
                 module_provider: Optional[Callable[..., Any]] = None) -> StageTable:
    """Construct the ARP stages for one device and return the ``slot -> object`` table.

    The renderer's answer to "what registers the passes": call this once, hand the result
    to ``AdvRenderPipeline.set_stages``. A group whose module is absent is left out of the
    table so ``plan()`` reports that slot as having no stage; a constructor that raises
    costs that group only, with the reason as one ASCII line in ``table.failures``. The
    table is empty-but-usable when everything is wrong, and nothing here is raised except a
    missing device, which is a caller error rather than a degraded frame.
    """
    if device is None:
        raise ArpStagesError("build_stages needs a wgpu device to build stages against")
    table = StageTable()
    for group in GROUPS:
        try:
            module = stage_module(group.module)
        except Exception as exc:  # noqa: BLE001
            table.reason(group.key, "advrender/%s.py is not available (%s)"
                         % (group.module, _one_line(exc)))
            continue
        found, reasons = _resolve(module, group)
        for key, text in reasons:
            table.reason(key, text)
        if not found:
            continue
        built: List[Tuple[str, Any]] = []
        for index, (name, cls) in enumerate(found):
            try:
                obj = _construct(cls, device, adapter, module_provider)
            except Exception as exc:  # noqa: BLE001
                table.reason("%s/%s" % (group.key, name),
                             "constructor raised (%s)" % _one_line(exc))
                if index == 0:
                    break
                continue
            table.inners.append(obj)
            built.append((_label(obj, name), obj))
        if not built:
            continue
        if group.kind == "pair":
            table[group.slots[0]] = StagePair(group.slots[0], built)
        elif group.kind == "shared":
            before, after = _handoffs(group)
            for slot in group.slots:
                table[slot] = SharedStage(slot, built[0][1], group.slots,
                                          before=before, after=after)
        else:
            table[group.slots[0]] = built[0][1]
    return table


def _handoffs(group: _Group) -> Tuple[Optional[Callable[[Any, Any, Any], None]],
                                      Optional[Callable[[Any, Any, Any], None]]]:
    """The per-frame publish hooks a shared group owes the slots that read after it."""
    if group.key == "ao":
        return None, _publish_ao
    if group.key == "post":
        return _prepare_post, None
    return None, None
