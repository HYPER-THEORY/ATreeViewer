"""UI-side facade protocol plus a self-contained fake implementation.

Ownership note: ``atreeviewer.core`` (dev1), ``atreeviewer.render`` (dev2) and
``atreeviewer.cli`` (dev4) are not merged into this branch.  Nothing in
``atreeviewer/ui`` may import them at module scope.  Instead the widgets talk to
an object satisfying :class:`ViewerFacade`, and this module ships a
:class:`FakeController` that produces the same shapes so the UI is testable
alone.

The protocol is intentionally structural (duck typed): :func:`facade_call`
tolerates a small set of alternative method names so the integration step does
not hinge on exact naming in dev4's controller.

A fourth rule lives here because this module is where the view learns what a node
shows.  "The node has no representation" is an **empty answer**, spelled ``None``,
and never the number ``-1``: :func:`representation_slot` is the one door that decides
it, and every seam in this module answers through it.  Two hierarchy columns still
carry an int per row because another owner's model rebuilds them eagerly with
``int(v)``; :data:`_BUNDLE_ABSENT_CELL` names that exception, states the measured lines
that force it, and is the single place left to delete when the read becomes
``None`` tolerant.  The retired sentinel is a legal Python index, so a
viewer that reads it unguarded draws the last row of the table for a node that has no
representation at all -- which is the defect docs/CONTRACT.md 10.71 describes as a
substitution the caller cannot read.
"""

from __future__ import annotations

import inspect
import math
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:  # Python 3.8+ has Protocol in typing, keep a soft fallback anyway.
    from typing import Protocol
except ImportError:  # pragma: no cover - defensive for odd toolchains
    Protocol = object  # type: ignore


# ---------------------------------------------------------------------------
# asset path bootstrap
# ---------------------------------------------------------------------------

def _archive_asset_dir(path: str) -> Optional[str]:
    """The asset directory when ``path`` is a date-stamped archive inside it.

    Mirrors the guard in :func:`atreeviewer._deps.assets_dir` (which owns the
    pattern); ``re`` is deliberately not imported here, so the shape test is
    spelled out.  Returns ``None`` for anything that is not such an archive.
    """
    norm = os.path.normpath(path)
    head = os.path.basename(norm)
    parent = os.path.dirname(norm)
    if os.path.basename(parent) != "yoshino_cherry_01":
        return None
    parts = head.split(".")
    if len(parts) != 3 or not all(p.isdigit() and p for p in parts):
        return None
    if len(parts[0]) != 4:
        return None
    return parent


def assets_dir() -> str:
    """Directory holding ``yoshino_cherry_01`` test assets.

    TODO(dev3/integration): delete this helper once dev1's
    ``atreeviewer/_deps.py`` is merged and call ``_deps.assets_dir()`` from
    ``main_window`` instead.  It duplicates only the resolution order from
    CONTRACT.md section 7, including its archive guard: an override naming a
    date-stamped subdirectory of the asset folder is corrected to the folder
    itself, because those archives reuse the shipped file names in a format this
    build cannot read, and a dialog that started there is one click from loading
    one.  Order: ``ATREEVIEWER_ASSETS``, then the first existing
    ``assets/yoshino_cherry_01`` found while walking up from the package
    directory (worktrees are nested under the repository root), then the
    repository-root path anyway.
    """
    env = os.environ.get("ATREEVIEWER_ASSETS")
    if env:
        return _archive_asset_dir(env) or env
    here = os.path.dirname(os.path.abspath(__file__))
    rel = os.path.join("assets", "yoshino_cherry_01")
    current = here
    for _ in range(8):
        candidate = os.path.join(current, rel)
        if os.path.isdir(candidate):
            return candidate
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return os.path.join(os.path.dirname(os.path.dirname(here)), rel)


# ---------------------------------------------------------------------------
# protocol
# ---------------------------------------------------------------------------

class ViewerFacade(Protocol):
    """What the UI needs from a controller.

    All identifiers are plain ints and all payloads are plain dicts / lists so
    the boundary stays JSON friendly for the CLI protocol in CONTRACT.md
    section 6.
    """

    def load(self, path: str) -> Dict[str, Any]:
        ...

    # Optional background loading (CONTRACT.md section 5).  Not in
    # FACADE_METHODS: :func:`supports_async_load` reports the capability, and a
    # facade without it stays usable through the window's explicit synchronous path.
    def load_async(self, path: str) -> Dict[str, Any]:
        ...

    def wait(self, timeout_s: Optional[float] = None) -> Dict[str, Any]:
        ...

    def pending_load(self) -> Dict[str, Any]:
        ...

    @property
    def loaded_path(self) -> Optional[str]:
        ...

    def node_ids(self) -> List[int]:
        ...

    def node_info(self, node: int) -> Dict[str, Any]:
        ...

    def representations(self, node: int) -> List[Dict[str, Any]]:
        ...

    def bounds(self) -> Optional[Tuple[Sequence[float], Sequence[float]]]:
        ...

    def materials(self) -> List[Dict[str, Any]]:
        ...

    def set_material_map(self, index: int, kind: str, path: str) -> Dict[str, Any]:
        ...

    def set_alpha_clip(self, index: int, value: float) -> Dict[str, Any]:
        ...

    def material_models(self) -> List[Dict[str, Any]]:
        ...

    #: The four material editing hooks above are optional in the same way
    #: ``set_double_sided`` is: the editor probes each with ``getattr`` and leaves the
    #: matching row out when a session cannot answer, so a controller that only lists
    #: materials still satisfies :data:`FACADE_METHODS`.

    def set_material_model(self, index: int, model: str) -> Dict[str, Any]:
        ...

    def set_material_param(self, index: int, name: str, value: Any) -> Dict[str, Any]:
        ...

    def load_material(self, index: int, path: str) -> Dict[str, Any]:
        ...

    #: ``autoload_materials`` is optional on exactly these terms too, and answers the dict
    #: the CLI's ``material autoload`` replies with.  The material panel has no widget for
    #: it -- ``MaterialEditorTab.autoload_materials`` states the pixel-archive reason --
    #: but a session driven through the panel reaches the scan through this door.
    def autoload_materials(self, directory: str = "") -> Dict[str, Any]:
        ...

    #: Three further material doors are optional in exactly the same way, and are
    #: probed with ``getattr`` rather than required: ``reset_material`` hands back the
    #: parameters the model declares, ``clear_double_sided`` drops one row's explicit
    #: shading answer so the asset's own rule returns, and ``sync_materials`` pushes the
    #: table to the renderer the next frame is about to be drawn with. A session without
    #: one of them shows no reset button for it, draws the old frame and says so.
    def reset_material(self, index: int) -> Dict[str, Any]:
        ...

    def clear_double_sided(self, index: int) -> Dict[str, Any]:
        ...

    def sync_materials(self) -> Dict[str, Any]:
        ...

    #: Also optional, and the answer is allowed to be ``None``: the decoded block behind
    #: a texture path, asked for only to paint a thumbnail. ``atreeviewer/ui`` may not
    #: import the render tier that reads a ``.TGA``, so the pixels come through a door.
    def texture_pixels(self, path: str, max_size: int = 64) -> Optional[Dict[str, Any]]:
        ...

    def set_selection(self, nodes: Sequence[int]) -> List[int]:
        ...

    def selected_nodes(self) -> List[int]:
        ...

    def stats(self) -> Dict[str, Any]:
        ...

    # Optional ARP doors (SPEC 7.4).  Not in FACADE_METHODS: the advanced render panel
    # probes them with ``getattr`` and reports what it found when one is absent, so a facade
    # built over a controller without the ``arp`` verb stays a working facade.  All three
    # return the controller's own reply block, which is where the ``applied``/``pending``
    # pair and the availability reason live.
    def set_arp_param(self, name: str, value: Any) -> Dict[str, Any]:
        ...

    def arp_state(self) -> Dict[str, Any]:
        ...

    def reset_arp(self, key: Optional[str] = None) -> Dict[str, Any]:
        ...


def facade_call(target: Any, names: Sequence[str], *args: Any,
                **kwargs: Any) -> Any:
    """Call the first existing method out of ``names`` on ``target``.

    Returns ``None`` when the target implements none of them.  Used so a
    slightly different controller API surface degrades quietly instead of
    raising in the middle of a paint or click handler.
    """
    for name in names:
        fn = getattr(target, name, None)
        if callable(fn):
            return fn(*args, **kwargs)
    return None


def facade_value(target: Any, names: Sequence[str], *args: Any,
                 default: Any = None) -> Any:
    """Read the first named member of ``target``, callable **or** plain data.

    CONTRACT.md section 10.2 lists the accessors dev4 still has to add, and the
    merged controller answers some of them as plain attributes rather than
    methods: ``channel`` and ``voxel_backend`` are strings, ``debug_layers`` is a
    dict.  :func:`facade_call` skips those because ``callable()`` is false, which
    silently emptied the Render menu.  This helper takes the value either way, so
    the UI reads the state the controller really publishes; it makes no decision
    of its own, it only accepts both shapes.

    Pass-through rule: the first member answering with a non-empty value wins.
    ``False`` and ``0`` are answers, so they survive; only ``None``, ``""`` and
    empty containers fall through to the next name and finally to ``default``.
    """
    if target is None:
        return default
    for name in names:
        member = getattr(target, name, None)
        if member is None:
            continue
        if callable(member):
            call_args = tuple(args)
            span = _positional_span(member)
            if span is not None:
                required, maximum = span
                if maximum is not None:
                    call_args = call_args[:maximum]
                if len(call_args) < required:
                    # The accessor wants arguments a read cannot invent, so it is
                    # not this member's turn; keep looking instead of passing a
                    # short tuple and letting TypeError hide the next name.
                    continue
            try:
                value = member(*call_args)
            except TypeError:
                # Only a callable whose signature we could not read may still be
                # guessed at: the canvas aware form takes the canvas, the plain
                # form takes nothing.  When the signature was known the call above
                # already matched it, so a TypeError here came from inside the
                # accessor and must not be re-tried into a fake "absent" answer.
                if span is not None:
                    continue
                if not call_args:
                    continue
                try:
                    value = member()
                except Exception:
                    continue
            except Exception:
                continue
        else:
            value = member
        if _has_content(value):
            return value
    return default


def facade_attempt(target: Any, names: Sequence[str], *args: Any,
                   **kwargs: Any) -> Tuple[Any, str]:
    """Call the first named member that answers, and report why one refused.

    :func:`facade_value` folds a raising accessor into ``None``, which is the right thing for
    reading published state and the wrong thing for producing a frame: "this controller has no
    render entry point" and "the controller refused because nothing is loaded yet" are both
    ``None`` to that helper, and only the second one is not a failure.  Returns
    ``(value, refusal)``, at most one of them set, where ``refusal`` is one ASCII line naming
    the exception the last candidate raised.
    """
    refusal = ""
    if target is None:
        return None, "no facade"
    for name in names:
        member = getattr(target, name, None)
        if member is None:
            continue
        if not callable(member):
            if _has_content(member):
                return member, ""
            continue
        call_args = tuple(args)
        span = _positional_span(member)
        if span is not None:
            required, maximum = span
            if maximum is not None:
                call_args = call_args[:maximum]
            if len(call_args) < required:
                continue
        try:
            value = member(*call_args, **kwargs)
        except TypeError:
            if span is not None:
                continue
            if not call_args:
                continue
            try:
                value = member(**kwargs)
            except Exception as exc:
                refusal = "{0}: {1}".format(type(exc).__name__, exc)
            else:
                if _has_content(value):
                    return value, ""
        except Exception as exc:
            # The reason matters here: the caller has to tell an empty session apart from a
            # broken renderer, and "it raised" is the only evidence a facade gives back.
            refusal = "{0}: {1}".format(type(exc).__name__, exc)
            continue
        if _has_content(value):
            return value, ""
    return None, " ".join(refusal.split())


def facade_probe(target: Any, name: str) -> Tuple[bool, Any]:
    """Read one named member and report ``(answered, value)`` without a content filter.

    :func:`facade_value` stops at the first member that answers with something non-empty,
    which is the right pass-through rule for publishing state and the wrong one for asking
    "is this session empty?": an empty path and an empty node list both read as "accessor
    missing", so a caller cannot tell ``""`` from "this facade never said".  This helper
    returns the raw answer -- including ``None``, ``""`` and ``[]`` -- and only reports
    ``answered=False`` when there is genuinely no such member or reading it raised.  A member
    that exists and returns ``None`` counts as an answer: ``loaded_path`` is documented as
    ``Optional[str]``, so ``None`` is the accessor saying "nothing".
    """
    if target is None or not name:
        return False, None
    own = getattr(target, "__dict__", None)
    if not (hasattr(type(target), name) or (isinstance(own, dict) and name in own)):
        return False, None
    try:
        member = getattr(target, name, None)
    except Exception:
        # A property that refuses to be read is "no answer", the same as a missing accessor:
        # the caller asks this helper whether a facade *reports* a state, not what its
        # internals throw.
        return False, None
    if member is None:
        return True, None
    if not callable(member):
        return True, member
    span = _positional_span(member)
    if span is not None and span[0] > 0:
        # The member needs arguments a read cannot invent, so it does not answer here.
        return False, None
    try:
        return True, member()
    except Exception:
        return False, None


def _positional_span(member: Any) -> Optional[Tuple[int, Optional[int]]]:
    """Return ``(required, maximum)`` positional slots for ``member``.

    ``maximum`` is ``None`` when the callable takes ``*args``, and the whole
    helper returns ``None`` when no signature can be read at all.  This exists so
    :func:`facade_value` picks an argument count that matches the callable instead
    of calling it wrongly and treating the resulting ``TypeError`` as "capability
    missing", which is how the Render menu lost every method backed option.
    """
    try:
        parameters = inspect.signature(member).parameters
    except (TypeError, ValueError):
        return None
    required = 0
    maximum = 0
    for parameter in parameters.values():
        kind = parameter.kind
        if kind in (kind.POSITIONAL_ONLY, kind.POSITIONAL_OR_KEYWORD):
            maximum += 1
            if parameter.default is parameter.empty:
                required += 1
        elif kind == kind.VAR_POSITIONAL:
            return (required, None)
    return (required, maximum)


def _has_content(value: Any) -> bool:
    """False for "no answer", True for anything the caller may act on."""
    if value is None:
        return False
    if isinstance(value, (str, bytes, bytearray)):
        return bool(value)
    if isinstance(value, (list, tuple, dict, set, frozenset)):
        return bool(value)
    return True


def controller_target(facade: Any) -> Any:
    """The session controller behind a facade, wrapped or not.

    CONTRACT.md section 10.2 makes ``HeadlessController`` the only facade, so
    :func:`wrap_controller` hands it back untouched and only a controller that
    still lacks facade names comes back as a :class:`ControllerBridge`.  Callers
    that need the underlying session (tests, the integration layer, a CLI bridge)
    use this accessor instead of ``facade.target``, which exists on the wrapper
    only.
    """
    if isinstance(facade, ControllerBridge):
        return facade.target
    return facade


# ---------------------------------------------------------------------------
# asynchronous loading (CONTRACT.md section 5: "Load runs on a background thread")
# ---------------------------------------------------------------------------
#: Names a controller may answer a background load with.  These are deliberately
#: **not** part of :data:`FACADE_METHODS`: a session that can only load
#: synchronously still satisfies the facade, and the window has to notice that and
#: say so instead of failing to open the file at all.  The UI never decodes or
#: parses anything itself -- it starts the controller's own command, polls the
#: controller's own readiness report and finishes on the UI thread.
ASYNC_START_METHODS = ("load_async", "start_load", "load_background")
ASYNC_WAIT_METHODS = ("wait", "wait_for_load", "await_load")
#: Readiness members, then ``stats()["pending_load"]`` as the documented fallback.
ASYNC_PENDING_MEMBERS = ("pending_load", "load_pending", "async_load_state")


def supports_async_load(target: Any) -> bool:
    """True when ``target`` can start a load itself and report when it finished.

    Both halves are needed: a start command nobody can await would leave the window
    showing "loading" forever, so a facade with only one of them is treated as
    synchronous.  A :class:`ControllerBridge` answers through its own
    ``can_async_load``, because the bridge forwards both names whether or not the
    controller behind it has them, and a forwarded call into nothing would load the
    asset silently rather than through the documented synchronous path.
    """
    if target is None:
        return False
    gate = getattr(target, "can_async_load", None)
    if callable(gate):
        try:
            return bool(gate())
        except Exception:
            return False
    if not any(callable(getattr(target, name, None)) for name in ASYNC_START_METHODS):
        return False
    return any(callable(getattr(target, name, None)) for name in ASYNC_WAIT_METHODS)


def start_async_load(target: Any, path: str) -> Dict[str, Any]:
    """Ask the controller to load ``path`` on its own worker thread.

    Returns the controller's own reply (``{"pending": True, "path": ..., "state":
    "running", "thread": ...}`` for the real session).  Exceptions are **not**
    swallowed here: a refusal such as dev4's "an async load of ... is still
    running, run 'wait' first" is the reportable outcome the window has to show.
    """
    reply = facade_call(target, ASYNC_START_METHODS, str(path))
    return dict(reply) if isinstance(reply, dict) else {}


def async_load_pending(target: Any) -> Dict[str, Any]:
    """``{"running", "state", "path", "error"}`` for the load in flight, or ``{}``.

    An empty dict means the controller reports no load in flight and none waiting to
    be adopted.  Read through the controller's own accessor, then through
    ``stats()["pending_load"]``, which is where CONTRACT.md section 10.2 puts it.
    """
    raw = facade_value(target, ASYNC_PENDING_MEMBERS)
    if not isinstance(raw, dict):
        stats = facade_value(target, ("stats", "summary"))
        raw = stats.get("pending_load") if isinstance(stats, dict) else None
    if not isinstance(raw, dict):
        return {}
    state = str(raw.get("state") or ("running" if raw.get("running") else ""))
    return {
        "running": bool(raw.get("running", state == "running")),
        "state": state,
        "path": str(raw.get("path") or ""),
        "error": str(raw.get("error") or ""),
    }


def await_async_load(target: Any, timeout_s: float) -> Dict[str, Any]:
    """Collect a finished background load, returning the controller's load summary.

    ``timeout_s`` is always positive: dev4's ``wait`` rejects a zero timeout, and an
    "is still running after N s" error is a reportable outcome for the window, not a
    reason to spin without a bound.
    """
    limit = max(0.001, float(timeout_s))
    reply = facade_call(target, ASYNC_WAIT_METHODS, limit)
    return dict(reply) if isinstance(reply, dict) else {}


# ---------------------------------------------------------------------------
# renderer warm-up (CONTRACT.md section 5's rule, applied to the GPU backend)
# ---------------------------------------------------------------------------
#: Names a controller may build its renderer in the background with, and the names
#: it reports that work under.  Also deliberately **not** part of
#: :data:`FACADE_METHODS`: a session that can only make its renderer inline still
#: satisfies the facade, and the window has to draw exactly the way it used to
#: rather than refuse to open.  What the two names buy when they do exist is a UI
#: thread that never waits on a driver: the first frame of a process costs a couple
#: of seconds inside ``wgpu``, and that cost belongs to a worker thread the window
#: polls instead of a frozen window the user waits behind.
WARMUP_START_METHODS = ("start_renderer_warmup", "warm_renderer", "prepare_renderer")
WARMUP_STATE_METHODS = ("renderer_warmup_state", "warmup_state", "renderer_warm_state")
#: The armed form of the same request: start the build, but hold it until the window is
#: on screen.  Falls back to the plain start names, so a session that can only build
#: immediately is still warmed up -- it just shares the interpreter with window
#: construction, which is slower for both.
WARMUP_ARM_METHODS = ("arm_renderer_warmup", "start_renderer_warmup",
                      "warm_renderer", "prepare_renderer")
WARMUP_RELEASE_METHODS = ("release_renderer_warmup", "resume_renderer_warmup",
                          "release_warmup")


def warmup_state_reader(target: Any) -> Optional[Callable[[], Any]]:
    """The controller's own warm-up report call, ``None`` when it publishes none.

    Handed back as a callable instead of being called here because the viewport pump
    asks on every tick: resolving the name once keeps a tick a single dict read
    rather than a signature hunt.

    A plain attribute counts as a report too (CONTRACT.md section 10.2 accepts both
    shapes, and :func:`renderer_warmup_state` reads either), so the returned closure
    re-reads the name on every call rather than capturing the value it found.  A pump
    that cached a snapshot would hold itself parked on a state that has long changed.
    """
    if target is None:
        return None
    for name in WARMUP_STATE_METHODS:
        member = getattr(target, name, None)
        if callable(member):
            return member
        if member is not None:
            def read(obj: Any = target, attr: str = name) -> Any:
                return getattr(obj, attr, None)
            return read
    return None


def renderer_warmup_supported(target: Any) -> bool:
    """True only when a warm-up can be started **and** observed.

    Both halves are required, for the same reason :func:`supports_async_load`
    requires them: an unobservable background build is worse than none, because the
    UI thread would still be the one to sit inside the driver waiting for the
    renderer while believing it had delegated the work.
    """
    if target is None:
        return False
    if not any(callable(getattr(target, name, None)) for name in WARMUP_START_METHODS):
        return False
    return warmup_state_reader(target) is not None


def start_renderer_warmup(target: Any) -> Dict[str, Any]:
    """Ask the controller to build its renderer on its own worker thread.

    Returns the controller's own report (``{"state": "running", ...}`` for the real
    session), ``{}`` for a controller without the door.  Refusals are not swallowed:
    a session that cannot build a renderer in the background has to say so to
    whoever started the launch.
    """
    reply = facade_call(target, WARMUP_START_METHODS)
    return dict(reply) if isinstance(reply, dict) else {}


