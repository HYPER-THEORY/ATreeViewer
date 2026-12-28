"""Material identity, texture slots and the editable per material parameters.

The ``.atree`` payload stores only material *names*, which are the USD prim paths
of the source scene, for example ``/Tree_Yoshino_Cherry_01_A/Materials/Tileable_
Material``. Everything else about a material (which textures to sample, where to
clip alpha) is viewer state that the material editor tab edits and the renderer
consumes, and it lives here.

Texture conventions, matching what the renderer is expected to do:

Base color map
    RGBA8. RGB is the base color, A is opacity. ``alpha_clip`` discards a
    fragment whose combined alpha falls below it.

Normal map
    RGBA8, but only RG is used: they are the octahedral style XY of the tangent
    space normal in [-1, 1], and Z is rebuilt as ``sqrt(1 - x*x - y*y)`` clamped
    to zero. B is unused and A carries no meaning for lighting here.

Double sided
    ``MaterialParams.double_sided`` is tri-state on the way in: ``None`` means
    the asset and the user said nothing, and :class:`MaterialTable` resolves that
    to a real bool while it is built, from the material name. A name containing
    ``twosided`` (case insensitive) is double sided, everything else is single
    sided. Readers therefore always see a bool and never re-derive it from the
    name; the resolver runs again for a parameter set that is installed later, so
    an explicitly edited value is never overwritten. The edit entry point is
    :meth:`MaterialTable.set_double_sided`, which stores a real bool, so a name
    based inference can never undo what the user picked.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from .errors import AtreeFormatError, AtreeIoError

DEFAULT_ALPHA_CLIP = 0.333
ALPHA_CLIP_MIN = 0.0
ALPHA_CLIP_MAX = 1.0

# The builder marks a double sided material by name, and the viewer keeps that
# rule as the only place the name is interpreted.
DOUBLE_SIDED_NAME_MARKER = "twosided"

# Aliases accepted by MaterialTable.from_dicts. The CLI, the renderer and the
# presets have each used more than one key for the same slot, and a row built by
# any of them must load without a translation layer.
BASE_COLOR_MAP_KEYS = ("base_color_map_path", "base_color_map", "diffuse_texture")
NORMAL_MAP_KEYS = ("normal_map_path", "normal_map", "normal_texture")
DOUBLE_SIDED_KEYS = ("double_sided", "two_sided", "is_two_sided")
MODEL_KEYS = ("model", "material_model", "shading_model")
PARAMS_KEYS = ("params", "material_params")


def _first_key(row, keys):
    # type: (Dict[str, object], Sequence[str]) -> Optional[object]
    """First present, non null value among ``keys`` of one row."""
    for key in keys:
        value = row.get(key)
        if value is not None:
            return value
    return None

MAP_BASE_COLOR = "base_color"
MAP_NORMAL = "normal"
MAP_KINDS = (MAP_BASE_COLOR, MAP_NORMAL)

PRESET_FORMAT_KEY = "atreeviewer_material_preset"
PRESET_FORMAT_VERSION = 2

# ---------------------------------------------------------------------------
# Shading models and their parameters
# ---------------------------------------------------------------------------

#: Plain viewer material: constant albedo times the base color map, the normal
#: map perturbing the vertex normal, and three scalars for the channels that
#: have no texture to derive them from.
MODEL_STANDARD = "standard"
#: ``Megaplant_Leaves``: the two sided foliage surface of the reference port.
#: Its normal map carries translucency in ``B``, and roughness and specular come
#: from the untinted ``R`` of the base color map.
MODEL_LEAVES = "megaplant_leaves"
#: ``Megaplant_Trunk``: the default-lit bark surface. Same base color grading,
#: but the normal map's ``B`` is ambient occlusion, which feeds roughness,
#: specular and the AO term, and there is no subsurface colour at all.
MODEL_TRUNK = "megaplant_trunk"

MODELS = (MODEL_STANDARD, MODEL_LEAVES, MODEL_TRUNK)

#: UI labels for the model picker, in :data:`MODELS` order.
MODEL_LABELS = {
    MODEL_STANDARD: "Standard",
    MODEL_LEAVES: "Megaplant Leaves",
    MODEL_TRUNK: "Megaplant Trunk",
}

#: Every model is double sided unless the material says otherwise. The reference
#: port sets ``doubleSided`` and ``thinSurface`` on the leaves material in its
#: constructor and leaves the trunk single sided, and a ``.T3D`` that does not
#: override ``TwoSided`` inherits that rather than the one-sided default.
MODEL_DOUBLE_SIDED = {
    MODEL_STANDARD: None,
    MODEL_LEAVES: True,
    MODEL_TRUNK: False,
}

FLOAT = "float"
COLOR = "color"


class ParamSpec(object):
    """One editable material parameter: its label, range, default and meaning.

    ``description`` is part of the spec and not a UI string: the table is the only
    place a parameter is explained, so the editor relays it as a tooltip instead of
    keeping a second set of sentences that can drift from the math.  A spec may leave
    it empty, and the editor then shows no tooltip rather than inventing one.
    """

    __slots__ = ("name", "label", "kind", "default", "minimum", "maximum", "step",
                 "models", "description")

    def __init__(self, name, label, kind, default, minimum, maximum, step, models,
                 description=""):
        # type: (str, str, str, object, float, float, float, Sequence[str], str) -> None
        self.name = name
        self.label = label
        self.kind = kind
        self.default = default
        self.minimum = minimum
        self.maximum = maximum
        self.step = step
        self.models = tuple(models)
        self.description = str(description or "")


# The two builders below take an optional ``desc``: one to two sentences on what the
# value does in the shader, written where the range is written so a slider cannot
# ship without an explanation for the person editing it.
def _f(name, label, default, minimum, maximum, step, models, desc=""):
    # type: (str, str, float, float, float, float, Sequence[str], str) -> ParamSpec
    return ParamSpec(name, label, FLOAT, float(default), float(minimum), float(maximum),
                     float(step), models, desc)


def _c(name, label, default, models, desc=""):
    # type: (str, str, Sequence[float], Sequence[str], str) -> ParamSpec
    return ParamSpec(name, label, COLOR, tuple(float(v) for v in default),
                     0.0, 10.0, 0.01, models, desc)


_BOTH = (MODEL_LEAVES, MODEL_TRUNK)
_LEAVES = (MODEL_LEAVES,)
_TRUNK = (MODEL_TRUNK,)
_ALL = MODELS

#: The complete parameter set, in the order the editor lists it.
#:
#: Names and ranges follow the reference port (``MegaplantLeavesMaterial.cpp`` /
#: ``MegaplantTrunkMaterial.cpp`` ``renderUI`` sliders and ``setScalar`` clamps),
#: because a loaded ``.T3D`` has to land inside these bounds without being
#: silently clipped. ``specular`` and ``specular_factor`` are deliberately two
#: parameters rather than one with two ranges: the trunk treats it as an
#: unbounded multiplier on a computed base, the standard model uses it as the
#: finished value, and a single 0..1 slider could not express both.
PARAM_SPECS = (
    _c("base_color_controls", "Base Color Controls", (1.0, 1.0, 1.0), _ALL,
       "Tint multiplied into the base color map, or the flat color when the row has "
       "no map. The range runs past one, so a texture can be brightened as well as darkened."),
    _f("normal_strength", "Normal Strength", 1.0, 0.0, 10.0, 0.01, _ALL,
       "How far the normal map is allowed to tilt the surface away from the vertex "
       "normal. Zero leaves the shading flat no matter what the map holds."),
    _f("roughness_contrast", "Roughness Contrast", 1.0, 0.01, 10.0, 0.01, _ALL,
       "Contrast pushed around the mid point of whatever drives roughness. Above one "
       "the surface splits into glossy and matte patches, below one it evens out."),
    _c("translucency_controls", "Translucency Controls", (1.0, 1.0, 1.0), _LEAVES,
       "Color of the light that passes through the leaf and lights it from behind, "
       "masked by the blue channel of the normal map."),
    _f("roughness_leaves_strength", "Roughness Leaves Strength", 1.0, 0.0, 10.0, 0.01, _LEAVES,
       "Weight of the leaf term of the roughness source, taken from the red channel "
       "of the base color map because the foliage has no separate roughness texture."),
    _f("roughness_seeds_strength", "Roughness Seeds Strength", 1.0, 0.0, 10.0, 0.01, _LEAVES,
       "Weight of the seed term of the same roughness source, so seeds can be made "
       "glossier or duller than the leaf they sit on."),
    _f("specular_leaves", "Specular Leaves", 0.5, 0.0, 1.0, 0.01, _LEAVES,
       "Strength of the highlight on the leaf surface, used as the finished value."),
    _f("specular_seeds", "Specular Seeds", 0.5, 0.0, 1.0, 0.01, _LEAVES,
       "Strength of the highlight where the seed mask applies, blended against "
       "Specular Leaves by the same mask."),
    _f("specular_max", "Specular Max", 1.0, 0.0, 1.0, 0.01, _LEAVES,
       "Ceiling the computed specular is clamped to, so a bright seed cannot outrun "
       "the rest of the foliage."),
    _f("translucency_mask_threshold", "Translucency Mask Threshold", 0.0, 0.0, 255.0, 1.0, _LEAVES,
       "Cut-off the blue channel of the normal map is compared against before it "
       "masks the translucency, measured in 0..255 texture units rather than in the "
       "0..1 the shader multiplies with."),
    _f("roughness_strength", "Roughness Strength", 1.0, 0.0, 10.0, 0.01, _TRUNK,
       "How far the bark's roughness source moves it away from the flat value the "
       "surface would have with no texture."),
    _f("roughness_ao", "Roughness AO", 0.0, 0.0, 10.0, 0.01, _TRUNK,
       "Amount of the normal map's occlusion channel folded into roughness, so "
       "sheltered bark scatters more than exposed bark."),
    _f("specular", "Specular", 1.0, 0.0, 10.0, 0.01, _TRUNK,
       "Multiplier on the specular the bark computes from its occlusion channel. It "
       "is a scale rather than a finished strength, which is why it is not capped at one."),
    _f("specular_ao", "Specular AO", 0.0, 0.0, 1.0, 0.01, _TRUNK,
       "Amount of the occlusion channel taken back out of the specular, so crevices "
       "lose their highlight as well as their light."),
    _f("ao_strength", "AO Strength", 1.0, 0.0, 10.0, 0.01, _TRUNK,
       "How much the ambient occlusion darkens the diffuse term of the bark."),
    _f("metallic", "Metallic", 0.0, 0.0, 1.0, 0.01, (MODEL_STANDARD,),
       "Metal behaviour of the plain surface: zero is dielectric, one tints the "
       "highlight with the base color and removes the diffuse term."),
    _f("roughness", "Roughness", 0.5, 0.0, 1.0, 0.01, (MODEL_STANDARD,),
       "Microsurface spread of the plain surface, used directly because the standard "
       "model has no roughness channel to read."),
    _f("specular_factor", "Specular", 0.5, 0.0, 1.0, 0.01, (MODEL_STANDARD,),
       "Finished highlight strength of the plain surface. The trunk spells the same "
       "word as a multiplier with its own range, so the two are separate parameters."),
)

#: Name -> spec, the only place a parameter is looked up by name.
PARAM_SPEC = {spec.name: spec for spec in PARAM_SPECS}


def model_params(model):
    # type: (str) -> List[ParamSpec]
    """The specs one shading model exposes, in declaration order."""
    return [spec for spec in PARAM_SPECS if model in spec.models]


def default_params(model):
    # type: (str) -> Dict[str, object]
    """A fresh parameter dict holding the defaults of ``model``."""
    return {spec.name: (tuple(spec.default) if spec.kind == COLOR else float(spec.default))
            for spec in model_params(model)}


def is_model(model):
    # type: (object) -> bool
    return str(model) in MODELS


def _clean_model(model):
    # type: (Optional[object]) -> str
    # An empty answer is "the file gave no evidence", which is the standard model,
    # not a bad value: a partially supported instance still loads.
    if model is None or not str(model).strip():
        return MODEL_STANDARD
    text = str(model).strip().lower().replace("-", "_").replace(" ", "_")
    if text in ("leaves", "megaplantleaves", "foliage"):
        text = MODEL_LEAVES
    elif text in ("trunk", "megaplanttrunk", "bark"):
        text = MODEL_TRUNK
    if text not in MODELS:
        raise AtreeFormatError("unknown material model %r, expected one of: %s"
                               % (model, ", ".join(MODELS)))
    return text


def _clean_param(spec, value):
    # type: (ParamSpec, object) -> object
    """Coerce one parameter value and push it inside the spec's range.

    Out of range is clamped, not refused: the values arrive from a ``.T3D``
    authored in Unreal, and a master material slider can be wider than the
    reference port's clamp. Rejecting the file over ``Roughness Max = 20`` would
    throw away every parameter in it for a number the shader would clamp anyway.
    """
    if spec.kind == COLOR:
        raw = value
        if isinstance(raw, str):
            raw = [entry for entry in raw.replace(",", " ").split()]
        flat = [float(v) for v in np.asarray(raw, dtype=np.float32).reshape(-1)]
        fallback = [float(v) for v in spec.default]
        flat = (flat + fallback)[:3]
        return tuple(min(max(v, spec.minimum), spec.maximum) for v in flat[:3])
    out = float(value)
    return min(max(out, spec.minimum), spec.maximum)


def normal_z_from_xy(x, y):
    # type: (object, object) -> np.ndarray
    """Rebuild the normal Z from its XY pair, clamped so the sqrt stays real."""
    xx = np.asarray(x, dtype=np.float32)
    yy = np.asarray(y, dtype=np.float32)
    if xx.shape != yy.shape:
        raise AtreeFormatError("normal xy components must have matching shapes")
    return np.sqrt(np.clip(np.float32(1.0) - xx * xx - yy * yy, 0.0, 1.0))


def normal_from_rg(rg):
    # type: (object) -> np.ndarray
    """(N, 2) or (2,) packed normal XY in -1..1 to (N, 3) float32 unit normals."""
    arr = np.asarray(rg, dtype=np.float32)
    flat = arr.ndim == 1
    if flat:
        arr = arr.reshape(1, 2)
    if arr.ndim != 2 or arr.shape[1] != 2:
        raise AtreeFormatError("normal XY input must be (N, 2), got %r" % (arr.shape,))
    xy = np.clip(arr, -1.0, 1.0)
    out = np.empty((xy.shape[0], 3), dtype=np.float32)
    out[:, 0] = xy[:, 0]
    out[:, 1] = xy[:, 1]
    out[:, 2] = normal_z_from_xy(xy[:, 0], xy[:, 1])
    length = np.sqrt((out * out).sum(axis=1))
    out /= np.where(length > 1e-9, length, 1.0)[:, None]
    return out[0] if flat else out


def rgba_to_float32(rgba):
    # type: (object) -> np.ndarray
    """RGBA8 bytes to float32 in 0..1, shape preserved on the last axis."""
    arr = np.asarray(rgba, dtype=np.uint8)
    if arr.shape[-1] != 4:
        raise AtreeFormatError("expected 4 channels, got %r" % (arr.shape,))
    return arr.astype(np.float32) / np.float32(255.0)


def _clean_path(value):
    # type: (Optional[object]) -> Optional[str]
    """Normalize a texture path, rejecting what the OS and the preset writer cannot carry.

    Control characters and non printable bytes are refused rather than escaped:
    they are illegal in Windows file names, and letting one through would push
    non ASCII content into a preset file that the format rules require to stay
    printable ASCII.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    bad = [ch for ch in text if ord(ch) < 0x20 or ord(ch) > 0x7E]
    if bad:
        raise AtreeFormatError(
            "material map path contains unusable characters: %r" % bad[:4]
        )
    return text


