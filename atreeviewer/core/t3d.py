"""Reader for Unreal Engine ``.T3D`` material instance exports.

A ``.T3D`` file is the ASCII object dump the UE editor writes for a
``MaterialInstanceConstant``.  It carries the *authored* parameter overrides of
one material instance, which is exactly what the material editor needs in order
to show a real Megaplant asset the way it ships::

    ScalarParameterValues(1)=(ParameterInfo=(Name="Specular Leaves"),ParameterValue=0.500000,ExpressionGUID=...)
    VectorParameterValues(4)=(ParameterInfo=(Name="Translucency Controls"),ParameterValue=(R=1.000000,G=2.000000,B=1.020000,A=0.000000),ExpressionGUID=...)
    TextureParameterValues(0)=(ParameterInfo=(Name="Base Color"),ParameterValue="/Script/Engine.Texture2D'/Game/.../T_Yoshino_Cherry_01_Foliage_CA.T_...'",ExpressionGUID=...)
    BasePropertyOverrides=(...,TwoSided=True,...,OpacityMaskClipValue=0.333300,...)
    BasePropertyOverrides=(bOverride_BlendMode=True,bOverride_TwoSided=True,...)

An override flag names the property without stating its value, and a value that
equals the engine default is not written at all, so the second form means two
sided is overridden *to* its default; see ``parse_t3d`` for how the two shapes are
told apart.

Every one of those lines is self contained, so the scan runs a line at a time:
a whole-text ``.*?`` sweep between two fields would let one value bleed into the
next parameter's line as soon as a field went missing.

The instance names parameters after the *master material* graph, which exposes
far more than the shading model implemented here can evaluate.  Only names in
:data:`UE_NAME_TO_PARAM` are taken and the rest are dropped: a master parameter
with no math behind it would otherwise appear in the editor as a slider that
does nothing.

The file names a parent rather than a shading model, and both Megaplant instance
families in the shipped assets inherit ``MA_Foliage_Trees``, so the model is
inferred from the parameters the instance actually overrides (see
:data:`LEAVES_MARKERS` and :data:`TRUNK_MARKERS`) before falling back to the
file name.

Beyond one named file, this module also answers the question an ``.atree`` cannot:
which instances are sitting beside it.  :func:`sidecar_dirs` and
:func:`find_material_files` locate the dumps, :func:`load_material_dir` reads a whole
folder without letting one broken file cancel the rest, and :func:`texture_gap` says
which maps an instance asked for that the bake never wrote -- the difference between
a texture that is missing and a texture nobody looked for.  Nothing here is called by
a load: :mod:`atreeviewer.core.materials` and the CLI's ``material autoload`` own the
decision about which row a file belongs to.
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional, Tuple

from .errors import AtreeFormatError, AtreeIoError

#: Texture extensions searched when a ``.T3D`` names an engine path such as
#: ``/Game/.../T_Yoshino_Cherry_01_Bark_C`` with no usable file suffix.
TEXTURE_SUFFIXES = (".tga", ".png", ".jpg", ".jpeg", ".bmp", ".dds", ".exr")

#: Parameters whose presence says "this instance overrides the foliage surface".
#: These are names only the leaves side of ``MA_Foliage_Trees`` exposes, so a bark
#: instance cannot light them up by accident.
LEAVES_MARKERS = (
    "specular leaves",
    "specular seeds",
    "specular max",
    "roughness leaves strength",
    "roughness seeds strength",
    "translucency controls",
    "translucency mask threshold",
    "basecolor controls leaves",
)

#: Parameters whose presence says "this instance overrides the trunk surface".
TRUNK_MARKERS = (
    "specular ao",
    "roughness ao",
    "roughness strength",
    "ao strength",
)

#: ``UE master material name -> viewer parameter name``, compared through
#: :func:`normalize_name`.  Deliberately missing entries are the point: a shipped
#: instance also carries ``Season Color 1``, ``Noise Tint Tiling``, ``Health
#: Offset``, ``Roughness Health Mask``, ``BaseColor Seeds``, ``Roughness Max``,
#: ``RefractionDepthBias`` and seven static switches, none of which has any
#: equation in this viewer.
UE_NAME_TO_PARAM = {
    # shared by both Megaplant surfaces
    "normal strength": "normal_strength",
    "roughness contrast": "roughness_contrast",
    "basecolor controls leaves": "base_color_controls",
    "basecolor controls": "base_color_controls",
    "base color controls": "base_color_controls",
    # leaves only
    "translucency controls": "translucency_controls",
    "roughness leaves strength": "roughness_leaves_strength",
    "roughness seeds strength": "roughness_seeds_strength",
    "specular leaves": "specular_leaves",
    "specular seeds": "specular_seeds",
    "specular max": "specular_max",
    "translucency mask threshold": "translucency_mask_threshold",
    # trunk only
    "roughness strength": "roughness_strength",
    "roughness ao": "roughness_ao",
    "specular": "specular",
    "specular ao": "specular_ao",
    "ao strength": "ao_strength",
    # texture slots
    "base color": "base_color_map",
    "base color map": "base_color_map",
    "color alpha": "base_color_map",
    "normal": "normal_map",
    "normal translucency": "normal_map",
    "normal ao": "normal_map",
}

_SCALAR_RE = re.compile(
    r'^\s*ScalarParameterValues\s*\(\s*\d+\s*\)\s*=\s*\((.*)\)\s*$',
    re.IGNORECASE,
)
_VECTOR_RE = re.compile(
    r'^\s*VectorParameterValues\s*\(\s*\d+\s*\)\s*=\s*\((.*)\)\s*$',
    re.IGNORECASE,
)
_TEXTURE_RE = re.compile(
    r'^\s*TextureParameterValues\s*\(\s*\d+\s*\)\s*=\s*\((.*)\)\s*$',
    re.IGNORECASE,
)
_NAME_RE = re.compile(r'(?<!\w)Name\s*=\s*"([^"]*)"')
_VALUE_RE = re.compile(r"ParameterValue\s*=\s*([^,)]*)")
_VECTOR_VALUE_RE = re.compile(r"ParameterValue\s*=\s*\(([^)]*)\)")
_XYZW_RE = re.compile(r"([RGBA])\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)")
_SWITCH_LIST_RE = re.compile(r"StaticSwitchParameters\s*=\s*\((.*)\)", re.IGNORECASE)
_SWITCH_NAME_RE = re.compile(
    r'ParameterInfo\s*=\s*\(\s*[^()]*?Name\s*=\s*"([^"]*)"', re.IGNORECASE
)
_SWITCH_VALUE_RE = re.compile(r"\bValue\s*=\s*(True|False)", re.IGNORECASE)
_BASE_OVERRIDES_RE = re.compile(
    r"BasePropertyOverrides\s*=\s*\(((?:[^()]|\([^()]*\))*)\)", re.IGNORECASE
)
_TWO_SIDED_RE = re.compile(r"(?<!\w)TwoSided\s*=\s*(True|False)", re.IGNORECASE)
_B_OVERRIDE_TWO_SIDED_RE = re.compile(r"bOverride_TwoSided\s*=\s*(True|False)", re.IGNORECASE)
_CLIP_RE = re.compile(r"OpacityMaskClipValue\s*=\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", re.IGNORECASE)
_PARENT_RE = re.compile(r'^\s*Parent\s*=\s*"([^"]*)"', re.IGNORECASE | re.MULTILINE)
_OBJECT_RE = re.compile(r"'([^']*)'")


def normalize_name(name: str) -> str:
    """Collapse a UE display name to a lookup key.

    ``"BaseColor Controls Leaves"``, ``"basecolor_controls_leaves"`` and
    ``"Basecolor  Controls.Leaves"`` all become ``"basecolor controls leaves"``,
    which is what makes the table above the only place spelling is decided.
    """
    text = str(name or "").strip().lower()
    text = re.sub(r"[_\-.]+", " ", text)
    return re.sub(r"\s+", " ", text)


def _engine_object_name(value: str) -> str:
    """``"/Script/Engine.Texture2D'/Game/A/B/T_Foo.T_Foo'"`` -> ``"T_Foo"``."""
    match = _OBJECT_RE.search(value or "")
    path = (match.group(1) if match else str(value or "")).strip()
    if not path:
        return ""
    tail = path.replace("\\", "/").rsplit("/", 1)[-1]
    return tail.split(".", 1)[0].strip()


class T3DMaterial(object):
    """The parameter overrides read out of one ``.T3D`` instance.

    :attr:`params` holds only names the viewer understands, keyed with the
    viewer's own spelling from :data:`UE_NAME_TO_PARAM`.  :attr:`model` is the
    inferred shading model (``""`` when the file gives no evidence),
    :attr:`textures` maps a UE texture parameter name to the engine object name
    (not a path -- see :func:`resolve_textures`), and :attr:`ignored` lists the
    parameter names that were dropped for want of any math behind them.
    """

    __slots__ = (
        "name",
        "parent",
        "model",
        "params",
        "scalars",
        "vectors",
        "switches",
        "textures",
        "two_sided",
        "alpha_clip",
        "ignored",
        "source_path",
    )

    def __init__(self) -> None:
        self.name = ""
        self.parent = ""
        self.model = ""
        self.params: Dict[str, object] = {}
        self.scalars: Dict[str, float] = {}
        self.vectors: Dict[str, Tuple[float, float, float, float]] = {}
        self.switches: Dict[str, bool] = {}
        self.textures: Dict[str, str] = {}
        self.two_sided: Optional[bool] = None
        self.alpha_clip: Optional[float] = None
        self.ignored: List[str] = []
        self.source_path = ""

    def __repr__(self) -> str:
        return "T3DMaterial(%r model=%r params=%d textures=%d ignored=%d)" % (
            self.name,
            self.model,
            len(self.params),
            len(self.textures),
            len(self.ignored),
        )



def _infer_model(
    scalars: Dict[str, float],
    vectors: Dict[str, Tuple[float, ...]],
    switches: Dict[str, bool],
    source_path: str,
) -> str:
    """Decide which Megaplant surface an instance overrides.

    Parameter evidence outranks the file name: a dump renamed ``Bark`` that
    overrides ``Specular Leaves`` is a foliage instance, and running it through
    the trunk equations would silently produce the wrong roughness and specular.
    """
    seen = set()
    for group in (scalars, vectors, switches):
        for key in group:
            seen.add(normalize_name(key))
    leaves = sum(1 for marker in LEAVES_MARKERS if marker in seen)
    trunk = sum(1 for marker in TRUNK_MARKERS if marker in seen)
    if leaves or trunk:
        return "megaplant_leaves" if leaves >= trunk else "megaplant_trunk"
    hint = os.path.basename(source_path or "").lower()
    if any(word in hint for word in ("leaf", "leaves", "foliage")):
        return "megaplant_leaves"
    if any(word in hint for word in ("bark", "trunk", "wood")):
        return "megaplant_trunk"
    return ""


def parse_t3d(text: str, source_path: str = "") -> T3DMaterial:
    """Parse the text of a ``.T3D`` material instance export.

    Raises :class:`AtreeFormatError` when the text has no parameter section at
    all, which means the file is not a material instance rather than one this
    viewer only partly understands.
    """
    if not isinstance(text, str):
        raise AtreeFormatError("material file content must be text")
    out = T3DMaterial()
    out.source_path = source_path
    found_any = False

    for line in text.splitlines():
        scalar = _SCALAR_RE.match(line)
        if scalar:
            body = scalar.group(1)
            name = _NAME_RE.search(body)
            value = _VALUE_RE.search(body, name.end() if name else 0)
            if name and value:
                try:
                    out.scalars[name.group(1)] = float(value.group(1))
                    found_any = True
                except ValueError:
                    pass
            continue
        vector = _VECTOR_RE.match(line)
        if vector:
            body = vector.group(1)
            name = _NAME_RE.search(body)
            value = _VECTOR_VALUE_RE.search(body, name.end() if name else 0)
            if name and value:
                components = dict(
                    (letter, float(text))
                    for letter, text in _XYZW_RE.findall(value.group(1))
                )
                if components:
                    out.vectors[name.group(1)] = tuple(
                        components.get(letter, 0.0) for letter in "RGBA"
                    )
                    found_any = True
            continue
        texture = _TEXTURE_RE.match(line)
        if texture:
            name = _NAME_RE.search(texture.group(1))
            value = _VALUE_RE.search(texture.group(1), name.end() if name else 0)
            if name and value:
                object_name = _engine_object_name(value.group(1))
                if object_name:
                    out.textures[name.group(1)] = object_name
                    found_any = True

    name_match = _NAME_RE.search(text)
    if name_match:
        out.name = name_match.group(1)
    parent = _PARENT_RE.search(text)
    if parent:
        out.parent = parent.group(1)

    switch_list = _SWITCH_LIST_RE.search(text)
    if switch_list:
        body = switch_list.group(1)
        for entry in _SWITCH_NAME_RE.finditer(body):
            # The value sits in front of the name inside the same tuple entry, so
            # the nearest ``Value=`` before this name is the one that belongs to it.
            # UE omits a serialised field that equals its default, and the default
            # of a static switch is False, so no ``Value=`` means an explicit off
            # rather than a malformed line.
            lead = body[: entry.start()]
            boundary = max(lead.rfind("),"), lead.rfind("),("))
            values = list(_SWITCH_VALUE_RE.finditer(lead[boundary + 1:]))
            out.switches[entry.group(1)] = bool(
                values and values[-1].group(1).lower() == "true"
            )
        found_any = True

    overrides = _BASE_OVERRIDES_RE.search(text)
    if overrides:
        body = overrides.group(1)
        sided = _TWO_SIDED_RE.search(body)
        if sided:
            out.two_sided = sided.group(1).lower() == "true"
        else:
            # ``bOverride_TwoSided`` announces that the instance replaces the
            # parent's answer, not what the replacement is. UE leaves out a
            # serialised field that equals its default and TwoSided defaults to
            # False, so an override flag without a value says the parent's two
            # sided answer is off, which is the shipped Bark material's shape. A
            # flag of False means nothing was overridden, so the answer stays
            # unknown and the model and name rules keep theirs.
            flag = _B_OVERRIDE_TWO_SIDED_RE.search(body)
            if flag and flag.group(1).lower() == "true":
                out.two_sided = False
        clip = _CLIP_RE.search(body)
        if clip:
            out.alpha_clip = float(clip.group(1))
        found_any = True

    if not found_any:
        raise AtreeFormatError(
            "%s is not a material instance export: no parameter values found"
            % (source_path or "material file")
        )

    _collect_params(out)
    out.model = _infer_model(out.scalars, out.vectors, out.switches, source_path)
    return out


def _collect_params(out: T3DMaterial) -> None:
    """Translate the engine names this file overrides into viewer parameters."""
    for name, value in out.scalars.items():
        key = UE_NAME_TO_PARAM.get(normalize_name(name))
        if key is None:
            out.ignored.append(name)
        elif key == "alpha_clip":
            out.alpha_clip = float(value)
        else:
            out.params[key] = float(value)
    for name, value in out.vectors.items():
        key = UE_NAME_TO_PARAM.get(normalize_name(name))
        if key is None or key.endswith("_map"):
            # A texture slot filled from a vector would be an RGB triple where the
            # renderer expects a path, so a master material that reuses the name
            # "Base Color" for a tint is reported as ignored instead.
            out.ignored.append(name)
        else:
            out.params[key] = (value[0], value[1], value[2])
    for name in out.textures:
        if UE_NAME_TO_PARAM.get(normalize_name(name)) is None:
            out.ignored.append(name)


def read_t3d(path: str) -> T3DMaterial:
    """Read and parse one ``.T3D`` file from disk."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        raise AtreeIoError("cannot read material file %s: %s" % (path, exc))
    return parse_t3d(text, source_path=str(path))


