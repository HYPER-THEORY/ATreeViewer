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
_last_selection: Dict[str, str] = {}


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

    try:
        adapters = wgpu.gpu.enumerate_adapters_sync()
    except Exception as exc:  # pragma: no cover - depends on driver state
        raise RenderDeviceError(
            "wgpu failed to enumerate adapters: %s: %s" % (type(exc).__name__, exc)
        ) from exc

    _last_selection.clear()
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
        _last_selection["path"] = "adapter index %s override" % index
        return chosen

    if not adapters:
        raise RenderDeviceError("wgpu reported zero adapters on this machine")

    chosen = None
    if backend:
        for adapter in adapters:
            if _adapter_matches(adapter, backend):
                chosen = adapter
                _last_selection["path"] = "backend filter %s" % backend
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
                _last_selection["path"] = "runtime request"
        except Exception as exc:
            # The reason the runtime's own choice failed is kept rather than dropped: the
            # fallback below takes ``adapters[0]``, which may be the integrated part, and a
            # reader of ``describe()`` has to be able to tell "this machine has no discrete
            # GPU" from "the request threw and the first row of the catalog won".
            chosen = None
            _last_selection["reason"] = "%s: %s" % (type(exc).__name__, str(exc).strip()[:200])
        if chosen is None:
            if power_preference == "high-performance" and adapters:
                discrete = [
                    a
                    for a in adapters
                    if "DiscreteGPU" in str(a.info or {}) or "discrete" in str(a.summary).lower()
                ]
                chosen = discrete[0] if discrete else adapters[0]
                _last_selection["path"] = (
                    "discrete scan" if discrete else "catalog order")
            else:
                chosen = adapters[0]
                _last_selection["path"] = "catalog order"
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
    """
    features = tuple(required_features or ())
    key = (_norm(backend), _norm(power_preference), features)
    hit = _CACHE.get(key)
    if hit is not None:
        return hit

    explicit = bool(
        backend or power_preference or os.environ.get("ATREEVIEWER_BACKEND")
    )
    if not explicit:
        if _FORCED_BACKEND[0]:
            # Somebody already chose a backend explicitly. Returning the wgpu
            # global default here could hand back a different (software) device,
            # and buffers created on one device cannot be bound by a pipeline
            # from another, so honour the earlier choice instead.
            return get_device(backend=_FORCED_BACKEND[0])
        try:
            device = wgpu.utils.get_default_device()
        except Exception as exc:  # pragma: no cover
            raise RenderDeviceError(
                "could not create the default wgpu device: %s: %s"
                % (type(exc).__name__, exc)
            ) from exc
        adapter = device.adapter
        entry = (adapter, device, device.queue)
        _CACHE[key] = entry
        if not _last_selection:
            # The device was already wgpu's own default, possibly created by
            # rendercanvas before this module picked anything. The route is genuinely
            # unknown here, and naming that beats leaving the record empty, which a
            # reader would take for "no adapter has been chosen yet".
            _last_selection["path"] = "wgpu global default"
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


def limit(device: Any, name: str, default: int = 0) -> int:
    """Read a device limit by either ``kebab-case`` or ``snake_case`` name."""
    limits = device.limits
    if isinstance(limits, dict):
        return int(limits.get(name.replace("_", "-"), default))
    return int(getattr(limits, name, default))


def describe() -> Dict[str, Any]:
    """Return a JSON-friendly capability summary for the CLI ``stats`` command."""
    adapter, device, queue = get_device()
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
    # A limit the runtime does not report becomes None, never a zero, so callers
    # cannot read "no index buffer allowed" out of wgpu-py simply omitting the
    # key. Of the limits listed above, wgpu-py 0.33 on Vulkan and D3D12 does not
    # report max-index-buffer-size, so uint32 index support has to be assumed.
    return {
        "summary": str(adapter.summary),
        "selection": dict(_last_selection),
        "backend": info.get("backend_type", ""),
        "device": info.get("device", ""),
        "vendor": info.get("vendor", ""),
        "description": info.get("description", ""),
        "adapter_type": info.get("adapter_type", ""),
        "features": sorted(str(f) for f in adapter.features),
        "requested_features": sorted(str(f) for f in device.features),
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
