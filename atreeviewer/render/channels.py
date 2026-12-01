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

#: UV view constants, mirrored by ``shaders/common.wgsl`` under the same names.
#: Decision 11 fixes the mapping to ``rgb = vec3(u, v, 0) * checker(fract(uv *
#: UV_TILE_N))`` and the same scale for all four sets, so the tests can evaluate
#: it per texel. Contract 9.2 freezes the spelling: ``UV_TILE_N`` and ``UV_DARK``
#: must be the identifier on both sides of the ABI.
UV_TILE_N = 8.0
UV_DARK = 0.35

#: Semantic ``vertex_color`` encoding, contract 9.2: the stored rgb is dimmed by
#: these factors and the stored alpha (the NDF anisotropy the voxel builder
#: writes) is drawn in the blue lane instead. ``common.wgsl`` uses the identical
#: literal and ``tests/test_render_channels.py`` greps for it, so the two sides
#: cannot drift apart silently.
VERTEX_COLOR_SEMANTIC_SCALE = (0.6, 0.6, 0.15)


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
    """Normalise an object or a mapping into the flags channels reads.

    Accepting a mapping lets the CLI forward a decoded json payload straight
    in, which is how ``describe_channels`` reaches the UI without a resource.
    """
    if resource_like_flags is None:
        return {}
    if isinstance(resource_like_flags, dict):
        return dict(resource_like_flags)
    view = {}
    for name in ("has_tangents", "has_vertex_colors", "num_tex_coords"):
        if hasattr(resource_like_flags, name):
            view[name] = getattr(resource_like_flags, name)
    return view


# ---------------------------------------------------------------------------
# Material table reading (shared with ``materials_gpu``, contract 9.5)
# ---------------------------------------------------------------------------

_NAME_KEYS = ("name", "path", "usd_path")
_BC_KEYS = ("base_color_map_path", "base_color_map", "diffuse_texture")
_NM_KEYS = ("normal_map_path", "normal_map", "normal_texture")
_CLIP_KEYS = ("alpha_clip", "alpha_threshold")
_TWO_SIDED_KEYS = ("double_sided", "two_sided", "is_two_sided", "double_side")
_COLOR_KEYS = ("base_color", "base_color_factor", "diffuse_color", "color")

#: The voxel builder resolves ``double_sided`` from the material name until
#: dev1's ``MaterialParams.double_sided`` lands as a real bool (contract 9.5).
#: Substring, case insensitive, matching decision 15.
TWO_SIDED_NAME_TOKEN = "twosided"


def _attr(source, names, default=None):
    """First present value among ``names`` on a mapping or an object.

    An empty string counts as absent because the CLI table initialises both map
    slots to ``""`` meaning "no texture assigned yet". ``False`` and ``0.0`` are
    returned untouched, they are meaningful for the bool and float slots.
    """
    if source is None:
        return default
    if isinstance(source, dict):
        for name in names:
            if name in source:
                value = source[name]
                if value is not None and value != "":
                    return value
        return default
    for name in names:
        value = getattr(source, name, None)
        if value is not None and value != "":
            return value
    return default


def material_entries(table) -> list:
    """Return one plain dict per material for any table shape.

    ``atreeviewer.core.materials.MaterialTable`` exposes ``params(index)`` plus a
    ``names`` list, the CLI forwards a list of dicts with ``base_color_map`` and
    ``normal_map`` keys, and the tests use dataclasses. This is the only place
    that knows those spellings, so ``available_channels`` and
    ``materials_gpu.MaterialLibrary.sync`` cannot drift apart.

    Every returned dict carries ``index``, ``name``, ``base_color_map_path``,
    ``normal_map_path``, ``alpha_clip``, ``double_sided`` (``None`` when the
    table does not resolve it), ``base_color`` and ``source``.
    """
    if table is None:
        return []
    if isinstance(table, dict):
        if any(key in table for key in ("materials", "params", "entries")):
            for key in ("materials", "params", "entries"):
                if isinstance(table.get(key), (list, tuple)):
                    return material_entries(table[key])
            return []
        # A single material record, not a table.
        table = [table]
    raw = None
    names = None
    params = getattr(table, "params", None)
    if callable(params):
        # The core MaterialTable: len(table) names, params(i) their state.
        try:
            count = len(table)
        except TypeError:
            count = 0
        raw = []
        for index in range(count):
            try:
                raw.append(params(index))
            except Exception:
                raw.append(None)
        names = getattr(table, "names", None)
        if names is None or not hasattr(names, "__getitem__"):
            names = None
    if raw is None:
        for key in ("materials", "entries", "params"):
            value = getattr(table, key, None)
            if isinstance(value, (list, tuple)):
                raw = list(value)
                break
    if raw is None:
        try:
            raw = list(table)
        except TypeError:
            return []
    out = []
    for index, source in enumerate(raw):
        name = _attr(source, _NAME_KEYS, None)
        if name is None and names is not None:
            try:
                name = names[index]
            except Exception:
                name = None
        if name is None and isinstance(source, (list, tuple)) and source:
            name = source[0]
        two_sided = _attr(source, _TWO_SIDED_KEYS, None)
        if two_sided is None and name is not None:
            # dev1 has not shipped the resolved bool yet. Derive it from the
            # name exactly as decision 15 does, so the behaviour is right today
            # and a real double_sided field simply takes precedence.
            two_sided = TWO_SIDED_NAME_TOKEN in str(name).lower()
        out.append(
            {
                "index": index,
                "name": str(name) if name is not None else "material_%d" % index,
                "base_color_map_path": _attr(source, _BC_KEYS, None),
                "normal_map_path": _attr(source, _NM_KEYS, None),
                "alpha_clip": _attr(source, _CLIP_KEYS, None),
                "double_sided": None if two_sided is None else bool(two_sided),
                "base_color": _attr(source, _COLOR_KEYS, None),
                "source": source,
            }
        )
    return out