def resolve_textures(
    material: T3DMaterial, roots: Optional[List[str]] = None
) -> Dict[str, str]:
    """Turn engine texture names into files that exist on disk.

    An instance stores ``/Game/Megaplant_Library/.../T_Foliage_CA.T_Foliage_CA``,
    which says nothing about where the bake put the file.  The shipped layouts put
    the textures beside the ``.T3D`` itself or one directory up, so each name is
    looked for in every root, with and without a ``Material`` subdirectory, across
    every suffix in :data:`TEXTURE_SUFFIXES`.  Returns viewer slot -> path; a name
    with no file on disk is left out rather than guessed.
    """
    resolved: Dict[str, str] = {}
    search = [root for root in (roots or []) if root]
    if material.source_path:
        here = os.path.dirname(os.path.abspath(material.source_path))
        search.insert(0, here)
        search.insert(1, os.path.dirname(here))
    for ue_name, texture_name in material.textures.items():
        slot = UE_NAME_TO_PARAM.get(normalize_name(ue_name))
        if slot is None or not slot.endswith("_map"):
            continue
        found = _find_texture(texture_name, search)
        if found:
            resolved[slot] = found
    return resolved


def _find_texture(name: str, roots: List[str]) -> Optional[str]:
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for directory in (root, os.path.join(root, "Material")):
            if not os.path.isdir(directory):
                continue
            # A directory scan first: it is the only way back to the real
            # capitalisation of the suffix, and the picker filters on it.
            for entry in os.listdir(directory):
                head, tail = os.path.splitext(entry)
                if head.lower() == name.lower() and tail.lower() in TEXTURE_SUFFIXES:
                    return os.path.join(directory, entry)
            for suffix in ("",) + TEXTURE_SUFFIXES:
                candidate = os.path.join(directory, name + suffix)
                if os.path.isfile(candidate):
                    return candidate
    return None


