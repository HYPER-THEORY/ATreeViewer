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
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Union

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
PRESET_FORMAT_VERSION = 1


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
    """Editable per material viewer state."""

    __slots__ = (
        "_base_color_map_path",
        "_normal_map_path",
        "_alpha_clip",
        "_double_sided",
    )

    def __init__(
        self,
        base_color_map_path=None,
        normal_map_path=None,
        alpha_clip=DEFAULT_ALPHA_CLIP,
        double_sided=None,
    ):
        # type: (Optional[str], Optional[str], float, Optional[bool]) -> None
        self._base_color_map_path = _clean_path(base_color_map_path)
        self._normal_map_path = _clean_path(normal_map_path)
        self._alpha_clip = _clamp_alpha_clip(alpha_clip)
        self._double_sided = _clean_double_sided(double_sided)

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

    def resolve_double_sided(self, name):
        # type: (Optional[str]) -> bool
        """Replace an unspecified double sided flag with the name derived answer.

        Returns the value that stands after the call. An explicit bool, set by
        the material editor or a preset, is left untouched, so resolving is
        idempotent and never discards a user edit.
        """
        if self._double_sided is None:
            self._double_sided = double_sided_from_name(name)
        return self._double_sided

    def map_path(self, kind):
        # type: (str) -> Optional[str]
        if kind == MAP_BASE_COLOR:
            return self._base_color_map_path
        if kind == MAP_NORMAL:
            return self._normal_map_path
        raise AtreeFormatError("unknown material map kind: %s" % kind)

    def set_map_path(self, kind, path):
        # type: (str, Optional[str]) -> None
        if kind == MAP_BASE_COLOR:
            self.base_color_map_path = path
        elif kind == MAP_NORMAL:
            self.normal_map_path = path
        else:
            raise AtreeFormatError("unknown material map kind: %s" % kind)

    def copy(self):
        # type: () -> MaterialParams
        return MaterialParams(
            self._base_color_map_path,
            self._normal_map_path,
            self._alpha_clip,
            self._double_sided,
        )

    def to_dict(self):
        # type: () -> Dict[str, object]
        return {
            "base_color_map_path": self._base_color_map_path,
            "normal_map_path": self._normal_map_path,
            "alpha_clip": self._alpha_clip,
            "double_sided": self._double_sided,
        }

    @staticmethod
    def from_dict(data):
        # type: (Dict[str, object]) -> MaterialParams
        if not isinstance(data, dict):
            raise AtreeFormatError("material parameters must be an object")
        return MaterialParams(
            base_color_map_path=data.get("base_color_map_path"),
            normal_map_path=data.get("normal_map_path"),
            alpha_clip=data.get("alpha_clip", DEFAULT_ALPHA_CLIP),
            double_sided=data.get("double_sided"),
        )

    def __eq__(self, other):
        # type: (object) -> bool
        if not isinstance(other, MaterialParams):
            return NotImplemented
        return self.to_dict() == other.to_dict()

    def __repr__(self):
        # type: () -> str
        return "MaterialParams(bc=%s, n=%s, alpha_clip=%.3f, double_sided=%s)" % (
            self._base_color_map_path,
            self._normal_map_path,
            self._alpha_clip,
            self._double_sided,
        )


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
        """Build a table from flat row dicts, the shape the CLI keeps state in.

        Map paths and the double sided flag are read under every name the viewer
        and the renderer have used, and an explicit flag wins over the name, so a
        row that already carries a decision is never second guessed.
        """
        names = []  # type: List[str]
        params = []  # type: List[MaterialParams]
        for row in rows:
            if not isinstance(row, dict):
                raise AtreeFormatError("material row must be an object")
            names.append(str(row.get("name", "")))
            params.append(
                MaterialParams(
                    base_color_map_path=_first_key(row, BASE_COLOR_MAP_KEYS),
                    normal_map_path=_first_key(row, NORMAL_MAP_KEYS),
                    alpha_clip=row.get("alpha_clip", DEFAULT_ALPHA_CLIP),
                    double_sided=_first_key(row, DOUBLE_SIDED_KEYS),
                )
            )
        return MaterialTable(names, params)

    def save_preset(self, path):
        # type: (Union[str, Path]) -> Path
        """Write a JSON preset. ASCII only, Windows path separators preserved."""
        target = Path(path)
        payload = {
            PRESET_FORMAT_KEY: PRESET_FORMAT_VERSION,
            "materials": self.to_dict()["materials"],
        }
        text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True)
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
        version = data.get(PRESET_FORMAT_KEY)
        if version is not None and int(version) != PRESET_FORMAT_VERSION:
            raise AtreeFormatError(
                "material preset %s uses format %r, expected %d"
                % (source, version, PRESET_FORMAT_VERSION)
            )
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


def _reject_non_ascii(text):
    # type: (str) -> None
    bad = [ch for ch in text if ord(ch) > 127]
    if bad:
        raise AtreeFormatError(
            "material preset would contain non ASCII characters: %r" % bad[:4]
        )
