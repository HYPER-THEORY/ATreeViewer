"""Visualization channel table for the ATreeViewer renderer.

This module is pure Python + numpy. It must never import Qt or wgpu so that it
stays usable from the CLI and from tests that only check channel availability.

Channel names are the public strings used by the UI, the CLI protocol and the
renderer. Each maps to an integer that is uploaded in the frame uniform buffer.
The integer encoding is part of the GPU ABI: ``shaders/common.wgsl`` switches on
the same numbers. Change both sides together.

The channels come in two groups. ``VERTEX_CHANNELS`` show what the asset *carries*
(positions aside: normals, tangents, colors, UV sets, which material a face uses)
and ``MATERIAL_CHANNELS`` show what the shading model *produces* after the Megaplant
evaluation. A vertex channel disappears from ``available_channels`` when the loaded
model has no such stream, which is why a mesh without tangents offers no Tangent
entry; a material channel never does, because ``roughness`` is meaningful for a flat
constant material too.
"""

from __future__ import annotations

from .geometry import MATERIAL_SLOTS

# ---------------------------------------------------------------------------
# Public channel ids (contract section 4)
# ---------------------------------------------------------------------------

#: vertex attribute channels
VERTEX_NORMAL = "vertex_normal"
VERTEX_TANGENT = "vertex_tangent"
VERTEX_COLOR = "vertex_color"
UV0 = "uv0"
UV1 = "uv1"
UV2 = "uv2"
UV3 = "uv3"
MATERIAL_ID = "material_id"
#: material evaluation channels
BASE_COLOR = "base_color"
WORLD_NORMAL = "world_normal"
ROUGHNESS = "roughness"
METALLIC = "metallic"
SPECULAR = "specular"
SUBSURFACE_COLOR = "subsurface_color"

#: channel name -> uniform integer. Keep in sync with ``common.wgsl``.
#:
#: ``shade`` is gone: with a real shading model an albedo-only pass and a ``base_color``
#: pass are the same picture twice, and a default that duplicates a listed channel is
#: one more name for the user to compare. ``vertex_normal`` is the default instead.
#: ``detailed_normal`` is folded into ``world_normal``, which reads the same normal map
#: but through the port's own tangent frame.
CHANNEL_CODE = {
    VERTEX_NORMAL: 0,
    VERTEX_TANGENT: 1,
    VERTEX_COLOR: 2,
    UV0: 3,
    UV1: 4,
    UV2: 5,
    UV3: 6,
    MATERIAL_ID: 7,
    BASE_COLOR: 8,
    WORLD_NORMAL: 9,
    ROUGHNESS: 10,
    METALLIC: 11,
    SPECULAR: 12,
    SUBSURFACE_COLOR: 13,
}

#: Reverse lookup, used when reporting errors.
CHANNEL_NAME = {code: name for name, code in CHANNEL_CODE.items()}

# ---------------------------------------------------------------------------
# Representation kinds (format 5)
# ---------------------------------------------------------------------------

#: ``PackedRepresentation::type`` of ``AssemblyTreeResources.h:84``: a representation is
#: either a mesh or a voxel level, never both, and format 5 replaced the format 4
#: ``flags`` bit 0 with this field. ``core.container`` owns the numbers; they are restated
#: here because ``atreeviewer.render`` may not import core, and ``_fake`` mirrors the
#: record so the restatement is checkable against the dtype it keys.
REPRESENTATION_TYPE_MESH = 0
REPRESENTATION_TYPE_VOXEL = 1
#: The record column the kind is read from.
REPRESENTATION_TYPE_COLUMN = "type"

#: Every channel in display order (top to bottom in the UI dropdown).
ALL_CHANNELS = list(CHANNEL_CODE.keys())

#: The two groups, in dropdown order. The UI renders them under headings.
VERTEX_CHANNELS = (
    VERTEX_NORMAL,
    VERTEX_TANGENT,
    VERTEX_COLOR,
    UV0,
    UV1,
    UV2,
    UV3,
    MATERIAL_ID,
)
MATERIAL_CHANNELS = (
    BASE_COLOR,
    WORLD_NORMAL,
    ROUGHNESS,
    METALLIC,
    SPECULAR,
    SUBSURFACE_COLOR,
)