def load_material_file(
    path: str, roots: Optional[List[str]] = None
) -> T3DMaterial:
    """:func:`read_t3d` plus :func:`resolve_textures` folded into ``params``.

    The slot keys added here are the viewer's (``base_color_map`` /
    ``normal_map``), so a caller can feed the result straight into
    ``MaterialParams`` without a second pass.
    """
    material = read_t3d(path)
    for slot, file_path in resolve_textures(material, roots).items():
        material.params[slot] = file_path
    return material


#: Suffixes a material instance export is written with.  The shipped sidecars spell
#: it ``.T3D``, so a scan always compares case insensitively.
MATERIAL_SUFFIXES = (".t3d",)

#: The directory a bake drops the sidecars in, beside the ``.atree`` itself.  The same
#: word :func:`_find_texture` walks when it looks for a map, which is why a folder
#: that holds the ``.T3D`` files is found by the map search without being named.
SIDECAR_DIR_NAME = "Material"


def sidecar_dirs(anchor: str) -> List[str]:
    """Where an autoload scan looks for ``.T3D`` files, best first, for one path.

    ``anchor`` is an ``.atree`` path or the directory holding one.  The shipped
    layout is ``<asset>/Material/*.T3D`` and a flat bake puts the dumps beside the
    asset, so both are offered in that order.  A directory that does not exist is
    left out rather than listed as a candidate: that is what lets the caller say
    "there is no sidecar folder here" instead of "nothing matched", which are two
    different answers to the same question.
    """
    text = str(anchor or "").strip()
    if not text:
        return []
    base = text if os.path.isdir(text) else os.path.dirname(os.path.abspath(text))
    out: List[str] = []
    for directory in (os.path.join(base, SIDECAR_DIR_NAME), base):
        full = os.path.abspath(directory)
        if full not in out and os.path.isdir(full):
            out.append(full)
    return out