def _clamp_alpha_clip(value):
    # type: (object) -> float
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise AtreeFormatError("alpha clip must be a number, got %r" % (value,))
    if not ALPHA_CLIP_MIN <= out <= ALPHA_CLIP_MAX:
        raise AtreeFormatError(
            "alpha clip %r is outside %g..%g"
            % (out, ALPHA_CLIP_MIN, ALPHA_CLIP_MAX)
        )
    return out


def double_sided_from_name(name):
    # type: (Optional[str]) -> bool
    """Name derived answer used when nothing explicit says otherwise."""
    if name is None:
        return False
    return DOUBLE_SIDED_NAME_MARKER in str(name).lower()


def _clean_double_sided(value):
    # type: (Optional[object]) -> Optional[bool]
    """``None`` stays unspecified, anything truthy or falsy collapses to a bool.

    ``numpy.bool_`` is accepted next to ``bool`` because a caller reading the flag
    out of a structured array hands over a numpy scalar, and refusing it would
    force every reader to cast before it can build a parameter set.
    """
    if value is None:
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, float, np.integer, np.floating)):
        return bool(value)
    raise AtreeFormatError(
        "double sided must be a bool or None, got %r" % (value,)
    )


class MaterialParams(object):
    """Editable per material viewer state.

    ``model`` selects which shading equations the renderer runs and therefore
    which entries of ``params`` mean anything. Switching the model re-keys
    ``params`` to that model's defaults: leaving a stale ``roughness_ao`` behind
    on a material that became leaves would put a number in the record that no
    equation reads, and the editor would have nothing to show for it.
    """

    __slots__ = (
        "_base_color_map_path",
        "_normal_map_path",
        "_alpha_clip",
        "_double_sided",
        "_sided_source",
        "_model",
        "_params",
    )

    def __init__(
        self,
        base_color_map_path=None,
        normal_map_path=None,
        alpha_clip=DEFAULT_ALPHA_CLIP,
        double_sided=None,
        model=MODEL_STANDARD,
        params=None,
    ):
        # type: (Optional[str], Optional[str], float, Optional[bool], str, Optional[Dict[str, object]]) -> None
        self._base_color_map_path = _clean_path(base_color_map_path)
        self._normal_map_path = _clean_path(normal_map_path)
        self._alpha_clip = _clamp_alpha_clip(alpha_clip)
        self._double_sided = _clean_double_sided(double_sided)
        #: Where ``_double_sided`` came from, so :meth:`set_model` knows whether it
        #: is allowed to change the answer. ``"explicit"`` never is.
        self._sided_source = "explicit" if self._double_sided is not None else None
        self._model = _clean_model(model)
        self._params = default_params(self._model)
        if params:
            # No ``keep_model`` here: the model arrives in this same call, so a name
            # from another family is a contradiction rather than a loader that has not
            # switched yet. Accepting it would leave a slider the renderer never reads
            # riding along in ``params`` into every preset and comparison.
            for name, value in params.items():
                self.set_param(name, value)

    @property
    def base_color_map_path(self):
        # type: () -> Optional[str]
        return self._base_color_map_path

    @base_color_map_path.setter
    def base_color_map_path(self, value):
        # type: (Optional[str]) -> None
        self._base_color_map_path = _clean_path(value)

    @property
    def normal_map_path(self):
        # type: () -> Optional[str]
        return self._normal_map_path

    @normal_map_path.setter
    def normal_map_path(self, value):
        # type: (Optional[str]) -> None
        self._normal_map_path = _clean_path(value)

    @property
    def alpha_clip(self):
        # type: () -> float
        return self._alpha_clip

    @alpha_clip.setter
    def alpha_clip(self, value):
        # type: (object) -> None
        self._alpha_clip = _clamp_alpha_clip(value)

    @property
    def double_sided(self):
        # type: () -> Optional[bool]
        """``None`` until a :class:`MaterialTable` resolves it from the name."""
        return self._double_sided

    @double_sided.setter
    def double_sided(self, value):
        # type: (Optional[object]) -> None
        self._double_sided = _clean_double_sided(value)
        self._sided_source = "explicit" if self._double_sided is not None else None

    def resolve_double_sided(self, name):
        # type: (Optional[str]) -> bool
        """Replace an unspecified double sided flag with the model and name answer.

        Returns the value that stands after the call. An explicit bool, set by
        the material editor or a preset, is left untouched, so resolving is
        idempotent and never discards a user edit.
        """
        if self._double_sided is None:
            inferred = MODEL_DOUBLE_SIDED.get(self._model)
            if inferred is None:
                self._double_sided = double_sided_from_name(name)
                self._sided_source = "name"
            else:
                self._double_sided = inferred
                self._sided_source = "model"
        return self._double_sided

    @property
    def model(self):
        # type: () -> str
        return self._model

    @model.setter
    def model(self, value):
        # type: (Optional[str]) -> None
        self.set_model(value)

    def set_model(self, model, keep_params=False):
        # type: (Optional[str], bool) -> Dict[str, object]
        """Switch the shading model, re-keying the parameters to its defaults.

        Parameters both models share are carried across, so picking trunk on a
        leaves material keeps the base color grading the user set. The
        double-sided answer is only re-inferred when the user never chose one: an
        explicit tick is an edit, and a model change must not undo it.
        """
        target = _clean_model(model)
        if target == self._model and not keep_params:
            return dict(self._params)
        carried = dict(self._params)
        self._model = target
        self._params = default_params(target)
        for spec in model_params(target):
            if spec.name in carried:
                self._params[spec.name] = _clean_param(spec, carried[spec.name])
        if self._sided_source == "model":
            # The current answer was this model's own, so the new model gets to
            # give a new one. A name or a user answer outlives the switch.
            self._double_sided = None
            self._sided_source = None
        return dict(self._params)

    @property
    def params(self):
        # type: () -> Dict[str, object]
        """The live parameter dict of this material's model."""
        return self._params

    def param(self, name):
        # type: (str) -> object
        try:
            spec = PARAM_SPEC[name]
        except KeyError:
            raise AtreeFormatError("unknown material parameter %r" % (name,))
        return self._params.get(spec.name)

    def set_param(self, name, value, keep_model=False):
        # type: (str, object, bool) -> object
        """Set one parameter, clamped to its spec range.

        A name belonging to a different model is refused unless ``keep_model``
        is set: silently switching the model to accept one value would drop every
        parameter the current one had. ``keep_model`` is what the ``.T3D`` loader
        uses, because it sets the model itself before pushing values in.
        """
        try:
            spec = PARAM_SPEC[name]
        except KeyError:
            raise AtreeFormatError("unknown material parameter %r" % (name,))
        if name not in self._params and not keep_model:
            raise AtreeFormatError(
                "material parameter %r belongs to %s, not to %s"
                % (name, "/".join(spec.models), self._model)
            )
        self._params[name] = _clean_param(spec, value)
        return self._params[name]

    def reset_params(self):
        # type: () -> Dict[str, object]
        """Restore every parameter of the current model to its default."""
        self._params = default_params(self._model)
        return dict(self._params)

    def apply_material(self, material):
        # type: (object) -> Dict[str, object]
        """Fold a parsed ``.T3D`` material into this parameter set.

        Duck typed on purpose: anything with ``model``, ``params`` and optionally
        ``two_sided`` / ``alpha_clip`` works, which keeps this module free of an
        import edge into :mod:`atreeviewer.core.t3d`. The model is switched first,
        then the values are written in, so an instance that overrides exactly the
        trunk sliders cannot leave leaves parameters in the record.

        "written in" means written into the switched model's own keys. A ``.T3D``
        instance carries the overrides of itself *and* the ones it inherited from a
        parent of another family, so ``params`` routinely names a slider this model
        has no equation for. Those names are left out and listed under
        ``"not_applied"``, because a value the row does not carry has to read as
        absent: written in with ``set_param(keep_model=True)`` it survives into every
        preset, and the constructor refuses a foreign name on the way back, so the
        round trip and :meth:`copy` raise for a row the user never edited. The reply
        always carries the key, empty when the file said nothing extra, so "nothing
        was dropped" is an answer rather than an omission.
        """
        model = getattr(material, "model", "") or MODEL_STANDARD
        self.set_model(model)
        applied = {}  # type: Dict[str, object]
        not_applied = []  # type: List[str]
        for name, value in (getattr(material, "params", None) or {}).items():
            if name.endswith("_map"):
                if isinstance(value, str):
                    self.set_map_path(name, value)
                continue
            if name not in PARAM_SPEC:
                continue
            if self._model not in PARAM_SPEC[name].models:
                not_applied.append(name)
                continue
            self.set_param(name, value)
            applied[name] = self._params[name]
        applied["not_applied"] = not_applied
        sided = getattr(material, "two_sided", None)
        if sided is not None:
            self.double_sided = bool(sided)
        clip = getattr(material, "alpha_clip", None)
        if clip is not None:
            try:
                self.alpha_clip = clip
            except AtreeFormatError:
                # An instance written against a master material whose opacity clip
                # is outside 0..1 is a bad number, not a reason to lose the rest.
                pass
        return applied

    def map_path(self, kind):
        # type: (str) -> Optional[str]
        if kind in (MAP_BASE_COLOR, "base_color_map"):
            return self._base_color_map_path
        if kind in (MAP_NORMAL, "normal_map"):
            return self._normal_map_path
        raise AtreeFormatError("unknown material map kind: %s" % kind)

    def set_map_path(self, kind, path):
        # type: (str, Optional[str]) -> None
        if kind in (MAP_BASE_COLOR, "base_color_map"):
            self.base_color_map_path = path
        elif kind in (MAP_NORMAL, "normal_map"):
            self.normal_map_path = path
        else:
            raise AtreeFormatError("unknown material map kind: %s" % kind)

    def copy(self):
        # type: () -> MaterialParams
        out = MaterialParams(
            self._base_color_map_path,
            self._normal_map_path,
            self._alpha_clip,
            self._double_sided,
            self._model,
            dict(self._params),
        )
        # A copy that forgot where the sidedness came from would turn an inferred
        # answer into a user edit and freeze it against a later model switch.
        out._sided_source = self._sided_source
        return out

    def to_dict(self):
        # type: () -> Dict[str, object]
        return {
            "base_color_map_path": self._base_color_map_path,
            "normal_map_path": self._normal_map_path,
            "alpha_clip": self._alpha_clip,
            "double_sided": self._double_sided,
            "double_sided_source": self._sided_source,
            "model": self._model,
            "params": dict(self._params),
        }

    @staticmethod
    def from_dict(data):
        # type: (Dict[str, object]) -> MaterialParams
        if not isinstance(data, dict):
            raise AtreeFormatError("material parameters must be an object")
        params = data.get("params")
        if params is None:
            # A v1 preset carries no model and no parameter dict; the flat keys it
            # does carry are still honoured so an old file loads unchanged.
            #
            # The two shapes treat an unrecognised name differently, and the shapes
            # are why: a flat preset's top level is the *material*, so a key the
            # reader has no field for is an ordinary stretch of the file and is passed
            # over. A nested ``params`` object is nothing but the parameter list, so
            # a name in it that is not a parameter is the file claiming a slider the
            # viewer has never heard of, and the constructor refuses it.
            params = {
                name: data[name]
                for name in PARAM_SPEC
                if name in data
            }
        elif not isinstance(params, dict):
            raise AtreeFormatError(
                "material params must be an object, got %s" % type(params).__name__
            )
        out = MaterialParams(
            base_color_map_path=data.get("base_color_map_path"),
            normal_map_path=data.get("normal_map_path"),
            alpha_clip=data.get("alpha_clip", DEFAULT_ALPHA_CLIP),
            double_sided=data.get("double_sided"),
            model=data.get("model", MODEL_STANDARD),
            params=dict(params),
        )
        # ``copy`` has always carried the provenance; the dict form dropped it, so a
        # sidedness the name rule inferred came back frozen as if the user had set it
        # and no longer followed a later model switch. An older file without the key
        # keeps the constructor's answer.
        source = data.get("double_sided_source")
        if source in ("model", "name") and out._double_sided is not None:
            out._sided_source = source
        return out

    def __eq__(self, other):
        # type: (object) -> bool
        if not isinstance(other, MaterialParams):
            return NotImplemented
        return self.to_dict() == other.to_dict()

    def __repr__(self):
        # type: () -> str
        return "MaterialParams(%s, bc=%s, n=%s, alpha_clip=%.3f, double_sided=%s)" % (
            self._model,
            self._base_color_map_path,
            self._normal_map_path,
            self._alpha_clip,
            self._double_sided,
        )