#: ``channel name -> label the UI shows``. The ids stay snake_case for the protocol;
#: the dropdown says "Base Color" and not "base_color", and the six material channels
#: are named after the GBuffer output they read rather than the map behind them.
CHANNEL_LABELS = {
    VERTEX_NORMAL: "Normal",
    VERTEX_TANGENT: "Tangent",
    VERTEX_COLOR: "Color",
    UV0: "UV0",
    UV1: "UV1",
    UV2: "UV2",
    UV3: "UV3",
    MATERIAL_ID: "Material",
    BASE_COLOR: "Base Color",
    WORLD_NORMAL: "World Normal",
    ROUGHNESS: "Roughness",
    METALLIC: "Metallic",
    SPECULAR: "Specular",
    SUBSURFACE_COLOR: "Subsurface Color",
}

#: The channel a viewport starts on and the value ``channel reset`` returns to.
DEFAULT_CHANNEL = VERTEX_NORMAL

#: Channel shown when an asset offers nothing at all, which cannot happen for a
#: loaded representation but does for an empty session.
FALLBACK_CHANNELS = (VERTEX_NORMAL, BASE_COLOR)

#: The channels no representation can fail to answer: one is a vertex attribute
#: every bake writes, the other is the representation itself. ``available_channels`` keeps
#: both whatever the maps, tangents or uv sets say, and ``cli/protocol.py`` restates
#: the same pair for a session that has no render layer to ask.
UNCONDITIONAL_CHANNELS = (VERTEX_NORMAL, MATERIAL_ID)


def channel_label(name: str) -> str:
    """Return the display label for a channel id, or the id itself."""
    return CHANNEL_LABELS.get(str(name), str(name))


#: Diagnostic colour for "the asset did not answer", mirrored by ``MISSING_STREAM``
#: in ``shaders/common.wgsl``. A unit direction encoded as ``n * 0.5 + 0.5`` and the
#: dimmed rgb of the semantic vertex colour mode are both too far from it to reach, so
#: a pixel in this colour is the channel reporting an absent or unusable stream rather
#: than reporting a value.
MISSING_STREAM_RGB = (255, 0, 255)

#: Channels that need UV data, in UV-set order.
#: channel names that show a uv set, in dropdown order
UV_CHANNELS = (UV0, UV1, UV2, UV3)

#: UV view constants, mirrored by ``shaders/common.wgsl`` under the same names.
#: Decision 11 fixes the mapping to ``rgb = vec3(u, v, clipped) * checker(fract(uv *
#: UV_TILE_N))``, where ``clipped`` flags a lane that left [0, 1] because an eight bit
#: ramp cannot show a coordinate past 1.0. The same scale is used for all four sets, so
#: the tests can evaluate it per texel. Contract 9.2 freezes the spelling:
#: ``UV_TILE_N`` and ``UV_DARK`` must be the identifier on both sides of the ABI.
UV_TILE_N = 8.0
UV_DARK = 0.35

#: Semantic ``vertex_color`` encoding, contract 9.2: the stored rgb is dimmed by
#: these factors and the stored alpha (the NDF anisotropy the voxel builder
#: writes) is drawn in the blue lane instead. ``common.wgsl`` uses the identical
#: literal and ``tests/test_render_channels.py`` greps for it, so the two sides
#: cannot drift apart silently.
VERTEX_COLOR_SEMANTIC_SCALE = (0.6, 0.6, 0.15)

#: The ``material_id`` palette: one deterministic colour per material index, so a
#: table of twelve materials gives twelve visibly different hues and re-loading the
#: same asset colours it the same way. ``common.wgsl`` reproduces the golden angle
#: ramp from this index; ``CHANNEL_HUE_STEP`` is the shared constant.
CHANNEL_HUE_STEP = 0.6180339887498949
#: First hue of the ramp, a teal that no later material collides with on screen.
CHANNEL_HUE_START = 0.46
#: Saturation and value of the ramp: high enough that adjacent materials differ,
#: below 1.0 so a pale material is not the same as a blank background.
CHANNEL_HUE_SATURATION = 0.62
CHANNEL_HUE_VALUE = 0.95


