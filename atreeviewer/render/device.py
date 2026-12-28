"""Process-wide wgpu adapter / device / queue handling.

The contract allows exactly one global mutable singleton in the whole project:
the device returned by ``get_device()``. Everything else in the render package
takes the device as an argument.

Backend selection
-----------------
``get_device()`` prefers the wgpu global default device so that third party
code (rendercanvas, wgpu.utils helpers) shares the same objects. It only
requests its own adapter when the caller forces a backend or asks for a
specific power preference, because the global default cannot be re-selected
once it exists.

Preferred features
------------------
:data:`PREFERRED_FEATURES` names the device features the product wants on that shared device
and renders without. They go to wgpu as *preferred*, never as *required*: the adapter's own
feature set decides, and an adapter that lacks one yields exactly the device this module
returned before the ask existed. That is what keeps a feature request out of the shipped
behaviour -- a demanded feature can fail the call, change which adapter a session lands on, or
split one session across two devices that cannot share buffers. See
:func:`preferred_feature_report` for the outcome of the last ask.

Environment variables
---------------------
``ATREEVIEWER_BACKEND``
    Force an adapter backend. Accepted values (case insensitive):
    ``vulkan``, ``dx12``, ``d3d12``, ``metal``, ``metal_emulated``, ``opengl``,
    ``webgpu``, ``null``, ``cpu``. Matching is done against
    ``adapter.info["backend_type"]`` plus the adapter summary text.
``ATREEVIEWER_POWER_PREFERENCE``
    ``high-performance`` or ``low-power``. Only consulted when no explicit
    adapter argument is given.
``ATREEVIEWER_ADAPTER_INDEX``
    Decimal index into ``wgpu.gpu.enumerate_adapters_sync()``, for debugging.

There is deliberately no ``ATREEVIEWER_MSAA``. The multisample request is a fixed
product decision (``MSAA_SAMPLES``), not a setting: a switch would make "is 4x in
force on this machine?" depend on an environment a reader cannot see from the
reply, and the question is only worth asking because it has one measurable answer
per device. :func:`msaa_sample_count` finds that answer by creating the texture,
and :func:`describe` publishes it together with the refusal reason.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

import wgpu

#: (cache key) -> (adapter, device, queue)
_CACHE: Dict[Any, Tuple[Any, Any, Any]] = {}

#: Formats that carry already-encoded display (gamma) values. The renderer
#: authors colors in display space, so these require a linearization step on
#: write, which is what ``srgb_target_is_linearizing`` reports to the shader.
_SRGB_SUFFIX = "-srgb"


class RenderDeviceError(RuntimeError):
    """Raised when no usable adapter or device can be created."""


def _norm(value: Optional[str]) -> str:
    return (value or "").strip().lower().replace("_", "").replace(" ", "")


_BACKEND_ALIASES = {
    "vulkan": ("vulkan",),
    "metal": ("metal",),
    "metal_emulated": ("metal",),
    "dx12": ("dx12", "d3d12"),
    "d3d12": ("dx12", "d3d12"),
    "opengl": ("opengl", "gl"),
    "webgpu": ("webgpu",),
    "null": ("null", "noop"),
    "cpu": ("cpu", "swiftshader", "llvmpipe", "basic"),
}


def _adapter_backend(adapter: Any) -> str:
    info = getattr(adapter, "info", None) or {}
    try:
        return str(info.get("backend_type", "")).lower()
    except AttributeError:
        return ""


def _adapter_matches(adapter: Any, wanted: str) -> bool:
    needle = _norm(wanted)
    tokens = _BACKEND_ALIASES.get(needle, (needle,))
    hay = _adapter_backend(adapter) + " " + _norm(str(adapter.summary))
    return any(_norm(token) in hay for token in tokens)


#: How :func:`pick_adapter` arrived at the adapter it returned: which branch chose it,
#: and why a branch that could not choose is being skipped. Reset per call, published by
#: :func:`describe`, because "the viewer is on the integrated GPU" is a fact about the
#: picture and not a fact about the asset.
#:
#: The reset happens before the enumeration, not after it: an enumeration that throws has
#: to leave the record genuinely empty rather than still holding the previous call's story,
#: which is what "reset per call" promises and what a ``stats`` reader assumes.
#:
#: ``_last_selection`` is only the working copy of the call in progress. The published
#: record belongs to the adapter it describes (``_selections``), because the process caches
#: a device per request and ``describe()`` reports the cached one -- which is not the one
#: the most recent ``pick_adapter`` call chose. A single module dict made an integrated
#: GPU's report claim the discrete adapter's route, and vice versa.
_last_selection: Dict[str, str] = {}

#: ``adapter key -> route`` for every adapter this module picked, in pick order.  The key
#: describes the GPU rather than the Python object: ``enumerate_adapters_sync`` hands back
#: fresh wrappers and ``device.adapter`` is not the object that was picked, so an
#: object-identity record would report "never picked" for the very GPU it chose.
_selections: Dict[str, Dict[str, str]] = {}

#: Adapters whose selection route stays on record. A machine enumerates a handful, so the
#: ceiling only stops a test suite that keeps fabricating GPUs.
SELECTION_LIMIT = 16


def _adapter_key(adapter: Any) -> str:
    """What identifies ``adapter`` across the wrappers wgpu keeps re-creating."""
    if adapter is None:
        return ""
    try:
        info = dict(getattr(adapter, "info", None) or {})
        name = str(info.get("name", "") or "") or str(getattr(adapter, "summary", ""))
        key = "%s|%s|%s|%s" % (
            info.get("backend_type", ""), info.get("vendor", ""),
            info.get("device", ""), name)
    except Exception:  # pragma: no cover - a fabricated adapter object
        return "object:%d" % id(adapter)
    return key if key.strip("|") else "object:%d" % id(adapter)


def remember_selection(adapter: Any, route: Dict[str, str]) -> None:
    """Attach ``route`` to ``adapter`` as the record of how it was chosen."""
    record = {str(key): str(value) for key, value in route.items()}
    _selections[_adapter_key(adapter)] = record
    while len(_selections) > SELECTION_LIMIT:
        _selections.pop(next(iter(_selections)), None)
    _last_selection.clear()
    _last_selection.update(record)


def selection_for(adapter: Any) -> Dict[str, str]:
    """The recorded route of ``adapter``, or ``{}`` when this module never picked it."""
    hit = _selections.get(_adapter_key(adapter))
    return {} if hit is None else dict(hit)


def last_selection() -> Dict[str, str]:
    """The route the most recent :func:`pick_adapter` call reached, ``{}`` when it failed.

    Diagnostics only.  :func:`describe` publishes :func:`selection_for` instead, because
    the adapter being described is not necessarily the adapter the last call returned.
    """
    return dict(_last_selection)


def pick_adapter(
    backend: Optional[str] = None,
    power_preference: Optional[str] = None,
    fallback: bool = False,
) -> Any:
    """Return an adapter, raising ``RenderDeviceError`` when none matches.

    ``backend`` overrides ``ATREEVIEWER_BACKEND``. ``power_preference``
    overrides ``ATREEVIEWER_POWER_PREFERENCE``.
    """
    backend = backend or os.environ.get("ATREEVIEWER_BACKEND") or None
    power_preference = (
        power_preference or os.environ.get("ATREEVIEWER_POWER_PREFERENCE") or None
    )
    index = os.environ.get("ATREEVIEWER_ADAPTER_INDEX")
    _last_selection.clear()

    try:
        adapters = wgpu.gpu.enumerate_adapters_sync()
    except Exception as exc:  # pragma: no cover - depends on driver state
        raise RenderDeviceError(
            "wgpu failed to enumerate adapters: %s: %s" % (type(exc).__name__, exc)
        ) from exc

    route: Dict[str, str] = {}
    if index:
        try:
            chosen = adapters[int(index)]
        except (ValueError, IndexError):
            raise RenderDeviceError(
                "ATREEVIEWER_ADAPTER_INDEX=%r is not a valid adapter index "
                "(%d adapters available)" % (index, len(adapters))
            ) from None
        # An override is a selection path like any other. Leaving it unrecorded
        # would make ``describe()`` report an empty choice, which a reader cannot
        # tell apart from a device that came from a stale or skipped enumeration.
        route["path"] = "adapter index %s override" % index
        remember_selection(chosen, route)
        return chosen

    if not adapters:
        raise RenderDeviceError("wgpu reported zero adapters on this machine")

    chosen = None
    if backend:
        for adapter in adapters:
            if _adapter_matches(adapter, backend):
                chosen = adapter
                route["path"] = "backend filter %s" % backend
                break
        if chosen is None:
            raise RenderDeviceError(
                "no adapter for backend %r, available: %s"
                % (
                    backend,
                    ", ".join(
                        "%s/%s"
                        % (_adapter_backend(a) or "?", str(a.summary).split(" (")[0])
                        for a in adapters
                    ),
                )
            )
    else:
        # Prefer the GPU the runtime itself would have picked: request_adapter
        # already understands power preference and headless constraints.
        kwargs: Dict[str, Any] = {"force_fallback_adapter": bool(fallback)}
        if power_preference:
            kwargs["power_preference"] = power_preference
        try:
            chosen = wgpu.gpu.request_adapter_sync(**kwargs)
            if chosen is not None:
                route["path"] = "runtime request"
        except Exception as exc:
            # The reason the runtime's own choice failed is kept rather than dropped: the
            # fallback below takes ``adapters[0]``, which may be the integrated adapter, and a
            # reader of ``describe()`` has to be able to tell "this machine has no discrete
            # GPU" from "the request threw and the first row of the catalog won".
            chosen = None
            route["reason"] = "%s: %s" % (type(exc).__name__, str(exc).strip()[:200])
        if chosen is None:
            if power_preference == "high-performance" and adapters:
                discrete = [
                    a
                    for a in adapters
                    if "DiscreteGPU" in str(a.info or {}) or "discrete" in str(a.summary).lower()
                ]
                chosen = discrete[0] if discrete else adapters[0]
                route["path"] = (
                    "discrete scan" if discrete else "catalog order")
            else:
                chosen = adapters[0]
                route["path"] = "catalog order"
    remember_selection(chosen, route)
    return chosen


def srgb_target_is_linearizing(fmt: str) -> bool:
    """True when writing ``c`` to a target of ``fmt`` stores ``srgb_encode(c)``.

    The renderer always authors colors in display (sRGB) space, so a target
    whose name ends in ``-srgb`` needs the shader to linearize first; otherwise
    the value would be gamma encoded twice and the on-screen pixels would not
    match the requested colors.
    """
    return _SRGB_SUFFIX in str(fmt).lower().replace("_", "-")


def preferred_canvas_format(context: Any, adapter: Any = None) -> str:
    """Choose the canvas texture format to configure.

    Prefers a non-sRGB format so display-referred colors pass through the
    GPU untouched. Falls back to the context's own preference. Callers may
    still pass anything to ``ViewerRenderer``, which handles both cases.
    """
    adapter = adapter if adapter is not None else get_device()[0]
    try:
        want = str(context.get_preferred_format(adapter))
    except Exception:
        want = ""
    if not srgb_target_is_linearizing(want):
        return want
    # Scan the context's own advertised formats for a linear twin.
    caps = getattr(context, "_capabilities", None) or {}
    for fmt in caps.get("formats", []):
        if not srgb_target_is_linearizing(fmt):
            return fmt
    return want


#: Backend chosen by an explicit get_device or adapter_catalog call. A list so
#: the module level name stays rebindable without a global statement.
_FORCED_BACKEND: List[str] = [""]


#: Features the product wants on the shared device and can render without.
#: ``primitive-index`` is what lets the ARP indexed visibility arm read
#: ``@builtin(primitive_index)`` at the fragment stage (measured on this backend: the vertex
#: stage refuses that builtin whatever the device carries, and without the device feature the
#: WGSL ``enable primitive_index;`` directive is refused at parse time for the whole module).
#: It has to arrive on the device the whole session shares, because buffers created on one
#: device cannot be bound by a pipeline from another -- which is why :func:`get_device` hands
#: back ``wgpu.utils.get_default_device()`` rather than its own adapter. A hard requirement
#: cannot be expressed on that door at all, and would turn a machine without the feature into a
#: ``RenderDeviceError`` before a single frame. So the ask goes through wgpu's soft door, whose
#: own definition is the rule wanted here: preferred features are intersected with
#: ``adapter.features`` inside ``get_default_device`` -- against the very adapter the device is
#: about to come from -- so an adapter that lacks them yields today's device and no error.
#: Being preferred also means an adapter that stops offering it costs a slower draw, never a
#: broken one, which is the only degradation shape compatible with "ARP off stays byte
#: identical".
#:
#: One door is deliberately left alone: a call that names a backend, a power preference or its
#: own ``required_features`` -- including ``ATREEVIEWER_BACKEND``, which nothing in the product
#: sets and which exists for a developer comparing adapters -- builds its device through
#: ``adapter.request_device_sync`` with exactly the list it was handed, and the cost is that the
#: indexed ARP arm stays inert on a session that forced its own backend. Two of those explicit
#: calls are measured ones and each now states its own contract rather than inheriting this one:
#: ``render/gpu_time.py`` asks for ``timestamp-query`` alone, because its probe runs a compute
#: kernel and encodes no visibility raster, while ``tools/gpu_frame_time.py`` asks for its
#: timestamp features AND for the names in :data:`PREFERRED_FEATURES` that the adapter offers --
#: because a millisecond budget is a claim about the frame the product ships, and the shipped
#: frame is the indexed one. ``DeviceFeatureRequestTest`` pins what reaches that adapter either
#: way. :func:`preferred_feature_report` still says an empty ``asked`` lane means the shared door
#: was never the one taken.
PREFERRED_FEATURES: Tuple[str, ...] = ("primitive-index",)

#: The outcome of the most recent shared-device feature ask (``asked``, ``granted``,
#: ``error``), published by :func:`preferred_feature_report` and reset on every
#: :func:`get_device` call that takes the shared door. Three lanes because the three outcomes
#: are different facts: asked and carried, asked and dropped by the adapter, and never asked
#: because a device already existed. ``describe()`` reports it because "the indexed arm is
#: absent" must not read as "the indexed arm was never written".
_preferred: Dict[str, Any] = {}


def preferred_feature_report() -> Dict[str, Any]:
    """The preferred-feature record of the last shared-device door, freshly empty if it never ran."""
    return {
        "asked": list(_preferred.get("asked", ())),
        "granted": list(_preferred.get("granted", ())),
        "error": str(_preferred.get("error", "")),
    }


def _prefer_shared_device_features() -> None:
    """Ask the shared default device for :data:`PREFERRED_FEATURES` before it is created.

    ``wgpu.utils.preconfigure_default_device`` is the documented door for this and it is
    additive: it unions the wish into the helper's device arguments, and the union is filtered
    against the adapter when ``get_default_device`` builds the device. Doing it here rather than
    at import time is what makes the ask belong to the device this module is about to create
    instead of being a side effect of importing the package.

    Nothing in here can break a frame. The call raises once a default device exists --
    rendercanvas or an earlier caller got there first -- and that is recorded as ``error`` and
    dropped, leaving the shared device exactly as it would have been; the ARP indexed arm then
    downgrades to the shipped non-indexed draw on its own ``device.features`` gate. The
    attribute is read off ``wgpu.utils`` at call time instead of imported, so a wheel without
    the hook takes the same recorded no-op path.
    """
    asked = tuple(str(f) for f in PREFERRED_FEATURES)
    _preferred.clear()
    _preferred["asked"] = list(asked)
    _preferred["granted"] = []
    _preferred["error"] = ""
    if not asked:
        return
    preconfigure = getattr(wgpu.utils, "preconfigure_default_device", None)
    if not callable(preconfigure):  # pragma: no cover - a wheel without the hook
        _preferred["error"] = "wgpu.utils.preconfigure_default_device is not available"
        return
    try:
        preconfigure("atreeviewer.render.device", preferred_features=set(asked))
    except Exception as exc:
        # ``_exception_line`` rather than an inline ``str(exc)``: the same reason the MSAA probe
        # has one -- formatting someone else's exception must not be the thing that escapes.
        _preferred["error"] = _exception_line(exc)


def _record_preferred_grant(device: Any) -> None:
    """Read :data:`PREFERRED_FEATURES` back off the device that came from the shared door.

    The grant is read off the object rather than trusted from the ask, the rule
    :func:`msaa_sample_count` applies to a sample count: an adapter that dropped the feature,
    and a hook that never ran, have to stay tellable apart from a device that carries it. A
    device object with no ``features`` attribute (the suite's stubs) answers "nothing".
    """
    if not _preferred:
        return
    try:
        carried = {str(f) for f in (getattr(device, "features", None) or ())}
    except Exception:  # pragma: no cover - a fabricated feature set
        carried = set()
    _preferred["granted"] = sorted(f for f in _preferred["asked"] if f in carried)


def get_device(
    backend: Optional[str] = None,
    power_preference: Optional[str] = None,
    required_features: Optional[Tuple[str, ...]] = None,
) -> Tuple[Any, Any, Any]:
    """Return ``(adapter, device, queue)``, cached process-wide.

    With no arguments this is the contract's ``get_device()`` and reuses the
    wgpu global default device when one has not been created yet, so objects
    stay shareable with rendercanvas. Forcing a backend creates (and caches) a
    dedicated device instead.

    The shared door is the only one that reads :data:`PREFERRED_FEATURES`, through
    :func:`_prefer_shared_device_features`, and it reads them as wishes rather than demands:
    an argument-free call still returns the same object it returned before, on the same
    adapter, and the only thing a grant changes about it is the set the device advertises.
    An explicit call -- a backend, a power preference, or a ``required_features`` tuple --
    states its own contract and gets exactly that, so :func:`gpu_time.timestamp_probe` keeps
    the one-feature device it was measured with instead of acquiring a second feature nobody
    asked for.
    """
    features = tuple(required_features or ())
    key = (_norm(backend), _norm(power_preference), features)
    hit = _CACHE.get(key)
    if hit is not None:
        return hit

    explicit = bool(
        backend or power_preference or features
        or os.environ.get("ATREEVIEWER_BACKEND")
    )
    # A feature request is as explicit as a backend name. It used to be ignored here, so
    # ``get_device(required_features=("depth-clip-control",))`` fell through to the wgpu
    # global default below -- a door that never reads the adapter's feature list, never
    # builds the ``missing`` report, and hands back a device that cannot answer the ask.
    # The feature check and the ``request_device`` handoff only exist on the explicit path.
    forced = _FORCED_BACKEND[0]
    if forced and not (backend or power_preference or os.environ.get("ATREEVIEWER_BACKEND")):
        # Somebody already chose a backend explicitly. Returning the wgpu
        # global default here could hand back a different (software) device,
        # and buffers created on one device cannot be bound by a pipeline
        # from another, so honour the earlier choice instead. Carrying the
        # features through the call is the whole point: dropping them here is
        # how a request came back satisfied by a device that lacks them. ``features``
        # rather than ``required_features`` because the argument may be any iterable, and
        # the one pass through it above already consumed it.
        return get_device(backend=forced, required_features=features)
    if not explicit:
        _prefer_shared_device_features()
        try:
            device = wgpu.utils.get_default_device()
        except Exception as exc:  # pragma: no cover
            raise RenderDeviceError(
                "could not create the default wgpu device: %s: %s"
                % (type(exc).__name__, exc)
            ) from exc
        _record_preferred_grant(device)
        adapter = device.adapter
        entry = (adapter, device, device.queue)
        _CACHE[key] = entry
        if not selection_for(adapter):
            # The device was already wgpu's own default, possibly created by
            # rendercanvas before this module picked anything. The route is genuinely
            # unknown here, and naming that beats leaving the record empty, which a
            # reader would take for "no adapter has been chosen yet".
            remember_selection(adapter, {"path": "wgpu global default"})
        return entry

    chosen = backend or os.environ.get("ATREEVIEWER_BACKEND", "").strip()
    if chosen:
        _FORCED_BACKEND[0] = _norm(chosen)
    adapter = pick_adapter(
        backend=backend,
        power_preference=power_preference,
    )
    have = set(str(f) for f in adapter.features)
    missing = [f for f in features if f not in have]
    if missing:
        raise RenderDeviceError(
            "adapter %s lacks required feature(s): %s"
            % (adapter.summary, ", ".join(missing))
        )
    try:
        device = adapter.request_device_sync(
            label="atreeviewer", required_features=list(features)
        )
    except Exception as exc:
        raise RenderDeviceError(
            "could not create a device on adapter %s: %s: %s"
            % (adapter.summary, type(exc).__name__, exc)
        ) from exc
    entry = (adapter, device, device.queue)
    _CACHE[key] = entry
    return entry


#: The sample count the project requests, for every frame, on every device. It is the
#: single source of truth for that request: the renderer builds its pipelines against
#: :func:`msaa_sample_count`, and nothing in the product lets a caller lower it.
MSAA_SAMPLES = 4

#: ``(adapter key, id(device), color format, depth format) -> (samples, note, device)``
#: for every probe this module ran. The value keeps a reference to the device on purpose:
#: a key built from ``id(device)`` is only honest while that object cannot be collected
#: and its address recycled under a different device, and :func:`reset_device_cache`
#: drops both together. The ceiling follows ``SELECTION_LIMIT``: a test suite that keeps
#: fabricating devices must not grow this dict without bound.
_MSAA_PROBES: Dict[Tuple[str, int, str, str], Tuple[int, str, Any]] = {}
_MSAA_PROBE_LIMIT = 16

#: The probe answer of the most recent :func:`msaa_sample_count` call, as the working
#: copy of that call (``samples``, ``note``). Same shape of argument as
#: ``_last_selection`` above: the rejection sentence is a fact a ``stats`` reader needs,
#: and a function that returns only the int would leave "requested 4, got 1" without a
#: reason anywhere outside the traceback that never escapes the probe.
_last_msaa: Dict[str, Any] = {}


def last_msaa_note() -> str:
    """The refusal sentence of the most recent :func:`msaa_sample_count` call, ``""`` on grant.

    The public door to ``_last_msaa``, the same shape as :func:`last_selection` for the
    adapter route: ``msaa_sample_count`` is frozen to answer only an ``int``, so the probe
    note reaches its other consumer -- the renderer's ``stats()["msaa_fallback"]`` -- only
    through here. A renderer that re-worded the refusal itself would report a second,
    slightly different sentence for one measurement.
    """
    return str(_last_msaa.get("note", ""))


def _exception_line(exc: BaseException) -> str:
    """``"TypeError: message"`` for ``exc``, taken apart defensively.

    :func:`msaa_sample_count` promises never to raise, and formatting an exception is not
    a safe operation: ``str(exc)`` runs raiser-owned code, and a fabricated exception with
    a throwing ``__str__`` escaped the probe through exactly this interpolation until a
    crafted case was run against it.
    """
    try:
        name = type(exc).__name__
    except Exception:  # pragma: no cover - pathological metaclass
        name = "Exception"
    try:
        text = str(exc).strip()[:200]
    except Exception:
        text = "<unprintable>"
    return "%s: %s" % (name, text) if text else name


def msaa_sample_count(
    adapter: Any = None,
    device: Any = None,
    color_format: str = "rgba8unorm",
    depth_format: str = "depth24plus-stencil8",
) -> int:
    """Return the sample count usable on ``device``: ``MSAA_SAMPLES`` or ``1``.

    Never raises.  WebGPU's core promise is that a conformant implementation accepts
    ``sample_count=4`` for both formats the renderer attaches (``rgba8unorm`` color and
    ``depth24plus-stencil8`` depth), and a ``sample_mask`` of ``0xFFFFFFFF`` needs no
    ``multisample`` feature at all -- but wgpu-py also exposes the OpenGL backend, and the
    null backend if a wheel compiles it in, and neither is held to that conformance bar.
    So the answer this function gives is not the spec's, it is the device's: the probe
    creates exactly the texture a render pass would attach, once per format, and 4x is
    in force only if both creations succeed *and* both textures come back reporting
    ``sample_count == 4``. Reading the count back is not decoration: a backend that
    clamps the request instead of refusing it raises nothing, and the only trace of the
    clamp is the object it hands back.

    The temporary textures are released with ``_release()`` on every exit path, so the
    probe leaves no GPU object behind and cannot land in any allocation or leak count.
    The result is cached per ``(adapter, device, formats)`` because the renderer asks on
    every target rebuild; the refusal reason of the most recent call is published by
    :func:`describe` as ``msaa_note``, since "fell back to 1x" has to stay distinguishable
    from "never asked".
    """
    if device is None:
        # Only the device is fetched here. ``get_device()`` also returns an adapter, but
        # storing it over the caller's used to key the probe on the cached default's GPU
        # even when a different card was named in (measured: any adapter argument still
        # probed the global device, and the cache entry claimed the wrong card). The
        # ``adapter is None`` branch below already resolves the device's own adapter.
        try:
            _cached_adapter, device, _queue = get_device()
            if adapter is None:
                adapter = _cached_adapter
        except Exception as exc:  # a machine with no device also has no 4x
            _last_msaa.clear()
            _last_msaa.update({
                "samples": 1,
                "note": "no device to probe: %s" % _exception_line(exc),
            })
            return 1
    if adapter is None:
        adapter = getattr(device, "adapter", None)

    key = (_adapter_key(adapter), id(device), str(color_format), str(depth_format))
    hit = _MSAA_PROBES.get(key)
    if hit is not None:
        _last_msaa.clear()
        _last_msaa.update({"samples": hit[0], "note": hit[1]})
        return hit[0]

    samples = MSAA_SAMPLES
    note = ""
    for fmt in (str(color_format), str(depth_format)):
        texture = None
        try:
            texture = device.create_texture(
                size=(4, 4, 1),
                mip_level_count=1,
                sample_count=MSAA_SAMPLES,
                dimension="2d",
                format=fmt,
                usage=wgpu.TextureUsage.RENDER_ATTACHMENT,
            )
            # Read the grant back off the object instead of trusting the request.
            # ``GPUTexture.sampleCount`` is a readonly attribute of the interface (the
            # vendored ``webgpu.idl`` declares it), so every conformant backend answers
            # it, and the backends this probe exists because they are not held to the
            # conformance bar -- OpenGL, and a null backend if one is compiled in -- are
            # precisely the ones that clamp a 4 to a 1 without raising. A clamp that
            # goes unread makes this function answer 4 for a device that will not give
            # 4, and ``describe()``/``stats()["msaa_samples"]`` report it as the grant.
            # ``renderer._build_msaa_pair`` already treats the same mismatch as a
            # refusal; leaving the probe blind is the second lane disagreeing with the
            # first, which is the bug the single probe was introduced to close.
            #
            # Absent means "no evidence", not "refused": the fabricated textures in this
            # project's own recorder do not carry the attribute at all, and a device that
            # created the texture without complaint keeps its grant.
            granted = getattr(texture, "sample_count", None)
            if granted is not None and int(granted) != MSAA_SAMPLES:
                samples = 1
                note = ("%s at sample_count=%d was answered with %d samples "
                        "(a silent downgrade counts as a refusal)"
                        % (fmt, MSAA_SAMPLES, int(granted)))
        except Exception as exc:
            samples = 1
            # ``_exception_line`` rather than an inline ``str(exc)``: a refusal whose
            # ``__str__`` throws would otherwise raise out of the ``except`` handler and
            # break the never-raises promise at its most ironic moment (the device said
            # no, and formatting the no is what escapes).
            note = "%s at sample_count=%d was refused: %s" % (
                fmt, MSAA_SAMPLES, _exception_line(exc))
        finally:
            if texture is not None:
                release = getattr(texture, "_release", None)
                if callable(release):
                    # ``_release`` runs on the ``finally`` path, so an unguarded raise here
                    # escapes even when the create succeeded: a real device whose backing
                    # store is already gone throws RuntimeError from ``_release`` (measured
                    # with a fake that raises), and the probe would propagate it. Best-effort
                    # release only; the promise is that nothing leaves this function.
                    try:
                        release()
                    except Exception:
                        pass
        if texture is None and not note:
            # A create that returned nothing is a refusal a conformant device cannot
            # perform, but fake devices exist in this project's tests, and the absence
            # of an exception is not evidence that the texture was made.
            samples = 1
            note = ("%s at sample_count=%d produced no texture"
                    % (fmt, MSAA_SAMPLES))
        if samples == 1:
            break

    _MSAA_PROBES[key] = (samples, note, device)
    while len(_MSAA_PROBES) > _MSAA_PROBE_LIMIT:
        _MSAA_PROBES.pop(next(iter(_MSAA_PROBES)), None)
    _last_msaa.clear()
    _last_msaa.update({"samples": samples, "note": note})
    return samples


def limit(device: Any, name: str, default: int = 0) -> int:
    """Read a device limit by either ``kebab-case`` or ``snake_case`` name."""
    limits = device.limits
    if isinstance(limits, dict):
        return int(limits.get(name.replace("_", "-"), default))
    return int(getattr(limits, name, default))


def describe() -> Dict[str, Any]:
    """Return a JSON-friendly capability summary for the CLI ``stats`` command."""
    try:
        adapter, device, queue = get_device()
    except Exception:
        # Contract 9.5 with 10.98: an unmeasured answer is None, never a number that
        # reads like one. Without this guard ``describe()`` propagated the RuntimeError
        # (measured red in the MSAA acceptance suite) and a status line had no report
        # at all -- the three msaa lanes above have to stay distinguishable from a
        # driver that refused multisampling, so the whole summary answers unmeasured,
        # and the limits dict stays a dict because callers index it unconditionally.
        return {
            "summary": None,
            "selection": {},
            "backend": None,
            "device": None,
            "vendor": None,
            "description": None,
            "adapter_type": None,
            "features": None,
            "requested_features": None,
            # An empty report, not the last one this process made: no door ran on a machine
            # that produced no device, and a stale ask from an earlier call would read as an
            # answer about this one.
            "preferred_features": {"asked": [], "granted": [], "error": ""},
            "msaa_requested": None,
            "msaa_samples": None,
            "msaa_note": None,
            "limits": {},
        }
    limits = device.limits
    if isinstance(limits, dict):
        lim = dict(limits)
    else:  # pragma: no cover - other backends
        lim = {
            n: getattr(limits, n)
            for n in dir(limits)
            if not n.startswith("_") and not callable(getattr(limits, n))
        }
    info = dict(getattr(adapter, "info", None) or {})
    interesting = [
        "max_texture_dimension_2d",
        "max_storage_buffer_binding_size",
        "max_uniform_buffer_binding_size",
        "max_index_buffer_size",
        "max_buffer_size",
        "max_bind_groups",
        "max_vertex_buffers",
        "min_storage_buffer_offset_alignment",
        "min_uniform_buffer_offset_alignment",
    ]
    kebab = {k.replace("_", "-"): v for k, v in lim.items()}
    # Multisampling is a fixed request, so the report has to carry the outcome of the
    # probe rather than the size of the wish. ``msaa_samples`` distinguishes "4x is in
    # force" from "fell back to 1x" and ``msaa_note`` names why; both are per-device
    # facts, which is why they sit beside ``selection`` (which card, and how we got it)
    # rather than inside it -- ``selection`` is reset on every ``pick_adapter`` call and
    # only ever records the route, while this probe result belongs to the cached device.
    # The no-device case never reaches here: it answers from the guard above, where all
    # three lanes are None.
    msaa_samples = msaa_sample_count(adapter=adapter, device=device)
    # A limit the runtime does not report becomes None, never a zero, so callers
    # cannot read "no index buffer allowed" out of wgpu-py simply omitting the
    # key. Of the limits listed above, wgpu-py 0.33 on Vulkan and D3D12 does not
    # report max-index-buffer-size, so uint32 index support has to be assumed.
    return {
        "summary": str(adapter.summary),
        # The route of the adapter this report describes, not of whatever
        # ``pick_adapter`` was last asked about: the process caches a device per request,
        # so those two are different GPUs whenever a second backend was asked for.
        "selection": selection_for(adapter),
        "backend": info.get("backend_type", ""),
        "device": info.get("device", ""),
        "vendor": info.get("vendor", ""),
        "description": info.get("description", ""),
        "adapter_type": info.get("adapter_type", ""),
        "features": sorted(str(f) for f in adapter.features),
        "requested_features": sorted(str(f) for f in device.features),
        # What this module asked the shared device for, and what it came back carrying.
        # ``requested_features`` already holds the truth about the device, so this lane is not
        # evidence -- it is the difference between "nothing was asked" and "it was asked and the
        # adapter dropped it", which is the sentence an absent indexed ARP arm needs.
        "preferred_features": preferred_feature_report(),
        "msaa_requested": MSAA_SAMPLES,
        "msaa_samples": msaa_samples,
        "msaa_note": last_msaa_note(),
        "limits": {k: kebab.get(k.replace("_", "-")) for k in interesting},
    }


def adapter_catalog() -> List[Dict[str, str]]:
    """Every adapter visible on this machine (diagnostics only)."""
    rows = []
    for adapter in wgpu.gpu.enumerate_adapters_sync():
        info = dict(getattr(adapter, "info", None) or {})
        rows.append(
            {
                "summary": str(adapter.summary),
                "backend": info.get("backend_type", ""),
                "device": info.get("device", ""),
                "features": len(adapter.features),
            }
        )
    return rows


def reset_device_cache() -> None:
    """Drop cached devices. Test-only; does not destroy the wgpu devices."""
    _CACHE.clear()
    # Probe results are keyed by ``id(device)`` of a dropped device, whose address can be
    # reused by the next one, so they leave together or a fabricated successor inherits the
    # verdict of the device it replaced.
    _MSAA_PROBES.clear()
    _last_msaa.clear()
    # Same argument, one door earlier: the preferred-feature record describes the shared
    # device this module last built, and once that entry is dropped the report has to read
    # "nothing asked" rather than keep answering for a device nobody holds.
    _preferred.clear()