def renderer_warmup_state(target: Any) -> Dict[str, Any]:
    """The controller's warm-up report, ``{}`` when it publishes nothing.

    Read through :func:`facade_value`, so a controller that reports it as a plain
    attribute instead of a method is still understood.
    """
    raw = facade_value(target, WARMUP_STATE_METHODS)
    return dict(raw) if isinstance(raw, dict) else {}


def arm_renderer_warmup(target: Any) -> Dict[str, Any]:
    """Ask the controller to warm up when the window says so; its report back.

    Falls through to :data:`WARMUP_START_METHODS` semantics on a session without the
    armed door (see :data:`WARMUP_ARM_METHODS`), so this is the one call a launch makes
    either way and never has to know which shape it hit.
    """
    reply = facade_call(target, WARMUP_ARM_METHODS)
    return dict(reply) if isinstance(reply, dict) else {}


def warmup_release_supported(target: Any) -> bool:
    """True when an armed warm-up can actually be released.

    Only the launch needs to know: a session that arms but cannot be released would
    wait out the arm timeout before building, and that is slower than never arming.
    """
    if target is None:
        return False
    return any(callable(getattr(target, name, None)) for name in WARMUP_RELEASE_METHODS)


def release_renderer_warmup(target: Any) -> Dict[str, Any]:
    """Tell a warm-up that the window is up and the build can have the interpreter.

    Returns the controller's report, ``{}`` when it has no release door at all.
    """
    reply = facade_call(target, WARMUP_RELEASE_METHODS)
    return dict(reply) if isinstance(reply, dict) else {}


def warmup_is_running(state: Any) -> bool:
    """True when one warm-up report says the renderer is still being built.

    The single reading of that answer, shared by the pump's gate and by the tests:
    ``running`` is what the worker sets last, and the boolean is what a controller
    that has no distinct states publishes, so both count.
    """
    if not isinstance(state, dict):
        return False
    return bool(state.get("running")) or str(state.get("state") or "") == "running"


def renderer_is_warming(target: Any) -> bool:
    """True while ``target`` is still building the renderer it will draw with."""
    return warmup_is_running(renderer_warmup_state(target))


def frame_ms(result: Any, default: float = -1.0) -> float:
    """CPU wall clock milliseconds out of any documented frame reply.

    ``ViewerRenderer.render()`` and the controller answer with a dict, an injected
    test renderer returns the number itself.  Key order is ``cpu_ms`` before
    ``ms``: both are a CPU cost the app paid while producing the frame, and
    :func:`frame_gpu_wait_ms` is the door for the device side number.  The
    sequence deliberately reads no GPU key -- a sub millisecond GPU wait is not
    the frame cost the user sees, and the key that used to sit at the end of this
    chain (``gpu_ms``) was a CPU number wearing that label.  Absent and ``None``
    keys are skipped, because the merged controller writes ``cpu_ms: None`` for a
    backend that does not measure it.
    """
    if result is None:
        return default
    if isinstance(result, dict):
        for name in ("cpu_ms", "ms"):
            value = result.get(name)
            if value is None:
                continue
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
        return default
    return _as_float(result, default)


#: The reply keys that carry a GPU completion measurement, in preference order.
GPU_WAIT_KEYS = ("gpu_wait_ms", "last_gpu_wait_ms")


def frame_gpu_wait_ms(result: Any) -> Optional[float]:
    """The frame's GPU completion milliseconds, or ``None`` when nothing waited.

    Reads :data:`GPU_WAIT_KEYS` off a frame reply, then the renderer-facing
    ``last_gpu_wait_ms`` a caller may have handed in directly.  ``None`` is the
    honest answer for a frame nobody blocked on -- contract 9.5 keeps "the GPU was
    instant" apart from "nobody looked", and a HUD that printed ``0.00`` for the
    second one would be re-running the mistake that made ``gpu_ms`` a lie.
    """
    if isinstance(result, dict):
        for name in GPU_WAIT_KEYS:
            value = result.get(name)
            if value is None:
                continue
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
        return None
    if result is None:
        return None
    try:
        return float(result)
    except (TypeError, ValueError):
        return None


def frame_pixels(result: Any) -> Dict[str, Any]:
    """The ``pixels`` block of a frame reply, or ``{}`` when there is none."""
    if isinstance(result, dict):
        pixels = result.get("pixels")
        if isinstance(pixels, dict):
            return dict(pixels)
    return {}


#: The keys CONTRACT.md section 10.1 freezes for a representation crossing the
#: controller boundary.  ``space`` belongs to that set; a reply missing any of
#: them is a boundary defect, not something the UI may invent a value for.
REPRESENTATION_KEYS = ("node", "representation_index", "kind", "label", "lod_error",
                       "is_voxel", "space")


#: The names a row used to carry for what this seam calls ``representation_index``, and
#: what each one is called now.  Provenance is re-read off the tree rather than assumed, and
#: this table refuses every name in it: eight of the nine are string literals in the
#: pre-rename facade (``git show 4d19774:atreeviewer/ui/facade.py``), the same map NAMING.md
#: 2.B/2.C files as B06-B09, B27, B28.  The seam refuses ``cluster``, ``part`` and
#: ``mesh_cluster`` on the row reads, refuses ``voxel_clusters``, ``chosen_cluster`` and
#: ``cluster_space`` on the same rows, and refuses the bundle pair ``rep_cluster`` and
#: ``clusters_own`` under B28.  The ninth refusal is ``parts``, which is not in that file: the
#: controller wrote it onto the row, so the seam refuses it too (``4d19774`` controller line
#: 871; it refuses the ``out["parts"] = sorted(...)`` write and the
#: ``instances["part_index"]`` read alike, because a seam that refused only what its own
#: source spelled would let a whole owner column through.  No entry here is a guess: this
#: table refuses no row key the pre-rename seam did not read, and it refuses here neither
#: ``voxel_cluster``, ``mesh_clusters`` nor ``cluster_bounds``, and it rejects neither
#: ``builder_version``, ``cluster_count`` nor ``cluster_summary``: those six are refused
#: at the CLI reply door, which refuses them in
#: :data:`atreeviewer.cli.protocol.RETIRED_WIRE_KEYS`, because format 5 moved them off the
#: wire rather than off the row.  A ``None`` value is a key the rename deleted rather than
#: moved: format 5 stores no owner column, so the row has no successor to be read under.
#:
#: The point is the refusal, not the map.  :func:`retired_row_keys` is how the boundary
#: says "this controller answers the old spelling" out loud instead of reading the row as
#: if the retired key were simply absent, which is the silent ``-1`` this lane used to
#: produce; accepting the old spelling under the new name would be the alias NAMING.md 5
#: rule 7 forbids.  The CLI refuses the wire names on its own reply door in
#: :mod:`atreeviewer.cli.protocol`, which is where that spelling lives; this table is
#: the controller-to-UI half of that ruling, so the seam keeps its own copy of its own keys
#: and neither layer has to know the other's list.
RETIRED_ROW_KEYS: Dict[str, Optional[str]] = {
    "cluster": "representation_index",          # B06, B27
    "cluster_space": "space",                   # A09, the row's own space key
    "mesh_cluster": "mesh_representation",      # B08
    "voxel_clusters": "voxel_representations",  # B09
    "chosen_cluster": "chosen",                 # B20, the node row's picked row
    "rep_cluster": "rep_index",                 # B28, hierarchy bundle
    "clusters_own": "reps_own",                 # B28, hierarchy bundle
    "part": None,                               # B07
    "parts": None,                              # B14
}


#: Retired *values*, keyed by the field that carries them.  The local token used to name an owner
#: column, and format 5 has none, so the value moved with the column it described (the round-2
#: ruling on the space spelling); ``assembly`` never moved, which is why it is absent.  A retired
#: value decides which transform the renderer applies, so translating it at the seam would be the
#: alias NAMING.md 5 rule 7 forbids *and* a transform the row never asked for.
RETIRED_ROW_VALUES: Dict[str, Dict[str, str]] = {
    "space": {"part": "local"},
}


def retired_row_keys(item: Any) -> List[Tuple[str, Optional[str]]]:
    """``(retired, current)`` pairs for every retired name one row still carries.

    The order is document order, so the first pair is the key a reader of the reply meets
    first.  ``current`` is ``None`` for a key that has no successor, which the note below
    words differently: an absent value can be reported as unstated, a retired name cannot
    be read at all.
    """
    if not isinstance(item, dict):
        return []
    return [(key, RETIRED_ROW_KEYS[key]) for key in item if key in RETIRED_ROW_KEYS]


def report_retired_row(row: Any, source: str, facade: Any = None) -> None:
    """Record the boundary defect of a row that still speaks a retired name.

    One note per retired spelling, deduplicated by :func:`boundary_shape_note`, so a sweep
    over a whole asset blames the seam once rather than once per node.
    """
    for retired, current in retired_row_keys(row):
        if current is None:
            boundary_shape_note(
                "NAMING 2.B: %s carries the retired key '%s', which no v5 reply answers"
                % (source, retired), facade=facade)
        else:
            boundary_shape_note(
                "NAMING 2.B: %s carries the retired key '%s'; this seam reads '%s' and "
                "does not fall back" % (source, retired, current), facade=facade)


#: Notes about CONTRACT 10.1 boundary violations one session has produced.  The
#: renderer caps its disclosure lanes at ``render.channels.NOTE_LIMIT``; this lane
#: answers the same question one layer up -- how many boundary refusals stay
#: readable -- and carries the same ceiling so a reader assumes one number, not two.
BOUNDARY_NOTE_LIMIT = 32

#: How many lines of that lane one read renders.  The value is a status line, so the
#: sweep's first three refusals are shown and the rest are counted, never dropped.
#: ``controller.renderer_geometry`` truncates its reply the same way, at
#: ``GEOMETRY_NOTES_IN_REPLY``.
BOUNDARY_NOTE_LINES = 3

#: How many sessions the registry holds before the oldest is retired.  ``id()`` alone
#: is not a key: a freed controller's address can be handed to the next one, and that
#: stranger would inherit the old session's complaints.  So the registry keeps the
#: controller alive for as long as it keeps the notes, and the ceiling bounds that.
BOUNDARY_SESSION_LIMIT = 8

#: ``session id -> (session, notes)`` in first-seen order.  ``0`` is the anonymous
#: lane for a write that names no session.  ``_BOUNDARY_NOTE_SESSIONS`` is a ``dict``
#: on purpose: insertion order is the report order, and the oldest key retires first.
_BOUNDARY_NOTE_SESSIONS: Dict[int, Tuple[Any, List[str]]] = {}

#: Key of the lane used when no session is named.
_ANONYMOUS_SESSION = 0


def _session_key(target: Any) -> int:
    """The registry slot a session's boundary notes live in."""
    return _ANONYMOUS_SESSION if target is None else id(target)


def _boundary_lane(target: Any, create: bool) -> List[str]:
    """The note list belonging to ``target``, or the anonymous list when unnamed.

    Notes live on the registry rather than on the controller because the controller is
    dev4's object: writing an attribute onto a session to store the UI's own complaint
    would be a boundary violation of a different kind, and one a ``__slots__`` class
    would refuse anyway.  A session that arrives after :data:`BOUNDARY_SESSION_LIMIT`
    windows exist retires the oldest lane, because the alternative is a registry that
    outlives every window in the process.
    """
    key = _session_key(target)
    entry = _BOUNDARY_NOTE_SESSIONS.get(key)
    if entry is not None:
        return entry[1]
    if not create:
        return []
    if len(_BOUNDARY_NOTE_SESSIONS) >= BOUNDARY_SESSION_LIMIT:
        for stale in list(_BOUNDARY_NOTE_SESSIONS):
            if stale == key:
                continue
            _BOUNDARY_NOTE_SESSIONS.pop(stale, None)
            break
    notes: List[str] = []
    _BOUNDARY_NOTE_SESSIONS[key] = (target, notes)
    return notes


def boundary_shape_note(value: Any = None, facade: Any = None) -> str:
    """Record a CONTRACT 10.1 boundary violation, or read the ones on record.

    Passing ``value`` appends it to the lane of the session named by ``facade`` --
    ``facade=None`` writes to the anonymous lane -- and returns "".  A duplicate
    sentence is not appended a second time, which is what lets a sweep over a whole
    asset name every refusing node instead of only the last one, and the lane holds at
    most :data:`BOUNDARY_NOTE_LIMIT` of them.

    Reading with no value prefers the wrapped bridge's own ``last_error``, so a single
    status line still tells the whole story.  With a ``facade`` it then returns that
    session's notes: a second viewport tab cannot overwrite or be overwritten by this
    one, and cannot be described by the other's violation either.  Without one it
    returns every session's notes, oldest session first, because the caller has not
    said which session it means and the alternative is to guess.  Either way at most
    :data:`BOUNDARY_NOTE_LINES` lines are rendered and the remainder is counted.
    """
    target = controller_target(facade) if facade is not None else None
    if value is not None:
        lane = _boundary_lane(target, create=True)
        line = _ascii_line(value)
        if line and line not in lane and len(lane) < BOUNDARY_NOTE_LIMIT:
            lane.append(line)
        return ""
    if facade is not None:
        bridge = getattr(facade, "last_error", "")
        if callable(bridge):
            try:
                bridge = bridge()
            except Exception:  # pragma: no cover - defensive
                bridge = ""
        bridge = str(bridge or "")
        if bridge:
            return bridge
        return _boundary_report(_boundary_lane(target, create=False))
    return _boundary_report([line for key in list(_BOUNDARY_NOTE_SESSIONS)
                            for line in _BOUNDARY_NOTE_SESSIONS[key][1]])


def _boundary_report(lines: Sequence[str]) -> str:
    """Render recorded violations as the one status line every reader expects."""
    shown = list(lines[:BOUNDARY_NOTE_LINES])
    extra = len(lines) - len(shown)
    if extra > 0:
        shown.append("%d further boundary note(s) not shown in this reply" % extra)
    return " | ".join(shown)


def reset_boundary_shape_note(facade: Any = None) -> None:
    """Forget recorded boundary violations.

    With a ``facade`` only that session's lane is cleared, which is what a fresh load
    in one window means: the previous asset's refusals describe a session that may
    still be drawing another tab.  Without one every lane is cleared, the process-wide
    reset a test uses to start from a known state.
    """
    if facade is None:
        _BOUNDARY_NOTE_SESSIONS.clear()
        return
    _BOUNDARY_NOTE_SESSIONS.pop(_session_key(controller_target(facade)), None)


def default_representation(facade: Any, node: int) -> Optional[Dict[str, Any]]:
    """The controller's default representation for ``node``, as a dict or None.

    CONTRACT.md section 10.1 makes ``default_representation(node)`` a dict holding
    :data:`REPRESENTATION_KEYS`, and section 10.2 forbids a second copy of the
    representation rule in the UI, so this never derives a representation from
    geometry.  When the boundary hands back a tuple or a bare dataclass the reply
    is reported through :func:`boundary_shape_note` and the controller's own
    dict-shaped row marked ``default`` or ``selected`` is used instead: the same
    decision, read from the table the controller already produced.

    When no row carries either mark the answer is ``None``, and that is reported.
    It used to be ``dict_rows[0]``.  Under the retired coarse-to-fine list that
    first row happened to be the coarsest proxy, which is what the rule wants for a
    branch, so the substitution looked like a harmless stand-in.  The list is now
    stored order with LOD 0 as the finest level, so the same line would have become
    a UI-side decision -- "show the finest level of a branch" -- made by a list
    index, silently, on every node whose session did not answer.  Ruling 10.71 is the
    opposite instruction: a value the asset never stated stays unstated, and the
    outline paints the row without a badge.
    """
    found = facade_value(facade, ("default_representation",), int(node))
    if isinstance(found, dict):
        report_retired_row(found, "default_representation(%d)" % int(node), facade=facade)
        return dict(found)
    if found is not None:
        boundary_shape_note(
            "CONTRACT 10.1: default_representation(%d) returned %s, not a dict"
            % (int(node), type(found).__name__), facade=facade)
    rows = facade_value(facade, ("representations",), int(node)) or []
    dict_rows = [row for row in rows if isinstance(row, dict)]
    if not dict_rows:
        return None
    for row in dict_rows:
        if row.get("default") or row.get("selected"):
            report_retired_row(row, "representations(%d)" % int(node), facade=facade)
            return dict(row)
    boundary_shape_note(
        "CONTRACT 9.5: node %d answered no default, so the row stays unbadged"
        % int(node), facade=facade)
    return None


def lod_index_of(row: Any) -> Optional[int]:
    """The LOD slot a representation row claims inside its node's voxel ladder.

    Reads the ``lod_index`` key :func:`fill_lod_indices` publishes, so a caller asks
    one question of one row instead of counting list positions.  ``None`` means "no
    slot": a mesh row is the exact source geometry rather than a level of a ladder, so
    numbering it would put an integer on a row nobody may call an LOD.

    The number is derived from ``lod_error`` and not from a position, and that is the
    whole point.  All 2732 multi level ladders measured across the four shipped assets
    are non-decreasing in ``lod_error``, so once the reader refuses a decreasing ladder
    (CONTRACT.md 10.82, landed there) the value ranking and the stored order are the same
    integers -- but a position-derived number is wrong for as long as any producer
    still sorts the list, and a value-derived one is not.  Every consumer that used to
    mean "an LOD" by taking the first or the last entry of the list reads this instead,
    so the label, the menu and the pick reply cannot agree on three different numbers.

    Ties go to the smaller slot, which is the same tie rule the coarsest/finest
    selection uses: ``lod_error`` ascending, list order breaking equal errors.
    """
    if not isinstance(row, dict):
        return None
    value = row.get("lod_index")
    return None if value is None else int(value)


