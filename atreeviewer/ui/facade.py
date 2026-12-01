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

def assets_dir() -> str:
    """Directory holding ``yoshino_cherry_01`` test assets.

    TODO(dev3/integration): delete this helper once dev1's
    ``atreeviewer/_deps.py`` is merged and call ``_deps.assets_dir()`` from
    ``main_window`` instead.  It duplicates only the resolution order from
    CONTRACT.md section 7: ``ATREEVIEWER_ASSETS``, then the first existing
    ``assets/yoshino_cherry_01`` found while walking up from the package
    directory (worktrees are nested under the repository root), then the
    repository-root path anyway.
    """
    env = os.environ.get("ATREEVIEWER_ASSETS")
    if env:
        return env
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

    def set_selection(self, nodes: Sequence[int]) -> List[int]:
        ...

    def selected_nodes(self) -> List[int]:
        ...

    def stats(self) -> Dict[str, Any]:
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
    test renderer returns the number itself.  Key order is ``cpu_ms`` before ``ms``
    before ``gpu_ms``: only the first two are a CPU submission cost, and reading a
    GPU number as a frame time would report a sub millisecond submit instead of the
    cost the user sees.  Absent and ``None`` keys are skipped, because the merged
    controller writes ``cpu_ms: None`` for a backend that does not measure it.
    """
    if result is None:
        return default
    if isinstance(result, dict):
        for name in ("cpu_ms", "ms", "gpu_ms"):
            value = result.get(name)
            if value is None:
                continue
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
        return default
    return _as_float(result, default)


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
REPRESENTATION_KEYS = ("node", "cluster", "kind", "label", "lod_error",
                       "is_voxel", "space")

#: Last CONTRACT 10.1 boundary violation the UI read, "" when none did.
_BOUNDARY_NOTE = ""


def default_representation(facade: Any, node: int) -> Optional[Dict[str, Any]]:
    """The controller's default representation for ``node``, as a dict or None.

    CONTRACT.md section 10.1 makes ``default_representation(node)`` a dict holding
    :data:`REPRESENTATION_KEYS`, and section 10.2 forbids a second copy of the
    representation rule in the UI, so this never derives a representation from
    geometry.  When the boundary hands back a tuple or a bare dataclass the reply
    is reported through :func:`boundary_shape_note` and the controller's own
    dict-shaped row marked ``default`` or ``selected`` is used instead: the same
    decision, read from the table the controller already produced.
    """
    found = facade_value(facade, ("default_representation",), int(node))
    if isinstance(found, dict):
        return dict(found)
    if found is not None:
        boundary_shape_note(
            "CONTRACT 10.1: default_representation(%d) returned %s, not a dict"
            % (int(node), type(found).__name__))
    rows = facade_value(facade, ("representations",), int(node)) or []
    dict_rows = [row for row in rows if isinstance(row, dict)]
    if not dict_rows:
        return None
    for row in dict_rows:
        if row.get("default") or row.get("selected"):
            return dict(row)
    return dict(dict_rows[0])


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
        # is the whole point of the note, otherwise the picker just looks empty.
        boundary_shape_note(
            "CONTRACT 10.1: representations(%d) returned %d %s rows, not dicts"
            % (int(node), len(rows), type(rows[0]).__name__))
    default = default_representation(facade, node)
    if default and not any(_same_representation(row, default) for row in out):
        out.append(default)
    for position, row in enumerate(out):
        row.setdefault("index", position)
    return out


def missing_representation_keys(item: Any) -> List[str]:
    """Names from :data:`REPRESENTATION_KEYS` a reply does not carry."""
    if not isinstance(item, dict):
        return list(REPRESENTATION_KEYS)
    return [key for key in REPRESENTATION_KEYS if key not in item]


def representation_space(item: Any) -> str:
    """The documented cluster space of a representation row, "" when unknown."""
    if not isinstance(item, dict):
        return ""
    return str(first_of(item, ("space", "cluster_space"), "") or "")


def boundary_shape_note(value: Any = None, facade: Any = None) -> str:
    """Record and read the last CONTRACT 10.1 boundary violation.

    Passing ``value`` records it (ASCII, single line) and returns "".  Reading
    with no value prefers the wrapped bridge's own ``last_error`` so a single
    status line still tells the whole story, then falls back to the module note.
    """
    global _BOUNDARY_NOTE
    if value is not None:
        _BOUNDARY_NOTE = _ascii_line(value)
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
    return _BOUNDARY_NOTE


def reset_boundary_shape_note() -> None:
    """Forget the recorded boundary violation (a fresh load starts clean)."""
    global _BOUNDARY_NOTE
    _BOUNDARY_NOTE = ""


def _same_representation(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
    """Compare two rows on their identity fields, ignoring extra metadata."""
    if left is right:
        return True
    for key in ("node", "cluster", "kind"):
        if key in left and key in right and left[key] != right[key]:
            return False
    return all(key in left and key in right
               for key in ("node", "cluster"))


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
# fallback camera
# ---------------------------------------------------------------------------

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
        # Screen relative pan: right and up vectors derived from the current
        # spherical basis so dragging always follows the cursor.
        sa, ca = math.sin(self.azimuth), math.cos(self.azimuth)
        se, ce = math.sin(self.elevation), math.cos(self.elevation)
        right = (-ca, 0.0, sa)
        up = (sa * se, ce, -ca * se)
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
        """Frame a ``((minx,miny,minz),(maxx,maxy,maxz))`` pair."""
        if not bounds or len(bounds) < 2:
            return
        lo, hi = list(bounds[0]), list(bounds[1])
        center = [(lo[i] + hi[i]) * 0.5 for i in range(3)]
        extent = max(abs(hi[i] - lo[i]) for i in range(3)) or 1.0
        self.target = center
        self.distance = extent * 1.6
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


def _positive(value: Any) -> Optional[int]:
    """Index or ``None``.

    The container stores "no instance" / "no mesh cluster" as the unsigned 32 bit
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
    plus a mesh and internal nodes carry only assembly-space voxel proxies, which
    matches the cluster semantics in CONTRACT.md section 2.  Selection,
    materials, tabs and stats are all in-memory so the UI suite needs no
    renderer, no GPU and no ``.atree`` file.

    The background loading surface of CONTRACT.md section 5 is mirrored too
    (:meth:`load_async`, :meth:`wait`, :meth:`pending_load`, refused reentry
    included) on a real worker thread, so the async path is testable in-process:
    ``load_delay_s`` stretches the loading window and ``load_error`` makes the
    worker fail.  This class stays unreachable from ``atreeviewer.app.main``.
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
        self._cluster_seq = 0
        self.materials_list: List[Dict[str, Any]] = []
        if node_count > 0:
            self._build_tree(node_count)
        if materials:
            self.materials_list = [self._make_material(i) for i in range(materials)]

    # ---- construction -----------------------------------------------------
    def _make_material(self, index: int) -> Dict[str, Any]:
        return {
            "index": index,
            "name": "/Tree_Fake/Materials/TwoSided_Material_{0}".format(index),
            "base_color_map": "",
            "normal_map": "",
            "alpha_clip": 0.333,
            "two_sided": index % 2 == 0,
        }

    def _new_cluster(self, kind: str) -> int:
        self._cluster_seq += 1
        return self._cluster_seq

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
                "part": None,
                "representations": [],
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
                self.nodes[node]["part"] = None
                self.reps[node] = self._voxel_reps(node, depth, leaf=False)
            else:
                depth = self.nodes[node]["mip_level"]
                self.nodes[node]["lod_error"] = round(0.25 * (0.5 ** depth), 6)
                self.nodes[node]["instance"] = node
                self.nodes[node]["part"] = node
                self.reps[node] = self._voxel_reps(node, depth, leaf=True)

    def _voxel_reps(self, node: int, depth: int, leaf: bool) -> List[Dict[str, Any]]:
        levels = max(1, 3 - (depth % 3))
        # CONTRACT.md section 2: part voxel levels live in part space, BVH node
        # voxel clusters are assembly space proxies and take no instance
        # transform.  The UI must forward this so dev2 can pick a transform.
        space = "part" if leaf else "assembly"
        out: List[Dict[str, Any]] = []
        # Coarse to fine, exactly the ordering rule in CONTRACT.md section 3.
        for step in range(levels, 0, -1):
            err = round(0.25 * (0.5 ** (depth + step)), 6)
            cluster = self._new_cluster("voxel")
            out.append({
                "node": node,
                "cluster": cluster,
                "kind": "voxel",
                # CONTRACT.md section 10.1 freezes the row keys, is_voxel included.
                "is_voxel": True,
                "space": space,
                "lod_error": err,
                "label": "node {0} voxel LOD {1} ({2:.4f})".format(node, step, err),
            })
        if leaf:
            cluster = self._new_cluster("mesh")
            out.append({
                "node": node,
                "cluster": cluster,
                "kind": "mesh",
                "is_voxel": False,
                "space": "part",
                "lod_error": 0.0,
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
                "part": None, "representations": [],
            }
        out = dict(info)
        out["representation_count"] = len(self.reps.get(node, []))
        return out

    def representations(self, node: int) -> List[Dict[str, Any]]:
        return list(self.reps.get(node, []))

    def default_representation(self, node: int) -> Optional[Dict[str, Any]]:
        """Which representation the viewer shows first, per CONTRACT.md section 9.5.

        Section 10.2 forbids the UI from keeping a second copy of this rule, so the
        stand-in for dev1's ``AtreeResource`` has to answer it the way the real
        resource does: the finest voxel level when the node has voxels, the mesh
        otherwise.  ``representations`` is ordered coarse to fine (section 3), so the
        finest voxel is the last voxel entry.
        """
        rows = self.representations(int(node))
        if not rows:
            return None
        voxels = [index for index, row in enumerate(rows)
                  if str(row.get("kind", "")) == "voxel"]
        if voxels:
            return dict(rows[voxels[-1]])
        for row in rows:
            if str(row.get("kind", "")) == "mesh":
                return dict(row)
        return dict(rows[0])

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
        self._selection = sorted({int(n) for n in nodes})
        for listener in list(self._listeners):
            listener(list(self._selection))
        return list(self._selection)

    def selected_nodes(self) -> List[int]:
        return list(self._selection)

    def stats(self) -> Dict[str, Any]:
        return {
            "path": self._path or "",
            "nodes": len(self.nodes),
            "leaf_nodes": sum(1 for n in self.nodes.values() if n["is_leaf"]),
            "clusters": self._cluster_seq,
            "materials": len(self.materials_list),
            "selected": len(self._selection),
        }

    def summary(self) -> Dict[str, Any]:
        return {"format_version": 3, "container_version": 2, **self.stats()}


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


def default_available_channels(flags: Dict[str, Any], cluster: Any = None) -> List[str]:
    """Channel list for an asset capability dict, from the authoritative table.

    Delegates to ``atreeviewer.render.channels.available_channels``, which documents the
    flags it reads (``has_tangents``, ``has_vertex_colors``, ``num_tex_coords``) and accepts
    a plain mapping, and owns the material map rules as well: pass the controller's
    ``base_color_map``/``normal_map`` entries or a ``materials`` table in ``flags`` and the
    two map channels appear or disappear exactly as the renderer would honour them.
    ``cluster`` (a cluster id, a ``RepresentationId`` or a ``Geometry``) scopes the list to
    the representation the dropdown is being built for.

    The fallback for a tree without ``atreeviewer.render`` is the pair ``channels.py``
    itself calls unconditional -- ``shade`` and ``vertex_normal``, which every representation
    carries decoded normals for.  Nothing else is guessed here, because a second copy of the
    rules is what let this function drift from the table it mirrored.
    """
    channels = channel_authority()
    if channels is None:  # pragma: no cover - only a broken tree reaches this
        return ["shade", "vertex_normal"]
    return list(channels.available_channels(flags, cluster))


def describe_available_channels(flags: Dict[str, Any],
                               cluster: Any = None) -> List[Dict[str, Any]]:
    """Every channel, whether this asset can show it, and why not.

    The CLI's ``channel`` command answers with this shape (CONTRACT.md section 4), so the
    viewport's "why is ``uv2`` missing" report comes from the same rows instead of a second
    set of reasons written here.  Delegates to ``channels.describe_channels``.
    """
    channels = channel_authority()
    if channels is None:  # pragma: no cover - only a broken tree reaches this
        return []
    return [dict(row) for row in channels.describe_channels(flags, cluster)]


def channel_reason(flags: Dict[str, Any], name: str, cluster: Any = None) -> str:
    """Why ``name`` is or is not offerable, or ``""`` when the table is unreachable."""
    for row in describe_available_channels(flags, cluster):
        if row.get("name") == name:
            return str(row.get("reason") or "")
    return ""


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
        return {
            "id": index,
            "parent": self._parents.get(index),
            "children": children,
            "is_leaf": bool(first_of(row, ("leaf", "is_leaf"), not children)),
            "mip_level": _as_int(row.get("mip_level"), 0),
            "lod_error": _as_float(row.get("lod_error"), 0.0),
            "instance": _positive(row.get("instance")),
            "part": _positive(first_of(row, ("mesh_cluster", "part"), None)),
            "representation_count": _as_int(
                first_of(row, ("representations", "representation_count"), 0), 0),
            "representations": [],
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
        for position, rep in enumerate(reps):
            item = dict(rep) if isinstance(rep, dict) else _rep_fields(rep)
            item.setdefault("node", int(node))
            item.setdefault("index", position)
            out.append(item)
        if out:
            return out
        # Degraded path: dev4's representations() currently raises before it can
        # return anything (it dict()-ifies a RepresentationId).  The controller
        # still knows which cluster it would draw, so the picker shows that one
        # entry instead of an empty list.  Nothing is decided here: the cluster
        # comes from chosen_cluster() and the kind is read back out of the node
        # row the controller produced.
        return self._chosen_entry(node)

    def _chosen_entry(self, node: int) -> List[Dict[str, Any]]:
        cluster = self.chosen_cluster(node)
        if cluster is None or cluster < 0:
            return []
        row = self._row(node)
        kind = _cluster_kind(row, cluster)
        return [{
            "node": int(node),
            "cluster": int(cluster),
            "kind": kind,
            "index": 0,
            "label": "node {0} {1} cluster {2}".format(node, kind, cluster),
            "lod_error": _as_float(row.get("lod_error"), 0.0),
            "selected": True,
            "from_controller_choice": True,
        }]

    def default_representation(self, node: int) -> Optional[Dict[str, Any]]:
        """Ask the controller which representation the viewer shows by default.

        CONTRACT.md section 9.5 assigns that rule to dev1's
        ``AtreeResource.default_representation``.  The UI must not own it, so when
        the controller does not expose it yet this falls back to the entry the
        controller itself picked (``chosen_cluster``), never to a UI-side guess.
        """
        found = self._call_safe(("default_representation",), int(node))
        if found is not None:
            return _rep_fields(found) if not isinstance(found, dict) else dict(found)
        entries = self.representations(node)
        cluster = self.chosen_cluster(node)
        if cluster is None:
            return entries[0] if entries else None
        for entry in entries:
            if _as_int(entry.get("cluster"), -1) == cluster:
                return entry
        return entries[0] if entries else None

    def chosen_cluster(self, node: int) -> Optional[int]:
        value = self._call_safe(("chosen_cluster",), int(node))
        return None if value is None else _as_int(value, -1)

    def choose(self, node: int, ref: Any) -> Optional[Dict[str, Any]]:
        return self._call(("choose", "pick"), int(node), ref)

    def render_items(self) -> List[Any]:
        # Bridged shape: the controller hands back dicts carrying a Geometry, the
        # facade protocol is the (node, cluster, kind) triple the renderer wants.
        out: List[Any] = []
        for item in self._call_safe(("render_items",)) or []:
            if isinstance(item, dict):
                node = _as_int(first_of(item, ("node", "id"), -1), -1)
                cluster = _as_int(item.get("cluster"), -1)
                kind = str(first_of(item, ("kind",), "")
                           or getattr(item.get("geometry"), "kind", "") or "")
                if node >= 0 and cluster >= 0:
                    out.append((node, cluster, kind))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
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
        # The controller broadcasts every event name; the UI only wants selection.
        if str(event) != "selection":
            return
        data = payload if isinstance(payload, dict) else {}
        try:
            nodes = [int(v) for v in (data.get("selected") or [])]
        except Exception:  # pragma: no cover - a listener must not break a command
            return
        for callback in list(self._listeners):
            callback(nodes)

    # ---------------------------------------------------------------- channels
    def available_channels(self, cluster: Optional[int] = None) -> List[str]:
        # Bridged signature: section 9.2 froze available_channels(res,
        # cluster=None); the controller wrapper still takes no argument, so both
        # call shapes are tried and the cluster filter works the day dev4 adds it.
        names = self._call_safe(("available_channels",), cluster)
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

    # ------------------------------------- render switches (section 5 overlay)
    def voxel_backends(self) -> List[str]:
        found = self._call_safe(("voxel_backends",))
        return [str(name) for name in found] if found else []

    def voxel_backend(self) -> str:
        return str(self._call_safe(("voxel_backend",)) or self.stats().get("voxel_backend") or "")

    def set_voxel_backend(self, name: str) -> Optional[Dict[str, Any]]:
        return self._call(("set_voxel_backend",), str(name))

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

    def color_modes(self) -> List[str]:
        found = self._call_safe(("color_modes", "vertex_color_modes"))
        return [str(name) for name in found] if found else []

    def color_mode(self) -> str:
        value = self._call_safe(("color_mode", "vertex_color_mode"))
        return str(value or self.stats().get("vertex_color_mode") or "")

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


def _child_ids(row: Dict[str, Any]) -> List[int]:
    kids = row.get("children")
    if isinstance(kids, (list, tuple)):
        return [int(v) for v in kids if _as_int(v, -1) >= 0]
    return [int(v) for v in (row.get("child0"), row.get("child1"))
            if _as_int(v, -1) >= 0]


def _rep_fields(rep: Any) -> Dict[str, Any]:
    """Read a RepresentationId, or any object, by attribute and never by index."""
    out: Dict[str, Any] = {}
    for name in ("node", "cluster", "kind", "label", "lod_error", "is_voxel",
                 "space", "selected", "index"):
        if hasattr(rep, name):
            out[name] = getattr(rep, name)
    return out


def _cluster_kind(row: Dict[str, Any], cluster: int) -> str:
    """Label an already chosen cluster as mesh, voxel or unknown.

    The cluster itself is the controller's decision; this only reads the node row
    to name it, so no representation rule moves into the UI.
    """
    if cluster < 0:
        return "unknown"
    if _positive(row.get("mesh_cluster")) == cluster:
        return "mesh"
    if _positive(row.get("part")) == cluster:
        return "mesh"
    for value in row.get("voxel_clusters") or ():
        if _as_int(value, -1) == cluster:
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