def _material_table_of(resource):
    """Return a material table reachable from ``resource``, or ``None``.

    ``None`` means "the caller gave us no material information at all", which is
    different from "an empty table". ``available_channels`` hides the map
    channels only for the second case, because contract section 5 requires a
    missing map to degrade rather than to disappear: a viewer that has not built
    its material state yet must still be able to select ``base_color``.
    """
    if isinstance(resource, dict):
        for key in ("materials", "material_table", "params"):
            if key in resource:
                return resource[key]
        return None
    for attr in ("materials", "material_table", "viewer_materials"):
        value = getattr(resource, attr, None)
        if value is not None:
            return value
    return None


def _used_materials(resource, cluster):
    """Material indices one cluster references, or ``None`` when unknown."""
    if cluster is None or resource is None:
        return None
    getter = getattr(resource, "material_ids_of_cluster", None)
    if not callable(getter):
        return None
    try:
        ids = list(getter(int(cluster)))
    except Exception:
        return None
    if not ids:
        return None
    return set(int(value) for value in ids)


def map_presence(resource, cluster=None):
    """Return ``(has_base_color_map, has_normal_map, known)``.

    ``known`` is False when no table is reachable, in which case the caller
    keeps both channels. When a table exists only the materials the cluster
    actually uses are considered, so an asset whose selected part has no texture
    does not offer a channel that would paint flat white.
    """
    table = _material_table_of(resource)
    if table is None:
        # The UI facade shape passes the two booleans directly in a mapping.
        if isinstance(resource, dict) and any(
            key in resource for key in _BC_KEYS + _NM_KEYS
        ):
            bc = any(bool(resource.get(key)) for key in _BC_KEYS)
            nm = any(bool(resource.get(key)) for key in _NM_KEYS)
            return bc, nm, True
        return False, False, False
    wanted = _used_materials(resource, cluster)
    bc = False
    nm = False
    for row in material_entries(table):
        if wanted is not None and row["index"] not in wanted:
            continue
        bc = bc or bool(row["base_color_map_path"])
        nm = nm or bool(row["normal_map_path"])
    if wanted is not None and not bc and not nm:
        # The filter can be wrong when a cluster carries no material ranges;
        # fall back to the whole table before deciding to hide a channel.
        for row in material_entries(table):
            bc = bc or bool(row["base_color_map_path"])
            nm = nm or bool(row["normal_map_path"])
    return bc, nm, True


def cluster_is_voxel(resource, cluster):
    """True/False for a cluster id, or ``None`` when the kind is unknowable.

    Accepts what the callers actually hand over: an int cluster id, a
    ``core.model.RepresentationId`` (read by attribute, never unpacked, contract
    9.1) or an already decoded ``Geometry``.
    """
    if cluster is None:
        return None
    kind = getattr(cluster, "kind", None)
    if isinstance(kind, str) and kind:
        return kind == "voxel"
    is_voxel = getattr(cluster, "is_voxel", None)
    if isinstance(is_voxel, bool):
        return is_voxel
    if resource is None or isinstance(resource, dict):
        return None
    try:
        index = int(getattr(cluster, "cluster", cluster))
    except (TypeError, ValueError):
        return None
    probe = getattr(resource, "is_voxel_cluster", None)
    if callable(probe):
        try:
            return bool(probe(index))
        except Exception:
            pass
    clusters = getattr(resource, "clusters", None)
    try:
        flags = clusters["flags"]
        if index < 0 or index >= int(flags.shape[0]):
            return None
        return (int(flags[index]) & 1) != 0
    except Exception:
        return None