def fill_lod_indices(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rank one node's voxel rows by ``lod_error`` and publish ``lod_index`` on them.

    Written onto the rows rather than returned as a map, because the rows are what the
    tooltip, the badge menu and the CLI reply carry.  A row with no readable error, and
    every mesh row, keeps no ``lod_index`` at all, so no caller can mistake a mesh for
    the finest level.  In-place and idempotent: filling twice changes nothing.
    """
    voxels = []
    for row in rows:
        if not isinstance(row, dict) or str(row.get("kind") or "") == "mesh":
            continue
        if "lod_index" in row:
            # The session stated the slot -- or stated, by an explicit ``None``, that it
            # does not know one.  Either answer outranks a number derived here.
            continue
        try:
            voxels.append((float(row["lod_error"]), row))
        except (KeyError, TypeError, ValueError):
            continue
    # ``list.sort`` is stable, so two rows that carry the same error keep their list
    # order and the earlier one takes the smaller slot.  The ranking is a rule, not a
    # tie coin toss, which is what makes it safe to show in a label.
    voxels.sort(key=lambda pair: pair[0])
    for slot, (_error, row) in enumerate(voxels):
        row["lod_index"] = slot
    return rows


def _lod_rank(row: Any, position: int) -> Optional[Tuple[float, int]]:
    """Sort key of one representation row, or None when the row is not an LOD.

    Ranking is by value, never by list position: rulings C and D make the stored order
    an accident of the writer, so "first" and "last" say nothing about detail.  A row
    ranks on its ``lod_error``, falling back to a published ``lod_index`` for a session
    that states a slot without an error.  Mesh rows rank as nothing at all -- they are
    the exact source geometry appended after the ladder, not a level of it.
    """
    if not isinstance(row, dict) or str(row.get("kind") or "") == "mesh":
        return None
    for key in ("lod_error", "lod_index"):
        value = row.get(key)
        if value is None:
            continue
        try:
            return (float(value), position)
        except (TypeError, ValueError):
            continue
    return None


def pick_voxel(rows: Any, coarsest: bool) -> Optional[Dict[str, Any]]:
    """One end of a node's voxel ladder: the finest by default, the coarsest on request.

    This is the local copy of the ``finest_voxel`` / ``coarsest_voxel`` pair the plan
    puts in ``core.model``.  It has to live here too: section 4 forbids the UI from
    importing ``core`` at module scope, and this module's own stand-in session
    :class:`FakeController` has to answer CONTRACT.md section 9.5 the way the owner does.
    Tie rule: the smaller LOD slot wins both ends, which matters because a ladder can
    repeat an error.  The bake archived 2026-12-14 tied at the coarse end: ``tools/
    _order_scan.py`` read 94 of that bake's 1181 tier A multi level nodes sharing one
    largest ``lod_error``, 95 over its 2732 multi level spans (A 94, B 1, C 0, D 0); the
    416 this sentence carried before is what the retired order table printed ahead of that
    re-bake.  Measured over the shipped bakes of this tree, the multi level counts are the
    same -- 1181 / 787 / 618 / 146 for A / B / C / D, 2732 in all -- and none repeats its
    coarsest ``lod_error``, so the rule guards a case no current bake takes.
    """
    ranked: List[Tuple[Tuple[float, int], Dict[str, Any]]] = []
    for position, row in enumerate(rows or ()):
        key = _lod_rank(row, position)
        if key is not None:
            ranked.append((key, row))
    if not ranked:
        return None
    # ``list.sort`` is stable, and ``position`` is already in the key, so the order is
    # total and ties cannot be decided by whatever the session happened to append.
    ranked.sort(key=lambda pair: pair[0])
    if not coarsest:
        return ranked[0][1]
    top = ranked[-1][0][0]
    chosen = ranked[-1][1]
    for key, row in reversed(ranked):
        if key[0] != top:
            break
        chosen = row
    return chosen


def coarsest_voxel(rows: Any) -> Optional[Dict[str, Any]]:
    """The voxel row with the largest ``lod_error``; None when there is no voxel row.

    The branch-node default: a subtree is previewed by its heaviest proxy.
    """
    return pick_voxel(rows, True)


def finest_voxel(rows: Any) -> Optional[Dict[str, Any]]:
    """The voxel row with the smallest ``lod_error``, i.e. LOD 0; None if there is none.

    The meshless-leaf default, and the row the outline's chooser lists first.
    """
    return pick_voxel(rows, False)


def sole_row(rows: Any) -> Optional[Dict[str, Any]]:
    """The one dict of ``rows`` when there is exactly one, else None.

    A last resort for the two ladder helpers, which answer None when no row states an
    ``lod_error`` or a ``lod_index`` at all.  Requiring a single candidate is what keeps
    it a last resort rather than a detail-level decision: with one row there is nothing
    to rank, so naming it selects no level, while with two unranked rows the first one
    would be a guess.  Taking it anyway is the ``dict_rows[0]`` stand-in that proposed
    ruling 10.81 retires, so the ambiguity is declined and the row stays unbadged.
    """
    candidates = [row for row in (rows or ()) if isinstance(row, dict)]
    if len(candidates) != 1:
        return None
    return candidates[0]


def representation_items(facade: Any, node: int) -> List[Dict[str, Any]]:
    """Every representation dict the controller reports for ``node``.

    ``representations(node)`` is the documented list; the single default row is
    appended only when that list does not already carry it, so a controller that
    reports the default in both places still shows one entry per representation.
    """
    rows = facade_value(facade, ("representations",), int(node)) or []
    out: List[Dict[str, Any]] = [dict(row) for row in rows if isinstance(row, dict)]
    if rows and not out:
        # Every row was dropped: the list crossed as sequences, not dicts.  Saying so
        # is the whole point of the note, otherwise the badge menu just looks empty.
        boundary_shape_note(
            "CONTRACT 10.1: representations(%d) returned %d %s rows, not dicts"
            % (int(node), len(rows), type(rows[0]).__name__), facade=facade)
    for row in out:
        # A row that still names a field with a retired word is a different defect from a
        # row that is missing one, and it is the one a stale build produces: report it here
        # rather than letting the read below answer "absent".  One note per spelling is
        # enough for a whole asset, so the loop stops at the first offending row.
        if retired_row_keys(row):
            report_retired_row(row, "representations(%d)" % int(node), facade=facade)
            break
    default = default_representation(facade, node)
    if default and not any(_same_representation(row, default) for row in out):
        out.append(default)
    # No ``index`` is invented here.  A row used to be stamped with its list position
    # under that key, which after the order flip reads as "the LOD number" and is not:
    # the mesh row is in the list too, and the ladder slot has a name of its own now.
    # :func:`fill_lod_indices` publishes ``lod_index``, derived from ``lod_error``.
    return fill_lod_indices(out)


def missing_representation_keys(item: Any) -> List[str]:
    """Names from :data:`REPRESENTATION_KEYS` a reply does not carry."""
    if not isinstance(item, dict):
        return list(REPRESENTATION_KEYS)
    return [key for key in REPRESENTATION_KEYS if key not in item]


def representation_space(item: Any) -> str:
    """The documented representation space of a representation row, "" when unknown.

    "" answers two different questions and the note lane tells them apart: a row that says nothing
    about its space is *unstated*, and a row that names a space this build retired is *refused*.
    The second is not silently translated, because the value decides which transform the renderer
    applies.
    """
    if not isinstance(item, dict):
        return ""
    value = str(first_of(item, ("space",), "") or "")
    current = RETIRED_ROW_VALUES.get("space", {}).get(value)
    if current is not None:
        boundary_shape_note(
            "NAMING 2.B: a representation row names the retired space '%s'; this build spells it "
            "'%s', and this seam reports no space rather than substitute a transform"
            % (value, current))
        return ""
    return value


def _same_representation(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
    """Compare two rows on their identity fields, ignoring extra metadata."""
    if left is right:
        return True
    for key in ("node", "representation_index", "kind"):
        if key in left and key in right and left[key] != right[key]:
            return False
    return all(key in left and key in right
               for key in ("node", "representation_index"))


def _ascii_line(value: Any) -> str:
    text = str(value)
    try:
        text.encode("ascii")
    except UnicodeEncodeError:
        text = text.encode("ascii", "replace").decode("ascii")
    return " ".join(text.split())


def first_of(mapping: Dict[str, Any], names: Sequence[str], default: Any = None) -> Any:
    """Read the first present key out of ``mapping``."""
    for name in names:
        if name in mapping:
            return mapping[name]
    return default


# ---------------------------------------------------------------------------
# the empty representation state
# ---------------------------------------------------------------------------

#: The container's own "this slot names nothing" marker, spelled ``K_INVALID_INDEX`` in dev6's
#: ``atreeviewer.core.container`` (line 48) and documented in docs/FORMAT.md section 2.  It is
#: written here rather than imported because no module under ``atreeviewer/ui`` imports
#: numpy at module scope (the rule :func:`_plain_list` states), and ``core.container`` is a
#: numpy module.  A single value, not a table: the header offsets this build needs are dev6's
#: ``HEADER_FIELD_OFFSETS`` and are never restated in this file.
_K_INVALID_INDEX = 0xFFFFFFFF


def representation_slot(value: Any) -> Optional[int]:
    """The representation a caller named, or ``None`` when it named none.

    Format 5 retires the ``-1`` this module used to keep for "the node has no representation".
    The number is a legal Python index, so one reader that forgets to test it lands on the
    last row of the table -- which is why :meth:`atreeviewer.cli.controller.HeadlessController.chosen_representation`
    answers ``None`` from the session side and why the ``nodes`` reply publishes
    ``"chosen": null``.  Every representation seam here answers ``Optional[int]`` for the
    same reason: an index, or ``None``.

    Absent, unparsable, negative and the container's unsigned marker all read as ``None``,
    so a door that still answers the retired ``-1`` reaches the view as the typed empty
    state instead of as an index.  A range test needs the table length, so a caller that has
    it still applies it (:func:`_representation_at`); this only decides "named vs. not".
    """
    if value is None:
        return None
    number = _stated_int(value)
    if number is None or number < 0 or number >= _K_INVALID_INDEX:
        return None
    return number


def _representation_at(value: Any, total: Optional[int]) -> Optional[int]:
    """One ``rep_index`` cell as a slot: named, inside the table, and not the marker."""
    slot = representation_slot(value)
    if slot is None:
        return None
    if total is not None and slot >= total:
        return None
    return slot


#: The single number this module still writes to mean "this row has no representation".
#: It is *not* the typed empty state -- :func:`representation_slot` answers that as ``None``, and
#: every seam in the module uses it.  This value exists only because two int-typed hierarchy
#: columns are rebuilt eagerly by another owner's model: ``hierarchy_outline.py:388`` runs
#: ``[int(v) for v in (bundle.get("rep_index") or [])]`` before it ever reaches a row, ``:393``
#: does the same to ``material``, and :meth:`HierarchyOutlineModel.representation_ref` re-reads the
#: column with a bare ``int(...)`` at ``:896``.  Measured on the merged tree: a bundle that carries
#: ``None`` in either column raises ``TypeError: int() argument must be ... not 'NoneType'`` out of
#: ``set_bundle``, which is a crash in the view rather than a refusal.  The eager comprehension is
#: the whole obstacle -- the per-row reads at ``:407`` and ``:430`` already tolerate a row the
#: column does not answer for -- so one dev1 change (a ``None``-tolerant comprehension in those two
#: lines) lets this constant and both adapters below be deleted, and nothing else in the module
#: has to be found again.
_BUNDLE_ABSENT_CELL = -1


def _bundle_cell(slot: Optional[int]) -> int:
    """One cell of an int-typed bundle column: the slot, or the absent marker above."""
    return _BUNDLE_ABSENT_CELL if slot is None else int(slot)


#: The marker for "this row has no row in front of it", in the two columns that carry *row
#: addresses* rather than representation slots (``parent`` and ``row_of``).  Kept apart from
#: :data:`_BUNDLE_ABSENT_CELL` on purpose: a representation index is an identity the view asks the
#: session to draw, while a row address is a position in the model's own arrays, and the outline
#: reads the second one as a range question at ``hierarchy_outline.py:353`` (``parent < 0`` is the
#: root), ``:410``, ``:659`` and ``:913-918``.  Those reads are written for the marker, so the
#: column is not the defect the representation columns are; the literal is named here so the module
#: holds two documented markers instead of five unexplained sentinels in three call sites.
_ABSENT_ROW = -1


def _representation_column(slot: Optional[int]) -> int:
    """The bundle's ``rep_index`` cell for one row, in the only shape the outline reads today.

    Deliberately thin over :func:`_bundle_cell` so the column keeps its own name at the call site:
    ``rep_index`` is B28's successor and the relay that forces the int is
    ``hierarchy_outline.py:388``/``:896``, which is a different line from the material one.
    """
    return _bundle_cell(slot)


def _material_column(slot: Optional[int]) -> int:
    """The bundle's ``material`` cell for one row, ints for the same reason as above.

    ``_compose_text`` rebuilds ``material`` at ``hierarchy_outline.py:393`` and paints
    ``material < 0`` as "no material known" at ``:431``, so the empty state cannot be a ``None``
    there either until that read is ``None`` tolerant.  Same shape as
    :func:`_representation_column`, different column and different relay line.
    """
    return _bundle_cell(slot)


def _representation_total(resource: Any) -> Optional[int]:
    """How many rows the representation table has, asked through the reader's own door.

    ``AtreeResource.representations`` is a *method* (``representations(node)``), not the
    table, so reading ``.shape`` off it answered nothing and the count came out ``0``.  Every
    live index then looked out of range and the bundle wrote the empty sentinel on all of
    them -- the bug this door closes.  The names that answer are ``representation_count()``
    and the ``representation_rows`` array.  ``None`` means the reader would not say, and the
    caller then keeps the marker test instead of rejecting live indices against a guess.
    """
    counter = getattr(resource, "representation_count", None)
    if callable(counter):
        try:
            total = int(counter())
        except Exception:
            total = 0
        if total > 0:
            return total
    table = getattr(resource, "representation_rows", None)
    try:
        total = int(table.shape[0])
    except Exception:
        return None
    return total if total > 0 else None


# ---------------------------------------------------------------------------
# hierarchy bundle (CONTRACT.md ruling 10.36)
# ---------------------------------------------------------------------------

#: Every key :func:`hierarchy_bundle` answers with.  The outline may not paint a value it
#: cannot name from this list, so a degraded bundle keeps every key and empties the values
#: instead of dropping them: a view then disables that column rather than guessing.
#:
#: One column is not a typed-empty list: ``rep_index`` carries an int per row, because the
#: outline rebuilds it with ``int(v)``.  :func:`_representation_column` owns that exception
#: and the relay note that lifts it.
HIERARCHY_BUNDLE_KEYS = (
    "source",
    "note",
    "rows",
    "node",
    "row_of",
    "parent",
    "depth",
    "children",
    "leaf",
    "subtree_size",
    "mip",
    "mip_source",
    "rep_kind",
    "rep_index",
    "reps_own",
    "triangles_own",
    "triangles_subtree",
    "voxels_own",
    "elements_own",
    "material",
    "material_count",
    "material_names",
    "bounds_min",
    "bounds_max",
)


def _plain_list(value: Any) -> List[Any]:
    """A numpy array, list, tuple or scalar as a plain python list.

    No module under ``atreeviewer/ui`` imports numpy at module scope -- the one
    exception is a function local read inside
    :meth:`~atreeviewer.ui.facade.FallbackOrbitCamera.view_matrix`, which answers
    ``None`` when the import fails -- and this bundle is the place the row arrays
    have to cross into the view, so the conversion goes through the array's own
    ``tolist``: one C level call per column, never a per element read.
    """
    if value is None:
        return []
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        try:
            return list(tolist())
        except Exception:
            return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def derived_mips(rows: int, children: Sequence[Any]) -> List[int]:
    """Subtree heights: ``0`` at a leaf, ``1 + max(children)`` above it.

    This is docs/FORMAT.md section 2's definition of ``mip_level`` recomputed from the tree
    the bundle already carries, so it needs no node table.  Row order is pre-order, which
    puts every child at a larger row index than its parent, so one reverse pass is post-order.
    """
    out: List[int] = [0] * rows
    for row in range(rows - 1, -1, -1):
        best = -1
        for child in children[row] if row < len(children) else ():
            index = int(child)
            if 0 <= index < rows and out[index] > best:
                best = out[index]
        out[row] = 0 if best < 0 else best + 1
    return out


def mips_agree(mips: Sequence[int], rows: int, children: Sequence[Any]) -> bool:
    """Whether a node table's ``mip_level`` column describes the tree beside it.

    A column can be present and still mean nothing.  A reader whose dtype declares
    ``mip_level`` without filling it answers ``0`` for every node, which would collapse the
    whole outline onto one band, and the UI's stand-in reports a depth rather than a height.
    So the column is trusted only where it satisfies the format's own rule, and the tree wins
    otherwise.
    """
    for row in range(rows):
        own = int(mips[row])
        if own < 0:
            return False
        kids = [int(c) for c in (children[row] if row < len(children) else ())
                if 0 <= int(c) < rows]
        if not kids:
            if own != 0:
                return False
        elif own < 1 or any(int(mips[c]) >= own for c in kids):
            return False
    return True


def _fill_bundle_mips(bundle: Dict[str, Any], nodes: Any = None) -> None:
    """Give a finished bundle its row-indexed ``mip`` column, from the table if it agrees."""
    rows = int(bundle.get("rows") or 0)
    children = list(bundle.get("children") or [])
    if rows <= 0:
        bundle["mip"] = []
        bundle["mip_source"] = "none"
        return
    order = list(bundle.get("node") or [])
    column: Optional[List[int]] = None
    if nodes is not None and len(order) == rows:
        try:
            values = _plain_list(nodes["mip_level"][order])
        except Exception:
            values = []
        if len(values) == rows:
            column = [int(v) for v in values]
    if column is not None and mips_agree(column, rows, children):
        bundle["mip"] = column
        bundle["mip_source"] = "column"
    else:
        bundle["mip"] = derived_mips(rows, children)
        bundle["mip_source"] = "tree"


def _empty_bundle(source: str = "none", note: str = "") -> Dict[str, Any]:
    bundle: Dict[str, Any] = {key: [] for key in HIERARCHY_BUNDLE_KEYS}
    bundle["source"] = source
    bundle["note"] = note
    bundle["rows"] = 0
    return bundle


def _append_bundle_note(bundle: Dict[str, Any], text: str) -> None:
    """Add one disclosure sentence to a bundle's note without erasing what is already there.

    A bundle is built in stages, and each stage can fail on its own: the projection can be
    short a column and the node table can be missing its bounds. Written as an assignment,
    the later failure replaces the earlier one, so the outline reports one hole where the
    bundle has two. Every stage that discloses something goes through here instead.
    """
    before = str(bundle.get("note") or "").strip()
    line = _ascii_line(text)
    if not line:
        return
    if line in before:
        return
    bundle["note"] = "%s; %s" % (before, line) if before else line


def _representation_table(resource: Any) -> Any:
    """The representation array, or ``None`` when this reader has no array to hand out.

    ``AtreeResource`` names the array ``representation_rows`` and keeps ``representations``
    for the per node *method* (``representations(node)``, docs/FORMAT.md section 9.5), so a
    caller that reaches for ``representations`` gets a bound method and every read off it
    raises.  A structured array is recognised by its ``dtype``, which a method does not have.
    """
    for name in ("representation_rows", "representations"):
        value = getattr(resource, name, None)
        if getattr(value, "dtype", None) is not None and getattr(value, "shape", None) is not None:
            return value
    return None


def _bundle_materials(projection: Any, resource: Any, rows: int,
                     representation_total: Optional[int]) -> Tuple[List[int], List[int], List[str]]:
    """First material index and material range count per row, plus the asset's names.

    The gather runs on the arrays dev1 already built, so a material chip per row costs no
    per node Python call.  A row whose representation names nothing outside the tables reads
    the empty state, which the delegate paints as "no material known" rather than as material
    zero.  The column is ints because ``_compose_text`` rebuilds it with ``int(v)`` -- the same
    blocker :func:`_representation_column` documents for ``rep_index``.
    """
    names = [str(name) for name in _plain_list(getattr(resource, "material_names", None))]
    table = _representation_table(resource)
    ranges = getattr(resource, "material_ranges", None)
    rep = getattr(projection, "rep_index", None)
    if table is None or ranges is None or rep is None or rows <= 0:
        return [_material_column(None)] * rows, [0] * rows, names
    try:
        range_total = int(ranges.shape[0])
        table_total = int(table.shape[0])
        limit = min(representation_total or table_total, table_total)
        safe = rep.clip(0, max(0, limit - 1))
        first = table["first_material_range"][safe]
        count = table["num_material_ranges"][safe]
        picks = first.clip(0, max(0, range_total - 1))
        ids = _plain_list(ranges["material_index"][picks])
        firsts = _plain_list(first)
        counts = _plain_list(count)
        owned = _plain_list(rep)
    except Exception:
        return [_material_column(None)] * rows, [0] * rows, names
    indices: List[int] = []
    tallies: List[int] = []
    for row in range(rows):
        try:
            has_representation = _representation_at(owned[row], limit) is not None
            has_range = bool(has_representation and int(counts[row]) > 0 and int(firsts[row]) < range_total)
        except Exception:
            has_range = False
        value = int(ids[row]) if has_range and row < len(ids) else None
        if names and value is not None and value >= len(names):
            value = None
        indices.append(_material_column(value))
        tallies.append(int(counts[row]) if has_range else 0)
    return indices, tallies, names


def _bundle_from_projection(projection: Any, resource: Any) -> Optional[Dict[str, Any]]:
    """Row lists straight off dev1's ``HierarchyProjection``, or None when it is unusable."""
    if projection is None:
        return None
    try:
        rows = int(getattr(projection, "row_count", 0) or 0)
    except Exception:
        return None
    if rows <= 0:
        return None
    node_at_row = _plain_list(getattr(projection, "node_at_row", None))
    parent_row = _plain_list(getattr(projection, "parent_row", None))
    depth = _plain_list(getattr(projection, "depth", None))
    leaf = _plain_list(getattr(projection, "leaf", None))
    subtree_size = _plain_list(getattr(projection, "subtree_size", None))
    indptr = _plain_list(getattr(projection, "child_indptr", None))
    child_rows = _plain_list(getattr(projection, "child_rows", None))
    rep_index = _plain_list(getattr(projection, "rep_index", None))
    if len(node_at_row) != rows or len(parent_row) != rows or len(indptr) < rows + 1:
        return None

    representation_total = _representation_total(resource)

    bundle = _empty_bundle("projection")
    bundle["rows"] = rows
    bundle["node"] = [int(v) for v in node_at_row]
    bundle["parent"] = [int(v) if int(v) < rows else _ABSENT_ROW for v in parent_row]
    bundle["depth"] = [int(v) for v in depth[:rows]] + [0] * max(0, rows - len(depth))
    bundle["leaf"] = [bool(v) for v in leaf[:rows]] + [True] * max(0, rows - len(leaf))
    bundle["subtree_size"] = [int(v) for v in subtree_size[:rows]] + [1] * max(0, rows - len(subtree_size))
    # The three columns above are padded because the outline indexes one value per row and
    # would otherwise misalign every badge. Padding is a shape requirement, not an answer:
    # depth 0 says "root", leaf True says "no children", subtree_size 1 says "one node per
    # subtree", and all three are wrong for a reader that simply did not fill the column.
    # So the shortfall is named, the way the empty representation state is named by
    # :func:`representation_slot` rather than by a number the reader has to remember.
    short = [name for name, column in (("depth", depth), ("leaf", leaf),
                                       ("subtree_size", subtree_size))
             if len(column) < rows]
    if short:
        shortfall = "%d of %d rows padded: the projection answered no %s column" % (
            max(rows - len(depth), rows - len(leaf), rows - len(subtree_size)),
            rows, ", ".join(short))
        _append_bundle_note(bundle, shortfall)
    kids: List[List[int]] = []
    for row in range(rows):
        start = int(indptr[row])
        stop = int(indptr[row + 1])
        kids.append([int(v) for v in child_rows[start:stop] if int(v) < rows])
    bundle["children"] = kids
    row_of = [_ABSENT_ROW] * (max(bundle["node"]) + 1 if bundle["node"] else 0)
    for row, node in enumerate(bundle["node"]):
        row_of[node] = row
    bundle["row_of"] = row_of
    bundle["rep_index"] = [
        _representation_column(_representation_at(v, representation_total))
        for v in rep_index[:rows]
    ] + [_representation_column(None)] * max(0, rows - len(rep_index))
    naming = getattr(projection, "rep_kind_name", None)
    kinds: List[Optional[str]] = []
    for row in range(rows):
        kind = None
        # A kind is only published for a row that names a representation.  The delegate
        # prints the badge text off ``rep_kind`` and the number off ``rep_index``, so a kind
        # beside an empty row reaches the user as "vox -1" -- the sentinel, spelled out in
        # the tree.  Without the kind the same row falls to the "none" badge, which is the
        # asset's answer rather than the viewer's placeholder.
        named = (row < len(rep_index)
                 and _representation_at(rep_index[row], representation_total) is not None)
        if callable(naming) and named:
            try:
                kind = naming(row)
            except Exception:
                kind = None
        kinds.append(None if kind is None else str(kind))
    bundle["rep_kind"] = kinds
    for key in ("reps_own", "triangles_own", "triangles_subtree", "voxels_own", "elements_own"):
        bundle[key] = [int(v) for v in _plain_list(getattr(projection, key, None))[:rows]]
    indices, tallies, names = _bundle_materials(projection, resource, rows, representation_total)
    bundle["material"] = indices
    bundle["material_count"] = tallies
    bundle["material_names"] = names
    nodes_arr = getattr(resource, "nodes", None)
    order = getattr(projection, "node_at_row", None)
    if nodes_arr is not None and order is not None:
        try:
            bundle["bounds_min"] = [list(v) for v in _plain_list(nodes_arr["bounds_min"][order])]
            bundle["bounds_max"] = [list(v) for v in _plain_list(nodes_arr["bounds_max"][order])]
        except Exception:
            _append_bundle_note(
                bundle,
                "the node table has no bounds columns, so the outline cannot fly the camera to one row")
    # Its own block, not the bounds one: a table without a mip column must not also cost the
    # outline its bounds, and the note above is pinned to that one failure.
    _fill_bundle_mips(bundle, nodes_arr)
    return bundle


def _swept_default(target: Any, node: int,
                   reps: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The representation the controller says this node shows, read through its door.

    Section 9.5 gives ``AtreeResource.default_representation`` the only copy of the
    viewer heuristic and forbids a second one, so the sweep asks the boundary rather
    than ordering the node's own rows by kind.  A row the controller marks ``default``
    counts as that answer; anything else leaves the row unknown, which the outline
    paints without a badge instead of with a badge it invented.
    """
    found = facade_value(target, ("default_representation",), int(node))
    if isinstance(found, dict):
        report_retired_row(found, "default_representation(%d)" % int(node), facade=target)
        return found
    if found is not None:
        boundary_shape_note(
            "CONTRACT 10.1: default_representation(%d) returned %s, not a dict"
            % (int(node), type(found).__name__), facade=target)
    for rep in reps:
        if rep.get("default") or rep.get("selected"):
            report_retired_row(rep, "the swept representation rows", facade=target)
            return rep
    return None


def _bundle_from_rows(facade: Any) -> Dict[str, Any]:
    """Degraded bundle: one ``node_info`` per node, for a facade with no bulk door.

    This is the shape ``FakeController`` answers with, and the shape a reader without
    ``hierarchy_projection`` lands on.  It is deliberately loud: :func:`hierarchy_bundle`
    reports the sweep in ``note`` so a test and the status line can both see that the row
    data came from the slow path rather than from dev1's batch arrays.
    """
    target = facade if facade is not None else None
    if target is None:
        return _empty_bundle("none", "no facade to read the hierarchy from")
    try:
        ids = [int(n) for n in _plain_list(facade_call(target, ("node_ids",)) or [])]
    except Exception as exc:
        return _empty_bundle("none", "node_ids refused (%s)" % type(exc).__name__)
    if not ids:
        return _empty_bundle("none", "the session reports no nodes")
    infos: Dict[int, Dict[str, Any]] = {}
    for node in ids:
        try:
            infos[node] = dict(facade_call(target, ("node_info", "node_row"), node) or {})
        except Exception:
            infos[node] = {}
    parent_of: Dict[int, int] = {}
    for node, info in infos.items():
        # Once per sweep, not once per node: the retired spelling is a property of the
        # build on the other side of the seam, and naming it once is enough to say so.
        if retired_row_keys(info):
            report_retired_row(info, "node_info(%d)" % node, facade=target)
            break
    for node, info in infos.items():
        for child in _child_ids(info):
            if child in infos:
                parent_of[child] = node
    roots = [node for node in sorted(infos) if node not in parent_of]
    order: List[int] = []
    seen: set = set()
    stack = list(reversed(roots))
    while stack and len(order) <= len(infos):
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        order.append(node)
        kids = sorted(child for child in _child_ids(infos.get(node, {})) if child in infos and child not in seen)
        stack.extend(reversed(kids))
    for node in sorted(infos):
        if node not in seen:
            order.append(node)
            seen.add(node)
    rows = len(order)
    bundle = _empty_bundle("rows")
    bundle["rows"] = rows
    bundle["note"] = (
        "the hierarchy came from %d node_info calls because this reader has no "
        "hierarchy_projection" % rows
    )
    bundle["node"] = list(order)
    index_of = {node: row for row, node in enumerate(order)}
    bundle["row_of"] = [index_of.get(node, _ABSENT_ROW) for node in range(max(order) + 1 if order else 0)]
    parents: List[int] = []
    depths: List[int] = []
    children: List[List[int]] = []
    leaf: List[bool] = []
    kinds: List[Optional[str]] = []
    representations: List[int] = []
    own_counts: List[int] = []
    tri_counts: List[int] = []
    vox_counts: List[int] = []
    elem_counts: List[int] = []
    materials: List[int] = []
    material_counts: List[int] = []
    lows: List[Any] = []
    highs: List[Any] = []
    for node in order:
        info = infos.get(node, {})
        father = parent_of.get(node)
        parents.append(index_of[father] if father is not None else _ABSENT_ROW)
        depth = 0
        walk = father
        while walk is not None and depth < rows:
            depth += 1
            walk = parent_of.get(walk)
        depths.append(depth)
        kids = [index_of[c] for c in sorted(_child_ids(info)) if c in index_of]
        children.append(kids)
        # Ruling 10.36 keeps the loud note with the sweep: a node whose representations
        # crossed as sequences (CONTRACT.md section 10.1) loses its badge, and the reason
        # has to reach ``boundary_shape_note`` rather than leaving the column blank.  The
        # rows are still dropped, never guessed at (section 10.2).  Every refusing node
        # gets its own line now: the lane is a bounded list, so a sweep over a whole asset
        # reports which nodes failed rather than only the last one, and each sentence
        # names its node, so the dedup inside the lane cannot collapse two of them.
        raw = list(info.get("representations") or ())
        reps = [rep for rep in raw if isinstance(rep, dict)]
        if raw and not reps:
            boundary_shape_note(
                "CONTRACT 10.1: node %d reported %d %s representations, not dicts"
                % (node, len(raw), type(raw[0]).__name__), facade=target)
        own = _as_int(first_of(info, ("representation_count",), len(reps)), len(reps))
        leaf_value = bool(first_of(info, ("leaf", "is_leaf"), not kids))
        leaf.append(leaf_value)
        own_counts.append(own)
        chosen = representation_slot(info.get("chosen"))
        default = None
        for rep in reps:
            if chosen is not None and representation_slot(rep.get("representation_index")) == chosen:
                default = rep
                break
        if default is None:
            default = _swept_default(target, node, reps)
        stated_kind = default.get("kind") if default else None
        # ``None`` is the empty state here, not the string "None": the delegate tests the
        # kind against "voxel"/"mesh" and a spelled-out None would take the badge of a row
        # that named no kind at all.
        kinds.append(str(stated_kind) if stated_kind else None)
        representations.append(_representation_column(representation_slot(
            None if default is None else default.get("representation_index"))))
        tri_counts.append(_as_int(default.get("triangles"), 0) if default else 0)
        vox_counts.append(_as_int(default.get("voxels"), 0) if default else 0)
        elem_counts.append(tri_counts[-1] + vox_counts[-1])
        # A source index is not a material index, so the sweep only takes a material the
        # session actually names; otherwise the delegate says "unknown" rather than
        # painting a chip that means something else than the projection path's chip.
        materials.append(_material_column(
            _positive(first_of(info, ("material", "material_index"), None))))
        material_counts.append(0)
        bounds = info.get("bounds")
        if isinstance(bounds, (list, tuple)) and len(bounds) == 2:
            lows.append([float(v) for v in _plain_list(bounds[0])])
            highs.append([float(v) for v in _plain_list(bounds[1])])
        else:
            lows.append([])
            highs.append([])
    bundle["parent"] = parents
    bundle["depth"] = depths
    bundle["children"] = children
    bundle["leaf"] = leaf
    # Subtree sizes and subtree rollups are derived here rather than read: a session without
    # a projection does not have to answer either question per node, and the sweep already
    # holds the whole tree.  Row order is pre-order, so one reverse pass is post-order.
    subtree_sizes: List[int] = [0] * rows
    subtree_tris: List[int] = [0] * rows
    mips: List[int] = [0] * rows
    for row in range(rows - 1, -1, -1):
        total = 1
        tri = tri_counts[row]
        best = -1
        for child in children[row]:
            if 0 <= child < rows:
                total += subtree_sizes[child]
                tri += subtree_tris[child]
                if mips[child] > best:
                    best = mips[child]
        subtree_sizes[row] = total
        subtree_tris[row] = tri
        mips[row] = 0 if best < 0 else best + 1
    bundle["subtree_size"] = subtree_sizes
    # Derived from the tree the sweep just collected, not from a ``mip_level`` answer: a
    # session can report a column that is present and meaningless, and the heights are what
    # the outline's bands mean.  The sweep's note has to say so as well.
    bundle["mip"] = mips
    bundle["mip_source"] = "tree"
    bundle["note"] += ", and the mip bands come from the tree rather than from a node row"
    bundle["rep_kind"] = kinds
    bundle["rep_index"] = representations
    bundle["reps_own"] = own_counts
    bundle["triangles_own"] = tri_counts
    bundle["triangles_subtree"] = subtree_tris
    bundle["voxels_own"] = vox_counts
    bundle["elements_own"] = elem_counts
    bundle["material"] = materials
    bundle["material_count"] = material_counts
    bundle["material_names"] = [
        str(first_of(m, ("name", "material"), ""))
        for m in (_plain_list(facade_call(target, ("materials",)) or []))
    ]
    bundle["bounds_min"] = lows
    bundle["bounds_max"] = highs
    return bundle


def hierarchy_bundle(facade: Any) -> Dict[str, Any]:
    """The whole tree as row indexed lists, from one call (ruling 10.36).

    CONTRACT.md 10.32 retires the graph, and the reason it was slow is the reason this
    exists: a view that paints one row per node may not sweep the tree through
    ``node_info`` (88 to 95 ms for the 2361 rows of tier A, and 332 ms once wrapped in
    scene building, phase 15).  dev1's ``HierarchyProjection`` answers the same questions
    in about 0.8 ms, so this reads it when the session exposes it and converts every
    column once, through ``tolist``, into the plain lists the model stores.

    When there is no projection to read -- a stand-in controller, a reader without the
    door -- the function falls back to the per node sweep and *says so* in ``note``,
    because a silently slow path is the defect this ruling is about.  Every key of
    :data:`HIERARCHY_BUNDLE_KEYS` is present on every answer.
    """
    target = controller_target(facade)
    resource = getattr(target, "resource", None) if target is not None else None
    getter = getattr(resource, "hierarchy_projection", None)
    if callable(getter):
        try:
            projection = getter()
        except Exception:
            projection = None
        bundle = _bundle_from_projection(projection, resource)
        if bundle is not None:
            return bundle
    return _bundle_from_rows(target if target is not None else facade)


def _session_door(facade: Any, names: Sequence[str], args: Sequence[Any] = (),
                  kwargs: Optional[Dict[str, Any]] = None) -> Tuple[Any, str]:
    """Call the first named door the session has, and keep the refusal.

    Ruling 10.42 keeps the controller as the only owner of what is drawn, so a facade that
    cannot answer is a facade the outline has to disable the column for -- stated, never
    quietly allowed.
    """
    target = controller_target(facade)
    if target is None:
        return None, "no session to change the draw set on"
    refusal = ""
    for name in names:
        member = getattr(target, name, None)
        if not callable(member):
            continue
        try:
            return member(*args, **(kwargs or {})), ""
        except Exception as exc:
            refusal = "{0}: {1}".format(type(exc).__name__, exc)
    return None, refusal or "this session has no draw-set door (%s)" % "/".join(names)


def draw_state(facade: Any) -> Dict[str, Any]:
    """The session's draw set as a mapping, or ``{}`` when it publishes no door."""
    value, _refusal = _session_door(facade, ("draw_state",))
    return dict(value) if isinstance(value, dict) else {}


def drawn_node_ids(facade: Any) -> List[int]:
    """The nodes on the frame.  ``[]`` answers when nothing is drawn, which is the default."""
    value, _refusal = _session_door(facade, ("drawn_nodes", "draw_state"))
    if isinstance(value, dict):
        value = value.get("drawn") or []
    return [int(v) for v in _plain_list(value)]


def draw_nodes(facade: Any, nodes: Sequence[int], subtree: bool = False) -> Tuple[Any, str]:
    return _session_door(facade, ("draw_nodes",), (list(nodes),), {"subtree": bool(subtree)})


def undraw_nodes(facade: Any, nodes: Sequence[int], subtree: bool = False) -> Tuple[Any, str]:
    return _session_door(facade, ("undraw_nodes",), (list(nodes),), {"subtree": bool(subtree)})


def toggle_drawn_nodes(facade: Any, nodes: Sequence[int], subtree: bool = False) -> Tuple[Any, str]:
    """Flip the row toggle.  The controller decides the new state, never the view.

    This is why the door exists even though the outline already knows what it can see: a
    row that painted itself from its last-known value is how the old panel came to disagree
    with the frame.
    """
    return _session_door(facade, ("toggle_drawn",), (list(nodes),), {"subtree": bool(subtree)})


def draw_all_nodes(facade: Any) -> Tuple[Any, str]:
    """The toolbar's Draw all: every node that stores geometry, each at its own level."""
    return _session_door(facade, ("draw_all",))


def clear_drawn_nodes(facade: Any) -> Tuple[Any, str]:
    """The toolbar's Clear: nothing on the frame, the selection left alone."""
    return _session_door(facade, ("undraw_nodes",), ([],), {"everything": True})


def can_control_draw(facade: Any) -> Tuple[bool, str]:
    """Whether this session has a draw door at all, and the refusal if not.

    Ruling 10.42 puts the toggle on every row, so a facade that cannot answer has to say so
    in the toolbar instead of accepting clicks that do nothing.
    """
    _value, refusal = _session_door(facade, ("drawn_nodes", "draw_state"))
    return (not refusal), refusal


def choose_representation(facade: Any, node: int, ref: Any) -> Tuple[Any, str]:
    """Ask the session to pick a representation, by representation, index or label.

    The outline's row badge is the only representation control left after the picker
    is retired (ruling 10.36), and it sends the representation rather than a list position:
    a position moves when the list does, a representation does not.  The refusal is returned
    instead of raised because a click inside a paint driven widget must not unwind.
    """
    target = controller_target(facade)
    if target is None:
        return None, "no session to choose a representation on"
    sender = getattr(target, "choose", None)
    if not callable(sender):
        return None, "this session has no choose door"
    try:
        return sender(int(node), ref), ""
    except Exception as exc:
        return None, "{0}: {1}".format(type(exc).__name__, exc)


def render_triples(facade: Any) -> Tuple[List[Tuple[int, int, str]], str]:
    """``(node, representation, kind)`` for what the session says to draw, plus a note.

    This is the seam's own reading of :meth:`ControllerBridge.render_items`, and it stands in for
    the picker-side list builder ruling
    10.36 retired: the chosen representation is the controller's state now, so the draw list is
    read back from it instead of being assembled from a second copy of the rule in the
    UI (section 10.2 forbids that copy).  Ruling 10.42 moved the answer from the selection
    to the draw set, so the list is what the user asked for and nothing else -- no filter
    for visibility is applied here because there is no visibility state left to filter.

    The note is empty on the preferred path.  It is filled when the session has no
    ``render_items`` door and the list had to be rebuilt node by node from the draw set,
    so the degraded route is visible in the status bar rather than merely slower.
    """
    target = controller_target(facade) if facade is not None else None
    if target is None:
        return [], "no session to read the draw list from"
    getter = getattr(target, "render_items", None)
    if callable(getter):
        try:
            rows = getter() or []
        except Exception as exc:
            return [], "render_items refused (%s)" % type(exc).__name__
        out: List[Tuple[int, int, str]] = []
        for row in rows:
            if isinstance(row, dict):
                node = _positive(row.get("node"))
                representation_index = representation_slot(row.get("representation_index"))
                kind = str(row.get("kind") or row.get("label") or "mesh")
            elif isinstance(row, (list, tuple)) and len(row) >= 2:
                node = _positive(row[0])
                representation_index = representation_slot(row[1])
                kind = str(row[2]) if len(row) > 2 else "mesh"
            else:
                continue
            # Both halves are ``Optional`` now: a row that names no node or no representation
            # is skipped rather than being carried through the draw list as a negative number
            # a downstream ``[-1]`` read would land on.
            if node is not None and representation_index is not None:
                out.append((node, representation_index, kind))
        return out, ""
    note = "the draw list came from the per node path because this session has no render_items door"
    nodes, _refusal = _session_door(target, ("drawn_nodes", "draw_state"))
    if isinstance(nodes, dict):
        nodes = nodes.get("drawn") or []
    if nodes is None:
        # Ruling 10.42 keeps the selection and the draw set apart, so a session with a
        # draw door that answers empty gets an empty list: nothing is on the frame.  Only
        # a session with no door at all falls back to the selected nodes, and then the
        # note says the list stands in for a draw set the session never published.
        try:
            nodes = [int(v) for v in _plain_list(facade_call(target, ("selected_nodes",)) or [])]
        except Exception:
            nodes = []
        if nodes:
            note += ", and from the selection because this session publishes no draw-set door"
    else:
        nodes = [int(v) for v in _plain_list(nodes)]
    out = []
    for node in nodes:
        rep = default_representation(target, node)
        if not isinstance(rep, dict):
            continue
        representation_index = representation_slot(rep.get("representation_index"))
        if representation_index is None:
            continue
        out.append((node, representation_index, str(rep.get("kind") or "mesh")))
    return out, note


def subtree_node_ids(facade: Any, node: int) -> List[int]:
    """``node`` and every descendant, from the session's own door.  ``[]`` when absent."""
    value, _refusal = _session_door(facade, ("subtree_of", "subtree_nodes"), (int(node),))
    if value is None:
        return []
    if isinstance(value, dict):
        value = value.get("nodes") or value.get("subtree") or []
    return [int(v) for v in _plain_list(value)]


def box_numbers(bounds: Any) -> List[float]:
    """Flatten any published bounds shape to six numbers, ``[]`` when it is not a box.

    The outliner hands the camera flight whatever the session published for a node, and
    CONTRACT.md 10.1 has seen that as a ``(2, 3)`` array, as two lists and as a flat six
    (the same value the map is written against).  Anything else is refused rather than
    guessed at, because a wrong box moves the viewport somewhere the user did not ask for.
    """
    rows = _plain_list(bounds)
    if len(rows) == 6:
        return [_as_float(value, 0.0) for value in rows]
    if len(rows) != 2:
        return []
    low = [_as_float(value, 0.0) for value in _plain_list(rows[0])]
    high = [_as_float(value, 0.0) for value in _plain_list(rows[1])]
    if len(low) != 3 or len(high) != 3:
        return []
    return low + high


def camera_frame_box(facade: Any) -> Optional[List[List[float]]]:
    """The box the session's camera currently frames, ``None`` when it cannot say.

    A flight needs a first keyframe, and only the session knows the framing constant that
    turns a ``distance`` back into a box (CONTRACT.md 9.1.2 keeps that rule with the camera),
    so this asks instead of deriving it here.  ``None`` is an ordinary answer for a session
    that has no orbit camera to read, and the viewport then frames the node at once.
    """
    target = controller_target(facade) if facade is not None else None
    getter = getattr(target, "camera_box", None)
    if not callable(getter):
        return None
    try:
        value = getter()
    except Exception:
        return None
    flat = box_numbers(value)
    if len(flat) != 6:
        return None
    return [flat[:3], flat[3:]]


def focus_camera(facade: Any, bounds: Any) -> Tuple[bool, str]:
    """Frame one box on the session's camera.  Returns ``(moved, note)``.

    The command path comes first: ``camera focus`` re-derives near and far from the box, and
    a flight that only moved the eye would clip the node it is flying to.  A session without
    that verb is served by its own camera object, which is the same instance the renderer
    reads, and the note then says the depth range did not follow.  A session with neither
    returns ``False``: the viewport still has its own camera to move, and :class:`ViewportTab`
    owns that choice rather than this door.
    """
    flat = box_numbers(bounds)
    if len(flat) != 6:
        return False, "the node has no usable bounds box"
    target = controller_target(facade) if facade is not None else None
    if target is None:
        return False, "no session to move a camera on"
    sender = getattr(target, "drive_camera", None)
    if callable(sender):
        try:
            reply = sender("focus", flat)
        except Exception as exc:
            reply = None
            note = "camera focus refused (%s)" % type(exc).__name__
        else:
            if isinstance(reply, dict) and reply.get("action") == "focus":
                return True, ""
            note = "camera focus answered without a box"
    else:
        note = "this session has no drive_camera door"
    camera = getattr(target, "camera", None)
    fitter = getattr(camera, "fit", None)
    if not callable(fitter):
        return False, note
    try:
        try:
            fitter(flat[:3], flat[3:])
        except TypeError:
            fitter([flat[:3], flat[3:]])
    except Exception as exc:
        return False, "{0}; the camera refused fit ({1})".format(note, type(exc).__name__)
    return True, "{0}; the depth range stayed on the asset".format(note)


# ---------------------------------------------------------------------------
# fallback camera
# ---------------------------------------------------------------------------

#: How much room a fitted camera leaves around the asset's bounding diagonal.  The same figure
#: ``atreeviewer.core.camera.FIT_MARGIN`` carries, repeated here because CONTRACT.md section 8 keeps
#: ``atreeviewer/ui`` from importing ``atreeviewer/core``: the two must agree, or a "fit view" frames
#: one asset at two distances depending on whether the integration layer injected a core camera.
FIT_MARGIN = 1.7


class FallbackOrbitCamera:
    """Orbit camera used when no core ``OrbitCamera`` has been injected.

    Mirrors the semantics required by CONTRACT.md section 5 and the reference
    implementation in ImprovedAOBaker: left drag orbits, middle drag pans,
    wheel dollies.  It keeps only spherical state plus a target point and
    exposes ``dirty`` so the viewport can stop rendering while idle.  The real
    core camera is preferred at integration time; both satisfy the same duck
    type (:meth:`orbit`, :meth:`pan`, :meth:`zoom`, :meth:`fit`,
    :attr:`dirty`).
    """

    def __init__(self) -> None:
        self.target: List[float] = [0.0, 0.0, 0.0]
        self.azimuth = 0.6
        self.elevation = 0.4
        self.distance = 4.0
        self.dirty = True
        self._min_distance = 0.001
        self._rotate_speed = 0.006
        self._pan_speed = 0.0035
        self._zoom_speed = 0.0015

    # ---- input ------------------------------------------------------------
    def orbit(self, dx: float, dy: float) -> None:
        self.azimuth += dx * self._rotate_speed
        self.elevation = _clamp(self.elevation + dy * self._rotate_speed,
                                -1.5533, 1.5533)
        self.dirty = True

    def pan(self, dx: float, dy: float) -> None:
        """Drag the scene with the cursor, scaled by the current distance.

        The two screen axes are derived from the state :meth:`eye` publishes rather than
        remembered beside it: ``right`` is ``forward x world_up`` and ``up`` is ``right x
        forward``, which is how ``atreeviewer.core.camera.OrbitCamera.pan`` builds the same pair,
        so the same drag moves a fallback camera and a core camera the same way.  The literals this
        method used to hold were ``(-ca, 0, sa)`` for right -- the negative of the screen axis --
        and an up vector with its horizontal half flipped to match, which left the two neither
        aligned to the screen nor perpendicular to each other: a horizontal drag pushed the asset
        against the cursor, and a diagonal drag travelled a slanted line.
        """
        sa, ca = math.sin(self.azimuth), math.cos(self.azimuth)
        se, ce = math.sin(self.elevation), math.cos(self.elevation)
        forward = (-ce * sa, -se, -ce * ca)
        right = _norm(_cross(forward, (0.0, 1.0, 0.0)))
        up = _norm(_cross(right, forward))
        k = self._pan_speed * self.distance
        self.target = [
            self.target[0] + (-dx * right[0] + dy * up[0]) * k,
            self.target[1] + (-dx * right[1] + dy * up[1]) * k,
            self.target[2] + (-dx * right[2] + dy * up[2]) * k,
        ]
        self.dirty = True

    def zoom(self, delta: float) -> None:
        self.distance = _clamp(self.distance * math.exp(-delta * self._zoom_speed),
                               self._min_distance, 1.0e7)
        self.dirty = True

    def fit(self, bounds: Sequence[Sequence[float]]) -> None:
        """Frame a ``((minx,miny,minz),(maxx,maxy,maxz))`` pair.

        The pull back distance is measured on the box's diagonal, times :data:`FIT_MARGIN`, which is
        what ``atreeviewer.core.camera.OrbitCamera.fit`` does: the longest side alone under-frames
        an asset whose extent is spread across axes -- a tree that is tall and wide meets the frame
        at its corners, not at its tallest branch -- and a fallback camera that framed tighter than
        the injected one would make "fit view" answer two different pictures depending on whether a
        core camera happened to be handed in.
        """
        if not bounds or len(bounds) < 2:
            return
        lo, hi = list(bounds[0]), list(bounds[1])
        center = [(lo[i] + hi[i]) * 0.5 for i in range(3)]
        size = [abs(hi[i] - lo[i]) for i in range(3)]
        diagonal = math.sqrt(size[0] * size[0] + size[1] * size[1] + size[2] * size[2])
        self.target = center
        self.distance = max(diagonal * FIT_MARGIN, 1.0e-3)
        self.dirty = True

    # ---- derived state ----------------------------------------------------
    def eye(self) -> Tuple[float, float, float]:
        sa, ca = math.sin(self.azimuth), math.cos(self.azimuth)
        se, ce = math.sin(self.elevation), math.cos(self.elevation)
        return (self.target[0] + self.distance * ce * sa,
                self.target[1] + self.distance * se,
                self.target[2] + self.distance * ce * ca)

    def view_matrix(self) -> Any:
        """Column-vector look-at matrix, or ``None`` without numpy."""
        try:
            import numpy as np
        except Exception:  # pragma: no cover - numpy is a hard dep in practice
            return None
        eye = self.eye()
        fwd = _norm([self.target[0] - eye[0], self.target[1] - eye[1],
                     self.target[2] - eye[2]])
        up = [0.0, 1.0, 0.0]
        if abs(_dot(fwd, up)) > 0.999:
            up = [0.0, 0.0, 1.0]
        right = _norm(_cross(fwd, up))
        true_up = _cross(right, fwd)
        m = np.eye(4, dtype=np.float32)
        m[0, 0], m[0, 1], m[0, 2] = right[0], right[1], right[2]
        m[1, 0], m[1, 1], m[1, 2] = true_up[0], true_up[1], true_up[2]
        m[2, 0], m[2, 1], m[2, 2] = -fwd[0], -fwd[1], -fwd[2]
        m[0, 3] = -_dot(right, eye)
        m[1, 3] = -_dot(true_up, eye)
        m[2, 3] = _dot(fwd, eye)
        return m

    def consume_dirty(self) -> bool:
        """Return the dirty flag and clear it."""
        value = self.dirty
        self.dirty = False
        return value


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def _as_int(value: Any, default: int = 0) -> int:
    """Coerce anything numeric-looking to int, keeping ``default`` on failure."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _stated_int(value: Any) -> Optional[int]:
    """``int(value)``, or ``None`` when nothing was stated.

    The counterpart of :func:`_as_int` for a number that has a meaning at zero: a
    substituted ``0`` and an asset's ``0`` have to stay apart, so the answer to "unreadable"
    is the same ``None`` every other unreadable field gets.
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _stated_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _positive(value: Any) -> Optional[int]:
    """Index or ``None``.

    The container stores "no instance" / "no mesh representation" as the unsigned 32 bit
    sentinel 0xFFFFFFFF (and dev1's reader hands back -1 for the same slot), so
    both have to read as absent; a raw 4294967295 in a node box is noise.
    """
    number = _as_int(value, -1)
    if number < 0 or number >= 0xFFFFFFFF:
        return None
    return number


def _dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0]]


