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
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Union

import numpy as np

from .errors import AtreeFormatError, AtreeIoError

DEFAULT_ALPHA_CLIP = 0.333
ALPHA_CLIP_MIN = 0.0
ALPHA_CLIP_MAX = 1.0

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


class MaterialParams(object):
    """Editable per material viewer state."""

    __slots__ = ("_base_color_map_path", "_normal_map_path", "_alpha_clip")

    def __init__(self, base_color_map_path=None, normal_map_path=None, alpha_clip=DEFAULT_ALPHA_CLIP):
        # type: (Optional[str], Optional[str], float) -> None
        self._base_color_map_path = _clean_path(base_color_map_path)
        self._normal_map_path = _clean_path(normal_map_path)
        self._alpha_clip = _clamp_alpha_clip(alpha_clip)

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
        return MaterialParams(self._base_color_map_path, self._normal_map_path, self._alpha_clip)

    def to_dict(self):
        # type: () -> Dict[str, object]
        return {
            "base_color_map_path": self._base_color_map_path,
            "normal_map_path": self._normal_map_path,
            "alpha_clip": self._alpha_clip,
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
        )

    def __eq__(self, other):
        # type: (object) -> bool
        if not isinstance(other, MaterialParams):
            return NotImplemented
        return self.to_dict() == other.to_dict()

    def __repr__(self):
        # type: () -> str
        return "MaterialParams(bc=%s, n=%s, alpha_clip=%.3f)" % (
            self._base_color_map_path,
            self._normal_map_path,
            self._alpha_clip,
        )


class MaterialTable(object):
    """The material list of one resource plus its editable parameters."""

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
        self._check(index)
        if not isinstance(value, MaterialParams):
            raise AtreeFormatError("material parameters must be a MaterialParams")
        self._params[int(index)] = value

    def set_map(self, index, kind, path):
        # type: (int, str, Optional[str]) -> None
        self.params(index).set_map_path(kind, path)

    def set_alpha_clip(self, index, value):
        # type: (int, object) -> None
        self.params(index).alpha_clip = value

    def map_path(self, index, kind):
        # type: (int, str) -> Optional[str]
        return self.params(index).map_path(kind)

    def alpha_clip(self, index):
        # type: (int) -> float
        return self.params(index).alpha_clip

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
        return MaterialTable.from_dict({"materials": data.get("materials", [])})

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