# ---------------------------------------------------------------------------
# Sidecar auto matching
# ---------------------------------------------------------------------------

#: The two surface families a foliage bake splits a plant across.  A tier D
#: ``.atree`` names its rows with the *Unreal slot* names and the ``.T3D`` beside it
#: carries the *authored instance* name, and both sides are read with this one
#: vocabulary, so neither has to be spelled a particular way to be understood.
SURFACE_FOLIAGE = "foliage"
SURFACE_BARK = "bark"

#: Whole words that say which family a name speaks of.
#:
#: Deliberately absent, and this is the part a later reader must not "fix":
#: ``twosided``, ``tileable``, ``default``, ``material``, ``mi``, ``inst``.  A tier D
#: asset names its rows ``TwoSided_Material`` and ``Tileable_Material`` -- the slot
#: names the DCC exporter invented -- and those words describe how the *shader* is
#: configured, not which part of the plant the row draws.  Reading a botanical family
#: out of them would be reading the bake convention, and it would be alphabetical
#: order wearing a lab coat.  Sidedness is what carries those two rows, and it is
#: scored as sidedness, in the open, below.
SURFACE_WORDS = {
    SURFACE_FOLIAGE: (
        "leaf", "leaves", "foliage", "frond", "fronds", "blossom", "blossoms",
        "flower", "flowers", "petal", "petals", "canopy", "needle", "needles",
    ),
    SURFACE_BARK: (
        "bark", "trunk", "wood", "bole", "branch", "branches", "stem", "stems",
        "twig", "twigs", "log", "logs",
    ),
}