def _norm(a):
    length = math.sqrt(_dot(a, a)) or 1.0
    return [a[0] / length, a[1] / length, a[2] / length]


# ---------------------------------------------------------------------------
# fake controller
# ---------------------------------------------------------------------------

class FakeController:
    """Deterministic stand-in for ``HeadlessController``.

    Builds a binary BVH of ``node_count`` nodes where leaves carry voxel LODs
    plus a mesh row drawn from a small shared table (format 5: leaves reuse geometry
    rows) and internal nodes carry only assembly-space voxel proxies, which
    matches the representation semantics in CONTRACT.md section 2.  Selection,
    materials, tabs and stats are all in-memory so the UI suite needs no
    renderer, no GPU and no ``.atree`` file.

    The background loading surface of CONTRACT.md section 5 is mirrored too
    (:meth:`load_async`, :meth:`wait`, :meth:`pending_load`, refused reentry
    included) on a real worker thread, so the async path is testable in-process:
    ``load_delay_s`` stretches the loading window and ``load_error`` makes the
    worker fail.  The render-switch surface of section 10.2 is mirrored as well, so a
    corner-panel or menu claim has a session to talk to in the UI suite: the names come
    from dev2's catalogs at call time and the replies carry the triple 10.67 wired here, with
    ``applied`` false because a stand-in that binds no renderer measures nothing.  This
    class stays unreachable from ``atreeviewer.app.main``.
    """

    def __init__(self, node_count: int = 21, materials: Optional[int] = 2,
                 load_delay_s: float = 0.0,
                 load_error: Optional[str] = None) -> None:
        self._path: Optional[str] = None
        self._selection: List[int] = []
        self._listeners: List[Callable[[List[int]], None]] = []
        self.load_count = 0
        self.async_load_count = 0
        self.selection_calls = 0
        #: Seconds the background worker "decodes" for, so a UI test can watch a
        #: real loading window on the event loop without a GPU or an asset file.
        self.load_delay_s = float(load_delay_s)
        #: When set, the background load reports this as its failure text.
        self.load_error = load_error
        self._pending: Optional[Dict[str, Any]] = None
        self._pending_lock = threading.Lock()
        self.nodes: Dict[int, Dict[str, Any]] = {}
        self.reps: Dict[int, List[Dict[str, Any]]] = {}
        #: Mesh rows shared across leaves, so a leaf-to-row map is many-to-few here too.
        self._mesh_rows: List[int] = []
        self._leaf_seq = 0
        #: Explicit draw choices, mirroring the controller's owner (ruling 10.42).
        self._drawn: set = set()
        #: node -> chosen representation, so the stand-in answers ``render_items`` the way
        #: dev4's controller does instead of leaving the UI to guess a default.
        self._chosen: Dict[int, int] = {}
        self.draw_calls = 0
        self._representation_seq = 0
        #: Times the viewport asked for a material push, so the frame-path door is countable.
        self.material_syncs = 0
        #: The render switches this stand-in holds, under the controller's own key names.
        #: Every value here is a *request*: the fake binds no renderer, so its replies say
        #: ``applied: false`` and the readback accessors answer what was asked for, which is
        #: the split CONTRACT.md section 10.73 makes the real controller keep as well.
        self._switch: Dict[str, str] = {
            "vertex_color_mode": "raw",
            "requested_voxel_backend": "hardware",
            "requested_voxel_granularity": switch_default("DEFAULT_VOXEL_GRANULARITY", "voxel"),
        }
        #: Per debug layer, always the owner's full name list, as ``debug_state`` is.
        self._layers: Dict[str, bool] = dict(
            (str(name), False) for name in switch_names("debug_layers", ()))
        #: The through-geometry tint switch, mirroring the controller's field.  The
        #: stand-in binds no renderer, so it records the request and nothing was ever
        #: measured -- the same 10.73 split as ``_switch`` above.
        self._selection_highlight: bool = False
        #: Times the tinted selection was (re)pushed, so a test can see the gate fire.
        self.highlight_selection_syncs = 0
        #: Times a switch verb was accepted, so a test can tell a no-op from a request.
        self.switch_calls = 0
        #: The ARP table exactly as :meth:`arp` leaves it, seeded from dev1's defaults so a
        #: panel sees the same 49 keys here as the live controller reads from the owner.
        self._arp_enabled: bool = False
        arp_module = arp_param_authority()
        try:
            self._arp_state: Dict[str, Any] = (
                dict(arp_module.defaults()) if arp_module is not None else {})
        except Exception:
            self._arp_state = {}
        self._arp_enabled = bool(self._arp_state.get("enable", False))
        #: Times an arp verb changed the table, mirroring :attr:`switch_calls`.
        self.arp_calls = 0
        self.materials_list: List[Dict[str, Any]] = []
        if node_count > 0:
            self._build_tree(node_count)
        if materials:
            self.materials_list = [self._make_material(i) for i in range(materials)]

    # ---- construction -----------------------------------------------------
    def _node_bounds(self, node: int) -> Tuple[List[float], List[float]]:
        """A deterministic box that nests with depth, so fly to bounds is testable.

        The stand-in has no geometry, but the outline's camera door needs a per node
        extent to union, and ``node_info`` reports ``bounds`` on the real controller.
        """
        depth = int(math.floor(math.log2(node + 1))) if node >= 0 else 0
        span = 1.0 / float(2 ** depth)
        return ([-span, -span, -span], [span, span, span])

    def _make_material(self, index: int) -> Dict[str, Any]:
        return {
            "index": index,
            "name": "/Tree_Fake/Materials/TwoSided_Material_{0}".format(index),
            "base_color_map": "",
            "normal_map": "",
            "alpha_clip": 0.333,
            "two_sided": index % 2 == 0,
            "model": "standard",
            "params": {},
        }

    # ---- material model and parameters ------------------------------------
    def material_models(self) -> List[Dict[str, Any]]:
        """A stand-in catalog with the shape dev1's ``PARAM_SPECS`` produces.

        Small on purpose: the UI tests need one float and one color parameter to
        exercise the widget builder, and repeating dev1's full table here would be a
        second authority that can drift.
        """
        return [
            {"name": "standard", "label": "Standard", "double_sided": None,
             "params": [
                 {"name": "roughness", "label": "Roughness", "kind": "float",
                  "default": 0.5, "min": 0.0, "max": 1.0, "step": 0.01,
                  "description": "Microsurface spread of the plain surface."},
                 {"name": "metallic", "label": "Metallic", "kind": "float",
                  "default": 0.0, "min": 0.0, "max": 1.0, "step": 0.01,
                  "description": "Metal behaviour of the plain surface."},
             ]},
            {"name": "megaplant_leaves", "label": "Megaplant Leaves", "double_sided": True,
             "params": [
                 {"name": "base_color_controls", "label": "Base Color Controls",
                  "kind": "color", "default": [1.0, 1.0, 1.0], "min": 0.0, "max": 10.0,
                  "step": 0.01,
                  "description": "Tint multiplied into the base color map."},
                 {"name": "normal_strength", "label": "Normal Strength", "kind": "float",
                  "default": 1.0, "min": 0.0, "max": 10.0, "step": 0.01,
                  "description": "How far the normal map tilts the surface."},
             ]},
        ]

    def _model_names(self) -> List[str]:
        return [str(row["name"]) for row in self.material_models()]

    def _model_params(self, model: str) -> Dict[str, Any]:
        for row in self.material_models():
            if row["name"] == model:
                return dict((spec["name"], spec["default"]) for spec in row["params"])
        return {}

    def set_material_model(self, index: int, model: str) -> Dict[str, Any]:
        material = self._material(index)
        names = self._model_names()
        if model not in names:
            raise ValueError("unknown material model {0}, expected {1}".format(
                model, " ".join(names)))
        shared = dict(material.get("params") or {})
        material["model"] = str(model)
        # A stand-in of dev1's rule: parameters the new model also has survive.
        material["params"] = {
            name: shared.get(name, default)
            for name, default in self._model_params(model).items()
        }
        return dict(material)

    def set_material_param(self, index: int, name: str, value: Any) -> Dict[str, Any]:
        material = self._material(index)
        params = dict(material.get("params") or {})
        params[str(name)] = value
        material["params"] = params
        return dict(material)

    def load_material(self, index: int, path: str) -> Dict[str, Any]:
        """Record the file and switch to its model; the stand-in parses nothing."""
        material = self._material(index)
        material["source_material"] = str(path)
        model = "megaplant_leaves" if "foliage" in str(path).lower() else material.get("model")
        if model:
            self.set_material_model(int(index), str(model))
        return dict(self._material(index))

    def autoload_materials(self, directory: str = "") -> Dict[str, Any]:
        """Stand in for the sidecar scan: pair the stub rows by their sidedness only.

        The real rule is ``MaterialTable.match_materials`` and the stand-in does not
        reproduce it -- it has no ``.T3D`` to read and no textures to resolve.  What it
        does keep is the *shape* of the reply, including the reason a row was left alone,
        so a panel test can assert that a scan refreshed the rows without depending on
        dev1's weights.
        """
        bound: List[Dict[str, Any]] = []
        unbound: List[Dict[str, Any]] = []
        for position, material in enumerate(self.materials_list):
            sided = bool(material.get("two_sided"))
            # The stub catalog carries two models, not dev1's three, so the single sided
            # rows stay where they are instead of the stand-in inventing a model its own
            # ``material_models`` would refuse.
            model = "megaplant_leaves" if sided else str(material.get("model") or "standard")
            self.set_material_model(position, model)
            row = dict(self._material(position))
            row["source_material"] = "Stub_%s.T3D" % ("Foliage" if sided else "Bark")
            self.materials_list[position] = row
            bound.append({"row": position, "candidate": position, "score": 4,
                          "file": row["source_material"], "reasons": [
                              "sidedness: stub row is double_sided=%s (+4)" % sided]})
        return {"directory": str(directory or ""), "searched": [str(directory or "")],
                "explicit": bool(directory), "found": [], "read": len(bound),
                "unreadable": [], "rule": "stub sidedness only",
                "bound": bound, "unbound_rows": unbound, "unused_candidates": [],
                "collisions": [], "contested": [], "maps_missing": [],
                "reason": "%d stub row(s) bound by sidedness" % len(bound)}

    def reset_material(self, index: int) -> Dict[str, Any]:
        """Stand in for ``MaterialTable.reset_params``: the model's defaults, re-keyed."""
        material = self._material(index)
        material["params"] = dict(self._model_params(str(material.get("model") or "standard")))
        return {"index": int(index), "name": str(material.get("name") or ""),
                "params": dict(material["params"])}

    def clear_double_sided(self, index: int) -> Dict[str, Any]:
        """Stand in for dev1's clear: the shading answer falls back to the name rule."""
        material = self._material(index)
        name = str(material.get("name") or "").lower().replace("/", "").replace("_", "")
        stands = "twosided" in name
        material["two_sided"] = stands
        return {"index": int(index), "name": str(material.get("name") or ""),
                "double_sided": None, "resolved": stands, "cleared": True}

    def sync_materials(self) -> Dict[str, Any]:
        """Record the push the viewport asks for before it draws the next frame.

        The stand-in has no GPU, so ``pushed`` reports that it holds a table and the
        count is what the UI would have handed over. :attr:`material_syncs` lets a test
        assert the door was entered once per edit rather than once per tick.
        """
        self.material_syncs += 1
        rows = len(self.materials_list)
        return {"pushed": bool(rows), "rows": rows,
                "reason": "" if rows else "no material table, load an asset first"}

    def texture_pixels(self, path: str, max_size: int = 64) -> Optional[Dict[str, Any]]:
        """A deterministic block of pixels, so a thumbnail path is testable without PIL.

        Half the square is the file name's own colour band and half is transparent, which
        is enough for the UI to prove it scaled, copied and showed what the session
        answered. ``missing`` in the name keeps the door's refusal answer reachable.
        """
        text = str(path or "").strip()
        if not text or "missing" in text.lower():
            return None
        side = max(4, min(int(max_size or 64), 64))
        tone = (sum(ord(ch) for ch in text) % 200) + 28
        row = bytearray()
        for y in range(side):
            for x in range(side):
                if x < side // 2 and y < side // 2:
                    row.extend((tone, 255 - tone, 128, 255))
                else:
                    row.extend((tone, tone, tone, 0 if (x + y) % 7 == 0 else 255))
        return {"pixels": bytes(row), "width": side, "height": side,
                "original_width": 1024, "original_height": 1024,
                "path": text.replace("\\", "/")}

    def _new_representation(self, kind: str) -> int:
        self._representation_seq += 1
        return self._representation_seq

    def _shared_mesh_row(self, leaf: int) -> int:
        """The mesh row a leaf draws, from a handful of rows shared across leaves.

        Format 5 stores one mesh row per distinct geometry, not per leaf (the real asset
        answers 618 leaves out of 3 rows, in a leaf-to-row order that is not sorted by
        row), so the stand-in recycles a small row table too.  A UI seam that assumed
        "one mesh row per node" would pass here and fail on the asset; this keeps the
        assumption from re-forming in tests.
        """
        slot = leaf % 3
        while len(self._mesh_rows) <= slot:
            self._mesh_rows.append(self._new_representation("mesh"))
        return self._mesh_rows[slot]

    def _build_tree(self, count: int) -> None:
        # A complete binary tree is filled level by level, then truncated.
        for node in range(count):
            self.nodes[node] = {
                "id": node,
                "parent": (node - 1) // 2 if node else None,
                "children": [],
                "is_leaf": True,
                "mip_level": int(math.floor(math.log2(node + 1))) if node >= 0 else 0,
                "lod_error": 0.0,
                "instance": None,
                "representations": [],
                "bounds": self._node_bounds(node),
            }
        for node in range(count):
            left = node * 2 + 1
            right = node * 2 + 2
            kids = [c for c in (left, right) if c < count]
            self.nodes[node]["children"] = kids
            self.nodes[node]["is_leaf"] = not kids
            if kids:
                # Internal BVH nodes get a coarser proxy LOD than their children.
                depth = self.nodes[node]["mip_level"]
                self.nodes[node]["lod_error"] = round(0.25 * (0.5 ** depth), 6)
                self.nodes[node]["instance"] = None
                self.reps[node] = self._voxel_reps(node, depth, leaf=False)
            else:
                depth = self.nodes[node]["mip_level"]
                self.nodes[node]["lod_error"] = round(0.25 * (0.5 ** depth), 6)
                self.nodes[node]["instance"] = node
                self.reps[node] = self._voxel_reps(node, depth, leaf=True)

    def _voxel_reps(self, node: int, depth: int, leaf: bool) -> List[Dict[str, Any]]:
        levels = max(1, 3 - (depth % 3))
        # CONTRACT.md section 2 and docs/FORMAT.md section 6: a leaf's voxel levels live
        # in the leaf's own (local) space, a BVH node's voxel proxy is pre-merged in
        # assembly space and takes no instance transform.  The UI must forward this so
        # dev2 can pick a transform.
        space = "local" if leaf else "assembly"
        out: List[Dict[str, Any]] = []
        # Fine to coarse, which is the order format 5 stores, so LOD 0 is the finest
        # proxy and the error does not fall as the ladder position rises.  The label string is
        # unchanged byte for byte; only what its integer means moved, which is the wave 2 ruling
        # on ``docs/NAMING.md`` Q9 -- that file is adjudicated and binding, and this comment is
        # where this seam records applying it.  The counter below is named ``lod_index`` because
        # A42 landed that spelling for exactly this quantity: it is a position in this node's
        # ladder, which is what the published key holds.  It is still derived independently of
        # this counter -- ``fill_lod_indices`` reads the error, not the loop -- so the fake
        # and a real
        # asset answer the same question the same way.
        #
        # The errors are the same set the old direction wrote, reversed, so a test that
        # compared magnitudes keeps comparing them.  Internal nodes are left with more
        # than one level on purpose: no shipped asset does (every internal node of all
        # four files carries exactly one), which is precisely why the coarsest-selection
        # branch of ``default_representation`` below is only ever exercised here.
        # The label literal below is the third spelling of the published label, after
        # ``core/model.py:voxel_label`` and ``cli/_fallback.py``; it is written with
        # ``str.format`` where the other two use ``%``, which is why the lockstep is pinned
        # by rendering rather than by text equality -- tests/test_refusal_surfaces.py reads
        # this function's source and compares what all three produce. The mesh label right
        # after it is deliberately shorter than the shipped pair: this double has no
        # triangle row to count, and the divergence is recorded in the retired round-6
        # refusal-surfaces record instead of being asserted as parity.
        for lod_index in range(levels):
            step = levels - lod_index
            err = round(0.25 * (0.5 ** (depth + step)), 6)
            representation_index = self._new_representation("voxel")
            out.append({
                "node": node,
                "representation_index": representation_index,
                "kind": "voxel",
                # CONTRACT.md section 10.1 freezes the row keys, is_voxel included.
                "is_voxel": True,
                "space": space,
                "lod_error": err,
                "lod_index": lod_index,
                "label": "node {0} voxel LOD {1} ({2:.4f})".format(node, lod_index, err),
            })
        if leaf:
            # Format 5 shares mesh rows across leaves, so this is a recycled row number
            # rather than a fresh one; the label stays per node because the UI names the
            # node it is showing, not the geometry table.
            representation_index = self._shared_mesh_row(self._leaf_seq)
            self._leaf_seq += 1
            out.append({
                "node": node,
                "representation_index": representation_index,
                "kind": "mesh",
                "is_voxel": False,
                "space": "local",
                "lod_error": 0.0,
                # The mesh is appended after every voxel level, so the row list is not
                # monotonic in error and this row is not an LOD.  ``None`` says so in the
                # same key the voxel rows carry a number in.
                "lod_index": None,
                "label": "node {0} mesh".format(node),
            })
        return out

    # ---- facade API -------------------------------------------------------
    def load(self, path: str) -> Dict[str, Any]:
        self._path = path
        self.load_count += 1
        return self.summary()

    # ---- background loading (mirrors dev4's load_async/wait/pending trio) --
    def load_async(self, path: str) -> Dict[str, Any]:
        """Start a worker thread, same report shape as the real controller.

        The thread changes no tree data: this stand-in already holds its nodes, and
        the point of the delay is only that the window has a loading *window* to
        stay responsive through.  A second call while one is running is refused with
        the controller's own wording, because that refusal is what the UI must show.
        """
        if not path:
            raise ValueError("load_async needs a path")
        with self._pending_lock:
            live = self._pending
            if live is not None and live["thread"].is_alive():
                raise RuntimeError(
                    "an async load of %s is still running, run 'wait' first"
                    % str(live["path"]).replace("\\", "/"))
            record: Dict[str, Any] = {
                "path": str(path),
                "state": "running",
                "error": "",
                "started": time.perf_counter(),
                "elapsed_ms": 0.0,
            }
            thread = threading.Thread(
                target=self._load_worker, args=(path, record),
                name="atreeviewer-load", daemon=True)
            record["thread"] = thread
            self._pending = record
            self.async_load_count += 1
        thread.start()
        return {
            "pending": True,
            "path": os.path.abspath(str(path)).replace("\\", "/"),
            "backend": "fake",
            "state": "running",
            "thread": thread.name,
        }

    def _load_worker(self, path: str, record: Dict[str, Any]) -> None:
        """The decode stand-in, on the worker thread (never the UI thread)."""
        record["worker_ident"] = threading.get_ident()
        if self.load_delay_s > 0:
            time.sleep(self.load_delay_s)
        if self.load_error:
            record["error"] = str(self.load_error)
            record["state"] = "failed"
            return
        record["state"] = "ready"
        record["elapsed_ms"] = round(
            (time.perf_counter() - float(record["started"])) * 1000.0, 3)

    def pending_load(self) -> Dict[str, Any]:
        """Readiness report of the load in flight, ``{}`` when there is none."""
        with self._pending_lock:
            record = self._pending
        if record is None:
            return {}
        thread = record["thread"]
        if not thread.is_alive() and record["state"] == "running":
            # The worker is gone but nobody collected it yet: same meaning as the
            # real controller's "running: false, state: ready" pair.
            record["elapsed_ms"] = round(
                (time.perf_counter() - float(record["started"])) * 1000.0, 3)
            record["state"] = "ready"
        return {
            "path": str(record["path"]).replace("\\", "/"),
            "state": str(record.get("state", "running")),
            "error": str(record.get("error", "")),
            "running": bool(thread.is_alive()),
            "thread": str(thread.name),
            "worker_ident": int(record.get("worker_ident", 0)),
        }

    def wait(self, timeout_s: Optional[float] = None) -> Dict[str, Any]:
        """Adopt a finished background load, or say why it cannot be adopted."""
        limit = 2.0 if timeout_s is None else float(timeout_s)
        if limit <= 0.0:
            raise ValueError("wait timeout must be a positive number of seconds")
        with self._pending_lock:
            record = self._pending
        if record is None:
            return {"pending": False, "ready": self._path is not None,
                    "waited_ms": 0.0, "state": "idle"}
        started = time.perf_counter()
        deadline = started + limit
        while record["thread"].is_alive() and time.perf_counter() < deadline:
            time.sleep(0.002)
        waited = round((time.perf_counter() - started) * 1000.0, 3)
        state = str(record.get("state", "running"))
        if state == "running":
            raise RuntimeError("the async load of %s is still running after %.3f s"
                               % (str(record["path"]).replace("\\", "/"), limit))
        if state == "failed":
            error = str(record.get("error", ""))
            with self._pending_lock:
                self._pending = None
            raise RuntimeError("async load failed: %s" % error)
        path = str(record["path"])
        with self._pending_lock:
            self._pending = None
        self._path = path
        data = self.summary()
        data["pending"] = False
        data["waited_ms"] = waited
        data["state"] = "ready"
        return data

    @property
    def loaded_path(self) -> Optional[str]:
        return self._path

    def node_ids(self) -> List[int]:
        return sorted(self.nodes)

    def node_info(self, node: int) -> Dict[str, Any]:
        info = self.nodes.get(node)
        if info is None:
            return {
                "id": node, "parent": None, "children": [], "is_leaf": False,
                "mip_level": 0, "lod_error": 0.0, "instance": None,
                "representations": [], "chosen": None,
            }
        out = dict(info)
        # dev4's ``node_row`` carries the full representation rows, so the stand-in does
        # too: the outline's degraded bundle reads a node row and must not need a second
        # call per node to know which kinds the node has.
        out["representations"] = [dict(row) for row in self.reps.get(node, [])]
        out["representation_count"] = len(self.reps.get(node, []))
        # ``None`` is the answer to "the user never chose one", not ``-1``: the retired
        # sentinel is a legal index and the CLI already publishes ``"chosen": null`` for the
        # same state, so the stand-in and the session now say the same thing.
        out["chosen"] = representation_slot(self._chosen.get(int(node)))
        out["drawn"] = self.is_drawn(int(node))
        return out

    def representations(self, node: int) -> List[Dict[str, Any]]:
        return list(self.reps.get(node, []))

    def default_representation(self, node: int) -> Optional[Dict[str, Any]]:
        """Which representation the viewer shows first, per CONTRACT.md section 9.5.

        Section 10.2 forbids the UI from keeping a second copy of this rule, so this
        stand-in for dev1's ``AtreeResource`` has to answer it the way the owner does,
        and the owner's three branches are the ones that differ: a branch node takes
        its *coarsest* voxel proxy, a leaf that owns a mesh takes the mesh, and only a
        meshless leaf takes the finest voxel.  None of the three branches is a list
        position any more: the v3 reading of ``rows[0]`` as "the coarsest level" is now
        the *finest* one, so the two voxel picks go through ``coarsest_voxel`` and
        ``finest_voxel`` over the published rows, and a row set that states no error at
        all is only answered when it holds a single candidate row.
        """
        rows = self.representations(int(node))
        if not rows:
            return None
        voxels = [row for row in rows if str(row.get("kind", "")) != "mesh"]
        if not bool(self.nodes.get(int(node), {}).get("is_leaf", True)):
            pick = coarsest_voxel(voxels) or sole_row(voxels) or sole_row(rows)
            return dict(pick) if pick is not None else None
        for row in rows:
            if str(row.get("kind", "")) == "mesh":
                return dict(row)
        pick = finest_voxel(voxels) or sole_row(rows)
        return dict(pick) if pick is not None else None

    def bounds(self) -> Optional[Tuple[Sequence[float], Sequence[float]]]:
        if not self.nodes:
            return None
        return ((-1.0, 0.0, -1.0), (1.0, 2.0, 1.0))

    def materials(self) -> List[Dict[str, Any]]:
        return [dict(m) for m in self.materials_list]

    def set_material_map(self, index: int, kind: str, path: str) -> Dict[str, Any]:
        material = self._material(index)
        key = "base_color_map" if kind in ("bc", "base_color", "base_color_map") else "normal_map"
        material[key] = path
        return dict(material)

    def set_alpha_clip(self, index: int, value: float) -> Dict[str, Any]:
        material = self._material(index)
        material["alpha_clip"] = float(_clamp(value, 0.0, 1.0))
        return dict(material)

    def _material(self, index: int) -> Dict[str, Any]:
        for material in self.materials_list:
            if material["index"] == index:
                return material
        raise KeyError("no material {0}".format(index))

    def add_selection_listener(self, callback: Callable[[List[int]], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def set_selection(self, nodes: Sequence[int]) -> List[int]:
        self.selection_calls += 1
        self._selection = sorted(int(n) for n in nodes)
        for listener in list(self._listeners):
            listener(list(self._selection))
        # Same gate as the controller: the tint's id carrier moves when the
        # selection does, and only while the tint is wanted.
        self._sync_highlight_selection()
        return list(self._selection)

    def selected_nodes(self) -> List[int]:
        return list(self._selection)

    # ---- the draw set (ruling 10.42, same owner shape as the controller) ----
    def subtree_of(self, node: int) -> List[int]:
        """``node`` plus every descendant, ascending."""
        out: set = set()
        stack = [int(node)]
        while stack and len(out) <= len(self.nodes):
            current = stack.pop()
            if current in out:
                continue
            out.add(current)
            stack.extend(self.nodes.get(current, {}).get("children") or [])
        return sorted(out)

    def is_drawn(self, node: int) -> bool:
        return int(node) in self._drawn

    def drawn_nodes(self) -> List[int]:
        return sorted(self._drawn)

    def root_nodes(self) -> List[int]:
        return sorted(n for n, info in self.nodes.items() if info.get("parent") is None)

    def draw_state(self) -> Dict[str, Any]:
        return {
            "drawn": self.drawn_nodes(),
            "drawn_count": len(self._drawn),
            "nodes": len(self.nodes),
        }

    def draw_nodes(self, nodes: Sequence[int], subtree: bool = False) -> Dict[str, Any]:
        self.draw_calls += 1
        targets: List[int] = []
        for node in nodes:
            targets.extend(self.subtree_of(int(node)) if subtree else [int(node)])
        self._drawn.update(int(v) for v in targets)
        return self.draw_state()

    def undraw_nodes(self, nodes: Sequence[int], subtree: bool = False,
                     everything: bool = False) -> Dict[str, Any]:
        self.draw_calls += 1
        if everything:
            self._drawn = set()
            return self.draw_state()
        targets: List[int] = []
        for node in nodes:
            targets.extend(self.subtree_of(int(node)) if subtree else [int(node)])
        for value in targets:
            self._drawn.discard(int(value))
        return self.draw_state()

    def toggle_drawn(self, nodes: Sequence[int], subtree: bool = False) -> Dict[str, Any]:
        self.draw_calls += 1
        targets: List[int] = []
        for node in nodes:
            targets.extend(self.subtree_of(int(node)) if subtree else [int(node)])
        unique = sorted(set(int(v) for v in targets))
        for value in unique:
            if value in self._drawn:
                self._drawn.discard(value)
            else:
                self._drawn.add(value)
        return self.draw_state()

    def draw_all(self) -> Dict[str, Any]:
        """Every node this double has a row for, mirroring the real verb on format 5.

        ``HeadlessController.draw_all`` names every node whose chosen row stores geometry and
        keeps the roots only as the answer for a tree that stores nothing.  Every row this double
        builds carries geometry -- it has no coarse proxy row, which is exactly the thing format 5
        puts on top of a shipped tree -- so naming the rows and naming the nodes come to the same
        list here.
        """
        targets = [node for node in sorted(self.nodes) if self.reps.get(node)]
        return self.draw_nodes(targets or self.root_nodes())

    def clear_drawn(self) -> Dict[str, Any]:
        return self.undraw_nodes([], everything=True)

    # ---- representation choice and draw list (ruling 10.36) ----------------
    def choose(self, node: int, ref: Any) -> Dict[str, Any]:
        """Pick a representation by representation, list index or label.

        Mirrors dev4's :meth:`HeadlessController.choose` closely enough for the UI to
        drive the same door on both: an unknown reference refuses, and the stored answer
        is a representation.
        """
        node = int(node)
        rows = self.reps.get(node) or []
        if not rows:
            raise KeyError("node {0} has no representation".format(node))
        match: Optional[Dict[str, Any]] = None
        if ref is None:
            match = self.default_representation(node)
        else:
            text = str(ref).strip()
            for row in rows:
                if str(row.get("label", "")) == text:
                    match = row
                    break
            if match is None and text.isdigit():
                value = int(text)
                for row in rows:
                    if representation_slot(row.get("representation_index")) == value:
                        match = row
                        break
                if match is None and 0 <= value < len(rows):
                    match = rows[value]
        if match is None:
            raise KeyError("node {0} has no representation matching {1!r}".format(node, ref))
        slot = representation_slot(match.get("representation_index"))
        if slot is None:
            # A row that names no index is not a choice.  The stale entry goes away instead
            # of being replaced by a stand-in, so the node reports the empty state.
            self._chosen.pop(int(node), None)
        else:
            self._chosen[int(node)] = slot
        return dict(match)

    def chosen_representation(self, node: int) -> Optional[int]:
        stored = representation_slot(self._chosen.get(int(node)))
        if stored is not None:
            return stored
        default = self.default_representation(int(node))
        return representation_slot(None if default is None else default.get("representation_index"))

    def render_items(self) -> List[Dict[str, Any]]:
        """The draw list: the draw set, each at its chosen representation."""
        out: List[Dict[str, Any]] = []
        for node in self.drawn_nodes():
            representation_index = self.chosen_representation(node)
            if representation_index is None:
                continue
            kind = "mesh"
            # The chosen row answers the space question, not the node: a leaf's mesh and
            # its voxel levels live in local space, an internal node's proxy is pre-merged
            # in assembly space (docs/FORMAT.md section 6).  ``render_items`` forwards it
            # so the renderer picks the transform instead of guessing one from the node
            # index.  The retired spelling of the local token is gone: the value is now
            # ``local``, which is what ``render.geometry.pack_draw_params`` accepts.
            space = ""
            for row in self.reps.get(node, []):
                if representation_slot(row.get("representation_index")) == representation_index:
                    kind = str(row.get("kind", "mesh"))
                    # Read through the same helper a caller outside this module uses, and forward
                    # what it answers with no default behind it: a row that names the retired space
                    # reports "" and records the note, exactly as ``Controller.render_items`` refuses
                    # an unrecognised token instead of leaving the identity transform in the item.
                    # Every row this double builds carries a space (see ``_voxel_reps``), so an empty
                    # answer here means a caller injected the row or the chosen index has no row.
                    report_retired_row(row, "render_items(%d)" % node)
                    space = representation_space(row)
                    break
            out.append({"node": int(node), "representation_index": int(representation_index), "kind": kind,
                        "space": space})
        return out

    # ---- render switches --------------------------------------------------
    def _accepted_switch(self, key: str, reply_key: str, value: str,
                         offered: Sequence[str]) -> Dict[str, Any]:
        """Record one accepted switch and answer with the controller's triple.

        ``applied`` is false and ``pending`` true because this stand-in binds no renderer
        instance: the request is held, nothing measured it (CONTRACT.md section 10.73).
        A test that wants the measured side uses ``HeadlessController``, which answers the
        same keys from the renderer's own report.
        """
        self._switch[key] = str(value)
        self.switch_calls += 1
        return {
            reply_key: str(value),
            "applied": False,
            "pending": True,
            "renderer": "none (FakeController)",
            "offered": list(offered),
        }

    def color_modes(self) -> List[str]:
        return switch_names("color_modes", ("raw",))

    def color_mode(self) -> str:
        return self._switch["vertex_color_mode"]

    def set_color_mode(self, mode: str) -> Dict[str, Any]:
        name = str(mode or "")
        offered = self.color_modes()
        if name not in offered:
            raise ValueError(
                "vertex_color mode must be %s, got '%s'" % (" or ".join(offered), name))
        return self._accepted_switch("vertex_color_mode", "vertex_color", name, offered)

    def voxel_backends(self) -> List[str]:
        return switch_names("voxel_backends", ("hardware",))

    def voxel_backend(self) -> str:
        """The backend the fake session holds; it never measures one."""
        return self._switch["requested_voxel_backend"]

    def set_voxel_backend(self, backend: str) -> Dict[str, Any]:
        name = str(backend or "")
        offered = self.voxel_backends()
        if name not in offered:
            raise ValueError(
                "voxel backend must be %s, got '%s'" % (" or ".join(offered), name))
        return self._accepted_switch(
            "requested_voxel_backend", "voxel_backend", name, offered)

    def voxel_granularities(self) -> List[str]:
        return switch_names("voxel_granularities", ("voxel",))

    def voxel_granularity(self) -> str:
        """The box unit the fake session holds, requested and never reported."""
        return self._switch["requested_voxel_granularity"]

    def set_voxel_granularity(self, unit: str) -> Dict[str, Any]:
        """Accept a box unit only when dev2's own predicate does (section 10.67).

        The real controller refuses a granularity the bound renderer has no member for.
        The stand-in has no renderer to probe, so it refuses the names that are not box
        units at all and reports the rest as queued -- which is what lets a UI test watch
        the corner row snap back after a rejection instead of sitting inert.
        """
        name = str(unit or "")
        known = granularity_is_offered(name)
        offered = self.voxel_granularities()
        if known is False or (known is None and name not in offered):
            raise ValueError(
                "voxel granularity must be %s, got '%s'" % (" or ".join(offered), name))
        return self._accepted_switch(
            "requested_voxel_granularity", "voxel_granularity", name, offered)

    def debug_layers(self) -> List[str]:
        """Offered overlay layers; the on/off map is :meth:`debug_state`."""
        return switch_names("debug_layers", ())

    def debug_layers_offered(self) -> List[str]:
        return self.debug_layers()

    def debug_state(self) -> Dict[str, bool]:
        """On/off for every offered layer, so the menu needs no local default."""
        return dict((str(name), bool(self._layers.get(name, False)))
                    for name in self.debug_layers())

    def set_debug_layer(self, layer: str, enabled: bool) -> Dict[str, Any]:
        name = str(layer or "")
        offered = self.debug_layers()
        if name not in offered:
            raise ValueError(
                "unknown debug layer '%s', expected: %s" % (name, " ".join(offered)))
        self._layers[name] = bool(enabled)
        self.switch_calls += 1
        return {
            "layer": name,
            "enabled": bool(enabled),
            "applied": False,
            "pending": True,
            "renderer": "none (FakeController)",
            "offered": offered,
            "state": self.debug_state(),
        }

    # ---- arp (same reply keys as HeadlessController's, SPEC 7.4) --------------
    def arp_keys(self) -> List[str]:
        """The key grammar from the owner table, empty when the table is not in the tree."""
        module = arp_param_authority()
        if module is None:
            return []
        try:
            return [str(name) for name in module.ARP_PARAM_NAMES]
        except Exception:
            return []

    def arp_state(self) -> Dict[str, Any]:
        """The recorded ARP table (the stand-in stores what it was last handed)."""
        return dict(self._arp_state)

    def arp_enabled(self) -> bool:
        return bool(self._arp_enabled)

    def arp_availability(self) -> Dict[str, Any]:
        """Why the fake cannot apply anything: no renderer is bound to it."""
        module = arp_param_authority()
        return {
            "table": module is not None,
            "keys": len(self.arp_keys()),
            "renderer": "none (FakeController)",
            "switch": False,
            "pending": False,
            "enabled": bool(self._arp_enabled),
            "gaps": [] if module is not None
            else ["the arp parameter table is not available"],
            "reason": "" if module is not None else "the arp parameter table is not available",
        }

    def arp(self, name: Any = None, value: Any = None) -> Dict[str, Any]:
        """Read or set one ARP key with dev4's reply keys and no renderer behind it.

        The gate the real controller applies is the owner table's own coercion, so a panel
        driven by this double sees the same refusals it will see live. ``applied`` is false
        and ``pending`` is false because a fake binds no renderer at all -- the same honest
        triple :meth:`set_debug_layer` reports, and not a claim that a frame took the change.
        """
        module = arp_param_authority()
        if module is None:
            if name is None:
                return {"enabled": bool(self._arp_enabled), "state": self.arp_state(),
                        "applied": False, "pending": False, "keys": [],
                        "renderer": "none (FakeController)",
                        "availability": self.arp_availability(),
                        "reason": "the arp parameter table is not available"}
            raise ValueError("the arp parameter table is not available")
        if name is None:
            return {"enabled": bool(self._arp_enabled), "state": self.arp_state(),
                    "applied": False, "pending": False,
                    "keys": self.arp_keys(),
                    "renderer": "none (FakeController)",
                    "availability": self.arp_availability(), "reason": ""}
        if not isinstance(name, str):
            # The double refuses the same way the controller does, and for the same reason:
            # ``str(name)`` let an object that merely prints a declared key reach that key.
            raise ValueError("arp keys must be text, got %s" % type(name).__name__)
        key = name
        if not module.is_known(key):
            raise ValueError("unknown arp parameter '%s'" % key)
        coerced = module.coerce(key, value)
        state = dict(self._arp_state)
        state[key] = coerced
        self._arp_state = state
        if key == "enable":
            self._arp_enabled = bool(coerced)
        self.arp_calls += 1
        return {"key": key, "value": coerced, "state": self.arp_state(),
                "enabled": bool(self._arp_enabled), "applied": False, "pending": False,
                "renderer": "none (FakeController)",
                "availability": self.arp_availability(), "reason": ""}

    def set_arp_param(self, name: str, value: Any) -> Dict[str, Any]:
        if name is None:
            raise ValueError("set_arp_param needs a key")
        return self.arp(name, value)

    def reset_arp(self, key: Optional[str] = None) -> Dict[str, Any]:
        module = arp_param_authority()
        if module is None:
            raise ValueError("the arp parameter table is not available")
        if key is not None and not isinstance(key, str):
            raise ValueError("arp reset keys must be text, got %s" % type(key).__name__)
        name = "" if key is None else key.strip().lower()
        if name in ("", "all", "*"):
            self._arp_state = dict(module.defaults())
            self._arp_enabled = bool(self._arp_state.get("enable", False))
        else:
            if not module.is_known(name):
                raise ValueError("unknown arp parameter '%s'" % name)
            self.arp(name, module.default(name))
        self.arp_calls += 1
        return {"key": name or "all", "state": self.arp_state(),
                "enabled": bool(self._arp_enabled), "applied": False, "pending": False,
                "renderer": "none (FakeController)",
                "availability": self.arp_availability(),
                "reason": "reset %s to the table default" % (name or "all")}

    # ---- selection highlight (same gate as HeadlessController's) --------------
    def _selection_highlight_wanted(self) -> bool:
        return bool(self._selection_highlight)

    def selection_highlight(self) -> bool:
        """The recorded request; the fake binds no renderer, so nothing is measured."""
        return bool(self._selection_highlight)

    def selection_highlight_state(self) -> Dict[str, Any]:
        """The owner's honest empty state: no renderer, so no records to count.

        Mirrors dev4's method name and key set; the real controller reads dev2's
        tally, this double can only say that nothing was matched or skipped.
        """
        return {"enabled": bool(self._selection_highlight),
                "records": 0, "matched": 0, "skipped": 0}

    def set_selection_highlight(self, enabled: bool) -> Dict[str, Any]:
        """Record the tint switch the way the queued render switches are recorded.

        The stand-in has no renderer to refuse it, so -- like ``set_debug_layer``
        above -- the reply says ``applied: false, pending: true`` under the owner's
        key names.
        """
        self._selection_highlight = bool(enabled)
        self.switch_calls += 1
        if self._selection_highlight:
            self.highlight_selection_syncs += 1
        return {
            "enabled": bool(enabled),
            "applied": False,
            "pending": True,
            "selection": bool(enabled),
            "renderer": "none (FakeController)",
            "state": self.selection_highlight_state(),
        }

    def _sync_highlight_selection(self) -> None:
        if self._selection_highlight_wanted():
            self.highlight_selection_syncs += 1

    def stats(self) -> Dict[str, Any]:
        return {
            "path": self._path or "",
            "nodes": len(self.nodes),
            "leaf_nodes": sum(1 for n in self.nodes.values() if n["is_leaf"]),
            "representations": self._representation_seq,
            "materials": len(self.materials_list),
            "selected": len(self._selection),
            "drawn": self.drawn_nodes(),
            "drawn_count": len(self._drawn),
            "selection_highlight": bool(self._selection_highlight),
        }

    def summary(self) -> Dict[str, Any]:
        # The stand-in pretends to have loaded a shipped asset, and the shipped
        # assets are format 5; the number is what the about/status surfaces echo.
        return {"format_version": 5, "container_version": 2, **self.stats()}


class FakeRenderer:
    """Renderer double: counts frames and returns a monotonically rising ms.

    The UI only needs ``render() -> float``, ``resize``, ``set_channel`` and
    ``dispose`` from dev2's ``ViewerRenderer``; the idle logic in the viewport is
    verified by watching :attr:`render_count`.
    """

    def __init__(self, frame_ms: float = 4.0) -> None:
        self.render_count = 0
        self.dispose_count = 0
        self.resize_count = 0
        self.channels: List[str] = []
        self.items: List[Any] = []
        self._frame_ms = frame_ms
        self.disposed = False

    def set_items(self, items: Sequence[Any]) -> None:
        self.items = list(items)

    def set_camera(self, view: Any, proj: Any, eye: Any) -> None:
        self.camera_seen = True

    def set_channel(self, name: str) -> None:
        self.channels.append(name)

    def set_materials(self, table: Any) -> None:
        self.materials_seen = True

    def render(self) -> float:
        self.render_count += 1
        self._frame_ms += 0.5
        return self._frame_ms

    def last_frame_ms(self) -> float:
        return self._frame_ms

    def resize(self, width: int, height: int) -> None:
        self.resize_count += 1

    def dispose(self) -> None:
        self.dispose_count += 1
        self.disposed = True


def arp_param_authority():
    """``atreeviewer.render.advrender.params``, imported at call time.

    SPEC.md section 7.4 gives the panel its ARP doors but names dev1's parameter table as
    the only place a key, a default or a range is decided, and the layering rule at the top
    of this module forbids a module scope import of ``atreeviewer.render``.  A function
    level import satisfies both.  The table is the first module the side pipeline needs and
    the only one with no GPU behind it, so it is the one the stand-ins below can read; a
    missing or half delivered ``advrender`` package returns ``None`` here and every arp door
    degrades to "no table" instead of raising inside a widget.
    """
    try:
        from atreeviewer.render.advrender import params
    except Exception:
        return None
    return params


def channel_authority():
    """``atreeviewer.render.channels``, imported at call time.

    The layering rule at the top of this module forbids a module scope import of
    ``atreeviewer.render``, and the table that decides which visualization channels an
    asset can show belongs to dev2 (CONTRACT.md section 4 freezes the names, section 9.2
    the availability rules).  A function level import satisfies both: the ui still never
    depends on ``render`` when it is imported, and it never keeps its own copy of the
    rules.  Returns ``None`` only if the module cannot be reached at all, which the
    callers below degrade from rather than raising inside a widget.
    """
    try:
        from atreeviewer.render import channels
    except Exception:
        return None
    return channels


def default_channel_name() -> str:
    """The channel a session opens on, read from dev2's table.

    CONTRACT.md section 9.2 froze this as the vertex Normal: it is the one attribute
    every representation carries, so the first frame never depends on what the asset
    happens to have.  The literal is only the answer for a tree that cannot reach
    ``render``, which is the same degradation :func:`default_available_channels` uses.
    """
    channels = channel_authority()
    name = getattr(channels, "DEFAULT_CHANNEL", None) if channels is not None else None
    return str(name) if name else "vertex_normal"


def default_available_channels(flags: Dict[str, Any], representation_index: Any = None) -> List[str]:
    """Channel list for an asset capability dict, from the authoritative table.

    Delegates to ``atreeviewer.render.channels.available_channels``, which documents the
    flags it reads (``has_tangents``, ``has_vertex_colors``, ``num_tex_coords``) and accepts
    a plain mapping.  ``representation`` (a representation id, a ``RepresentationId`` or a ``Geometry``)
    scopes the list to the representation the dropdown is being built for.  The material
    channels are unconditional there, so a table with no textures still offers them: the
    renderer answers with the constant color rather than hiding the row.

    The fallback for a tree without ``atreeviewer.render`` is the pair ``channels.py``
    itself calls unconditional -- ``vertex_normal`` and ``material_id``, which every
    representation carries.  Nothing else is guessed here, because a second copy of the
    rules is what let this function drift from the table it mirrored.
    """
    channels = channel_authority()
    if channels is None:  # pragma: no cover - only a broken tree reaches this
        return ["vertex_normal", "material_id"]
    return list(channels.available_channels(flags, representation_index))


def describe_available_channels(flags: Dict[str, Any],
                               representation_index: Any = None) -> List[Dict[str, Any]]:
    """Every channel, whether this asset can show it, and why not.

    The CLI's ``channel`` command answers with this shape (CONTRACT.md section 4), so the
    viewport's "why is ``uv2`` missing" report comes from the same rows instead of a second
    set of reasons written here.  Delegates to ``channels.describe_channels``.
    """
    channels = channel_authority()
    if channels is None:  # pragma: no cover - only a broken tree reaches this
        return []
    return [dict(row) for row in channels.describe_channels(flags, representation_index)]


def channel_reason(flags: Dict[str, Any], name: str, representation_index: Any = None) -> str:
    """Why ``name`` is or is not offerable, or ``""`` when the table is unreachable."""
    for row in describe_available_channels(flags, representation_index):
        if row.get("name") == name:
            return str(row.get("reason") or "")
    return ""


def switch_names(reader: str, fallback: Sequence[str]) -> List[str]:
    """One of dev2's render-switch catalogs, read at call time through the authority.

    CONTRACT.md section 9.2 makes ``render/channels.py`` the owner of the backend, box
    granularity, vertex-color and debug-layer names, and section 10.73 says a UI that
    keeps its own copy of a switch list can offer a name nobody draws with.  The reader
    is called by name so a table can be added without touching this function; the
    ``fallback`` only serves a tree that cannot import ``render`` at all, and is the
    owner's default alone -- enough to keep the row describing one legal value.
    """
    channels = channel_authority()
    member = getattr(channels, reader, None) if channels is not None else None
    if not callable(member):
        return [str(name) for name in fallback]
    try:
        return [str(name) for name in member()]
    except Exception:
        return [str(name) for name in fallback]


def switch_default(name: str, fallback: str) -> str:
    """One of dev2's switch defaults (``DEFAULT_VOXEL_GRANULARITY`` and friends)."""
    channels = channel_authority()
    value = getattr(channels, name, None) if channels is not None else None
    return str(value) if value else str(fallback)


def granularity_is_offered(name: Any) -> Optional[bool]:
    """dev2's own predicate for a box granularity, or ``None`` when unreachable.

    Section 4 lists ``is_voxel_granularity`` as the public door to
    ``VOXEL_GRANULARITY_NAMES``.  Asking it is how the UI and the CLI validate against
    one list instead of two that can drift (section 10.73).
    """
    channels = channel_authority()
    member = getattr(channels, "is_voxel_granularity", None) if channels is not None else None
    if not callable(member):
        return None
    try:
        return bool(member(name))
    except Exception:
        return None


def human_ms(value: float) -> str:
    """Format a millisecond reading for the overlay (fixed width, ASCII)."""
    return "{0:6.2f} ms".format(float(value))


def distance3(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((float(a[i]) - float(b[i])) ** 2 for i in range(3)))


# ---------------------------------------------------------------------------
# controller bridge
# ---------------------------------------------------------------------------

#: Method names that make an object usable by the UI without any adaptation.
#: ``loaded_path`` is checked separately because it is a property, not a method.
FACADE_METHODS = (
    "load",
    "node_ids",
    "node_info",
    "representations",
    "bounds",
    "materials",
    "set_material_map",
    "set_alpha_clip",
    "set_selection",
    "selected_nodes",
    "stats",
)


def satisfies_facade(candidate: Any) -> bool:
    """True when ``candidate`` already exposes the ViewerFacade surface."""
    if candidate is None:
        return False
    if not all(callable(getattr(candidate, name, None)) for name in FACADE_METHODS):
        return False
    return hasattr(candidate, "loaded_path")


def wrap_controller(candidate: Any) -> Any:
    """Return an object the UI can drive, adapting only where names differ.

    A controller that already satisfies the facade (:class:`FakeController`, and
    ``HeadlessController`` once the CONTRACT.md section 9.6 additions land) is
    returned untouched, so the bridge never sits in the way of the real thing.
    """
    if candidate is None or satisfies_facade(candidate):
        return candidate
    return ControllerBridge(candidate)


#: The controller events that carry the settled selection.  The CLI publishes a selection under
#: exactly this name (``select``, ``unselect``, ``clear`` and -- since ruling 10.77 -- a ``pick``
#: that reached a new row), so the whitelist here is the whole channel list rather than a guess
#: at it.  ``atreeviewer/ui`` may not import ``atreeviewer.cli`` at module scope, so the pairing
#: is pinned by ``tests/test_cli_end_to_end.py`` instead of by an import.
SELECTION_EVENT = "selection"


class ControllerBridge(object):
    """Name and shape translation for a controller that lacks facade methods.

    CONTRACT.md section 9.6 makes the controller the only programmatic facade and
    says anything the UI needs must be added to the controller rather than
    reimplemented in the UI.  This class therefore holds **no viewer logic**: it
    never picks a representation, never decides a channel set, never derives a
    material default.  It calls the controller's own accessor under whatever name
    that controller happens to use and reshapes the returned dict or list so the
    widgets read one consistent schema.  Anything it cannot serve comes back as
    ``None`` or an empty list, so the widget disables that control instead of
    guessing.

    The bridge is scheduled to disappear as soon as the section 9.6 requests are
    merged; each mapping below names the controller method that replaces it.
    """

    def __init__(self, controller: Any) -> None:
        self._controller = controller
        self._rows: Dict[int, Dict[str, Any]] = {}
        self._parents: Dict[int, int] = {}
        self._path: Optional[str] = None
        self._listeners: List[Callable[[List[int]], None]] = []
        #: Last controller-side failure, as ``"ExcName: message"``, or "".
        self.last_error = ""

    # ---------------------------------------------------------------- plumbing
    @property
    def target(self) -> Any:
        """The wrapped controller, for tests and direct command dispatch."""
        return self._controller

    def unwrap(self) -> Any:
        return self._controller

    def _call(self, names: Sequence[str], *args: Any, **kwargs: Any) -> Any:
        return facade_call(self._controller, names, *args, **kwargs)

    def _call_safe(self, names: Sequence[str], *args: Any, **kwargs: Any) -> Any:
        """Read-only call that must never reach a paint or click handler.

        A controller defect (for instance dev4's ``dict(rep)`` on a
        ``RepresentationId``) would otherwise take down the whole window.  The
        message is kept in :attr:`last_error` so the status bar can show it and a
        test can assert the degradation instead of a silent empty panel.
        """
        try:
            return self._call(names, *args, **kwargs)
        except Exception as exc:
            self.last_error = "{0}: {1}".format(type(exc).__name__, exc)
            return None

    def _clear_cache(self) -> None:
        self._rows = {}
        self._parents = {}

    # ------------------------------------------------------------------- asset
    def load(self, path: str) -> Dict[str, Any]:
        result = self._call(("load",), path)
        if not isinstance(result, dict):
            result = {}
        self._clear_cache()
        self._path = result.get("path") or self.loaded_path
        return result

    def load_async(self, path: str) -> Dict[str, Any]:
        """Forward the controller's own background load, no shape invention."""
        result = start_async_load(self._controller, path)
        self._clear_cache()
        return result

    def wait(self, timeout_s: Optional[float] = None) -> Dict[str, Any]:
        result = await_async_load(self._controller, _as_float(timeout_s, 2.0))
        if isinstance(result, dict):
            self._path = result.get("path") or self.loaded_path
        return result

    def pending_load(self) -> Dict[str, Any]:
        return async_load_pending(self._controller)

    def can_async_load(self) -> bool:
        """Ask the wrapped controller, not the bridge, whether loading is async."""
        return supports_async_load(self._controller)

    @property
    def loaded_path(self) -> Optional[str]:
        # Bridged name: HeadlessController keeps the session path in .path and
        # repeats it in stats()["loaded"].
        for attr in ("loaded_path", "path"):
            value = getattr(self._controller, attr, None)
            if value:
                return str(value)
        stats = self._call_safe(("stats", "summary")) or {}
        return stats.get("loaded") or stats.get("path") or self._path

    def summary(self) -> Dict[str, Any]:
        return dict(self._call_safe(("summary",)) or {})

    def stats(self) -> Dict[str, Any]:
        return dict(self._call_safe(("stats", "summary")) or {})

    def backends(self) -> Dict[str, Any]:
        return dict(self._call_safe(("backends",)) or {})

    def dispose(self) -> None:
        self._call(("dispose",))

    # --------------------------------------------------------------- hierarchy
    def _row(self, node: int) -> Dict[str, Any]:
        index = int(node)
        row = self._rows.get(index)
        if row is not None:
            return row
        fetched = self._call_safe(("node_row", "node_info", "describe_node"), index)
        if isinstance(fetched, dict):
            self._remember(index, fetched)
        return fetched if isinstance(fetched, dict) else {}

    def _remember(self, node: int, row: Dict[str, Any]) -> None:
        self._rows[node] = row
        for child in _child_ids(row):
            self._parents[int(child)] = int(node)

    def _ensure_rows(self) -> Dict[int, Dict[str, Any]]:
        if self._rows:
            return self._rows
        # One bulk call beats one call per node on a 2300 node BVH.
        bulk = self._call_safe(("nodes",), None)
        items: Any = None
        if isinstance(bulk, dict):
            items = bulk.get("items")
        elif isinstance(bulk, (list, tuple)):
            items = bulk
        for row in items or ():
            if not isinstance(row, dict):
                continue
            key = first_of(row, ("node", "id"), None)
            if key is None:
                continue
            self._remember(int(key), row)
        return self._rows

    def node_ids(self) -> List[int]:
        rows = self._ensure_rows()
        if rows:
            return sorted(rows)
        count = _as_int(self.summary().get("nodes"), 0)
        return list(range(count)) if count > 0 else []

    def node_info(self, node: int) -> Dict[str, Any]:
        row = self._row(node)
        index = int(node)
        children = _child_ids(row)
        if not self._rows:
            self._ensure_rows()
        # The bridge's own rule is that what it cannot serve comes back as ``None``, so a
        # column the controller left unstated stays unstated here.  A ``0`` would be a
        # claim: mip level zero says "leaf", lod error zero says "this node draws at full
        # precision", a representation count zero says "nothing to draw" -- each a wrong
        # answer to a question the asset never got asked.
        reps = self.representations(index)
        stated = first_of(row, ("representation_count",), None)
        return {
            "id": index,
            "parent": self._parents.get(index),
            "children": children,
            "is_leaf": bool(first_of(row, ("leaf", "is_leaf"), not children)),
            "mip_level": _stated_int(row.get("mip_level")),
            "lod_error": _stated_float(row.get("lod_error")),
            "instance": _positive(row.get("instance")),
            "mesh_representation": _positive(first_of(row, ("mesh_representation",), None)),
            "representation_count": (
                _stated_int(stated) if stated is not None else len(reps)),
            "representations": reps,
        }

    def bounds(self) -> Optional[Tuple[Sequence[float], Sequence[float]]]:
        # Bridged shape: the controller reports the corners as two flat summary
        # keys while the facade returns the (min, max) pair.
        summary = self.summary()
        low = summary.get("bounds_min")
        high = summary.get("bounds_max")
        if low is not None and high is not None:
            return (list(low), list(high))
        pair = self._call_safe(("bounds",))
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            return (list(pair[0]), list(pair[1]))
        return None

    # --------------------------------------------------------- representations
    def representations(self, node: int) -> List[Dict[str, Any]]:
        reps = self._call_safe(("representations",), int(node)) or []
        out: List[Dict[str, Any]] = []
        for rep in reps:
            item = dict(rep) if isinstance(rep, dict) else _rep_fields(rep)
            item.setdefault("node", int(node))
            out.append(item)
        if out:
            return out
        # Degraded path: dev4's representations() currently raises before it can
        # return anything (it dict()-ifies a RepresentationId).  The controller
        # still knows which representation it would draw, so the badge menu gets that one
        # entry instead of an empty list.  Nothing is decided here: the representation
        # comes from chosen_representation() and the kind is read back out of the node
        # row the controller produced.
        return self._chosen_entry(node)

    def _chosen_entry(self, node: int) -> List[Dict[str, Any]]:
        representation_index = self.chosen_representation(node)
        if representation_index is None:
            return []
        row = self._row(node)
        kind = _representation_kind(row, representation_index)
        return [{
            "node": int(node),
            "representation_index": int(representation_index),
            "kind": kind,
            # An explicit ``None`` rather than an absent key: this row names one
            # representation the controller chose, and nothing in the file says which
            # rung of the node's ladder it is.  Ranking a one row list would answer
            # "LOD 0", i.e. "the finest level", which is a claim the asset never made
            # (ruling 10.71).  :func:`fill_lod_indices` leaves a stated ``None`` alone.
            "lod_index": None,
            "label": "node {0} {1} representation_index {2}".format(node, kind, representation_index),
            "lod_error": _stated_float(row.get("lod_error")),
            "selected": True,
            "from_controller_choice": True,
        }]

    def default_representation(self, node: int) -> Optional[Dict[str, Any]]:
        """Ask the controller which representation the viewer shows by default.

        CONTRACT.md section 9.5 assigns that rule to dev1's
        ``AtreeResource.default_representation``, and the ruling proposed as 10.81
        forbids a UI-side stand-in
        for it, so this reads the door and otherwise says the session did not answer.
        The fallback used to be the controller's own ``chosen_representation``; when that door
        was missing too it fell to ``entries[0]``, which under the retired coarse-to-fine
        list was the coarsest proxy and under the stored order is the finest one.  The
        same line, silently meaning the opposite level, on the node the outline is
        about to badge.
        """
        found = self._call_safe(("default_representation",), int(node))
        if found is not None:
            return _rep_fields(found) if not isinstance(found, dict) else dict(found)
        entries = self.representations(node)
        representation_index = self.chosen_representation(node)
        if representation_index is None:
            return None
        for entry in entries:
            if representation_slot(entry.get("representation_index")) == representation_index:
                return entry
        return None

    def chosen_representation(self, node: int) -> Optional[int]:
        """Which representation the session shows, or ``None`` when it shows none.

        The session's own door already answers ``None`` (dev1's
        ``HeadlessController.chosen_representation`` documents why ``-1`` cannot travel).  This
        bridge keeps that shape: a door that still answers the retired sentinel, or a value
        that is not an index, is read as the empty state rather than forwarded as a number the
        view would index a table with.
        """
        return representation_slot(self._call_safe(("chosen_representation",), int(node)))

    def choose(self, node: int, ref: Any) -> Optional[Dict[str, Any]]:
        return self._call(("choose", "pick"), int(node), ref)

    def render_items(self) -> List[Any]:
        # Bridged shape: the controller hands back dicts carrying a Geometry, the
        # facade protocol is the (node, representation, kind) triple the renderer wants.
        out: List[Any] = []
        for item in self._call_safe(("render_items",)) or []:
            if isinstance(item, dict):
                node = _positive(first_of(item, ("node", "id"), None))
                representation_index = representation_slot(item.get("representation_index"))
                kind = str(first_of(item, ("kind",), "")
                           or getattr(item.get("geometry"), "kind", "") or "")
                if node is not None and representation_index is not None:
                    out.append((node, representation_index, kind))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                # Same gate as the dict path: an entry naming no node or no representation is
                # not a draw item, and ``-1`` in either half is the retired stand-in for that
                # silence rather than a value the renderer may index a table with.
                if _positive(item[0]) is not None and representation_slot(item[1]) is not None:
                    out.append(tuple(item))
        return out

    # --------------------------------------------------------------- selection
    def set_selection(self, nodes: Sequence[int]) -> List[int]:
        result = self._call(("set_selection",), list(nodes))
        return _selection_list(result, nodes)

    def selected_nodes(self) -> List[int]:
        return [int(v) for v in (self._call_safe(("selected_nodes",)) or [])]

    def unselect(self, nodes: Sequence[int]) -> List[int]:
        return _selection_list(self._call(("unselect",), list(nodes)), [])

    def clear_selection(self) -> List[int]:
        return _selection_list(self._call(("clear_selection",)), [])

    def add_selection_listener(self, callback: Callable[[List[int]], None]) -> None:
        if callback in self._listeners:
            return
        self._listeners.append(callback)
        self._call(("add_listener",), self._forward_selection)

    def _forward_selection(self, event: Any, payload: Any = None) -> None:
        # The controller broadcasts every event name; the UI only wants the ones that carry a
        # settled selection, which is the single name in ``SELECTION_EVENT``.  A verb that moves
        # the selection publishes it here, so nothing has to know that the verb happened; what
        # this does **not** do is claim a consumer.  No production widget calls
        # :meth:`add_selection_listener` -- the outline pushes its rows and reads them back from
        # the model, ruling 10.42's one-way door -- so the chain ends at this method in the
        # shipped window, and CONTRACT.md 10.77 records that as unwired rather than as fixed.
        if str(event) != SELECTION_EVENT:
            return
        data = payload if isinstance(payload, dict) else {}
        try:
            nodes = [int(v) for v in (data.get("selected") or [])]
        except Exception:  # pragma: no cover - a listener must not break a command
            return
        for callback in list(self._listeners):
            callback(nodes)

    # ---------------------------------------------------------------- channels
    def available_channels(self, representation_index: Optional[int] = None) -> List[str]:
        # Bridged signature: section 9.2 froze available_channels(res,
        # representation=None); the controller wrapper still takes no argument, so both
        # call shapes are tried and the representation filter works the day dev4 adds it.
        names = self._call_safe(("available_channels",), representation_index)
        if names is None:
            names = self._call_safe(("available_channels",))
        if names is None:
            names = self.summary().get("channels") or []
        return [str(name) for name in (names or [])]

    def channel(self) -> str:
        value = self._call_safe(("channel",))
        return str(value or self.stats().get("channel") or "")

    def set_channel(self, name: str) -> Optional[Dict[str, Any]]:
        return self._call(("set_channel",), str(name))

    # ------------------------------------------------------------------ camera
    def camera(self) -> Any:
        """The controller's own camera, renamed to the UI's verbs.

        Returns ``None`` when no asset is loaded: the viewport then keeps its
        fallback camera rather than talking to a camera that does not exist.
        """
        raw = getattr(self._controller, "camera", None)
        if raw is None:
            return None
        if not hasattr(raw, "orbit") or not hasattr(raw, "state"):
            return ControllerCameraAdapter(raw)
        return raw

    def camera_state(self) -> Dict[str, Any]:
        state = self._call_safe(("camera_state",))
        if not state:
            # Bridged shape: dev4's camera_state() still calls a state() method
            # the core camera does not have yet, so read the adapter directly.
            camera = self.camera()
            getter = getattr(camera, "state", None)
            state = getter() if callable(getter) else {}
        return dict(state or {})

    def drive_camera(self, action: str, args: Sequence[float]) -> Optional[Dict[str, Any]]:
        result = self._call_safe(("drive_camera",), str(action),
                                 [float(v) for v in args])
        if result is not None:
            return result
        # dev4's drive_camera is the single command path for camera moves; while
        # it raises, the same verbs are applied to the controller's camera object,
        # which keeps
        # one camera in play instead of silently switching to a UI only one.
        camera = self.camera()
        if camera is None:
            return None
        values = [float(v) for v in args]
        mover = getattr(camera, str(action), None)
        if not callable(mover):
            return None
        try:
            if action in ("orbit", "pan"):
                mover(*values[:2])
            elif action == "zoom":
                mover(values[0] if values else 0.0)
            elif action == "fit":
                bounds = self.bounds()
                if bounds is None:
                    return None
                mover(bounds[0], bounds[1])
            else:
                return None
        except TypeError:
            return None
        except Exception:
            return None
        state = getattr(camera, "state", None)
        result = dict(state()) if callable(state) else {}
        # Tagged so the viewport can tell "the CLI command worked" from "the
        # bridge had to drive the camera object directly" and report which one.
        result.setdefault("via", "camera")
        return result

    # --------------------------------------------------------------- materials
    def materials(self) -> List[Dict[str, Any]]:
        rows = self._call_safe(("materials",))
        if rows is None:
            listed = self._call_safe(("material_list",))
            if isinstance(listed, dict):
                rows = listed.get("items")
            elif listed is None:
                rows = self._call_safe(("material_table",))
        out: List[Dict[str, Any]] = []
        for position, row in enumerate(rows or ()):
            data = dict(row) if isinstance(row, dict) else {}
            data.setdefault("index", position)
            # ``double_sided`` is dev1's resolved field name (section 9.5); the
            # bridge only renames, it never derives the value from the material
            # name, because that rule belongs to dev1's MaterialTable.
            if "double_sided" not in data and "two_sided" in data:
                data["double_sided"] = data["two_sided"]
            out.append(data)
        return out

    def set_material_map(self, index: int, kind: str, path: str) -> Dict[str, Any]:
        slot = "normal" if str(kind) in ("normal", "normal_map") else "bc"
        result = self._call(("set_material_map",), int(index), slot, str(path))
        return result if isinstance(result, dict) else {}

    def clear_material_map(self, index: int, kind: str) -> Dict[str, Any]:
        slot = "normal" if str(kind) in ("normal", "normal_map") else "bc"
        result = self._call(("clear_material_map",), int(index), slot)
        if result is None:
            result = self._call(("set_material_map",), int(index), slot, "")
        return result if isinstance(result, dict) else {}

    def set_alpha_clip(self, index: int, value: float) -> Dict[str, Any]:
        result = self._call(("set_alpha_clip",), int(index), float(value))
        return result if isinstance(result, dict) else {}

    def set_double_sided(self, index: int, enabled: bool) -> Optional[Dict[str, Any]]:
        return self._call(("set_double_sided", "set_two_sided"), int(index), bool(enabled))

    def material_models(self) -> List[Dict[str, Any]]:
        found = self._call_safe(("material_models",))
        if not isinstance(found, (list, tuple)):
            return []
        return [dict(row) for row in found if isinstance(row, dict)]

    def set_material_model(self, index: int, model: str) -> Dict[str, Any]:
        result = self._call(("set_material_model",), int(index), str(model))
        return result if isinstance(result, dict) else {}

    def set_material_param(self, index: int, name: str, value: Any) -> Dict[str, Any]:
        result = self._call(("set_material_param",), int(index), str(name), value)
        return result if isinstance(result, dict) else {}

    def reset_material(self, index: int) -> Dict[str, Any]:
        result = self._call(("reset_material",), int(index))
        return result if isinstance(result, dict) else {}

    def load_material(self, index: int, path: str) -> Dict[str, Any]:
        result = self._call(("load_material",), int(index), str(path))
        return result if isinstance(result, dict) else {}

    def clear_double_sided(self, index: int) -> Optional[Dict[str, Any]]:
        """Ask for the row's explicit shading answer to be dropped, index included."""
        result = self._call_safe(("clear_double_sided",), int(index))
        return result if isinstance(result, dict) else None

    def sync_materials(self) -> Optional[Dict[str, Any]]:
        """Ask the controller to hand its table to the renderer it draws with.

        The controller owns both sides of that hand over, so the bridge carries the
        request and no viewer logic. ``None`` means the session has no such door, which is
        what a canvas routed around the controller's frame path reports instead of
        pretending an edited parameter reached the GPU.
        """
        result = self._call_safe(("sync_materials",))
        return result if isinstance(result, dict) else None

    def texture_pixels(self, path: str, max_size: int = 64) -> Optional[Dict[str, Any]]:
        result = self._call_safe(("texture_pixels",), str(path), int(max_size))
        return result if isinstance(result, dict) else None

    # ------------------------------------- render switches (section 5 overlay)
    def _published_switch(self, *keys: str) -> str:
        """A switch value read out of the state the controller publishes itself.

        Only for a session that has no readback accessor or attribute for the switch:
        the accessor above is the answer whenever it exists.  ``HeadlessController``
        publishes its requests inside ``stats()["state"]``, under the ``requested_*``
        names section 10.73 gives them, so the fallback reads what is really there.  The
        ``stats().get("voxel_backend")`` this replaces looked at the top level of a reply
        that never had that key, so the fallback could only ever answer empty -- the row
        kept whatever the click had put there and nothing said the session disagreed.
        """
        stats = self.stats()
        state = stats.get("state") if isinstance(stats, dict) else None
        if not isinstance(state, dict):
            return ""
        for key in keys:
            value = state.get(key)
            if value:
                return str(value)
        return ""

    def voxel_backends(self) -> List[str]:
        found = self._call_safe(("voxel_backends",))
        return [str(name) for name in found] if found else []

    def voxel_backend(self) -> str:
        return str(self._call_safe(("voxel_backend",))
                   or self._published_switch("requested_voxel_backend", "voxel_backend"))

    def set_voxel_backend(self, name: str) -> Optional[Dict[str, Any]]:
        return self._call(("set_voxel_backend",), str(name))

    def voxel_granularities(self) -> List[str]:
        found = self._call_safe(("voxel_granularities",))
        return [str(name) for name in found] if found else []

    def voxel_granularity(self) -> str:
        return str(self._call_safe(("voxel_granularity",))
                   or self._published_switch("requested_voxel_granularity",
                                             "voxel_granularity"))

    def set_voxel_granularity(self, name: str) -> Optional[Dict[str, Any]]:
        return self._call(("set_voxel_granularity",), str(name))

    def debug_layers(self) -> List[str]:
        found = self._call_safe(("debug_layers",))
        return [str(name) for name in found] if found else []

    def debug_state(self) -> Dict[str, bool]:
        found = self._call_safe(("debug_state", "debug_layers_state"))
        if not isinstance(found, dict):
            return {}
        return dict((str(key), bool(value)) for key, value in found.items())

    def set_debug_layer(self, layer: str, enabled: bool) -> Optional[Dict[str, Any]]:
        return self._call(("set_debug_layer",), str(layer), bool(enabled))

    # ------------------------------------------------- selection highlight parity
    def selection_highlight(self) -> bool:
        return bool(self._call_safe(("selection_highlight",)))

    def selection_highlight_state(self) -> Dict[str, Any]:
        found = self._call_safe(("selection_highlight_state",))
        return dict(found) if isinstance(found, dict) else {}

    def set_selection_highlight(self, enabled: bool) -> Optional[Dict[str, Any]]:
        return self._call(("set_selection_highlight",), bool(enabled))

    # -------------------------------------------------------------- arp parity
    # The three doors SPEC 7.4 puts on the facade.  A write goes through ``_call`` so a
    # refused value reaches the panel's ``error`` signal with the controller's own sentence
    # instead of being swallowed into ``None``; a read goes through ``_call_safe``, because
    # a panel that is only being painted must not take the window down over a gap.
    def arp(self, name: Optional[str] = None,
            value: Any = None) -> Optional[Dict[str, Any]]:
        """The controller's ``arp`` reply block, or ``None`` for a facade without the verb."""
        if name is None:
            return self._call_safe(("arp",))
        # Forwarded as handed in.  ``str(name)`` here stringified the key before the
        # controller could see what it actually was, which is the one way a caller could
        # bring its own key object and still be taken at its word.
        return self._call_safe(("arp",), name, value)

    def set_arp_param(self, name: str, value: Any) -> Optional[Dict[str, Any]]:
        return self._call(("set_arp_param",), name, value)

    def arp_state(self) -> Dict[str, Any]:
        found = self._call_safe(("arp_state",))
        return dict(found) if isinstance(found, dict) else {}

    def arp_availability(self) -> Dict[str, Any]:
        found = self._call_safe(("arp_availability",))
        return dict(found) if isinstance(found, dict) else {}

    def reset_arp(self, key: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if key is None:
            return self._call(("reset_arp",))
        return self._call(("reset_arp",), key)

    def color_modes(self) -> List[str]:
        found = self._call_safe(("color_modes", "vertex_color_modes"))
        return [str(name) for name in found] if found else []

    def color_mode(self) -> str:
        value = self._call_safe(("color_mode", "vertex_color_mode"))
        return str(value or self._published_switch("vertex_color_mode"))

    def set_color_mode(self, mode: str) -> Optional[Dict[str, Any]]:
        return self._call(("set_color_mode", "set_vertex_color_mode"), str(mode))

    # ------------------------------------------------ tabs and layout parity
    def set_layout(self, mode: str) -> Optional[Dict[str, Any]]:
        return self._call(("set_layout",), str(mode))

    def tab_list(self) -> List[Dict[str, Any]]:
        return list(self._call_safe(("tab_list",)) or [])

    # ------------------------------------------------------------ frame drawing
    def render(self, width: int, height: int) -> float:
        """Draw one frame and return its CPU wall clock milliseconds.

        Tried in order: the canvas aware entry point requested in section 9.6
        (``render_to_target``, which takes no size while a canvas is attached),
        then the CLI ``render`` command.  A negative return means the controller
        offered no frame path at all, which the viewport reports instead of
        faking a frame.  The reply shape is read by :func:`frame_ms`, the single
        place this package knows the documented frame keys.
        """
        result = self._call_safe(("render_to_target",), int(width), int(height))
        if result is None:
            result = self._call_safe(("render",), int(width), int(height))
        if result is None:
            return -1.0
        return frame_ms(result, -1.0)

    def last_frame_ms(self) -> float:
        value = self._call_safe(("last_frame_ms",))
        if value is None:
            stats = self.stats()
            value = (stats.get("command_ms") or {}).get("render")
            if value is None:
                value = stats.get("last_render_ms")
        return _as_float(value, 0.0)

    def last_gpu_wait_ms(self) -> Optional[float]:
        """Device milliseconds of the last frame, or ``None`` when nothing waited.

        The device-side sibling of :meth:`last_frame_ms`, and it deliberately does not copy
        that method's shape: ``last_frame_ms`` floors at ``0.0`` because a window that never
        painted did no CPU work, while ``0.0`` here would be the claim that a submitted frame
        retired instantly.  A frame nobody blocked on has no GPU number at all (contract 9.5),
        so ``None`` is what this returns -- including for a session whose renderer refused the
        completion probe, which records its own reason in ``stats``.

        Two reads, first answer wins: a source that times its own completion (the renderer's
        documented ``last_gpu_wait_ms``), then the key the same source merged into its status
        report -- the controller puts it in ``stats()["metrics"]``, next to the two CPU lanes.
        """
        value = self._call_safe(("last_gpu_wait_ms",))
        if isinstance(value, (int, float)):
            return float(value)
        stats = self.stats()
        if not isinstance(stats, dict):
            return None
        for block in (stats, stats.get("metrics"), stats.get("renderer")):
            if isinstance(block, dict) and isinstance(block.get("last_gpu_wait_ms"), (int, float)):
                return float(block["last_gpu_wait_ms"])
        return None


def _child_ids(row: Dict[str, Any]) -> List[int]:
    kids = row.get("children")
    if isinstance(kids, (list, tuple)):
        return [int(v) for v in kids if _as_int(v, -1) >= 0]
    return [int(v) for v in (row.get("child0"), row.get("child1"))
            if _as_int(v, -1) >= 0]


def _rep_fields(rep: Any) -> Dict[str, Any]:
    """Read a RepresentationId, or any object, by attribute and never by index.

    ``lod_index`` is read if the session publishes one, so a stated ladder slot outranks
    the number :func:`fill_lod_indices` would derive (that function leaves a present key
    alone).  ``index`` stays on the list because a session row may still carry it as its
    own pick argument; the UI never treats it as an LOD number, which is the whole point of
    naming the LOD key separately.
    """
    out: Dict[str, Any] = {}
    for name in ("node", "representation", "kind", "label", "lod_error", "is_voxel",
                 "space", "selected", "index", "lod_index"):
        if hasattr(rep, name):
            out[name] = getattr(rep, name)
    return out


def _representation_kind(row: Dict[str, Any], representation_index: Optional[int]) -> str:
    """Label an already chosen representation as mesh, voxel or unknown.

    The representation itself is the controller's decision; this only reads the node row
    to name it, so no representation rule moves into the UI.  ``None`` -- the empty state of
    :func:`representation_slot` -- is "unknown", which is what the retired ``-1`` also meant
    without the number ever being mistaken for the last table row.
    """
    slot = representation_slot(representation_index)
    if slot is None:
        return "unknown"
    if _positive(row.get("mesh_representation")) == slot:
        return "mesh"
    for value in row.get("voxel_representations") or ():
        if representation_slot(value) == slot:
            return "voxel"
    return "unknown"


class ControllerCameraAdapter(object):
    """Expose the controller's camera under the names the viewport uses.

    dev1's ``core.camera.OrbitCamera`` rotates through ``rotate``, answers
    ``to_dict`` and fits from one bounds pair, while dev4's fallback camera and
    the UI protocol use ``orbit``, ``state`` and ``fit(min, max)``.  Only the
    names differ, so this forwards; the camera object stays the controller's and
    the renderer keeps seeing the same instance the mouse moves.
    """

    def __init__(self, camera: Any) -> None:
        self._camera = camera
        self.moves = 0

    def underlying(self) -> Any:
        return self._camera

    def _send(self, names: Sequence[str], *args: Any) -> Any:
        for name in names:
            method = getattr(self._camera, name, None)
            if callable(method):
                try:
                    return method(*args)
                except TypeError:
                    continue
        return None

    def orbit(self, dx: float, dy: float) -> bool:
        self.moves += 1
        return self._send(("orbit", "rotate"), float(dx), float(dy)) is not None

    def pan(self, dx: float, dy: float) -> bool:
        self.moves += 1
        return self._send(("pan",), float(dx), float(dy)) is not None

    def zoom(self, delta: float) -> bool:
        self.moves += 1
        return self._send(("zoom",), float(delta)) is not None

    def fit(self, bounds_min: Sequence[float],
            bounds_max: Sequence[float]) -> bool:
        if self._send(("fit",), (list(bounds_min), list(bounds_max))) is not None:
            return True
        return self._send(("fit",), list(bounds_min), list(bounds_max)) is not None

    def state(self) -> Dict[str, Any]:
        raw = self._send(("state", "to_dict")) or {}
        if not isinstance(raw, dict):
            return {}
        return dict(raw)

    def __getattr__(self, name: str) -> Any:
        # Anything the UI asks for that this adapter does not know (view_matrix,
        # projection_matrix, aspect, ...) is answered by the real camera, so the
        # renderer can keep using its own object through the adapter.
        return getattr(self._camera, name)


def _selection_list(result: Any, fallback: Sequence[int]) -> List[int]:
    if isinstance(result, dict):
        chosen = result.get("selected")
        if chosen is not None:
            return [int(v) for v in chosen]
    if isinstance(result, (list, tuple)):
        return [int(v) for v in result]
    return [int(v) for v in fallback]
