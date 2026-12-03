"""Per-material shading and texture editing tab.

Editing surface required by the brief:
    Shading Model     standard, Megaplant Leaves, Megaplant Trunk
    Base Color Map    RGB = colour, A = opacity
    Normal Map        RG = normal XY, Z reconstructed from XY, BA ignored
    Alpha Clip        cutout threshold, default 0.333, range 0..1
    Shading Side      the double sided answer, from the material table
    Model Parameters  every slider and color the selected model exposes
    Load Material     one .T3D material instance applied to the selected row

The rows are **one list at one level**: the maps, the fixed switches and the model
parameters all get the same row shape, because a parameter is a property of the
material exactly as its texture is. The old panel buried them inside a capped
sub-scroll, which made a model with ten sliders unusable and put the two things an
artist compares furthest apart.

Material names come from the asset and are USD paths such as
``/Tree_.../Materials/TwoSided_Material``.  Nothing here parses ``.atree`` or a
``.T3D``: the controller is asked for the material list, the model catalog and the
load, and every edit is also mirrored locally so the tab stays consistent when the
controller is a stub.

The parameter widgets are built from ``controller.material_models()``, which is
dev1's ``PARAM_SPECS`` relayed through the CLI.  A copy of that table here would be
a second authority, so a session whose controller cannot answer shows no sliders
rather than invented ones.  The same rule covers the pictures: a texture's pixels
come from ``controller.texture_pixels`` (dev2 owns the only reader that handles
``.TGA``), and a session that cannot answer draws no thumbnail.

The file dialogs are only reached from the browse, swatch and load buttons;
:meth:`apply_map`, :meth:`set_param` and :meth:`load_material_file` do the real
work, which is what the tests and the CLI call so nothing ever blocks on a modal
dialog in offscreen runs.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QColorDialog, QFrame,
    QHBoxLayout, QLabel, QPushButton, QScrollArea, QToolButton, QVBoxLayout,
    QWidget,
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

#: Width of the label column every property row shares.  Long enough for the longest
#: ``PARAM_SPECS`` label, short enough that the control column keeps the room.
ROW_LABEL_W = 150
#: Edge of a texture thumbnail, and the size the decoder is asked for.  The two are
#: separate because a 24 px mark wants a little more than 24 px of source to stay sharp
#: when the widget is on a scaled screen.
THUMB_PX = 24
THUMB_DECODE = 64
#: Edge of the reset and colour marks.  Both are inside :data:`icons.ICON_SIZES`.
RESET_PX = 14
SWATCH_PX = 16
#: Suffixes a row will take from a drag, split so a ``.TGA`` map cannot land on the
#: ``.T3D`` door and the other way round.
MAP_SUFFIXES = (".tga", ".png", ".jpg", ".jpeg", ".bmp", ".exr")
MATERIAL_SUFFIXES = (".t3d",)

BC_KEYS = ("bc", "base", "base_color", "base_color_map")
NORMAL_KEYS = ("n", "normal", "normal_map")

#: The parameter kinds ``PARAM_SPECS`` uses; anything else gets no widget.
COLOR_KIND = "color"

#: What each row is, in the row's own words.  They live here rather than beside the
#: widgets because the tooltip and the reset mark's tooltip have to say the same thing
#: twice, and a sentence written once cannot drift from itself.
TIP_MODEL = ("Which shading equations the renderer runs for this material. Switching "
             "it re-keys every parameter row below: the names that survive are the ones "
             "the new model declares.")
TIP_BC = ("RGB is the albedo, A is opacity multiplied into the alpha clip. Drag a "
          "texture onto this row or browse for one; the picture beside the name is the "
          "file itself, downsampled.")
TIP_NORMAL = ("RG is the tangent space normal, Z is rebuilt from them, BA is ignored. "
              "The picture is shown as stored, not as the decoded vectors.")
TIP_CLIP = ("How opaque a texel has to be before it is drawn at all. Below it the "
            "surface is cut away, so this is the edge quality of a leaf silhouette.")
TIP_SIDE = ("Whether the back face of the geometry is shaded. An asset usually declares "
            "nothing and the answer comes from the material's name; writing this box "
            "replaces that answer for this row only.")
TIP_LOAD = "Apply a .T3D material instance to the selected material"
TIP_RESET_ALL = ("Put this material back: the parameters to what the shading model "
                 "declares, the two texture rows, the alpha clip, the shading model and "
                 "the shading answer to what the asset declared when it loaded.")
TIP_ROW_BACK = "Back to what the asset declared, taken when this material list was read"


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


def authored_view(material: Dict[str, Any]) -> Dict[str, Any]:
    """The subset of a row that a reset mark gives back.

    Taken when the controller's list is first read, before the panel has edited
    anything, so "back to what the asset declared" survives every later write
    without a reload.  Parameters are not carried here: their authority is
    ``PARAM_SPECS``, relayed by the controller, and a second default chosen from a
    snapshot would be a default the renderer never agreed to.
    """
    return {
        "base_color_map": str(material.get("base_color_map") or ""),
        "normal_map": str(material.get("normal_map") or ""),
        "alpha_clip": float(material.get("alpha_clip", DEFAULT_ALPHA_CLIP)),
        "double_sided": read_double_sided(material),
        "model": str(material.get("model") or "standard"),
    }


class _RowLabel(QLabel):
    """A row name that shortens itself instead of being cut off by the row's edge.

    The property list is one column wide and the longest parameter name is 27
    characters, so a fixed label column either clips the tail in silence or takes the
    room the numbers need.  Cutting from the tail is the half that survives: the first
    word says which family the value belongs to.  The whole string stays in the
    tooltip, and the mark that says characters were dropped is the same ``~`` the
    texture rows and the status overlay use.
    """

    def __init__(self, text: str, parent: Optional[QWidget] = None) -> None:
        QLabel.__init__(self, text, parent)
        self._full = str(text)
        # Fixed, not minimum: the value column of every row has to start at the same x,
        # and a minimum lets a long parameter name grow the label to its own sizeHint so
        # the map rows and the parameter rows no longer line up.  A name that does not fit
        # is elided by ``_refit`` instead, which is the whole point of this label.
        self.setFixedWidth(ROW_LABEL_W)

    def set_full_text(self, text: str) -> None:
        self._full = str(text)
        self._refit()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, event) -> None:
        QLabel.resizeEvent(self, event)
        self._refit()

    def _refit(self) -> None:
        width = int(self.width())
        if width <= 0:
            QLabel.setText(self, self._full)
            return
        text = self._full
        QLabel.setText(self, text)
        while len(text) > 6 and int(self.sizeHint().width()) > width:
            text = text[:-1].rstrip()
            QLabel.setText(self, text + _NAME_ELLIPSIS)


class _DropRow(QWidget):
    """One property row that takes the file dropped on it.

    The row, not the panel, is the drop target, so where the pointer is released picks
    the slot: no mode switch, no dialog asking which of the three file doors was meant,
    and a ``.T3D`` cannot land on a texture because ``accept`` is asked by extension.
    A row that refuses the drag leaves it unaccepted, which is what makes the pointer
    show the prohibited mark rather than promising a write that will not happen.
    """

    def __init__(self, accept: Callable[[str], bool],
                 drop: Callable[[str], None],
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._accept_fn = accept
        self._drop_fn = drop
        self.setAcceptDrops(True)

    def _path_of(self, event) -> str:
        data = event.mimeData()
        if data is None or not data.hasUrls():
            return ""
        for url in data.urls():
            if url.isLocalFile():
                return str(url.toLocalFile())
        return ""

    def dragEnterEvent(self, event) -> None:
        if self._accept_fn(self._path_of(event)):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if self._accept_fn(self._path_of(event)):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        path = self._path_of(event)
        if not path or not self._accept_fn(path):
            event.ignore()
            return
        event.acceptProposedAction()
        self._drop_fn(path)


class _ThumbSignals(QObject):
    """Carries one decoded texture back to the GUI thread."""

    ready = Signal(str, object)


def image_from_block(payload: Any) -> Optional[QImage]:
    """``{pixels, width, height}`` -> an owning ``QImage``, or ``None``.

    ``QImage`` is reentrant and ``QPixmap`` is not, so the worker thread builds the one it
    may build and the panel converts it.  ``copy()`` detaches it from the bytes the caller
    handed over, which go out of scope as soon as this returns.
    """
    if not isinstance(payload, dict):
        return None
    try:
        width = int(payload.get("width") or 0)
        height = int(payload.get("height") or 0)
        data = payload.get("pixels")
        if width <= 0 or height <= 0 or not data:
            return None
        image = QImage(bytes(data), width, height, width * 4,
                       QImage.Format_RGBA8888)
        if image.isNull():
            return None
        return image.copy()
    except (TypeError, ValueError):
        return None


class _ThumbTask(QRunnable):
    """Decode one texture small enough to be a thumbnail, off the GUI thread.

    The shipped bark map is 4096 px; reading it on the panel thread stopped the dock
    painting for as long as the file took.  The reader is dev2's, reached through the
    facade's optional ``texture_pixels`` door, so this module still imports no render
    code and a session that cannot answer simply yields no picture.
    """

    def __init__(self, facade: Any, path: str, size: int) -> None:
        super().__init__()
        self.path = str(path)
        self.signals = _ThumbSignals()
        self._facade = facade
        self._size = int(size)
        # The panel holds the task until its signal lands; the pool deleting it under a
        # pending queued emit would drop the answer.
        self.setAutoDelete(False)

    def run(self) -> None:  # pragma: no cover - runs on a pool thread
        from .facade import facade_call
        image = None
        try:
            payload = facade_call(self._facade, ("texture_pixels",),
                                  self.path, self._size)
            image = image_from_block(payload)
        except Exception:
            image = None
        self.signals.ready.emit(self.path, image)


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
        #: parameter name -> swatch button, for the model on screen now.
        self._swatches: Dict[str, QToolButton] = {}
        #: authored row values, refreshed with the material list and read by every reset.
        self._authored: Dict[int, Dict[str, Any]] = {}
        #: path -> decoded thumbnail, and the paths that came back with no pixels.
        self._thumbs: Dict[str, QPixmap] = {}
        self._thumb_miss: List[str] = []
        self._thumb_tasks: Dict[str, _ThumbTask] = {}
        self._thumb_pool = QThreadPool(self)
        self._thumb_pool.setMaxThreadCount(2)
        #: the last .T3D loader's refused names, kept so the report outlives the load
        self.last_ignored: List[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(theme.SPACING * 2, theme.SPACING * 2,
                               theme.SPACING * 2, theme.SPACING * 2)
        root.setSpacing(theme.SPACING)

        header_host = QWidget(self)
        header_row = QHBoxLayout(header_host)
        header_row.setSpacing(theme.SPACING)
        header_row.addWidget(QLabel("Material", header_host))
        # icons.make_combo: the arrow is drawn by the widget, not by QSS (CONTRACT.md 10.32).
        self.material_combo = icons.make_combo(header_host)
        self.material_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.material_combo.setToolTip(
            "Which material row every row below is reading and writing")
        self.material_combo.currentIndexChanged.connect(self._on_material_selected)
        header_row.addWidget(self.material_combo, 1)
        # One button replaces the old preset pair's save half and the whole of its load
        # half: it goes back to what the asset declared, which is what a preset was
        # always reaching for.  Icon only on purpose -- see the hygiene sweep note below.
        self.reset_all_button = _reset_button(TIP_RESET_ALL, "Reset all material values",
                                              header_host, self._on_reset_all)
        header_row.addWidget(self.reset_all_button)
        root.addWidget(header_host)

        # The .T3D door stays above the property list because it is not a property: it
        # replaces most of the rows below at once.  Its own container keeps the row out of
        # the hygiene sweep's reading of the header -- a "Load Material" button sharing a
        # container with a "Material" label is one line echoing itself.
        self.load_row_host = _DropRow(self._wants_material_file,
                                      self._drop_material_file, self)
        load_row = QHBoxLayout(self.load_row_host)
        load_row.setContentsMargins(0, 0, 0, 0)
        load_row.setSpacing(theme.SPACING)
        self.load_button = QPushButton("Load Material", self.load_row_host)
        self.load_button.setToolTip(TIP_LOAD)
        self.load_button.clicked.connect(self._on_load_material)
        load_row.addWidget(self.load_button)
        self.source_label = QLabel("", self.load_row_host)
        self.source_label.setProperty("role", "dim")
        load_row.addWidget(self.source_label, 1)
        root.addWidget(self.load_row_host)

        # One scrolling list, one level: the maps, the fixed switches and the model
        # parameters are all properties of the same material, so they get the same row and
        # the same column. The old panel put the parameters behind a second scroll inside a
        # capped form row, which made a ten slider model unusable.
        self.props_host = QWidget(self)
        self.props_layout = QVBoxLayout(self.props_host)
        self.props_layout.setContentsMargins(0, 0, 0, 0)
        self.props_layout.setSpacing(theme.SPACING)
        self.props_scroll = QScrollArea(self)
        self.props_scroll.setWidget(self.props_host)
        self.props_scroll.setWidgetResizable(True)
        self.props_scroll.setFrameShape(QFrame.NoFrame)
        self.props_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.props_scroll.setMinimumHeight(theme.SPACING * 6)
        root.addWidget(self.props_scroll, 1)

        self.model_combo = icons.make_combo(self.props_host)
        self.model_combo.setToolTip(TIP_MODEL)
        self.model_combo.currentIndexChanged.connect(self._on_model_selected)
        self._model_row, model_layout = self._new_row("Shading Model", TIP_MODEL)
        model_layout.addWidget(self.model_combo, 1)
        model_layout.addWidget(_reset_button(
            "The shading model the asset declared for this material", "Reset shading model",
            self._model_row, self._on_reset_model))
        self.props_layout.addWidget(self._model_row)

        self.bc_thumb = _thumb_label(self.props_host)
        self.bc_edit = _path_label(self.props_host)
        self.normal_thumb = _thumb_label(self.props_host)
        self.normal_edit = _path_label(self.props_host)
        self.clip_spin = QDoubleSpinBox(self.props_host)
        self.clip_spin.setRange(0.0, 1.0)
        self.clip_spin.setSingleStep(0.01)
        self.clip_spin.setDecimals(3)
        self.clip_spin.setValue(DEFAULT_ALPHA_CLIP)
        self.clip_spin.setToolTip(TIP_CLIP)
        self.clip_spin.valueChanged.connect(self._on_clip_changed)

        # The shading side is a switch, not a read-only note: section 5 asks for a double
        # sided toggle whose initial value comes from the material table.
        self.two_sided_check = QCheckBox("Two sided", self.props_host)
        # Pinned separately from the visible text: the state annotation next to this box
        # used to print the same words again (the ``31_09_material_editor`` acceptance shot
        # showed "Two sided" twice on one row), and an accessible name that merely happens to
        # equal the visible label is what makes that wording safe to change.
        self.two_sided_check.setAccessibleName("Two sided")
        self.two_sided_check.setToolTip(TIP_SIDE)
        self.two_sided_check.toggled.connect(self._on_two_sided)
        self.two_sided_label = QLabel("-", self.props_host)
        self.two_sided_label.setProperty("role", "dim")

        self.props_layout.addWidget(
            self._map_row("base_color_map", self.bc_thumb, self.bc_edit, TIP_BC))
        self.props_layout.addWidget(
            self._map_row("normal_map", self.normal_thumb, self.normal_edit, TIP_NORMAL))

        clip_row, clip_layout = self._new_row("Alpha Clip", TIP_CLIP)
        clip_layout.addWidget(self.clip_spin, 1)
        self.clip_reset = _reset_button(
            "Alpha clip back to {0}, the contract's cutout threshold".format(
                DEFAULT_ALPHA_CLIP),
            "Reset alpha clip", clip_row, self._on_reset_clip)
        clip_layout.addWidget(self.clip_reset)
        self.props_layout.addWidget(clip_row)

        # The column name says what the row is without repeating the switch's own words:
        # "Two Sided" here and "Two sided" on the box is one line printing one flag twice,
        # which is the defect the hygiene sweep was written for.
        side_row, side_layout = self._new_row("Shading Side", TIP_SIDE)
        side_layout.addWidget(self.two_sided_check)
        side_layout.addWidget(self.two_sided_label)
        self.side_reset = _reset_button(
            "Drop this row's own shading answer, so the answer comes from the asset and "
            "the material's name again", "Reset shading side", side_row,
            self._on_reset_side)
        side_layout.addWidget(self.side_reset)
        side_layout.addStretch(1)
        self.props_layout.addWidget(side_row)

        # Parameters are rows of the same list, so their host carries no heading and no
        # box of its own; it is a sibling of the map rows, not a child of a form label.
        self.params_host = QWidget(self.props_host)
        self.params_layout = QVBoxLayout(self.params_host)
        self.params_layout.setContentsMargins(0, 0, 0, 0)
        self.params_layout.setSpacing(theme.SPACING)
        self.props_layout.addWidget(self.params_host)

        # The .T3D loader drops the parameters the viewer has no math for instead of
        # guessing a mapping. That list is a fact about the loaded file, so it stays on
        # screen until the next load rather than living in a status bar that moves on.
        self.ignored_label = QLabel("", self.props_host)
        self.ignored_label.setProperty("role", "dim")
        self.ignored_label.setWordWrap(True)
        self.ignored_label.setVisible(False)
        self.props_layout.addWidget(self.ignored_label)
        self.props_layout.addStretch(1)

        self.hint = QLabel("No asset loaded - material editing is unavailable.")
        self.hint.setProperty("role", "dim")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)

        self.name_label = QLabel("")
        self.name_label.setProperty("role", "mono")
        self.name_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.name_label)

        self._set_enabled(False)

    # ------------------------------------------------------------------ rows
    def _new_row(self, label: str, tip: str,
                 dropper: Any = None) -> Tuple[QWidget, QHBoxLayout]:
        """Start one property row: its name on the shared column, room for the value.

        Every row is its own container on purpose.  The hygiene sweep asks who owns a
        printer, and a panel that shares one grid across all rows asks it to compare every
        label in the panel against every button; one host per row keeps a repeated word a
        row level question.
        """
        if dropper is None:
            row = QWidget(self.props_host)
        else:
            accept, drop = dropper
            row = _DropRow(accept, drop, self.props_host)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING // 2)
        text = _RowLabel(label, row)
        text.setProperty("role", "dim")
        text.setToolTip(tip)
        layout.addWidget(text)
        return row, layout

    def _map_row(self, key: str, thumb: QLabel, display: QLabel, tip: str) -> QWidget:
        """One texture row: picture, stored name, the two file doors and the way back."""
        kind = "bc" if key == "base_color_map" else "normal"
        row, layout = self._new_row(
            describe_kind(key), tip,
            dropper=(self._wants_image_file, lambda path: self._drop_map(kind, path)))
        layout.addWidget(thumb)
        layout.addWidget(display, 1)
        browse = QPushButton("Browse", row)
        browse.setToolTip("Pick a texture file for this slot")
        browse.clicked.connect(lambda _checked=False, k=kind: self._on_browse(k))
        clear = QPushButton("Clear", row)
        clear.setToolTip("Unassign this slot; the material shades with no map")
        clear.clicked.connect(lambda _checked=False, k=kind: self._on_clear(k))
        layout.addWidget(browse)
        layout.addWidget(clear)
        reset = _reset_button(
            "{0} back to the file the asset declared, or empty when it declared none".format(
                describe_kind(key)),
            "Reset {0}".format(describe_kind(key)), row,
            lambda k=kind: self._on_reset_map(k))
        layout.addWidget(reset)
        setattr(self, "{0}_reset".format(kind), reset)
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
        # The reset marks answer "what did the asset say", and this is the only moment the
        # panel is sure it is reading the asset rather than its own edits: the controller
        # has not been written to since the load.  Every later write leaves this snapshot
        # alone, so a reset works without reloading the file.
        self._authored = {int(row["index"]): authored_view(row)
                          for row in self._materials}
        self._show_ignored()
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
        self._show_thumbs(material)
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

    def _show_ignored(self) -> None:
        """Keep the refused parameter names of the last .T3D on screen.

        A loader that silently drops half of a material is worse than one that says so:
        the file looks applied and the picture disagrees.  The row states the count, which
        is what fits, and the tooltip carries every name, which is what the person needs
        in order to decide whether the viewer is wrong or the file is.
        """
        names = [str(item) for item in self.last_ignored if str(item)]
        if not names:
            self.ignored_label.setText("")
            self.ignored_label.setToolTip("")
            self.ignored_label.setVisible(False)
            return
        head = names[:2]
        rest = len(names) - len(head)
        listed = ", ".join(head) + (" and {0} more".format(rest) if rest else "")
        self.ignored_label.setText("Ignored {0} name(s) from the material file: {1}"
                                  .format(len(names), listed))
        self.ignored_label.setToolTip("; ".join(names))
        self.ignored_label.setVisible(True)

    # ----------------------------------------------------------- thumbnails
    def _show_thumbs(self, material: Dict[str, Any]) -> None:
        """Paint the two texture rows' pictures, asking for what is not decoded yet."""
        for key, widget in (("base_color_map", self.bc_thumb),
                           ("normal_map", self.normal_thumb)):
            path = str(material.get(key) or "")
            pixmap = self._thumbs.get(path)
            if pixmap is None:
                widget.clear()
                widget.setToolTip("no picture yet" if path else "no texture assigned")
                if path:
                    self._request_thumb(path)
                continue
            widget.setPixmap(pixmap)
            widget.setToolTip(path)

    def _request_thumb(self, path: str) -> None:
        """Queue one decode, at most once per path, and never on this thread."""
        text = str(path or "").strip()
        if not text or text in self._thumbs or text in self._thumb_miss:
            return
        if text in self._thumb_tasks:
            return
        if not callable(getattr(self._facade, "texture_pixels", None)):
            # The door is optional: a session that cannot hand back pixels gets no
            # picture, which is the same rule that keeps an unanswered parameter catalog
            # from drawing invented sliders.
            return
        task = _ThumbTask(self._facade, text, THUMB_DECODE)
        task.signals.ready.connect(self._on_thumb_ready)
        self._thumb_tasks[text] = task
        self._thumb_pool.start(task)

    def _on_thumb_ready(self, path: str, image: Any) -> None:
        self._thumb_tasks.pop(str(path), None)
        if image is None:
            self._thumb_miss.append(str(path))
            return
        try:
            self._thumbs[str(path)] = QPixmap.fromImage(image)
        except (RuntimeError, TypeError):
            self._thumb_miss.append(str(path))
            return
        material = self.current_material()
        if material is not None and str(path) in (str(material.get("base_color_map")),
                                                 str(material.get("normal_map"))):
            self._show_thumbs(material)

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
                    # ``setParent(None)`` on a still-visible widget turns it into a
                    # top-level window, and that window stays on screen until the
                    # event loop gets around to the deferred delete.  Reset does
                    # three rebuild passes back to back, so a six-parameter model
                    # would flash eighteen stray windows before any of them is
                    # cleaned up.  Hiding first keeps the row invisible for the
                    # whole hand-off; the parent is dropped by the delete itself.
                    widget.hide()
                    widget.deleteLater()
            self._param_widgets = {}
            self._swatches = {}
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
                note = QLabel("No parameters for this model", self.params_host)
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
        """Build one property row out of one ``PARAM_SPECS`` entry.

        The row is the spec: its label, its range, its meaning as the tooltip and the
        default it declares as the reset target.  Nothing here is written by hand, which
        is what keeps a slider from shipping with no sentence next to it.
        """
        name = str(spec["name"])
        label = str(spec.get("label") or name)
        low = float(spec.get("min", 0.0))
        high = float(spec.get("max", 1.0))
        step = float(spec.get("step", 0.01)) or 0.01
        decimals = 0 if step >= 1.0 else (2 if step >= 0.01 else 3)
        # The explanation belongs to the parameter, so the spec carries it and the panel
        # relays it.  An empty description shows no tooltip rather than an invented one.
        tip = str(spec.get("description") or "")
        if str(spec.get("kind")) == COLOR_KIND:
            components = list(value) if isinstance(value, (list, tuple)) else list(
                spec.get("default") or [low, low, low])
            row, layout = self._new_row(label, tip)
            spins: List[QDoubleSpinBox] = []
            for axis in ("R", "G", "B"):
                spin = self._make_spin(low, high, step, decimals)
                spin.setPrefix(axis + " ")
                index = ("r", "g", "b").index(axis.lower())
                if index < len(components):
                    try:
                        spin.setValue(float(components[index]))
                    except (TypeError, ValueError):
                        pass
                spin.setToolTip("{0} of {1}{2}".format(
                    axis, label.lower(), ", " + tip if tip else ""))
                spin.valueChanged.connect(
                    lambda _value=False, n=name: self._on_color_changed(n))
                layout.addWidget(spin, 1)
                spins.append(spin)
            swatch = _swatch_button(self._components_of(spins), row,
                                    lambda n=name: self._on_pick_color(n))
            swatch.setToolTip("The colour this row holds; click to pick it"
                              + (". " + tip if tip else ""))
            layout.insertWidget(1, swatch)
            self._swatches[name] = swatch
            layout.addWidget(_reset_button(
                "{0} back to the value the shading model declares".format(label),
                "Reset {0}".format(label), row,
                lambda n=name: self._on_reset_param(n)))
            self.params_layout.addWidget(row)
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
        spin.setToolTip(tip or "{0} in {1}..{2}".format(label, low, high))
        spin.valueChanged.connect(lambda _value=False, n=name: self._on_param_changed(n))
        row, layout = self._new_row(label, tip or "A value of the selected shading model")
        layout.addWidget(spin, 1)
        layout.addWidget(_reset_button(
            "{0} back to the value the shading model declares".format(label),
            "Reset {0}".format(label), row,
            lambda n=name: self._on_reset_param(n)))
        self.params_layout.addWidget(row)
        self._param_widgets[name] = ([spin], spec)

    @staticmethod
    def _components_of(spins: Sequence[QDoubleSpinBox]) -> Tuple[float, float, float]:
        return tuple(max(0.0, min(1.0, float(spin.value()))) for spin in spins[:3]) \
            if len(spins) >= 3 else (1.0, 1.0, 1.0)

    def _paint_swatch(self, name: str) -> None:
        """Redraw one colour row's chip from the values its spin boxes hold."""
        entry = self._param_widgets.get(name)
        swatch = self._swatches.get(name)
        if not entry or swatch is None:
            return
        swatch.setIcon(_swatch_icon(self._components_of(entry[0])))

    def _on_pick_color(self, name: str) -> None:
        """Let the picker own 0..1 and leave the fields the room above it.

        ``QColorDialog`` cannot say 2.0, and a material in this asset family does use
        factors above one to brighten a map, so the dialog writes three of the values and
        the fields keep taking anything the spec's range allows.
        """
        entry = self._param_widgets.get(name)
        if entry is None or self._current is None:
            return
        spins = entry[0]
        initial = QColor()
        initial.setRgbF(*self._components_of(spins), 1.0)
        picked = QColorDialog.getColor(initial, self, "Pick {0}".format(
            str(entry[1].get("label") or name)))
        if not picked.isValid():
            return
        values = (picked.redF(), picked.greenF(), picked.blueF())
        self._rebuilding = True
        try:
            for spin, component in zip(spins, values):
                spin.setValue(float(component))
        finally:
            self._rebuilding = False
        self._paint_swatch(name)
        self.set_param(int(self._current), name, tuple(float(v) for v in values))

    def _make_spin(self, low: float, high: float, step: float,
                   decimals: int) -> QDoubleSpinBox:
        spin = QDoubleSpinBox(self.params_host)
        spin.setRange(low, high)
        spin.setSingleStep(step)
        spin.setDecimals(decimals)
        spin.setProperty("role", "param")
        # Three of these share a row with a name and a colour chip, and the dock is allowed
        # down to a narrow column: the field has to stay usable rather than push the reset
        # mark out of the panel.
        spin.setMinimumWidth(48)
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
        self._paint_swatch(name)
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
        flag = bool(enabled)
        for widget in (self.material_combo, self.model_combo, self.bc_edit,
                       self.normal_edit, self.clip_spin, self.two_sided_check,
                       self.load_button, self.reset_all_button, self.bc_reset,
                       self.normal_reset, self.clip_reset, self.side_reset,
                       self.props_scroll):
            widget.setEnabled(flag)
        if not enabled:
            self.two_sided_check.setChecked(False)
            self.two_sided_label.setText("-")
        # ``findChildren`` takes one type on this PySide6, not a tuple, so the two button
        # classes are walked separately.  Everything built after the fixed rows -- the
        # parameter rows and their marks -- comes and goes with the model, so it is reached
        # by the walk rather than remembered in a list that would go stale on a rebuild.
        for button in self.findChildren(QPushButton):
            button.setEnabled(flag)
        for button in self.findChildren(QToolButton):
            if button is not self.reset_all_button:
                button.setEnabled(flag)
        for spin in self.findChildren(QDoubleSpinBox):
            if spin is not self.clip_spin:
                spin.setEnabled(flag)

    # ------------------------------------------------------------- resets
    def _authored_for(self, index: int) -> Dict[str, Any]:
        return dict(self._authored.get(int(index)) or {})

    def _on_reset_map(self, kind: str) -> None:
        if self._current is None:
            return
        key = normalize_kind(kind)
        wanted = str(self._authored_for(self._current).get(key) or "")
        try:
            self.apply_map(int(self._current), kind, wanted)
        except (ValueError, KeyError) as exc:
            self.error.emit(str(exc))

    def _on_reset_clip(self) -> None:
        if self._current is None:
            return
        wanted = float(self._authored_for(self._current).get(
            "alpha_clip", DEFAULT_ALPHA_CLIP))
        self.set_alpha_clip(int(self._current), wanted)

    def _on_reset_model(self) -> None:
        if self._current is None:
            return
        wanted = str(self._authored_for(self._current).get("model") or "standard")
        self.set_model(int(self._current), wanted)

    def _on_reset_side(self) -> None:
        """Give the shading answer back to the asset.

        The authored state is usually "the table declared nothing", and re-checking a box
        cannot restore that: only dropping the explicit answer can.  So the row calls the
        controller's clearing door when it declared nothing and the plain setter when it
        declared a value.
        """
        if self._current is None:
            return
        declared = self._authored_for(self._current).get("double_sided")
        if declared is None:
            self.clear_shading(int(self._current))
        else:
            self.set_double_sided(int(self._current), bool(declared))

    def clear_shading(self, index: int) -> Dict[str, Any]:
        """Drop one row's own shading answer, asking the controller to do it.

        A session that cannot clear is told so: the alternative is a mark that looks like
        it did something while the checkbox keeps an answer the asset never gave.
        """
        material = self.material(index)
        if material is None:
            raise KeyError("no material {0}".format(index))
        clearer = getattr(self._facade, "clear_double_sided", None)
        if not callable(clearer):
            message = "this session cannot drop the shading answer"
            self.last_map_error = message
            self.error.emit(message)
            return {}
        try:
            reply = dict(clearer(int(index)) or {})
        except Exception as exc:
            self.last_map_error = "{0}: {1}".format(type(exc).__name__, exc)
            self.error.emit(self.last_map_error)
            self._show_current()
            return {}
        stands = reply.get("resolved")
        position = self._position_of(index)
        if position is not None and stands is not None:
            self._materials[position]["double_sided"] = bool(stands)
        self.change_log.append((int(index), "double_sided", "cleared"))
        if self._current == int(index):
            self._show_current()
        fresh = self.material(index) or material
        self.material_changed.emit(int(index), dict(fresh))
        return dict(fresh)

    def _on_reset_param(self, name: str) -> None:
        entry = self._param_widgets.get(name)
        if entry is None or self._current is None:
            return
        widgets, spec = entry
        default = spec.get("default")
        if str(spec.get("kind")) == COLOR_KIND:
            values = [float(v) for v in (default or (0.0, 0.0, 0.0))][:3]
            self._rebuilding = True
            try:
                for spin, component in zip(widgets, values):
                    spin.setValue(float(component))
            finally:
                self._rebuilding = False
            self._paint_swatch(name)
            self.set_param(int(self._current), name, tuple(values))
            return
        self._rebuilding = True
        try:
            widgets[0].setValue(float(default if default is not None else 0.0))
        finally:
            self._rebuilding = False
        self.set_param(int(self._current), name, float(default if default is not None
                                                        else 0.0))

    def _on_reset_all(self) -> None:
        if self._current is None:
            return
        try:
            self.reset_all(int(self._current))
        except KeyError as exc:
            self.error.emit(str(exc))

    def reset_all(self, index: Optional[int] = None) -> Dict[str, Any]:
        """Put one material back: authored rows to the asset, parameters to the model.

        Two authorities, because the panel has two kinds of value.  A texture path, the
        alpha clip and the shading answer are facts the asset stated, so the snapshot taken
        at load is what "back" means.  The parameters have no per-asset statement -- a
        ``.T3D`` can carry any subset -- so they go to what the shading model declares,
        which is dev1's ``MaterialTable.reset_params`` and the only default the renderer
        agrees with.
        """
        target = int(self._current if index is None else index)
        material = self.material(target)
        if material is None:
            raise KeyError("no material {0}".format(target))
        authored = self._authored_for(target)
        declared = authored.get("double_sided")
        if declared is None:
            self.clear_shading(target)
        else:
            self.set_double_sided(target, bool(declared))
        wanted_model = str(authored.get("model") or self.model(target))
        if wanted_model != self.model(target):
            self.set_model(target, wanted_model)
        for kind, key in (("bc", "base_color_map"), ("normal", "normal_map")):
            wanted = str(authored.get(key) or "")
            if str(material.get(key) or "") != wanted:
                self.apply_map(target, kind, wanted)
        self.set_alpha_clip(target, float(authored.get("alpha_clip",
                                                      DEFAULT_ALPHA_CLIP)))
        params = self._reset_params(target)
        fresh = self.material(target) or material
        fresh["params"] = params
        position = self._position_of(target)
        if position is not None:
            self._materials[position]["params"] = dict(params)
        self.change_log.append((target, "reset_all", dict(params)))
        if self._current == target:
            self._show_current()
        self.material_changed.emit(target, dict(fresh))
        return dict(fresh)

    def _reset_params(self, index: int) -> Dict[str, Any]:
        """Hand the parameter reset to the controller, or to the spec defaults.

        ``reset_material`` is the door dev1's table puts its own defaults behind; when a
        session has no such door the spec's own default is still an authority the panel is
        allowed to write, because it is the same number relayed by ``material_models``.
        """
        resetter = getattr(self._facade, "reset_material", None)
        if callable(resetter):
            try:
                reply = dict(resetter(int(index)) or {})
            except Exception as exc:
                self.error.emit("{0}: {1}".format(type(exc).__name__, exc))
                return dict((self.material(index) or {}).get("params") or {})
            if isinstance(reply.get("params"), dict):
                return dict(reply["params"])
            return dict((self.material(index) or {}).get("params") or {})
        return {
            str(spec["name"]): spec.get("default")
            for spec in self._model_specs(self.model(index))
        }

    # --------------------------------------------------------------- drops
    def _wants_image_file(self, path: str) -> bool:
        return bool(path) and str(path).lower().endswith(MAP_SUFFIXES)

    def _wants_material_file(self, path: str) -> bool:
        return bool(path) and str(path).lower().endswith(MATERIAL_SUFFIXES)

    def _drop_map(self, kind: str, path: str) -> None:
        if self._current is None:
            return
        try:
            self.apply_map(int(self._current), kind, path)
        except (ValueError, KeyError) as exc:
            self.error.emit(str(exc))

    def _drop_material_file(self, path: str) -> None:
        if self._current is None:
            return
        try:
            self.load_material_file(int(self._current), path)
        except (ValueError, KeyError) as exc:
            self.error.emit(str(exc))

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
        slot = "bc" if key == "base_color_map" else "normal"
        if stored:
            setter = getattr(self._facade, "set_material_map", None)
            if callable(setter):
                try:
                    setter(int(index), slot, stored)
                except Exception as exc:
                    # The controller owns the texture table; if it refuses, the editor
                    # must not claim the slot holds the file.
                    self.last_map_error = "{0}: {1}".format(type(exc).__name__, exc)
                    self.error.emit(self.last_map_error)
                    return dict(material)
        else:
            # dev1's controller refuses an empty path on set_material_map and points
            # at a dedicated clearing door instead.  A reset that only wants the slot
            # back to "nothing" has to go through that door, or it fails silently and
            # the picture the asset never declared stays on screen.  A session that
            # has no such door (the stand-in) still takes "" through the plain setter.
            clearer = getattr(self._facade, "clear_material_map", None)
            if callable(clearer):
                try:
                    clearer(int(index), slot)
                except Exception as exc:
                    self.last_map_error = "{0}: {1}".format(type(exc).__name__, exc)
                    self.error.emit(self.last_map_error)
                    return dict(material)
            else:
                setter = getattr(self._facade, "set_material_map", None)
                if callable(setter):
                    try:
                        setter(int(index), slot, "")
                    except Exception as exc:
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
        # The loader refuses the names the viewer has no shader for and says which. That
        # list is shown, not logged: a material that half applied has to read as half.
        refused = reply.get("ignored") if isinstance(reply, dict) else None
        self.last_ignored = [str(item) for item in (refused or []) if str(item)]
        self._show_ignored()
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