def available_channels(resource, cluster=None) -> list:
    """Return the channels a given asset can actually show (contract 9.2).

    ``resource`` needs only three attributes, so it can be an
    ``atreeviewer.core.resource.AtreeResource``, the light stand-in used by the
    tests, or a plain capability mapping:

    * ``has_tangents`` (bool)
    * ``has_vertex_colors`` (bool)
    * ``num_tex_coords`` (int, 0..4)

    ``cluster`` selects the representation the list is computed for and may be a
    cluster id, a ``RepresentationId`` or a ``Geometry``. The rules are:

    * ``shade`` and ``vertex_normal`` are always present, every representation
      carries decoded normals.
    * ``vertex_tangent`` needs ``has_tangents``.
    * ``vertex_color`` is present for every **voxel** cluster because the voxel
      builder always writes the color slot, even when the mesh attribute stream
      has none (contract 9.3). A **mesh** cluster needs ``has_vertex_colors``.
      Without a cluster argument the header flag decides.
    * ``uvN`` needs ``num_tex_coords > N``.
    * ``base_color`` and ``detailed_normal`` are offered when a reachable
      material table has the matching map assigned. With no table at all both
      stay listed, because contract section 5 requires a missing map to degrade
      to the constant color or the vertex normal instead of vanishing.

    Ordering follows ``ALL_CHANNELS`` so the UI dropdown is stable.
    """
    flags = _flag_view(resource)
    has_tangents = bool(flags.get("has_tangents", False))
    has_vertex_colors = bool(flags.get("has_vertex_colors", False))
    num_tex_coords = int(flags.get("num_tex_coords", 0) or 0)
    voxel = cluster_is_voxel(resource, cluster)
    has_bc, has_nm, known = map_presence(resource, cluster)

    out = []
    for name in ALL_CHANNELS:
        if name == VERTEX_TANGENT and not has_tangents:
            continue
        if name == VERTEX_COLOR:
            # A voxel cluster's color slot exists by construction; only a mesh
            # cluster is gated on the header flag.
            if voxel is not True and not has_vertex_colors:
                continue
        if name in UV_CHANNELS:
            uv_index = int(name[2])
            if uv_index >= num_tex_coords:
                continue
        if known and name == BASE_COLOR and not has_bc:
            continue
        if known and name == DETAILED_NORMAL and not has_nm:
            continue
        out.append(name)
    return out


def describe_channels(resource, cluster=None) -> list:
    """Return a list of ``{"name", "code", "available", "reason"}`` dicts.

    Used by the CLI ``channel`` command so it can explain why an unavailable
    channel is unavailable instead of silently hiding it.
    """
    flags = _flag_view(resource)
    have = set(available_channels(resource, cluster))
    num_tex_coords = int(flags.get("num_tex_coords", 0) or 0)
    voxel = cluster_is_voxel(resource, cluster)
    has_bc, has_nm, known = map_presence(resource, cluster)
    rows = []
    for name in ALL_CHANNELS:
        if name in have:
            reason = ""
        elif name == VERTEX_TANGENT:
            reason = "asset stream carries no tangents"
        elif name == VERTEX_COLOR:
            reason = "asset stream carries no vertex colors"
        elif name in UV_CHANNELS:
            reason = "asset has only %d UV set(s)" % num_tex_coords
        elif name == BASE_COLOR and known:
            reason = "no material has a base color map assigned"
        elif name == DETAILED_NORMAL and known:
            reason = "no material has a normal map assigned"
        else:
            reason = "unavailable"
        rows.append(
            {
                "name": name,
                "code": CHANNEL_CODE[name],
                "available": name in have,
                "reason": reason,
                "voxel_cluster": bool(voxel) if voxel is not None else None,
            }
        )
    return rows



# ---------------------------------------------------------------------------
# Backend and overlay capability tables (contract section 4, decisions round)
# ---------------------------------------------------------------------------

#: Vertex color sub modes for ``ViewerRenderer.set_vertex_color_mode``.
COLOR_MODES = ("raw", "semantic")

#: The debug overlay layers the viewport is expected to offer. Names are public
#: API for the UI and the CLI ``debug`` command; contract 9.2 freezes the set to
#: exactly these six, and ``ViewerRenderer.set_debug_layers`` keys on them.
DEBUG_LAYER_NAMES = (
    "bvh_box",
    "lod_sphere",
    "cluster_bounds",
    "mip_label",
    "selection_hull",
    "voxel_grid_hint",
)

#: Voxel backends that exist in this build. ``hardware`` is the CPU box expansion
#: in ``render/voxel.py``, drawn by the hardware rasterizer through the standard
#: triangle pipeline; ``compute`` is the screen cell software rasterizer in
#: ``render/voxel_compute.py`` and is only listed once that module imports.
VOXEL_BACKEND_NAMES = ("hardware", "compute")

#: The accent colour contract 9.2 gives the selected node labels, as 0..1 floats
#: so the shader and the overlay can share one value. ``#00E5A0``.
ACCENT_RGB = (0.0, 229.0 / 255.0, 160.0 / 255.0)
#: Text colour of an unselected label: white, per the same decision.
LABEL_RGB = (1.0, 1.0, 1.0)


def is_debug_layer(name) -> bool:
    """True when ``name`` is one of the six overlay layer names."""
    return str(name) in DEBUG_LAYER_NAMES


def voxel_backends() -> list:
    """Return the voxel rasterization backends available on this device.

    ``render/voxel_compute.py`` needs ``max-compute-workgroup-size-x`` plus a
    storage write, so a backend that exists in source but cannot run on the
    active adapter is left out rather than offered and failing later.
    """
    ready = ["hardware"]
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