def material_color(index: int):
    """Return the ``(r, g, b)`` in 0..1 the ``material_id`` channel gives index.

    Mirrors the ``hsv_to_rgb`` ramp in ``shaders/common.wgsl`` so the overlay legend,
    the material editor swatch and the pixels agree about which colour is which
    material. Indices below 48 cycle without a visible repeat; past that they do, and
    the shader uses the same modulo, so the Python side cannot promise uniqueness.
    """
    slot = int(index)
    if slot < 0:
        slot = 0
    hue = (CHANNEL_HUE_START + slot * CHANNEL_HUE_STEP) % 1.0
    saturation = CHANNEL_HUE_SATURATION
    value = CHANNEL_HUE_VALUE
    sector = hue * 6.0
    position = sector % 1.0
    chroma = value * saturation
    floor = value - chroma
    ramp = chroma * position
    if sector < 1.0:
        return (value, floor + ramp, floor)
    if sector < 2.0:
        return (floor + chroma - ramp, value, floor)
    if sector < 3.0:
        return (floor, value, floor + ramp)
    if sector < 4.0:
        return (floor, floor + chroma - ramp, value)
    if sector < 5.0:
        return (floor + ramp, floor, value)
    return (value, floor, floor + chroma - ramp)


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
_MODEL_KEYS = ("model", "material_model", "shading_model")
#: The resolved parameter mapping. ``core.materials.MaterialParams.to_dict()`` nests it
#: under ``params``; a hand written CLI table row spells the scalars out flat, so both
#: shapes are read and the flat keys are the fallback, not the other way around.
_PARAMS_KEYS = ("params", "material_params")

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


#: Every parameter name the ``Material`` record carries, vector components folded
#: back to their base name. Derived from :data:`~atreeviewer.render.geometry.MATERIAL_SLOTS`
#: so the ABI table and the reader cannot fall out of step when a slider is added.
_PARAM_NAMES = tuple(sorted({key.split(".", 1)[0] for key in MATERIAL_SLOTS}))


def _read_model(source, fallback="standard") -> str:
    """The shading model one table row declares, normalized for ``MODEL_CODES``."""
    value = _attr(source, _MODEL_KEYS, None)
    if value is None:
        return fallback
    return str(value).strip().lower().replace(" ", "_")


def _read_params(source) -> dict:
    """Return ``{parameter name -> value}`` for one table row.

    A resolved ``MaterialParams`` answers through the nested mapping under
    ``params``; a hand written table row spells the scalars out beside the map paths.
    The nested form wins because it is the one ``core.materials`` keeps in sync with
    the model's own defaults, and an unreadable value is dropped rather than raising:
    one bad row must not blank the whole material pass.
    """
    out = {}
    nested = _attr(source, _PARAMS_KEYS, None)
    for name in _PARAM_NAMES:
        for holder in (nested, source):
            if holder is None:
                continue
            value = _attr(holder, (name,), None)
            if value is None:
                continue
            out[name] = value
            break
    return out


def _reason(exc: BaseException) -> str:
    """One line naming why a read failed, for the note that goes with a fallback."""
    text = str(exc).strip().replace("\n", " ")
    return "%s: %s" % (type(exc).__name__, text[:160]) if text else type(exc).__name__