def _reset_button(tip: str, name: str, parent: QWidget,
                  slot: Callable[[], None]) -> QToolButton:
    """One row's way back, drawn as a glyph and named to a screen reader.

    The button carries no text on purpose.  The panel already prints the row's name, and a
    word on the mark too is the shape the hygiene sweep exists to refuse -- a control that
    repeats its own label.  ``icons.reset_icon`` draws the turn, and ``accessibleName`` is
    where the words go, so the button is still describable without being duplicated.
    """
    button = QToolButton(parent)
    button.setIcon(icons.reset_icon(icons.BLACK, (RESET_PX,)))
    button.setIconSize(_square(RESET_PX))
    button.setAutoRaise(True)
    button.setFocusPolicy(Qt.NoFocus)
    button.setFixedSize(RESET_PX + 8, RESET_PX + 6)
    button.setToolTip(tip)
    button.setAccessibleName(name)
    button.clicked.connect(lambda _checked=False: slot())
    return button


def _square(side: int) -> QSize:
    """An icon size that matches the mark's own edge, so nothing is resampled."""
    return QSize(int(side), int(side))


def _swatch_pixmap(components: Sequence[float]) -> QPixmap:
    """A chip of the row's own colour, edged with the theme's border.

    Unlike the glyphs in :mod:`atreeviewer.ui.icons` this one is allowed a colour outside
    the palette: 10.32 restricts the *icon* set, and this is a value readout -- the same
    kind of thing a texture thumbnail is.  The edge keeps it visible on a light or a dark
    surface, including when the colour itself is white.
    """
    side = SWATCH_PX
    canvas = QPixmap(side, side)
    canvas.fill(Qt.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.Antialiasing, False)
    values = list(components) + [1.0, 1.0, 1.0]
    channels = [max(0, min(255, int(round(float(v) * 255.0)))) for v in values[:3]]
    painter.setPen(QPen(QColor(theme.PALETTE["border"]), 1))
    painter.setBrush(QColor(channels[0], channels[1], channels[2]))
    painter.drawRect(0, 0, side - 1, side - 1)
    painter.end()
    return canvas


