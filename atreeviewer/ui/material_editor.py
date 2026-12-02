"""Per-material shading and texture editing tab.

Editing surface required by the brief:
    Shading Model     standard, Megaplant Leaves, Megaplant Trunk
    Model Parameters  every slider and color the selected model exposes
    Base Color Map    RGB = colour, A = opacity
    Normal Map        RG = normal XY, Z reconstructed from XY, BA ignored
    Alpha Clip        cutout threshold, default 0.333, range 0..1
    Load Material     one .T3D material instance applied to the selected row

Material names come from the asset and are USD paths such as
``/Tree_.../Materials/TwoSided_Material``.  Nothing here parses ``.atree`` or a
``.T3D``: the controller is asked for the material list, the model catalog and the
load, and every edit is also mirrored locally so the tab stays consistent when the
controller is a stub.

The parameter widgets are built from ``controller.material_models()``, which is
dev1's ``PARAM_SPECS`` relayed through the CLI.  A copy of that table here would be
a second authority, so a session whose controller cannot answer shows no sliders
rather than invented ones.

The file dialogs are only reached from the browse and load buttons;
:meth:`apply_map`, :meth:`set_param` and :meth:`load_material_file` do the real
work, which is what the tests and the CLI call so nothing ever blocks on a modal
dialog in offscreen runs.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from . import icons, theme

#: Contract default for the alpha clip threshold.
DEFAULT_ALPHA_CLIP = 0.333
#: Accepted extensions in the map pickers, kept narrow on purpose.
MAP_FILTER = "Textures (*.tga *.png *.TGA *.PNG);;All files (*)"
#: Unreal exports material instances as ``.T3D``; the case is not reliable, so both
#: spellings are offered and the parser is the one that has to refuse a bad file.
MATERIAL_FILTER = "Materials (*.T3D *.t3d);;All files (*)"
#: Marks a texture name whose head was cut to fit the row; the whole path stays in the
#: tooltip.  Same marker the status overlay uses, so one glyph means one thing.
_NAME_ELLIPSIS = "~"

BC_KEYS = ("bc", "base", "base_color", "base_color_map")
NORMAL_KEYS = ("n", "normal", "normal_map")

#: The parameter kinds ``PARAM_SPECS`` uses; anything else gets no widget.
COLOR_KIND = "color"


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
    """Store paths with forward slashes so they stay portable and ASCII.

    Windows backslashes are valid but hostile inside JSON, so they are collapsed
    here; the drive letter and UNC prefix are preserved.
    """
    if not path:
        return ""
    text = str(path).replace("\\", "/")
    if not _is_ascii(text):
        # Non ASCII paths are rejected rather than silently mangled: the brief
        # forbids non ASCII in the product, and a mojibake path is worse than
        # a clear error.
        raise ValueError("material path must be ASCII")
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
        "model": "standard",
        "params": {},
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


def model_catalog(controller: Any) -> List[Dict[str, Any]]:
    """The shading models and their parameter specs, asked of the controller.

    One row per model: ``name``, ``label``, ``params`` (a list of
    ``name``/``label``/``kind``/``default``/``min``/``max``/``step``).  An empty
    answer means the session has nothing to say about parameters, and the tab then
    shows no sliders.
    """
    getter = getattr(controller, "material_models", None)
    if not callable(getter):
        return []
    try:
        rows = list(getter() or [])
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        specs = []
        for spec in row.get("params") or []:
            if isinstance(spec, dict) and spec.get("name"):
                specs.append(dict(spec))
        out.append({
            "name": str(row.get("name") or ""),
            "label": str(row.get("label") or row.get("name") or ""),
            "params": specs,
        })
    return out


class MaterialEditorTab(QWidget):
    """Editing panel for every material in the loaded asset."""

    #: (material index, full parameter dict)
    material_changed = Signal(int, dict)
    #: (material index, .T3D path applied)
    material_loaded = Signal(int, str)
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
        #: model name -> parameter specs, refreshed with the material list.
        self._catalog: List[Dict[str, Any]] = []
        #: parameter name -> (widgets, spec) for the model on screen now.
        self._param_widgets: Dict[str, Tuple[List[QWidget], Dict[str, Any]]] = {}
        #: Guards the rebuild: a re-parented spin box emits valueChanged on its own.
        self._rebuilding = False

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

        # One button replaces the old preset pair: a .T3D material instance is the
        # format an artist actually has, and a viewer-private JSON preset of three
        # fields was a second thing to keep in sync for no extra capability.
        # The row is its own container on purpose: the hygiene sweep reads a repeated
        # word per line, and a "Load Material" button sitting in the same container as
        # the "Material" row label reads as one line echoing itself.
        self.load_row_host = QWidget(self)
        load_row = QHBoxLayout(self.load_row_host)
        load_row.setContentsMargins(0, 0, 0, 0)
        load_row.setSpacing(theme.SPACING)
        self.load_button = QPushButton("Load Material")
        self.load_button.setToolTip(
            "Apply a .T3D material instance to the selected material")
        self.load_button.clicked.connect(self._on_load_material)
        load_row.addWidget(self.load_button)
        self.source_label = QLabel("")
        self.source_label.setProperty("role", "dim")
        load_row.addWidget(self.source_label, 1)
        root.addWidget(self.load_row_host)

        form = QFormLayout()
        form.setContentsMargins(0, theme.SPACING, 0, theme.SPACING)
        form.setSpacing(theme.SPACING)
        form.setLabelAlignment(Qt.AlignLeft)

        self.model_combo = icons.make_combo(self)
        self.model_combo.setToolTip("Which shading equations the renderer runs")
        self.model_combo.currentIndexChanged.connect(self._on_model_selected)
        form.addRow("Shading Model", self.model_combo)

        # Parameters move with the model, so their rows live in one container that is
        # thrown away and rebuilt. The height bound keeps Alpha Clip and the shading
        # switch reachable when a model carries every slider at once.
        self.params_host = QWidget(self)
        self.params_layout = QVBoxLayout(self.params_host)
        self.params_layout.setContentsMargins(0, 0, 0, 0)
        self.params_layout.setSpacing(theme.SPACING)
        self.params_scroll = QScrollArea(self)
        self.params_scroll.setWidget(self.params_host)
        self.params_scroll.setWidgetResizable(True)
        self.params_scroll.setFrameShape(QFrame.NoFrame)
        self.params_scroll.setMinimumHeight(theme.SPACING * 4)
        self.params_scroll.setMaximumHeight(260)
        form.addRow("Parameters", self.params_scroll)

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
        """Reload the model catalog and the material list from the controller."""
        self._catalog = model_catalog(self._facade)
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
            merged["params"] = dict(merged.get("params") or {})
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
            self.source_label.setText("")
            self._rebuild_params("standard", {})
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
        self._show_source(material)
        self._show_model(material)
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

    def _show_source(self, material: Dict[str, Any]) -> None:
        """Name the .T3D this row was loaded from, or say that none was."""
        source = str(material.get("source_material") or "")
        if not source:
            self.source_label.setText("")
            self.source_label.setToolTip("")
            return
        unified = source.replace("\\", "/")
        self.source_label.setText(unified.rsplit("/", 1)[-1])
        self.source_label.setToolTip(unified)

    def _show_model(self, material: Dict[str, Any]) -> None:
        model = str(material.get("model") or "standard")
        self._rebuild_params(model, material.get("params") or {})
        self.model_combo.blockSignals(True)
        try:
            position = self._model_position(model)
            if position is None:
                # A model the catalog does not describe still has to be readable: the
                # row says what it is instead of the combo quietly showing Standard.
                self.model_combo.addItem(_model_label(model))
                self.model_combo.setCurrentIndex(self.model_combo.count() - 1)
            else:
                self.model_combo.setCurrentIndex(position)
        finally:
            self.model_combo.blockSignals(False)

    def _model_position(self, model: str) -> Optional[int]:
        for position in range(self.model_combo.count()):
            if self.model_combo.itemData(position) == model:
                return position
        return None

    def _rebuild_params(self, model: str, values: Dict[str, Any]) -> None:
        """Replace the parameter rows with the ones ``model`` declares.

        Every widget is created here and destroyed here, so switching leaves no orphan
        connected to a handler that would write the old model's parameter names.
        """
        self._rebuilding = True
        try:
            while self.params_layout.count():
                slot = self.params_layout.takeAt(0)
                widget = slot.widget()
                if widget is not None:
                    widget.setParent(None)
                    widget.deleteLater()
            self._param_widgets = {}
            specs = self._model_specs(model)
            self.model_combo.blockSignals(True)
            try:
                self.model_combo.clear()
                for row in self._catalog or [{"name": model, "label": model,
                                              "params": []}]:
                    self.model_combo.addItem(_model_label(str(row["name"])),
                                             str(row["name"]))
            finally:
                self.model_combo.blockSignals(False)
            if not specs:
                note = QLabel("No parameters for this model")
                note.setProperty("role", "dim")
                self.params_layout.addWidget(note)
            for spec in specs:
                self._add_param_row(spec, values.get(str(spec.get("name"))))
        finally:
            self._rebuilding = False

    def _model_specs(self, model: str) -> List[Dict[str, Any]]:
        for row in self._catalog:
            if row["name"] == model:
                return list(row["params"])
        return []

    def _add_param_row(self, spec: Dict[str, Any], value: Any) -> None:
        name = str(spec["name"])
        label = str(spec.get("label") or name)
        low = float(spec.get("min", 0.0))
        high = float(spec.get("max", 1.0))
        step = float(spec.get("step", 0.01)) or 0.01
        decimals = 0 if step >= 1.0 else (2 if step >= 0.01 else 3)
        if str(spec.get("kind")) == COLOR_KIND:
            row_widget = QWidget(self.params_host)
            row = QHBoxLayout(row_widget)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(theme.SPACING // 2)
            spins: List[QDoubleSpinBox] = []
            components = list(value) if isinstance(value, (list, tuple)) else list(
                spec.get("default") or [low, low, low])
            for axis in ("R", "G", "B"):
                spin = self._make_spin(low, high, step, decimals)
                spin.setPrefix(axis + " ")
                index = ("r", "g", "b").index(axis.lower())
                if index < len(components):
                    try:
                        spin.setValue(float(components[index]))
                    except (TypeError, ValueError):
                        pass
                spin.valueChanged.connect(
                    lambda _value=False, n=name: self._on_color_changed(n))
                row.addWidget(spin, 1)
                spins.append(spin)
            self.params_layout.addWidget(_param_row(label, row_widget))
            self._param_widgets[name] = (list(spins), spec)
            return
        spin = self._make_spin(low, high, step, decimals)
        fallback = spec.get("default")
        if value is None:
            value = fallback
        try:
            spin.setValue(float(value))
        except (TypeError, ValueError):
            pass
        spin.valueChanged.connect(lambda _value=False, n=name: self._on_param_changed(n))
        self.params_layout.addWidget(_param_row(label, spin))
        self._param_widgets[name] = ([spin], spec)

    def _make_spin(self, low: float, high: float, step: float,
                   decimals: int) -> QDoubleSpinBox:
        spin = QDoubleSpinBox(self.params_host)
        spin.setRange(low, high)
        spin.setSingleStep(step)
        spin.setDecimals(decimals)
        spin.setProperty("role", "param")
        return spin

    def _on_param_changed(self, name: str) -> None:
        if self._rebuilding or self._loading or self._current is None:
            return
        widgets = self._param_widgets.get(name)
        if not widgets:
            return
        self.set_param(int(self._current), name, float(widgets[0][0].value()))

    def _on_color_changed(self, name: str) -> None:
        if self._rebuilding or self._loading or self._current is None:
            return
        widgets = self._param_widgets.get(name)
        if not widgets:
            return
        value = tuple(float(spin.value()) for spin in widgets[0])
        self.set_param(int(self._current), name, value)

    def _on_two_sided(self, checked: bool) -> None:
        if self._loading or self._current is None:
            return
        self.set_double_sided(int(self._current), bool(checked))

    def _on_model_selected(self, position: int) -> None:
        if self._loading or self._rebuilding or self._current is None:
            return
        model = self.model_combo.itemData(position)
        if model:
            self.set_model(int(self._current), str(model))

    def _set_enabled(self, enabled: bool) -> None:
        for widget in (self.material_combo, self.bc_edit, self.normal_edit,
                       self.clip_spin, self.two_sided_check, self.load_button,
                       self.model_combo, self.params_scroll):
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

    def set_model(self, index: int, model: str) -> Dict[str, Any]:
        """Switch one row's shading model and re-key the parameter rows.

        The controller answers with the parameters that stand after the switch (dev1
        carries the shared ones over), so the editor repaints from that reply rather
        than assuming which names survive.
        """
        material = self.material(index)
        if material is None:
            raise KeyError("no material {0}".format(index))
        setter = getattr(self._facade, "set_material_model", None)
        if callable(setter):
            try:
                reply = setter(int(index), str(model)) or {}
            except Exception as exc:
                self.error.emit("{0}: {1}".format(type(exc).__name__, exc))
                self._show_current()
                return dict(material)
            material["model"] = str(reply.get("model") or model)
            if isinstance(reply.get("params"), dict):
                material["params"] = dict(reply["params"])
        else:
            # No controller to ask: the row changes locally and the parameters become
            # the catalog's defaults, which is what the renderer will read anyway.
            material["model"] = str(model)
            material["params"] = dict(
                (str(spec["name"]), spec.get("default"))
                for spec in self._model_specs(str(model))
            )
        position = self._position_of(index)
        if position is not None:
            self._materials[position]["model"] = material["model"]
            self._materials[position]["params"] = dict(material["params"])
        self.change_log.append((int(index), "model", material["model"]))
        if self._current == int(index):
            self._show_current()
        self.material_changed.emit(int(index), dict(material))
        return dict(material)

    def model(self, index: int) -> str:
        material = self.material(index)
        return str(material.get("model") or "standard") if material else "standard"

    def set_param(self, index: int, name: str, value: Any) -> Dict[str, Any]:
        material = self.material(index)
        if material is None:
            raise KeyError("no material {0}".format(index))
        params = dict(material.get("params") or {})
        stored = value
        setter = getattr(self._facade, "set_material_param", None)
        if callable(setter):
            try:
                reply = setter(int(index), str(name), value) or {}
            except Exception as exc:
                self.error.emit("{0}: {1}".format(type(exc).__name__, exc))
                self._show_current()
                return dict(material)
            # dev1 clamps to the spec range and reports what it kept; a reply without
            # the value falls back to what was asked, since the setter did accept it.
            stored = reply.get("value", value) if isinstance(reply, dict) else value
            if isinstance(reply.get("params"), dict):
                params = dict(reply["params"])
        if isinstance(stored, (list, tuple)):
            stored = tuple(float(component) for component in stored)
        params[str(name)] = stored
        material["params"] = params
        position = self._position_of(index)
        if position is not None:
            self._materials[position]["params"] = dict(params)
        self.change_log.append((int(index), str(name), stored))
        self.material_changed.emit(int(index), dict(material))
        return dict(material)

    def param(self, index: int, name: str) -> Any:
        material = self.material(index)
        if material is None:
            return None
        return (material.get("params") or {}).get(str(name))

    def load_material_file(self, index: int, path: str) -> Dict[str, Any]:
        """Apply a ``.T3D`` material instance to one row.

        The row is the caller's choice, not the file's, which is dev1's rule for
        ``MaterialTable.load_material``: the names a ``.T3D`` carries belong to the
        source scene and say nothing about the baked material list.  Parameters the
        viewer has no math for are dropped by the loader and listed in the reply.
        """
        material = self.material(index)
        if material is None:
            raise KeyError("no material {0}".format(index))
        stored = sanitize_path(path)
        if not stored:
            raise ValueError("material path must not be empty")
        if not os.path.isfile(stored.replace("/", os.sep)):
            message = "no such material file: {0}".format(stored)
            self.last_map_error = message
            self.error.emit(message)
            return dict(material)
        setter = getattr(self._facade, "load_material", None)
        if not callable(setter):
            message = "this session cannot load .T3D materials"
            self.last_map_error = message
            self.error.emit(message)
            return dict(material)
        try:
            reply = setter(int(index), stored) or {}
        except Exception as exc:
            self.last_map_error = "{0}: {1}".format(type(exc).__name__, exc)
            self.error.emit(self.last_map_error)
            return dict(material)
        self.last_map_error = ""
        position = self._position_of(index)
        # Read the row back from the controller when it can be asked: the loader set
        # the model, the parameters and possibly two texture paths in one call.
        getter = getattr(self._facade, "materials", None)
        fresh: Optional[Dict[str, Any]] = None
        if callable(getter):
            try:
                for row in list(getter() or []):
                    if int(dict(row or {}).get("index", -1)) == int(index):
                        fresh = dict(row)
                        break
            except Exception:
                fresh = None
        if fresh is not None:
            merged = default_material(int(index), fresh.get("name"))
            merged.update(fresh)
            merged["source_material"] = stored
            merged["params"] = dict(merged.get("params") or {})
            if position is not None:
                self._materials[position] = merged
            material = merged
        else:
            material["source_material"] = stored
            if position is not None:
                self._materials[position]["source_material"] = stored
        self.change_log.append((int(index), "load_material", stored))
        if self._current == int(index):
            self._show_current()
        self.material_changed.emit(int(index), dict(material))
        self.material_loaded.emit(int(index), stored)
        return dict(reply if isinstance(reply, dict) else {})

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

    def _on_load_material(self) -> None:
        if self._current is None:
            return
        path = QFileDialog.getOpenFileName(self, "Load material", _start_dir(),
                                          MATERIAL_FILTER)[0]
        if not path:
            return
        try:
            self.load_material_file(self._current, path)
        except (ValueError, KeyError) as exc:
            self.error.emit(str(exc))


def _model_label(model: str) -> str:
    return str(model).replace("_", " ").strip().title()


def _param_row(label: str, widget: QWidget) -> QWidget:
    """One parameter row: the spec label beside the control it names."""
    row = QWidget(widget.parent())
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(theme.SPACING)
    text = QLabel(label, row)
    text.setProperty("role", "dim")
    layout.addWidget(text, 1)
    layout.addWidget(widget, 2)
    return row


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