#: The viewer's own texture slots, in report order.
MAP_SLOT_KEYS = ("base_color_map", "normal_map")

#: Weights of the three signals.  Name evidence outranks sidedness because a name is
#: the file *saying* which surface it is, while sidedness is a property the two
#: families happen to differ in; texture evidence only breaks a tie that the first two
#: left standing, which is why it cannot outvote either of them.  A conflict is scored
#: negative rather than zero on purpose: ``-8 + 4 + 2`` is below the binding floor, so
#: an instance the names contradict stays unbound and gets reported instead of being
#: pushed onto the row that has nothing else to lose.
SURFACE_AGREEMENT = 8
SURFACE_CONFLICT = -8
SIDED_AGREEMENT = 4
SIDED_CONFLICT = -4
TEXTURE_EVIDENCE = 2
#: The least a pairing has to be worth before anything is written to the row.  A score
#: of zero means the two sides gave each other no positive evidence at all, and binding
#: on that is a guess with the word "match" painted over it.
AUTOLOAD_MIN_SCORE = 1

#: The rule as the verb states it.  This string, and not a paragraph written somewhere
#: else, is what ``material autoload`` answers with, so the sentence a caller reads
#: cannot drift from the code that scored the row.
AUTOLOAD_RULE_TEXT = (
    "each (row, .T3D) pair is scored: +8 when the row's slot name and the instance's "
    "name say the same surface family, -8 when they say opposite families; +4 when "
    "the row's double sided answer and the instance's sidedness agree, -4 when they "
    "contradict; +2 when the instance brought at least one texture file that exists. "
    "Unreal slot words (twosided, tileable) are not surface evidence and are decided "
    "by sidedness alone. The best pair wins, ties break to the lower row index and "
    "then to the earlier file in sorted-by-name order, and a pair scoring 0 or less is "
    "left unbound and reported. 'material <i> load <path>' overrides any row by hand "
    "and always wins."
)