def _swatch_icon(components: Sequence[float]) -> QIcon:
    return QIcon(_swatch_pixmap(components))


def _swatch_button(components: Sequence[float], parent: QWidget,
                   slot: Callable[[], None]) -> QToolButton:
    """The colour of a vector parameter, and the door to the picker.

    A triple of numbers is not a colour to look at.  The chip shows what the row holds and
    opens ``QColorDialog``; the fields stay, because a factor above one -- which this
    asset family uses to brighten a map -- is something no picker can say.
    """
    button = QToolButton(parent)
    button.setIcon(_swatch_icon(components))
    button.setIconSize(_square(SWATCH_PX))
    button.setAutoRaise(True)
    button.setFocusPolicy(Qt.NoFocus)
    button.setFixedSize(SWATCH_PX + 6, SWATCH_PX + 4)
    button.clicked.connect(lambda _checked=False: slot())
    return button


def _thumb_label(parent: QWidget) -> QLabel:
    """The picture a texture row is holding, so the name is not the only evidence."""
    label = QLabel(parent)
    label.setFixedSize(THUMB_PX, THUMB_PX)
    label.setAlignment(Qt.AlignCenter)
    label.setToolTip("no picture yet")
    return label


def _path_label(parent: QWidget) -> QLabel:
    label = QLabel("(none)", parent)
    label.setProperty("role", "mono")
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    # Wide enough for a real texture file name (T_Yoshino_Cherry_01_Bark_C.TGA is 30
    # characters of monospace) so the row shows the name instead of an ellipsis.  The
    # directory never fits and is not meant to: it lives in the tooltip.  Shorter than the
    # 216 px the old form row asked for, because the same row now also carries the
    # thumbnail, the row name and the way back, and a dock is allowed to be narrow.
    label.setMinimumWidth(120)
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