def find_material_files(directory: str) -> List[str]:
    """The ``.T3D`` paths directly in ``directory``, in a repeatable order.

    Sorting by the folded name is not cosmetic.  :func:`os.listdir` hands back the
    file system's own order, so an unsorted scan gives a folder a different
    candidate list on another volume, and a matcher that breaks ties by candidate
    position would then decide something else for the same folder.

    Only the directory itself is walked, never its subdirectories: a bake that
    nests its instances has stated a layout, and silently flattening it would
    match a row against a file the caller never pointed at.
    """
    try:
        entries = sorted(os.listdir(directory), key=lambda item: (item.lower(), item))
    except OSError as exc:
        raise AtreeIoError("cannot list material directory %s: %s" % (directory, exc))
    out: List[str] = []
    for entry in entries:
        stem, suffix = os.path.splitext(entry)
        if not stem or suffix.lower() not in MATERIAL_SUFFIXES:
            continue
        path = os.path.join(directory, entry)
        if os.path.isfile(path):
            out.append(os.path.abspath(path))
    return out


def load_material_dir(
    directory: str, roots: Optional[List[str]] = None
) -> Tuple[List[T3DMaterial], List[Dict[str, str]]]:
    """Every readable instance of one directory, plus one line per unreadable file.

    A dump that will not parse does not cancel the scan: a folder with three
    instances and one truncated file should still bind three rows, and the caller
    has to be able to say which file was left out and why.  Each failure is a
    single line ASCII sentence.
    """
    loaded: List[T3DMaterial] = []
    failures: List[Dict[str, str]] = []
    for path in find_material_files(directory):
        try:
            loaded.append(load_material_file(path, roots))
        except Exception as exc:
            failures.append({
                "file": os.path.abspath(path).replace("\\", "/"),
                "error": "%s: %s" % (type(exc).__name__, " ".join(str(exc).split())),
            })
    return loaded, failures


def texture_slot_of(ue_name: str) -> str:
    """The viewer slot a ``.T3D`` texture parameter name fills, or ``""``."""
    slot = UE_NAME_TO_PARAM.get(normalize_name(ue_name))
    return str(slot) if slot and str(slot).endswith("_map") else ""


def texture_gap(material: T3DMaterial) -> Dict[str, str]:
    """Slots an instance names a texture for but has no file for: slot -> map name.

    This is the distinction the picture cannot make.  A row with an empty
    ``base_color_map`` has either been left alone by a session that never looked
    for a sidecar, or had one say "the base colour is ``T_Foo``" while the bake
    never wrote ``T_Foo.TGA``.  Contract section 5 lets the second case render as a
    constant colour; the first is nobody having asked yet, and a report that
    collapses the two tells the reader the asset is flat when it is not.

    An instance that names no textures at all answers with an empty dict: the file
    asked for nothing, so there is nothing missing from it.
    """
    params = getattr(material, "params", None) or {}
    gap: Dict[str, str] = {}
    for ue_name, texture_name in (getattr(material, "textures", None) or {}).items():
        slot = texture_slot_of(ue_name)
        if not slot or str(params.get(slot) or ""):
            continue
        gap[slot] = str(texture_name or "")
    return gap
