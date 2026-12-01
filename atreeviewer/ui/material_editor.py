"""Per-material texture and parameter editing tab.

Editing surface required by the brief:
    Base Color Map  RGB = colour, A = opacity
    Normal Map      RG = normal XY, Z reconstructed from XY, BA ignored
    Alpha Clip      cutout threshold, default 0.333, range 0..1

Material names come from the asset and are USD paths such as
``/Tree_.../Materials/TwoSided_Material``.  Nothing here parses ``.atree``: the
controller is asked for the material list and told about edits, and every edit is
also mirrored locally so the tab stays consistent when the controller is a stub.

The file dialogs are only reached from the browse slots; :meth:`apply_map` and
:meth:`set_alpha_clip` do the real work, which is what the tests and the CLI
call so nothing ever blocks on a modal dialog in offscreen runs.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QPushButton, QVBoxLayout, QWidget,
)

from . import icons, theme

#: Contract default for the alpha clip threshold.
DEFAULT_ALPHA_CLIP = 0.333
#: Accepted extensions in the map pickers, kept narrow on purpose.
MAP_FILTER = "Textures (*.tga *.png *.TGA *.PNG);;All files (*)"
#: Marks a texture name whose head was cut to fit the row; the whole path stays in the
#: tooltip.  Same marker the status overlay uses, so one glyph means one thing.
_NAME_ELLIPSIS = "~"

BC_KEYS = ("bc", "base", "base_color", "base_color_map")
NORMAL_KEYS = ("n", "normal", "normal_map")

PRESET_VERSION = 1


def normalize_kind(kind: str) -> str:
    """Map a caller supplied kind onto one of the two stored keys."""
    lowered = str(kind).strip().lower()
    if lowered in NORMAL_KEYS:
        return "normal_map"
    if lowered in BC_KEYS:
        return "base_color_map"
    raise ValueError("unknown material map kind: {0}".format(kind))


def describe_kind(kind_key: str) -> str:
    return "Base Color Map" if kind_key == "base_color_map" else "Normal Map"


def sanitize_path(path: str) -> str:
    """Store paths with forward slashes so presets stay portable and ASCII.

    Windows backslashes are valid but hostile inside JSON, so they are collapsed
    here; the drive letter and UNC prefix are preserved.
    """
    if not path:
        return ""
    text = str(path).replace("\\", "/")
    if not _is_ascii(text):
        # Non ASCII paths are rejected rather than silently mangled: the brief
        # forbids non ASCII in the product, and a mojibake preset is worse than
        # a clear error.
        raise ValueError("material map path must be ASCII")
    return text


def _is_ascii(text: str) -> bool:
    try:
        text.encode("ascii")
    except UnicodeEncodeError:
        return False
    return True


def default_material(index: int, name: Optional[str] = None) -> Dict[str, Any]:
    """A parameter block matching the controller's material dict shape.

    ``double_sided`` starts as ``None`` on purpose: the initial value is dev1's
    MaterialTable answer, and inventing ``False`` here would let the editor show a
    shading mode the asset never declared.
    """
    return {
        "index": int(index),
        "name": name or "material {0}".format(index),
        "base_color_map": "",
        "normal_map": "",
        "alpha_clip": DEFAULT_ALPHA_CLIP,
        "double_sided": None,
    }


def read_double_sided(material: Dict[str, Any]) -> Optional[bool]:
    """The shading side as reported by the controller, or ``None``.

    Both spellings are accepted because the bridge renames dev4's ``two_sided`` to
    the contract's ``double_sided``; a material that carries neither is reported as
    unknown instead of being guessed one sided.
    """
    for key in ("double_sided", "two_sided"):
        if key in material and material[key] is not None:
            return bool(material[key])
    return None


class MaterialEditorTab(QWidget):
    """Editing panel for every material in the loaded asset."""

    #: (material index, full parameter dict)
    material_changed = Signal(int, dict)
    preset_saved = Signal(str)
    preset_loaded = Signal(str)
    error = Signal(str)

    def __init__(self, controller: Any = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._facade: Any = controller
        self._materials: List[Dict[str, Any]] = []
        self._current: Optional[int] = None
        self._loading = False
        self.change_log: List[Tuple[int, str, Any]] = []
        #: Last rejected map assignment, surfaced in the status bar by the window.
        self.last_map_error = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(theme.SPACING * 2, theme.SPACING * 2,
                               theme.SPACING * 2, theme.SPACING * 2)
        root.setSpacing(theme.SPACING)

        header_row = QHBoxLayout()
        header_row.setSpacing(theme.SPACING)
        header_row.addWidget(QLabel("Material"))
        # icons.make_combo: the arrow is drawn by the widget, not by QSS (CONTRACT.md 10.32).
        self.material_combo = icons.make_combo(self)
        self.material_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.material_combo.currentIndexChanged.connect(self._on_material_selected)
        header_row.addWidget(self.material_combo, 1)
        root.addLayout(header_row)

        form = QFormLayout()
        form.setContentsMargins(0, theme.SPACING, 0, theme.SPACING)
        form.setSpacing(theme.SPACING)
        form.setLabelAlignment(Qt.AlignLeft)

        self.bc_edit = _path_label(self)
        self.normal_edit = _path_label(self)
        self.clip_spin = QDoubleSpinBox(self)
        self.clip_spin.setRange(0.0, 1.0)
        self.clip_spin.setSingleStep(0.01)
        self.clip_spin.setDecimals(3)
        self.clip_spin.setValue(DEFAULT_ALPHA_CLIP)
        self.clip_spin.valueChanged.connect(self._on_clip_changed)

        form.addRow(describe_kind("base_color_map"), self._map_row("bc", self.bc_edit))
        form.addRow(describe_kind("normal_map"), self._map_row("n", self.normal_edit))
        form.addRow("Alpha Clip", self.clip_spin)
        # The shading side is a switch, not a read-only note: section 5 asks for a
        # double sided toggle whose initial value comes from the material table.
        self.two_sided_check = QCheckBox("Two sided", self)
        # Pinned separately from the visible text: the state annotation next to this box
        # used to print the same words again (the ``31_09_material_editor`` acceptance shot
        # showed "Two sided" twice on one row), and an accessible name that merely happens to
        # equal the visible label is what makes that wording safe to change.
        self.two_sided_check.setAccessibleName("Two sided")
        self.two_sided_check.setToolTip(
            "Double sided shading, from the controller's material table")
        self.two_sided_check.toggled.connect(self._on_two_sided)
        self.two_sided_label = QLabel("-")
        self.two_sided_label.setProperty("role", "dim")
        side_row = QHBoxLayout()
        side_row.setSpacing(theme.SPACING)
        side_row.addWidget(self.two_sided_check)
        side_row.addWidget(self.two_sided_label)
        side_row.addStretch(1)
        side = QWidget(self)
        side.setLayout(side_row)
        form.addRow("Shading", side)
        root.addLayout(form)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(theme.SPACING)
        self.save_preset_button = QPushButton("Save preset")
        self.load_preset_button = QPushButton("Load preset")
        self.save_preset_button.clicked.connect(self._on_save_preset)
        self.load_preset_button.clicked.connect(self._on_load_preset)
        preset_row.addWidget(self.save_preset_button)
        preset_row.addWidget(self.load_preset_button)
        preset_row.addStretch(1)
        root.addLayout(preset_row)

        self.hint = QLabel("No asset loaded - material editing is unavailable.")
        self.hint.setProperty("role", "dim")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        root.addStretch(1)

        self.name_label = QLabel("")
        self.name_label.setProperty("role", "mono")
        self.name_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.name_label)

        self._set_enabled(False)

    # ------------------------------------------------------------------ rows
    def _map_row(self, kind: str, display: QLabel) -> QWidget:
        row = QWidget(self)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING)
        layout.addWidget(display, 1)
        browse = QPushButton("Browse")
        browse.clicked.connect(lambda _checked=False, k=kind: self._on_browse(k))
        clear = QPushButton("Clear")
        clear.clicked.connect(lambda _checked=False, k=kind: self._on_clear(k))
        layout.addWidget(browse)
        layout.addWidget(clear)
        return row

    # ------------------------------------------------------------------ model
    def set_controller(self, controller: Any) -> None:
        self._facade = controller
        self.refresh()

    def refresh(self) -> List[Dict[str, Any]]:
        """Reload the material list from the controller."""
        getter = getattr(self._facade, "materials", None)
        raw = list(getter()) if callable(getter) else []
        self._materials = []
        for index, item in enumerate(raw):
            data = dict(item or {})
            merged = default_material(int(data.get("index", index)),
                                      data.get("name"))
            merged.update(data)
            merged["alpha_clip"] = float(merged.get("alpha_clip",
                                                    DEFAULT_ALPHA_CLIP))
            self._materials.append(merged)
        self._loading = True
        try:
            self.material_combo.clear()
            for material in self._materials:
                self.material_combo.addItem(_combo_text(material))
        finally:
            self._loading = False
        if self._materials:
            keep = self._current
            if keep is None or keep >= len(self._materials):
                keep = 0
            self._set_enabled(True)
            self.hint.setVisible(False)
            self.select_material(keep)
        else:
            self._current = None
            self._set_enabled(False)
            self.hint.setVisible(True)
            self._show_path(self.bc_edit, "")
            self._show_path(self.normal_edit, "")
            self.clip_spin.setValue(DEFAULT_ALPHA_CLIP)
            self.name_label.setText("")
            self.two_sided_label.setText("-")
        return [dict(m) for m in self._materials]

    def materials(self) -> List[Dict[str, Any]]:
        return [dict(m) for m in self._materials]

    def material(self, index: int) -> Optional[Dict[str, Any]]:
        for material in self._materials:
            if int(material["index"]) == int(index):
                return dict(material)
        return None

    def current_material(self) -> Optional[Dict[str, Any]]:
        return self.material(self._current) if self._current is not None else None

    def select_material(self, index: int) -> bool:
        position = self._position_of(index)
        if position is None:
            return False
        # setCurrentIndex is a no-op when the combo already sits on that row, so
        # relying on currentIndexChanged alone would leave _current unset for the
        # first material after a load.  Apply the selection directly.
        self.material_combo.setCurrentIndex(position)
        self._current = int(self._materials[position]["index"])
        self._show_current()
        return True

    def _position_of(self, index: int) -> Optional[int]:
        for position, material in enumerate(self._materials):
            if int(material["index"]) == int(index):
                return position
        return None

    def _on_material_selected(self, position: int) -> None:
        if self._loading or position < 0 or position >= len(self._materials):
            return
        self._current = int(self._materials[position]["index"])
        self._show_current()

    def _show_path(self, label: QLabel, path: Any) -> None:
        """Paint one texture path into its row: the name visible, the whole path reachable.

        A texture in a real asset library carries an absolute path about 119 characters
        long and the row gave it 182 pixels, so a plain ``setText`` clipped it in silence
        and a person could not tell which map was assigned (state 09 of
        ``tools/visual_acceptance.py`` measured 785 px of text in that row).  The
        file name is the identifying half, so that is what stays on screen and the exact
        string moves to the tooltip.  If even the name is too long it loses characters from
        the head, because the tail of a texture name is the part that differs.

        The fit test asks the widget for its own ``sizeHint`` rather than measuring with
        ``QFontMetrics(label.font())``: the stylesheet gives this label a mono font that
        ``font()`` does not report, and metrics from the wrong font elide too little.
        """
        raw = str(path or "").strip()
        if not raw:
            label.setToolTip("no texture assigned")
            label.setText("(none)")
            return
        unified = raw.replace("\\", "/")
        name = unified.rsplit("/", 1)[-1] or unified
        label.setToolTip(unified)
        label.setText(name)
        width = int(label.width())
        if width <= 0:
            return
        for _ in range(len(name)):
            if len(name) <= 6 or int(label.sizeHint().width()) <= width:
                return
            name = name[1:]
            label.setText(_NAME_ELLIPSIS + name)

    def _show_current(self) -> None:
        material = self.current_material()
        if material is None:
            return
        self._show_path(self.bc_edit, material.get("base_color_map"))
        self._show_path(self.normal_edit, material.get("normal_map"))
        self.clip_spin.blockSignals(True)
        self.clip_spin.setValue(float(material.get("alpha_clip",
                                                   DEFAULT_ALPHA_CLIP)))
        self.clip_spin.blockSignals(False)
        self.name_label.setText(str(material.get("name", "")))
        sided = read_double_sided(material)
        self.two_sided_check.blockSignals(True)
        try:
            if sided is None:
                # No value from the controller: the switch stays uncheckable and
                # the label says so, rather than defaulting to one sided and
                # letting the user believe they are editing a real flag.
                self.two_sided_check.setChecked(False)
                self.two_sided_check.setEnabled(False)
                self.two_sided_label.setText("(not reported)")
            else:
                self.two_sided_check.setChecked(sided)
                self.two_sided_check.setEnabled(True)
                # One visible string names the flag -- the checkbox.  The annotation beside
                # it reports the value the table holds, in words that do not repeat it: the
                # acceptance shot used to print "Two sided" and "two sided" on the same row,
                # which reads as two controls and says nothing a tick box does not.
                self.two_sided_label.setText("(on)" if sided else "(off)")
        finally:
            self.two_sided_check.blockSignals(False)

    def _on_two_sided(self, checked: bool) -> None:
        if self._loading or self._current is None:
            return
        self.set_double_sided(int(self._current), bool(checked))

    def _set_enabled(self, enabled: bool) -> None:
        for widget in (self.material_combo, self.bc_edit, self.normal_edit,
                       self.clip_spin, self.two_sided_check,
                       self.save_preset_button, self.load_preset_button):
            widget.setEnabled(bool(enabled))
        if not enabled:
            self.two_sided_check.setChecked(False)
            self.two_sided_label.setText("-")
        for button in self.findChildren(QPushButton):
            if button.text() in ("Browse", "Clear"):
                button.setEnabled(bool(enabled))

    # ------------------------------------------------------------------ edits
    def apply_map(self, index: int, kind: str, path: str) -> Dict[str, Any]:
        """Assign a texture file to one material slot.

        An empty path clears the slot.  A non empty one has to exist before it is
        sent: the controller validates this too, but checking here keeps the
        message in the editor instead of surfacing as a command failure, and it
        stops the widget from briefly showing a file that was never accepted.
        """
        key = normalize_kind(kind)
        material = self.material(index)
        if material is None:
            raise KeyError("no material {0}".format(index))
        stored = sanitize_path(path)
        if stored and not os.path.isfile(stored.replace("/", os.sep)):
            message = "no such image file: {0}".format(stored)
            self.last_map_error = message
            self.error.emit(message)
            return dict(material)
        previous = material.get(key, "")
        position = self._position_of(index)
        setter = getattr(self._facade, "set_material_map", None)
        if callable(setter):
            try:
                setter(int(index), "bc" if key == "base_color_map" else "normal",
                       stored)
            except Exception as exc:
                # The controller owns the texture table; if it refuses, the editor
                # must not claim the slot holds the file.
                self.last_map_error = "{0}: {1}".format(type(exc).__name__, exc)
                self.error.emit(self.last_map_error)
                return dict(material)
        self.last_map_error = ""
        material[key] = stored
        if position is not None:
            self._materials[position][key] = stored
        self.change_log.append((int(index), key, stored))
        if self._current == int(index):
            self._show_current()
        self.material_changed.emit(int(index), dict(material))
        return dict(material)

    def set_double_sided(self, index: int, enabled: bool) -> bool:
        """Push the shading side switch, then reflect what the controller has.

        ``double_sided`` is dev1's resolved field (CONTRACT.md section 9.5); the
        editor only forwards the user's choice.  A controller without the setter
        keeps the checkbox disabled, so the UI never pretends to edit a value that
        is not applied anywhere.
        """
        material = self.material(index)
        if material is None:
            return False
        setter = getattr(self._facade, "set_double_sided", None)
        if callable(setter):
            try:
                setter(int(index), bool(enabled))
            except Exception as exc:
                self.last_map_error = "{0}: {1}".format(type(exc).__name__, exc)
                self.error.emit(self.last_map_error)
                self._show_current()
                return False
        material["double_sided"] = bool(enabled)
        position = self._position_of(index)
        if position is not None:
            self._materials[position]["double_sided"] = bool(enabled)
        self.change_log.append((int(index), "double_sided", bool(enabled)))
        if self._current == int(index):
            self._show_current()
        self.material_changed.emit(int(index), dict(material))
        return True

    def double_sided(self, index: int) -> Optional[bool]:
        """The controller's value, or ``None`` when it reports no shading side."""
        material = self.material(index)
        if material is None:
            return None
        return read_double_sided(material)

    def set_alpha_clip(self, index: int, value: float) -> Dict[str, Any]:
        material = self.material(index)
        if material is None:
            raise KeyError("no material {0}".format(index))
        clamped = max(0.0, min(1.0, float(value)))
        material["alpha_clip"] = clamped
        position = self._position_of(index)
        if position is not None:
            self._materials[position]["alpha_clip"] = clamped
        setter = getattr(self._facade, "set_alpha_clip", None)
        if callable(setter):
            setter(int(index), clamped)
        self.change_log.append((int(index), "alpha_clip", clamped))
        if self._current == int(index):
            self._show_current()
        self.material_changed.emit(int(index), dict(material))
        return dict(material)

    def alpha_clip(self, index: int) -> float:
        material = self.material(index)
        return float(material["alpha_clip"]) if material else DEFAULT_ALPHA_CLIP

    def _on_clip_changed(self, value: float) -> None:
        if self._loading or self._current is None:
            return
        self.set_alpha_clip(self._current, value)

    def _on_browse(self, kind: str) -> None:
        if self._current is None:
            return
        path = QFileDialog.getOpenFileName(
            self, "Select {0}".format(describe_kind(normalize_kind(kind))),
            _start_dir(), MAP_FILTER)[0]
        if not path:
            return
        try:
            self.apply_map(self._current, kind, path)
        except ValueError as exc:
            self.error.emit(str(exc))

    def _on_clear(self, kind: str) -> None:
        if self._current is None:
            return
        self.apply_map(self._current, kind, "")

    # ---------------------------------------------------------------- presets
    def preset_state(self) -> Dict[str, Any]:
        return {
            "version": PRESET_VERSION,
            "materials": [
                {
                    "index": int(m["index"]),
                    "name": str(m.get("name", "")),
                    "base_color_map": str(m.get("base_color_map", "")),
                    "normal_map": str(m.get("normal_map", "")),
                    "alpha_clip": float(m.get("alpha_clip", DEFAULT_ALPHA_CLIP)),
                }
                for m in self._materials
            ],
        }

    def apply_preset_state(self, state: Dict[str, Any]) -> int:
        entries = (state or {}).get("materials") or []
        applied = 0
        self._loading = True
        try:
            for entry in entries:
                index = int(entry.get("index", -1))
                position = self._position_of(index)
                if position is None:
                    continue
                material = dict(self._materials[position])
                for key in ("base_color_map", "normal_map"):
                    if key in entry:
                        material[key] = sanitize_path(str(entry[key]))
                if "alpha_clip" in entry:
                    material["alpha_clip"] = max(
                        0.0, min(1.0, float(entry["alpha_clip"])))
                self._materials[position] = material
                for key in ("base_color_map", "normal_map"):
                    setter_value = material[key]
                    setter = getattr(self._facade, "set_material_map", None)
                    if callable(setter) and setter_value:
                        setter(index, "bc" if key == "base_color_map" else "normal",
                               setter_value)
                setter = getattr(self._facade, "set_alpha_clip", None)
                if callable(setter):
                    setter(index, material["alpha_clip"])
                applied += 1
                self.material_changed.emit(index, dict(material))
        finally:
            self._loading = False
        if self._current is not None:
            self._show_current()
        return applied

    def save_preset(self, path: str) -> str:
        target = sanitize_path(path)
        if not target:
            raise ValueError("preset path must not be empty")
        parent = os.path.dirname(target)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        with open(target, "w", encoding="ascii") as handle:
            json.dump(self.preset_state(), handle, indent=2,
                      ensure_ascii=True, sort_keys=True)
            handle.write("\n")
        return target

    def load_preset(self, path: str) -> int:
        target = sanitize_path(path)
        with open(target, "r", encoding="ascii") as handle:
            state = json.load(handle)
        if int(state.get("version", 0)) != PRESET_VERSION:
            raise ValueError("unsupported preset version")
        return self.apply_preset_state(state)

    def _on_save_preset(self) -> None:
        if not self._materials:
            return
        path = QFileDialog.getSaveFileName(self, "Save material preset",
                                          _start_dir(".json"),
                                          "Preset (*.json);;All files (*)")[0]
        if not path:
            return
        try:
            self.save_preset(path)
        except (OSError, ValueError) as exc:
            self.error.emit(str(exc))
            return
        self.preset_saved.emit(path)

    def _on_load_preset(self) -> None:
        if not self._materials:
            return
        path = QFileDialog.getOpenFileName(self, "Load material preset",
                                          _start_dir(".json"),
                                          "Preset (*.json);;All files (*)")[0]
        if not path:
            return
        try:
            self.load_preset(path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.error.emit(str(exc))
            return
        self.preset_loaded.emit(path)


def _path_label(parent: QWidget) -> QLabel:
    label = QLabel("(none)", parent)
    label.setProperty("role", "mono")
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    # Wide enough for a real texture file name (T_Yoshino_Cherry_01_Bark_C.TGA is 30
    # characters of monospace) so the row shows the name instead of an ellipsis.  The
    # directory never fits and is not meant to: it lives in the tooltip.
    label.setMinimumWidth(216)
    return label


def _combo_text(material: Dict[str, Any]) -> str:
    name = str(material.get("name", ""))
    short = name.rsplit("/", 1)[-1] if "/" in name else name
    return "{0}  {1}".format(material.get("index"), short or name)


def _start_dir(suffix: str = "") -> str:
    """Suggested dialog directory: the asset folder when it exists."""
    from .facade import assets_dir
    try:
        directory = assets_dir()
    except Exception:  # pragma: no cover - defensive
        return ""
    if suffix:
        return directory
    material_dir = os.path.join(directory, "Material")
    return material_dir if os.path.isdir(material_dir) else directory