def material_entries(table) -> list:
    """Return one plain dict per material for any table shape.

    ``atreeviewer.core.materials.MaterialTable`` exposes ``params(index)`` plus a
    ``names`` list, the CLI forwards a list of dicts with ``base_color_map`` and
    ``normal_map`` keys, and the tests use dataclasses. This is the only place
    that knows those spellings, so ``available_channels`` and
    ``materials_gpu.MaterialLibrary.sync`` cannot drift apart.

    Every returned dict carries ``index``, ``name``, ``base_color_map_path``,
    ``normal_map_path``, ``alpha_clip``, ``double_sided`` (``None`` when the
    table does not resolve it), ``base_color``, ``model`` and ``params`` (the
    shading parameters the ``Material`` record is packed from), ``params_error``
    (``None``, or why ``params`` could not be read) and ``source``.
    """
    if table is None:
        return []
    if isinstance(table, dict):
        # Only a list or tuple under one of these keys says "table wrapper". A single
        # material record spells its own scalars under ``params`` as a map, so testing the
        # keys alone read ``{"name": "bark", "params": {"roughness": 0.2}}`` as a wrapper,
        # found no list inside it and answered with no materials at all -- which the
        # library reports as "this material has no table", skipping every draw of the model.
        for key in ("materials", "entries", "params"):
            if key not in table:
                continue
            rows = table.get(key)
            if isinstance(rows, (list, tuple)):
                return material_entries(rows)
            # ``materials`` and ``entries`` are wrapper keys whatever sits under them; a
            # row that cannot be read as a table is an unusable table, not a material.
            if key != "params":
                return []
        # A single material record, not a table.
        table = [table]
    raw = None
    names = None
    params_errors: dict = {}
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
            except Exception as exc:
                # The row still has to be bindable, but the reason it is not carrying the
                # asset's numbers has to travel with it. A discarded exception here made
                # an unreadable material answer with the neutral defaults, which is the
                # same picture a material that legitimately declares nothing answers with.
                raw.append(None)
                params_errors[index] = _reason(exc)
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
                "model": _read_model(source),
                "params": _read_params(source),
                # ``None`` means the table answered for this row. A string is why it did
                # not, and the row's shading numbers are the neutral ones below it.
                "params_error": params_errors.get(index),
                "source": source,
            }
        )
    return out


def _material_table_of(resource):
    """Return a material table reachable from ``resource``, or ``None``.

    ``None`` means "the caller gave us no material information at all", which is
    different from "an empty table". ``available_channels`` no longer hides anything
    on the strength of that distinction --- every material channel is always offered
    --- but the overlay and the CLI report it, because "no map bound, showing the
    constant" and "no material state yet" are different things to tell a user.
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


def _used_materials(resource, representation_index):
    """Material indices one representation references, or ``None`` when unknown."""
    if representation_index is None or resource is None:
        return None
    getter = getattr(resource, "material_ids_of_representation", None)
    if not callable(getter):
        return None
    try:
        ids = list(getter(int(representation_index)))
    except Exception:
        return None
    if not ids:
        return None
    return set(int(value) for value in ids)


def map_presence(resource, representation_index=None):
    """Return ``(has_base_color_map, has_normal_map, known)``.

    ``known`` is False when no table is reachable, in which case the caller
    keeps both channels. When a table exists only the materials the representation
    actually uses are considered, so an asset whose selected representation has no texture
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
    wanted = _used_materials(resource, representation_index)
    bc = False
    nm = False
    for row in material_entries(table):
        if wanted is not None and row["index"] not in wanted:
            continue
        bc = bc or bool(row["base_color_map_path"])
        nm = nm or bool(row["normal_map_path"])
    if wanted is not None and not bc and not nm:
        # The filter can be wrong when a representation carries no material ranges;
        # fall back to the whole table before deciding to hide a channel.
        for row in material_entries(table):
            bc = bc or bool(row["base_color_map_path"])
            nm = nm or bool(row["normal_map_path"])
    return bc, nm, True


def representation_is_voxel(resource, representation_index):
    """True/False for a representation id, or ``None`` when the kind is unknowable.

    Accepts what the callers actually hand over: an int representation id, a
    ``core.model.RepresentationId`` (read by attribute, never unpacked, contract
    9.1) or an already decoded ``Geometry``.
    """
    if representation_index is None:
        return None
    kind = getattr(representation_index, "kind", None)
    if isinstance(kind, str) and kind:
        return kind == "voxel"
    is_voxel = getattr(representation_index, "is_voxel", None)
    if isinstance(is_voxel, bool):
        return is_voxel
    if resource is None or isinstance(resource, dict):
        return None
    try:
        index = int(getattr(representation_index, "representation_index", representation_index))
    except (TypeError, ValueError):
        return None
    probe = getattr(resource, "is_voxel_representation", None)
    if callable(probe):
        try:
            return bool(probe(index))
        except Exception:
            pass
    representations = getattr(resource, "representations", None)
    try:
        types = representations[REPRESENTATION_TYPE_COLUMN]
        if index < 0 or index >= int(types.shape[0]):
            return None
        return int(types[index]) == REPRESENTATION_TYPE_VOXEL
    except Exception:
        return None


