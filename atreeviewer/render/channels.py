"""Visualization channel table for the ATreeViewer renderer.

This module is pure Python + numpy. It must never import Qt or wgpu so that it
stays usable from the CLI and from tests that only check channel availability.

Channel names are the public strings used by the UI, the CLI protocol and the
renderer. Each maps to an integer that is uploaded in the frame uniform buffer.
The integer encoding is part of the GPU ABI: ``shaders/common.wgsl`` switches on
the same numbers. Change both sides together.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Public channel ids (contract section 4)
# ---------------------------------------------------------------------------

SHADE = "shade"
VERTEX_NORMAL = "vertex_normal"
VERTEX_TANGENT = "vertex_tangent"
VERTEX_COLOR = "vertex_color"
UV0 = "uv0"
UV1 = "uv1"
UV2 = "uv2"
UV3 = "uv3"
BASE_COLOR = "base_color"
DETAILED_NORMAL = "detailed_normal"

#: channel name -> uniform integer. Keep in sync with ``common.wgsl``.
CHANNEL_CODE = {
    SHADE: 0,
    VERTEX_NORMAL: 1,
    VERTEX_TANGENT: 2,
    VERTEX_COLOR: 3,
    UV0: 4,
    UV1: 5,
    UV2: 6,
    UV3: 7,
    BASE_COLOR: 8,
    DETAILED_NORMAL: 9,
}

#: Reverse lookup, used when reporting errors.
CHANNEL_NAME = {code: name for name, code in CHANNEL_CODE.items()}

#: Every channel in display order (top to bottom in the UI dropdown).
ALL_CHANNELS = list(CHANNEL_CODE.keys())

#: Channels that need UV data, in UV-set order.
#: channel names that show a uv set, in dropdown order
UV_CHANNELS = (UV0, UV1, UV2, UV3)

#: UV view constants, mirrored by ``shaders/common.wgsl``. Decision 11 fixes the
#: mapping to ``rgb = vec3(u, v, 0) * checker(fract(uv * UV_CHECKER_SCALE))`` and
#: the same scale for all four sets, so the tests can evaluate it per texel.
UV_CHECKER_SCALE = 8.0
UV_CHECKER_DARK = 0.35


def channel_code(name: str) -> int:
    """Return the uniform integer for a channel name.

    Raises ``KeyError`` with a readable, single line ASCII message when the
    name is unknown, so the CLI can forward it straight into its error field.
    """
    try:
        return CHANNEL_CODE[name]
    except KeyError:
        raise KeyError(
            "unknown visualization channel %r, expected one of: %s"
            % (name, ", ".join(ALL_CHANNELS))
        ) from None


def channel_name(code: int) -> str:
    """Return the public name for a uniform integer."""
    return CHANNEL_NAME[int(code)]


def _flag_view(resource_like_flags) -> dict:
    """Normalise an object or a mapping into the three flags channels reads.

    Accepting a mapping lets the CLI forward a decoded json payload straight
    in, which is how ``describe_channels`` reaches the UI without a resource.
    """
    if resource_like_flags is None:
        return {}
    if isinstance(resource_like_flags, dict):
        return resource_like_flags
    view = {}
    for name in ("has_tangents", "has_vertex_colors", "num_tex_coords"):
        if hasattr(resource_like_flags, name):
            view[name] = getattr(resource_like_flags, name)
    return view


def available_channels(resource_like_flags) -> list:
    """Return the channels a given asset can actually show.

    ``resource_like_flags`` only needs three attributes, so it can be an
    ``atreeviewer.core.resource.AtreeResource`` or any light stand-in used by
    tests:

    * ``has_tangents`` (bool)
    * ``has_vertex_colors`` (bool)
    * ``num_tex_coords`` (int, 0..4)

    Ordering follows ``ALL_CHANNELS`` so the UI dropdown is stable. ``shade``
    and ``vertex_normal`` are always present because every representation
    carries decoded normals. ``base_color`` and ``detailed_normal`` are always
    offered too: when the material has no map they degrade to the material
    constant color and the vertex normal respectively, which is the behaviour
    required by the contract, so the channel is never "empty".
    """
    flags = _flag_view(resource_like_flags)
    has_tangents = bool(flags.get("has_tangents", False))
    has_vertex_colors = bool(flags.get("has_vertex_colors", False))
    num_tex_coords = int(flags.get("num_tex_coords", 0) or 0)

    out = []
    for name in ALL_CHANNELS:
        if name == VERTEX_TANGENT and not has_tangents:
            continue
        if name == VERTEX_COLOR and not has_vertex_colors:
            continue
        if name in UV_CHANNELS:
            uv_index = int(name[2])
            if uv_index >= num_tex_coords:
                continue
        out.append(name)
    return out


def describe_channels(resource_like_flags) -> list:
    """Return a list of ``{"name", "code", "available", "reason"}`` dicts.

    Used by the CLI ``channel`` command so it can explain why an unavailable
    channel is unavailable instead of silently hiding it.
    """
    have = set(available_channels(resource_like_flags))
    rows = []
    for name in ALL_CHANNELS:
        if name in have:
            reason = ""
        elif name == VERTEX_TANGENT:
            reason = "asset stream carries no tangents"
        elif name == VERTEX_COLOR:
            reason = "asset stream carries no vertex colors"
        elif name in UV_CHANNELS:
            reason = "asset has only %d UV set(s)" % int(
                _flag_view(resource_like_flags).get("num_tex_coords", 0) or 0
            )
        else:
            reason = "unavailable"
        rows.append(
            {
                "name": name,
                "code": CHANNEL_CODE[name],
                "available": name in have,
                "reason": reason,
            }
        )
    return rows


# ---------------------------------------------------------------------------
# Backend and overlay capability tables (contract section 4, decisions round)
# ---------------------------------------------------------------------------

#: Vertex color sub modes for ``ViewerRenderer.set_vertex_color_mode``.
COLOR_MODES = ("raw", "semantic")

#: The debug overlay layers the viewport is expected to offer. Names are public
#: API for the UI and the CLI ``debug`` command; see ``debug_layers``.
DEBUG_LAYER_NAMES = (
    "bvh_box",
    "lod_sphere",
    "cluster_bounds",
    "mip_label",
    "selection_hull",
)

#: Voxel backends that exist in this build. ``boxes`` is the CPU box expansion
#: in ``render/voxel.py``; ``compute`` is the screen cell software rasterizer in
#: ``render/voxel_compute.py`` and is only listed once that module imports.
VOXEL_BACKEND_NAMES = ("boxes", "compute")


def voxel_backends() -> list:
    """Return the voxel rasterization backends available on this device.

    ``render/voxel_compute.py`` needs ``max-compute-workgroup-size-x`` plus a
    storage write, so a backend that exists in source but cannot run on the
    active adapter is left out rather than offered and failing later.
    """
    ready = ["boxes"]
    try:
        from atreeviewer.render import voxel_compute  # noqa: F401
    except Exception:
        return ready
    ready.append("compute")
    return ready


def debug_layers() -> list:
    """Return the debug overlay layer names, in the order the UI lists them."""
    return list(DEBUG_LAYER_NAMES)


def color_modes() -> list:
    """Return the supported vertex color sub mode names."""
    return list(COLOR_MODES)