def surface_words(text):
    # type: (object) -> List[str]
    """The lowercase whole words a material name is built out of.

    Both separator runs and camel case boundaries split, because the two sides of a
    tier D asset are spelled differently: the asset's slot is ``TwoSided_Material``
    and Megaplant's instance is ``MI_Yoshino_Cherry_01_Foliage``.  Matching on
    substrings instead would let ``unroll`` answer for ``roll`` and a decade of
    renamed assets find families in each other.
    """
    parts = []  # type: List[str]
    for chunk in re.split(r"[^A-Za-z0-9]+", str(text or "")):
        if not chunk:
            continue
        for piece in re.split(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", chunk):
            if piece:
                parts.append(piece.lower())
    return parts


def surface_family(text):
    # type: (object) -> str
    """:data:`SURFACE_FOLIAGE`, :data:`SURFACE_BARK`, or ``""`` when nothing says.

    A name that words *both* families says neither: ``Bark_And_Leaves`` is the name of
    a whole plant, and choosing a side from it would be the matcher answering a
    question the file never asked.
    """
    words = set(surface_words(text))
    found = set()  # type: set
    for family in (SURFACE_FOLIAGE, SURFACE_BARK):
        if words.intersection(SURFACE_WORDS[family]):
            found.add(family)
    if len(found) == 1:
        return found.pop()
    return ""


def material_sidedness(material):
    # type: (object) -> Optional[bool]
    """The sidedness a parsed instance answers with, or ``None`` when neither says.

    The file outranks the model: ``TwoSided`` is what this instance overrode, while
    :data:`MODEL_DOUBLE_SIDED` is only what this viewer's port of the master material
    starts with.  An instance of an unknown model answers ``None`` and scores nothing,
    which is the honest reading of a file that said nothing about the switch.
    """
    stated = getattr(material, "two_sided", None)
    if stated is not None:
        return bool(stated)
    return MODEL_DOUBLE_SIDED.get(str(getattr(material, "model", "") or ""))


def _material_face(material, position):
    # type: (object, int) -> Dict[str, object]
    """The row-independent facts one candidate brings to the matching.

    Duck typed on the same members :meth:`MaterialParams.apply_material` reads, so
    this module still does not import :mod:`atreeviewer.core.t3d`.
    """
    source = str(getattr(material, "source_path", "") or "")
    stem = os.path.basename(source).rsplit(".", 1)[0] if source else ""
    families = set()  # type: set
    for text in (str(getattr(material, "name", "") or ""), stem):
        family = surface_family(text)
        if family:
            families.add(family)
    params = getattr(material, "params", None) or {}
    maps = {}  # type: Dict[str, str]
    for slot in MAP_SLOT_KEYS:
        maps[slot] = str(params.get(slot) or "")
    found = [
        slot for slot in MAP_SLOT_KEYS
        if maps[slot] and os.path.isfile(maps[slot].replace("/", os.sep))
    ]
    return {
        "position": int(position),
        "file": os.path.abspath(source).replace("\\", "/") if source else "",
        "file_name": os.path.basename(source).replace("\\", "/") if source else "",
        "material": str(getattr(material, "name", "") or ""),
        "model": str(getattr(material, "model", "") or ""),
        "family": families.pop() if len(families) == 1 else "",
        "sided": material_sidedness(material),
        "maps": maps,
        "maps_on_disk": found,
    }


def _row_face(table, index):
    # type: (MaterialTable, int) -> Dict[str, object]
    """What a row can say about itself at matching time, including where it learned it.

    ``sided_source`` travels with the answer because the tier D rows are double sided
    *because of their names*, and a report that quotes the bool without the
    provenance reads as if the asset had stated a switch.
    """
    name = table._names[int(index)]
    params = table._params[int(index)]
    short = str(name).rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return {
        "index": int(index),
        "name": str(name),
        "short_name": short,
        #: Only the slot is read, never the USD path: the path carries the asset's own
        #: name, and an asset called ``Oak_Bark`` would otherwise declare every one of
        #: its rows bark, leaves included.
        "family": surface_family(short),
        "double_sided": bool(params.resolve_double_sided(name)),
        "sided_source": str(getattr(params, "_sided_source", None) or ""),
        "model": str(params.model),
    }


def score_material_pair(row, candidate):
    # type: (Dict[str, object], Dict[str, object]) -> Tuple[int, List[str]]
    """One pairing as a score plus the sentence each signal contributed.

    Every signal is stated, including the ones that stayed silent, because the
    standing rule is that a switch which does nothing has to say why: a caller who
    reads "row 1 took nothing" has to be able to tell "nothing agreed with it" from
    "nothing was looked at".
    """
    score = 0
    reasons = []  # type: List[str]
    row_family = str(row.get("family") or "")
    cand_family = str(candidate.get("family") or "")
    if row_family and cand_family and row_family == cand_family:
        score += SURFACE_AGREEMENT
        reasons.append("name: the row and the instance both say %s (+%d)"
                       % (row_family, SURFACE_AGREEMENT))
    elif row_family and cand_family:
        score += SURFACE_CONFLICT
        reasons.append("name: the row says %s and the instance says %s (%d)"
                       % (row_family, cand_family, SURFACE_CONFLICT))
    else:
        missing = []  # type: List[str]
        if not row_family:
            missing.append("the row slot '%s'" % row.get("short_name"))
        if not cand_family:
            missing.append("the instance name '%s'" % candidate.get("material"))
        reasons.append("name: no surface family in %s (0)" % " or ".join(missing))

    row_sided = bool(row.get("double_sided"))
    cand_sided = candidate.get("sided")
    row_words = "row is double_sided=%s (from %s)" % (
        row_sided, row.get("sided_source") or "nothing")
    if cand_sided is None:
        reasons.append("sidedness: the instance states no TwoSided answer and model "
                       "'%s' has no default (0)" % (candidate.get("model") or ""))
    elif bool(cand_sided) == row_sided:
        score += SIDED_AGREEMENT
        reasons.append("sidedness: %s and the instance says %s (+%d)"
                       % (row_words, cand_sided, SIDED_AGREEMENT))
    else:
        score += SIDED_CONFLICT
        reasons.append("sidedness: %s and the instance says %s (%d)"
                       % (row_words, cand_sided, SIDED_CONFLICT))

    found = list(candidate.get("maps_on_disk") or [])
    if found:
        score += TEXTURE_EVIDENCE
        reasons.append("textures: %d map file(s) of this instance are on disk (+%d)"
                       % (len(found), TEXTURE_EVIDENCE))
    else:
        reasons.append("textures: this instance brought no map file that exists (0)")
    return score, reasons


class MaterialTable(object):
    """The material list of one resource plus its editable parameters.
    Iterating the table, indexing it or reading ``materials`` all yield the live
    :class:`MaterialParams` objects in name order, which is what the renderer
    consumes. Every parameter set leaves the constructor with a resolved
    ``double_sided`` bool.
    """

    def __init__(self, names, params=None):
        # type: (List[str], Optional[List[MaterialParams]]) -> None
        self._names = [str(n) for n in names]
        if params is None:
            self._params = [MaterialParams() for _ in self._names]
        else:
            self._params = list(params)
        if len(self._params) != len(self._names):
            raise AtreeFormatError(
                "material table has %d names but %d parameter sets"
                % (len(self._names), len(self._params))
            )
        for index, entry in enumerate(self._params):
            if not isinstance(entry, MaterialParams):
                raise AtreeFormatError(
                    "material parameter set %d is a %s, expected MaterialParams"
                    % (index, type(entry).__name__)
                )
        self._resolve_double_sided()

    def _resolve_double_sided(self):
        # type: () -> None
        """Give every unresolved parameter set the double sided answer of its name.

        This is the single place a material name is interpreted, so the renderer,
        the material editor and the saved presets all read the same bool.
        """
        for index, name in enumerate(self._names):
            self._params[index].resolve_double_sided(name)

    @property
    def materials(self):
        # type: () -> List[MaterialParams]
        """The live parameter objects, in name order.

        Named ``materials`` because that is the attribute the renderer looks for
        when it normalizes a material table. The list is the table's own, so an
        edit through it is an edit of the table.
        """
        return self._params

    def __iter__(self):
        # type: () -> object
        return iter(self._params)

    def __getitem__(self, index):
        # type: (int) -> MaterialParams
        return self.params(index)

    @staticmethod
    def from_resource(res):
        # type: (object) -> MaterialTable
        return MaterialTable(list(res.material_names))

    @property
    def names(self):
        # type: () -> List[str]
        return list(self._names)

    def __len__(self):
        # type: () -> int
        return len(self._names)

    def short_names(self):
        # type: () -> List[str]
        """Last USD path component of each material, for compact UI labels."""
        return [name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] for name in self._names]

    def params(self, index):
        # type: (int) -> MaterialParams
        self._check(index)
        return self._params[int(index)]

    def set_params(self, index, value):
        # type: (int, MaterialParams) -> None
        """Install one parameter set, resolving its double sided flag from the name.

        The object is stored as handed in, so an unspecified flag becomes a bool
        on the caller's object too; an explicit one is kept.
        """
        self._check(index)
        if not isinstance(value, MaterialParams):
            raise AtreeFormatError("material parameters must be a MaterialParams")
        self._params[int(index)] = value
        value.resolve_double_sided(self._names[int(index)])

    def set_map(self, index, kind, path):
        # type: (int, str, Optional[str]) -> None
        self.params(index).set_map_path(kind, path)

    def set_model(self, index, model, keep_params=False):
        # type: (int, Optional[str], bool) -> str
        """Switch one material's shading model and return the model that stands."""
        params = self.params(index)
        params.set_model(model, keep_params=keep_params)
        params.resolve_double_sided(self._names[int(index)])
        return params.model

    def set_param(self, index, name, value):
        # type: (int, str, object) -> object
        """Set one material parameter, clamped to its spec range."""
        return self.params(index).set_param(name, value)

    def reset_params(self, index):
        # type: (int) -> Dict[str, object]
        return self.params(index).reset_params()

    def load_material(self, index, material):
        # type: (int, object) -> Dict[str, object]
        """Apply a parsed ``.T3D`` material to one row and return what it set.

        The row is the caller's choice, not the file's: the names a ``.T3D``
        carries belong to the source scene and have no reliable correspondence
        to the material names baked into an ``.atree``.
        """
        params = self.params(index)
        applied = params.apply_material(material)
        params.resolve_double_sided(self._names[int(index)])
        return applied

    # -- sidecar auto matching ---------------------------------------------------

    def match_materials(self, materials):
        # type: (Sequence[object]) -> Dict[str, object]
        """Plan which sidecar instance belongs to which row, writing nothing.

        Separated from :meth:`autoload_materials` because a plan is the answer to a
        question a caller is allowed to ask before committing to it, and because the
        plan has to be *complete* before the first row is written: binding one row
        makes its sidedness explicit, so scoring row 1 afterwards would be scoring a
        row that row 0 had already changed.

        The returned plan reports four things rather than one list, which is the whole
        point of it: :attr:`bindings` (with the sentences that decided each),
        :attr:`unbound_rows` and :attr:`unused_candidates` (what got left over, and the
        best score the loser ever reached), and :attr:`collisions` and
        :attr:`contested` (where two rows wanted one instance, or one row was wanted
        equally by two).  A silent tie-break is still a tie-break, so it is printed.
        """
        entries = list(materials or [])
        rows = [_row_face(self, index) for index in range(len(self._names))]
        faces = [_material_face(material, position) for position, material in enumerate(entries)]
        scores = {}  # type: Dict[Tuple[int, int], Tuple[int, List[str]]]
        for row_index in range(len(rows)):
            for position in range(len(faces)):
                scores[(row_index, position)] = score_material_pair(
                    rows[row_index], faces[position])

        # Highest score first, then the lower row index, then the earlier file.  The
        # last two are not "whichever came out of os.listdir": faces are built in the
        # order the caller scanned, which t3d.find_material_files sorts by name.
        ordered = sorted(
            [
                (-scores[(row_index, position)][0], row_index, position)
                for row_index in range(len(rows))
                for position in range(len(faces))
                if scores[(row_index, position)][0] >= AUTOLOAD_MIN_SCORE
            ]
        )
        row_winner = {}  # type: Dict[int, int]
        candidate_owner = {}  # type: Dict[int, int]
        for _negative, row_index, position in ordered:
            if row_index in row_winner or position in candidate_owner:
                continue
            row_winner[row_index] = position
            candidate_owner[position] = row_index

        bindings = []  # type: List[Dict[str, object]]
        for row_index in sorted(row_winner):
            position = row_winner[row_index]
            score, reasons = scores[(row_index, position)]
            rivals = [
                scores[(row_index, other)][0] for other in range(len(faces))
                if other != position and (row_index, other) in scores
                and scores[(row_index, other)][0] > 0
            ]
            bindings.append({
                "row": row_index,
                "candidate": position,
                "name": rows[row_index]["name"],
                "short_name": rows[row_index]["short_name"],
                "file": faces[position]["file"],
                "material": faces[position]["material"],
                "model": faces[position]["model"],
                "maps": dict(faces[position]["maps"]),
                "score": score,
                "reasons": reasons,
                "tied": bool(rivals and max(rivals) >= score),
            })

        collisions = []  # type: List[Dict[str, object]]
        for position in range(len(faces)):
            wanted = [
                scores[(row_index, position)] [0] for row_index in range(len(rows))
                if scores[(row_index, position)][0] >= AUTOLOAD_MIN_SCORE
            ]
            if len(wanted) < 2:
                continue
            best = max(wanted)
            tied = [
                row_index for row_index in range(len(rows))
                if scores[(row_index, position)][0] == best
            ]
            if len(tied) < 2:
                continue
            owner = candidate_owner.get(position)
            collisions.append({
                "file": faces[position]["file"],
                "material": faces[position]["material"],
                "rows": tied,
                "score": best,
                "chosen": owner,
                "basis": (
                    "lower row index, which is the stated tie-break"
                    if owner is not None and owner in tied
                    else "no row: each of these rows scored a different instance higher"
                ),
            })

        contested = []  # type: List[Dict[str, object]]
        for row_index in range(len(rows)):
            reachable = [
                scores[(row_index, position)][0] for position in range(len(faces))
                if scores[(row_index, position)][0] >= AUTOLOAD_MIN_SCORE
            ]
            if len(reachable) < 2:
                continue
            best = max(reachable)
            tied = [
                faces[position]["file"] for position in range(len(faces))
                if scores[(row_index, position)][0] == best
            ]
            if len(tied) < 2:
                continue
            contested.append({
                "row": row_index,
                "name": rows[row_index]["name"],
                "score": best,
                "files": tied,
                "chosen": faces[row_winner[row_index]]["file"] if row_index in row_winner else "",
                "basis": "earlier file in the sorted scan, which is the stated tie-break",
            })

        unbound_rows = []  # type: List[Dict[str, object]]
        for row_index in range(len(rows)):
            if row_index in row_winner:
                continue
            ranked = sorted(
                [(-scores[(row_index, position)][0], position) for position in range(len(faces))]
            )
            best_score, best_position = (-ranked[0][0], ranked[0][1]) if ranked else (0, 0)
            took = candidate_owner.get(best_position)
            if best_score >= AUTOLOAD_MIN_SCORE and took is not None and took != row_index:
                reason = ("its best instance went to row %d, which scored the same or "
                          "more and is the lower row" % took)
            elif best_score >= AUTOLOAD_MIN_SCORE:
                reason = "its best instance was taken by another row"
            elif ranked:
                reason = ("no instance agrees with this row: the closest reached %d, "
                          "and a pair has to score at least %d to be bound"
                          % (best_score, AUTOLOAD_MIN_SCORE))
            else:
                reason = "the scan found no .T3D file to match against"
            score, reasons = scores[(row_index, best_position)] if ranked else (0, [])
            unbound_rows.append({
                "row": row_index,
                "name": rows[row_index]["name"],
                "short_name": rows[row_index]["short_name"],
                "double_sided": rows[row_index]["double_sided"],
                "sided_source": rows[row_index]["sided_source"],
                "family": rows[row_index]["family"],
                "reason": reason,
                "best_file": faces[best_position]["file"] if ranked else "",
                "best_score": best_score,
                "best_reasons": reasons,
            })

        unused_candidates = []  # type: List[Dict[str, object]]
        for position in range(len(faces)):
            if position in candidate_owner:
                continue
            ranked = sorted(
                [(-scores[(row_index, position)][0], row_index) for row_index in range(len(rows))]
            )
            best_score, best_row = (-ranked[0][0], ranked[0][1]) if rows else (0, -1)
            if best_score >= AUTOLOAD_MIN_SCORE and best_row in row_winner:
                reason = ("row %d scored it %d but matched '%s' higher or earlier"
                          % (best_row, best_score,
                             faces[row_winner[best_row]]["file_name"]))
            elif not rows:
                reason = "the table has no rows"
            else:
                reason = ("no row agrees with it: the closest reached %d against a "
                          "binding floor of %d" % (best_score, AUTOLOAD_MIN_SCORE))
            score, reasons = scores[(best_row, position)] if rows else (0, [])
            unused_candidates.append({
                "file": faces[position]["file"],
                "material": faces[position]["material"],
                "model": faces[position]["model"],
                "maps": dict(faces[position]["maps"]),
                "reason": reason,
                "best_row": best_row,
                "best_score": best_score,
                "best_reasons": reasons,
            })

        return {
            "rule": AUTOLOAD_RULE_TEXT,
            "row_count": len(rows),
            "candidate_count": len(faces),
            "rows": rows,
            "candidates": faces,
            "bindings": bindings,
            "unbound_rows": unbound_rows,
            "unused_candidates": unused_candidates,
            "collisions": collisions,
            "contested": contested,
        }

    def autoload_materials(self, materials):
        # type: (Sequence[object]) -> Dict[str, object]
        """Match a folder of sidecar instances to the rows and apply what matched.

        This is the opt-in half of :meth:`match_materials` and it is the only place the
        rows change.  Nothing about it happens during a load: a resource whose
        ``Material/`` folder is sitting right there keeps its empty maps until a caller
        asks, because the picture a viewer paints from a sidecar the operator never
        chose is not a picture anyone agreed to.

        Each binding goes through :meth:`load_material`, so an autoloaded row is the
        same row a hand written ``material <i> load <path>`` would have produced --
        same model switch, same dropped parameters under ``not_applied``, same explicit
        sidedness, same map paths.  ``applied`` carries that reply per row.
        """
        entries = list(materials or [])
        plan = self.match_materials(entries)
        for binding in plan["bindings"]:
            material = entries[int(binding["candidate"])]
            index = int(binding["row"])
            try:
                binding["applied"] = dict(self.load_material(index, material) or {})
            except AtreeFormatError as exc:
                # A file that parsed but whose model or values the row cannot hold is
                # reported against that row rather than unwinding the rows already
                # bound, which the operator can see and reset individually.
                binding["applied"] = {}
                binding["error"] = " ".join(str(exc).split())
        plan["bound"] = len([row for row in plan["bindings"] if not row.get("error")])
        return plan

    def set_alpha_clip(self, index, value):
        # type: (int, object) -> None
        self.params(index).alpha_clip = value

    def set_double_sided(self, index, enabled):
        # type: (int, Optional[bool]) -> bool
        """Make one material's double sided answer explicit, without re-inferring it.

        ``enabled`` goes through the same normalization as the constructor, so a real
        bool from the UI checkbox and the CLI's ``material <i> double_sided on|off>``
        both land on a bool, and an unusable value is refused with the same message.
        The stored answer is then explicit, which means :meth:`_resolve_double_sided`
        leaves it alone: a material named ``TwoSided_Material`` can be switched off,
        and it stays off through a rebuild, a preset round trip and any later
        ``set_params`` on a neighbouring row. ``None`` clears the explicit answer, so
        the name rule answers that row again right away.

        Returns the value that stands after the call, which is what the renderer and
        the editor label must show, and is always the same answer
        :meth:`double_sided` and ``materials[i].double_sided`` give.
        """
        params = self.params(index)
        params.double_sided = enabled
        return bool(params.resolve_double_sided(self._names[int(index)]))

    def map_path(self, index, kind):
        # type: (int, str) -> Optional[str]
        return self.params(index).map_path(kind)

    def alpha_clip(self, index):
        # type: (int) -> float
        return self.params(index).alpha_clip

    def double_sided(self, index):
        # type: (int) -> bool
        """Resolved double sided flag of one material, never ``None``.

        The renderer should read this instead of probing the parameter object, so
        that a set installed through any path reports the same answer.
        """
        params = self.params(index)
        return bool(params.resolve_double_sided(self._names[int(index)]))

    def base_color_map_path(self, index):
        # type: (int) -> Optional[str]
        return self.params(index).base_color_map_path

    def normal_map_path(self, index):
        # type: (int) -> Optional[str]
        return self.params(index).normal_map_path

    def _check(self, index):
        # type: (int) -> None
        idx = int(index)
        if idx < 0 or idx >= len(self._names):
            raise AtreeFormatError(
                "material index %d out of range 0..%d" % (idx, len(self._names) - 1)
            )

    def to_dict(self):
        # type: () -> Dict[str, object]
        return {
            "materials": [
                {"name": self._names[i], "params": self._params[i].to_dict()}
                for i in range(len(self._names))
            ]
        }

    @staticmethod
    def from_dict(data):
        # type: (Dict[str, object]) -> MaterialTable
        if not isinstance(data, dict) or "materials" not in data:
            raise AtreeFormatError("material preset is missing the materials list")
        entries = data["materials"]
        if not isinstance(entries, list):
            raise AtreeFormatError("material preset materials entry must be a list")
        names = []  # type: List[str]
        params = []  # type: List[MaterialParams]
        for entry in entries:
            if not isinstance(entry, dict):
                raise AtreeFormatError("material preset entry must be an object")
            names.append(str(entry.get("name", "")))
            params.append(MaterialParams.from_dict(entry.get("params", {})))
        return MaterialTable(names, params)

    @staticmethod
    def from_dicts(rows):
        # type: (object) -> MaterialTable
        """Build a table from flat row dicts, the shape the CLI and the UI keep state in.

        Map paths, the shading model, the parameter dict and the double sided flag
        are each read under every name the viewer has used, and an explicit flag
        wins over the model and the name, so a row that already carries a decision
        is never second guessed. Parameters may sit beside the map slots or inside a
        nested ``params`` object; both are accepted so a table round trips through
        either shape without a translation layer.
        """
        names = []  # type: List[str]
        built = []  # type: List[MaterialParams]
        for row in rows:
            if not isinstance(row, dict):
                raise AtreeFormatError("material row must be an object")
            names.append(str(row.get("name", "")))
            nested = _first_key(row, PARAMS_KEYS)
            nested = dict(nested) if isinstance(nested, dict) else {}
            flat = {name: row[name] for name in PARAM_SPEC if name in row}
            built.append(
                MaterialParams(
                    base_color_map_path=nested.get("base_color_map")
                    or _first_key(row, BASE_COLOR_MAP_KEYS),
                    normal_map_path=nested.get("normal_map")
                    or _first_key(row, NORMAL_MAP_KEYS),
                    alpha_clip=_first_key(row, ("alpha_clip",))
                    if _first_key(row, ("alpha_clip",)) is not None
                    else DEFAULT_ALPHA_CLIP,
                    double_sided=_first_key(row, DOUBLE_SIDED_KEYS),
                    model=_first_key(row, MODEL_KEYS) or nested.get("model"),
                    params=dict(flat, **{
                        name: value for name, value in nested.items()
                        if name in PARAM_SPEC
                    }),
                )
            )
        return MaterialTable(names, built)

    def save_preset(self, path):
        # type: (Union[str, Path]) -> Path
        """Write a JSON preset. ASCII only, Windows path separators preserved."""
        target = Path(path)
        payload = {
            PRESET_FORMAT_KEY: PRESET_FORMAT_VERSION,
            "materials": self.to_dict()["materials"],
        }
        text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True)
        # Backstop, not the mechanism: ``ensure_ascii`` escapes everything above
        # 127, and ``_clean_path`` already refuses a non printable character, so
        # nothing should reach here. The check stays because the mechanism is one
        # removed argument, and a preset that failed to write as ASCII would raise
        # UnicodeEncodeError from the file layer instead of naming the characters.
        _reject_non_ascii(text)
        target.write_text(text + "\n", encoding="ascii")
        return target

    @staticmethod
    def load_preset(path):
        # type: (Union[str, Path]) -> MaterialTable
        source = Path(path)
        try:
            raw = source.read_text(encoding="utf-8")
        except OSError as exc:
            raise AtreeIoError("cannot read material preset %s: %s" % (source, exc))
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise AtreeFormatError("material preset %s is not valid JSON: %s" % (source, exc))
        if not isinstance(data, dict):
            raise AtreeFormatError("material preset %s is not an object" % source)
        _check_preset_version(source, data.get(PRESET_FORMAT_KEY))
        if "materials" not in data:
            # An absent list is a broken preset, not an empty table: loading it
            # quietly would clear every material the user has.
            raise AtreeFormatError("material preset %s has no materials list" % source)
        return MaterialTable.from_dict(data)

    def __eq__(self, other):
        # type: (object) -> bool
        if not isinstance(other, MaterialTable):
            return NotImplemented
        return self._names == other._names and self._params == other._params

    def __repr__(self):
        # type: () -> str
        return "MaterialTable(%d materials)" % len(self._names)


def _check_preset_version(source, version):
    # type: (object, object) -> None
    """Refuse a preset that announces a format this reader cannot produce.

    The number comes out of JSON, so it can be a string, a list, a float or a
    bool. It is inspected rather than converted: ``int("2")`` and ``int(2.7)`` both
    answer 2, which would let a file written by a different generator load as if it
    were this one, and a conversion failure must not escape as a bare ValueError
    from what is supposed to be a format check.
    """
    if version is None:
        return
    if isinstance(version, bool) or not isinstance(version, int):
        raise AtreeFormatError(
            "material preset %s has a format version that is not an integer: %r"
            % (source, version)
        )
    if version != PRESET_FORMAT_VERSION:
        raise AtreeFormatError(
            "material preset %s uses format %r, expected %d"
            % (source, version, PRESET_FORMAT_VERSION)
        )


def _reject_non_ascii(text):
    # type: (str) -> None
    """Refuse a literal non ASCII byte in a preset; ``save_preset`` says why this is a backstop."""
    bad = [ch for ch in text if ord(ch) > 127]
    if bad:
        raise AtreeFormatError(
            "material preset would contain non ASCII characters: %r" % bad[:4]
        )