def _vertex_capability_reason(resource, representation_index, name) -> str:
    """Why a *vertex* channel is not offered, or ``""`` when it is.

    Only the attribute channels have a reason to be missing: a material channel is a
    computation over the material record, not a stream the asset has to carry, so the
    six of them are always offered and never appear here.
    """
    flags = _flag_view(resource)
    has_tangents = bool(flags.get("has_tangents", False))
    has_vertex_colors = bool(flags.get("has_vertex_colors", False))
    num_tex_coords = int(flags.get("num_tex_coords", 0) or 0)
    voxel = representation_is_voxel(resource, representation_index)
    if name == VERTEX_TANGENT and not has_tangents:
        return "asset stream carries no tangents"
    if name == VERTEX_COLOR:
        # Format 5 gives both kinds the same record, so the color field always exists and
        # always uploads; what the flag decides is whether the bytes are the asset's own.
        # A voxel's are (rgb is the material-facing colour, alpha the NDF payload), a
        # mesh's are the white fill the builder writes when ``bHasVertexColors`` is off
        # (contract 9.3).
        if voxel is not True and not has_vertex_colors:
            return "asset declares no vertex colors, the mesh color field holds the white fill"
    if name in UV_CHANNELS:
        uv_index = int(name[2])
        if uv_index >= num_tex_coords:
            return "asset has only %d UV set(s)" % num_tex_coords
    return ""


def available_channels(resource, representation_index=None) -> list:
    """Return the channels a given asset can actually show (contract 9.2).

    ``resource`` needs only three attributes, so it can be an
    ``atreeviewer.core.resource.AtreeResource``, the light stand-in used by the
    tests, or a plain capability mapping:

    * ``has_tangents`` (bool)
    * ``has_vertex_colors`` (bool)
    * ``num_tex_coords`` (int, 0..4)

    ``representation`` selects the representation the list is computed for and may be a
    representation id, a ``RepresentationId`` or a ``Geometry``. The rules are:

    * ``vertex_normal`` is always present, every representation carries decoded
      normals, and it is the channel a viewport starts on.
    * ``vertex_tangent`` needs ``has_tangents``.
    * ``vertex_color`` is present for every **voxel** representation: the format 5 attribute
      record is shared, it always carries a colour field, and for a voxel that field holds
      the material colour with the NDF payload in alpha. A **mesh** representation needs
      ``has_vertex_colors``, because when the asset declares no vertex colours the builder
      fills the same field with white (contract 9.3). Without a representation argument the
      header flag decides for both kinds.
    * ``uvN`` needs ``num_tex_coords > N``. Format 5 gives a mesh representation the same
      UV fields as a voxel one, so the rule is identical on both sides.
    * ``material_id`` is always present: every representation resolves to at least
      one material row, so the channel has something to colour.
    * All six material channels are always present. They read the evaluated material,
      which exists whether or not a map is bound --- contract section 5 requires a
      missing map to degrade to the constant color or the vertex normal rather than
      to hide the channel. ``map_presence`` still reports the truth for the overlay,
      which says "no map" next to a channel that is showing a flat constant.

    Ordering follows ``ALL_CHANNELS`` so the UI dropdown is stable.
    """
    out = []
    for name in ALL_CHANNELS:
        if name in VERTEX_CHANNELS and _vertex_capability_reason(resource, representation_index, name):
            continue
        out.append(name)
    return out


def describe_channels(resource, representation_index=None) -> list:
    """Return a list of ``{"name", "code", "available", "reason", "label", "group"}`` dicts.

    Used by the CLI ``channel`` command so it can explain why an unavailable
    channel is unavailable instead of silently hiding it, and by the UI to build the
    two grouped sections of the dropdown.
    """
    have = set(available_channels(resource, representation_index))
    voxel = representation_is_voxel(resource, representation_index)
    rows = []
    for name in ALL_CHANNELS:
        if name in have:
            reason = ""
        elif name in MATERIAL_CHANNELS:
            reason = ""
        else:
            reason = _vertex_capability_reason(resource, representation_index, name) or "unavailable"
        rows.append(
            {
                "name": name,
                "label": CHANNEL_LABELS[name],
                "group": "material" if name in MATERIAL_CHANNELS else "vertex",
                "code": CHANNEL_CODE[name],
                "available": name in have,
                "reason": reason,
                "voxel_representation": bool(voxel) if voxel is not None else None,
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
    "representation_bounds",
    "mip_label",
    "selection_hull",
    "voxel_grid_hint",
)

#: Voxel backends that exist in this build. ``hardware`` is the CPU box expansion
#: in ``render/voxel.py``, drawn by the hardware rasterizer through the standard
#: triangle pipeline; ``compute`` is the screen cell software rasterizer in
#: ``render/voxel_compute.py`` and is only listed once that module imports.
VOXEL_BACKEND_NAMES = ("hardware", "compute")

#: What one drawn box stands for, in a voxel representation.  ``voxel`` inflates every
#: occupied cell, which is the picture the format's finest record can make.
#: ``voxel_brick`` inflates one ``PackedBrick`` per box, at the brick's own stored
#: range ``origin .. origin + block_max``, so the user sees the unit the builder
#: actually culls and LODs with.  The two names are ids of this switch and never of
#: :data:`VOXEL_BACKEND_NAMES`: which rasterizer covers a box and what a box means
#: are two questions, and ``tests/test_render_voxel.py`` pins the backend tuple to
#: exactly ``("hardware", "compute")``.
VOXEL_GRANULARITY_NAMES = ("voxel", "voxel_brick")

#: The granularity a viewport starts on, which is the picture every baseline holds.
DEFAULT_VOXEL_GRANULARITY = "voxel"

#: How many session level disclosure notes one reporter may hold.  Contract 10.71
#: surfaced the note lists, and a list nobody truncates is a list that stops being
#: readable: the renderer's runtime lane was capped at 32 while the compute raster's
#: refusal lane carried no ceiling at all, so the same audit found both an asymmetric
#: pair of numbers and one unbounded one.  One name for both, so the ceiling a reader
#: has to assume is stated rather than remembered.  The overlay keeps its own, smaller
#: cap (``debug_overlay.DebugOverlay.set_notes``) because a per layer note list is read
#: as a diagnostic panel, not as a scrollback.
NOTE_LIMIT = 32

#: The accent colour contract 9.2 gives the selected node labels, as 0..1 floats
#: so the shader and the overlay can share one value. ``#00E5A0``.
ACCENT_RGB = (0.0, 229.0 / 255.0, 160.0 / 255.0)
#: Text colour of an unselected label: white, per the same decision.
LABEL_RGB = (1.0, 1.0, 1.0)

#: Alpha of the selection highlight tint, display space. Paired with ``ACCENT_RGB``;
#: ``shaders/highlight.wgsl`` repeats both numbers because WGSL has no include.
HIGHLIGHT_ALPHA = 0.75


def is_debug_layer(name) -> bool:
    """True when ``name`` is one of the six overlay layer names."""
    return str(name) in DEBUG_LAYER_NAMES


def is_voxel_granularity(name) -> bool:
    """True when ``name`` is one of the two drawn box granularities."""
    return str(name) in VOXEL_GRANULARITY_NAMES


def voxel_granularities() -> list:
    """Return the box granularities a voxel representation can be drawn at.

    Both are always offered: ``voxel_brick`` needs nothing the decoder does not
    already unpack -- ``brick_fields`` answers ``origin`` and ``block_max`` for every
    brick -- so a device that lacks the compute backend still has a brick picture,
    drawn by the hardware path.
    """
    return list(VOXEL_GRANULARITY_NAMES)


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
