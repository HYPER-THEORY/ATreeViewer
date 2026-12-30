"""Minimal high-contrast theme for ATreeViewer.

Design rules (from the project brief):
  * minimalist, black and white plus a single saturated accent,
  * every control is a rectangle, no rounded corners anywhere,
  * one font family and one spacing unit.

The QSS is generated from :data:`PALETTE` plus a handful of metrics, and every
block is rendered through the same context dict so a missing role fails loudly at
build time rather than silently producing a broken sheet.  ``apply_theme(app)``
returns the installed sheet, which lets tests assert on the string without
re-deriving it.
"""

from __future__ import annotations

from typing import Dict, Optional

# ---------------------------------------------------------------------------
# palette
# ---------------------------------------------------------------------------

#: Single saturated theme color. Change this constant to rebrand the app.
#: The GPU side of the same green is ``channels.ACCENT_RGB`` in ``atreeviewer/render``, where the
#: selection hull and the selected-representation overlay are shaded: one color, two spellings,
#: because the ui package may not import the render package (CONTRACT.md boundary).  A render that
#: washes a selected row in ``#00e5a0`` is washing it in this constant.
ACCENT = "#00e5a0"

PALETTE: Dict[str, str] = {
    "accent": ACCENT,
    # darker sibling of the accent, used for pressed states
    "accent_dim": "#00b37d",
    "bg": "#ffffff",
    "bg_alt": "#f2f2f2",
    "bg_dark": "#000000",
    "fg": "#000000",
    "fg_dim": "#5a5a5a",
    "fg_on_accent": "#000000",
    "border": "#000000",
    "border_soft": "#c8c8c8",
    "selection": "#00e5a0",
    "hover": "#e6fff7",
    "disable": "#9a9a9a",
    # viewport / graph surfaces
    "canvas_bg": "#0a0a0a",
    "node_bg": "#ffffff",
    "node_border": "#000000",
    "node_edge": "#5a5a5a",
}

#: Uniform spacing unit in pixels.
SPACING = 6
#: Uniform control height in pixels, so rows never jitter.
CONTROL_H = 22
#: Font stack, deliberately system-only so nothing has to be bundled.
FONT_FAMILY = '"Segoe UI", "Helvetica Neue", Arial, sans-serif'
FONT_SIZE = 12
#: Scrollbars are the one place a slightly larger metric is needed.
SCROLL_W = 12
#: Monospace stack for numeric readouts and paths.
MONO_FAMILY = '"Consolas", "DejaVu Sans Mono", monospace'

#: The universal rule that kills rounded corners for anything Qt can match.
UNIVERSAL = "* { border-radius: 0; }"

_BLOCKS = (
    # ---- global -----------------------------------------------------------
    """
QWidget {
    background: {bg};
    color: {fg};
    font-family: {ff};
    font-size: {fs}px;
    border-radius: 0;
}
QMainWindow, QDialog, QMenu, QToolTip { border-radius: 0; }
QMainWindow::separator {
    background: {border};
    width: 1px;
    height: 1px;
    border-radius: 0;
}
QToolTip {
    background: {bg_dark};
    color: {bg};
    border: 1px solid {accent};
    border-radius: 0;
    padding: {s}px;
}
""",
    # ---- menus ------------------------------------------------------------
    # ``margin-left`` on QMenu::indicator is the one rule here that is not decoration.  Qt
    # answers the box's position from the menu edge and ignores QMenu::item's horizontal
    # padding for it, so a checkable row used to park the box on the menu's own 1px frame
    # (measured on an offscreen grab of a one-item menu: 0 px left, 5 px above, 5 px below).
    # {inset} is SPACING less the box's own border pixel, which is that same 5, so the box
    # sits as far from the menu edge as from the top and bottom of its row.
    """
QMenuBar {
    background: {bg};
    border-bottom: 1px solid {border};
    padding: {s}px;
    border-radius: 0;
}
QMenuBar::item {
    background: transparent;
    padding: {s}px {sp2}px;
    border-radius: 0;
}
QMenuBar::item:selected { background: {accent}; color: {fg_on}; }
QMenu {
    background: {bg};
    border: 1px solid {border};
    padding: 0px;
    border-radius: 0;
}
QMenu::item { padding: {s}px {sp3}px; border-radius: 0; }
QMenu::item:selected { background: {accent}; color: {fg_on}; }
QMenu::separator { height: 1px; background: {border_soft}; margin: 2px 0px; }
QMenu::indicator {
    width: 12px;
    height: 12px;
    border: 1px solid {border};
    background: {bg};
    border-radius: 0;
    margin-left: {inset}px;
}
QMenu::indicator:checked { background: {accent}; }
""",
    # ---- tabs -------------------------------------------------------------
    # QTabBar::close-button keeps only a background here.  A closable tab bar would need the
    # same treatment the dock title buttons got, because ``image:`` in QSS names a file and
    # 10.32 forbids a new asset directory -- icons.close_icon() is what such a wiring would
    # set on the tab bar.  Nothing sets tabsClosable today (this wave leaves that to the
    # hierarchy-tab rewrite), so the rule is a placeholder for the shape, not a glyph.
    """
QTabWidget::pane {
    border: 1px solid {border};
    background: {bg};
    border-radius: 0;
}
QTabBar { background: {bg_alt}; }
QTabBar::tab {
    background: {bg_alt};
    color: {fg};
    border: 1px solid {border};
    min-height: {h}px;
    padding: {s}px {sp2}px;
    margin: 0px;
    border-radius: 0;
}
QTabBar::tab:selected {
    background: {accent};
    color: {fg_on};
    border: 1px solid {border};
    border-bottom: 2px solid {fg};
}
QTabBar::tab:hover:!selected { background: {hover}; }
QTabBar::close-button { background: transparent; border-radius: 0; }
QTabBar::scroller { border-radius: 0; }
""",
    # ---- docks ------------------------------------------------------------
    # No titlebar-close-icon or titlebar-normal-icon property here.  Setting either to
    # ``none`` used to be read as "draw nothing": QStyleSheetStyle answers the property
    # itself and never asks the style below it, so the two title buttons kept a null icon,
    # their size hint collapsed to 18x4 and the corner came out invisible (CONTRACT.md
    # 10.32).  Letting the property go makes QDockWidget ask its style for the standard
    # pixmaps, which is where atreeviewer/ui/icons.py:arm_titlebar hands back the theme's
    # own drawn glyphs and keeps them there.
    """
QDockWidget {
    color: {fg};
    border: 1px solid {border};
    border-radius: 0;
}
QDockWidget::title {
    background: {bg_alt};
    border: 1px solid {border};
    border-bottom: 2px solid {border};
    text-align: left;
    padding: {s}px;
    min-height: {h}px;
    border-radius: 0;
}
QDockWidget::title:active { border-bottom: 2px solid {accent}; }
QDockWidget::close-button, QDockWidget::float-button {
    background: transparent;
    border: 1px solid transparent;
    width: 14px;
    height: 14px;
    border-radius: 0;
}
QDockWidget::close-button:hover, QDockWidget::float-button:hover {
    background: {accent};
    border: 1px solid {border};
}
""",
    # ---- buttons ----------------------------------------------------------
    """
QPushButton {
    background: {bg};
    color: {fg};
    border: 1px solid {border};
    padding: {s}px {sp2}px;
    min-height: {h}px;
    border-radius: 0;
}
QPushButton:hover { background: {hover}; }
QPushButton:pressed { background: {accent}; border: 1px solid {border}; }
QPushButton:checked { background: {accent}; color: {fg_on}; }
QPushButton:disabled { color: {disable}; border: 1px solid {border_soft}; }
QPushButton[role="primary"] {
    background: {accent};
    color: {fg_on};
    border: 1px solid {border};
    font-weight: bold;
}
QPushButton[role="primary"]:pressed { background: {accent_dim}; }
QToolButton::menu-indicator { image: none; width: 0px; }
""",
    # ---- sliders ----------------------------------------------------------
    # A bare QSlider is otherwise Fusion's: a round knob filled with the platform blue on a
    # blue filled groove -- an accent that is not this theme's, and corners the universal rule
    # exists to forbid, which the sheet can only keep by actually naming the sub-controls.
    # The groove is a 2px line of ``border_soft``; the passed page is ``accent``, the free page
    # stays ``border_soft``.  A horizontal handle takes its cross-axis size from the negative
    # vertical margins, not from ``height``: -6 above and below the 2px groove is the authored
    # 14, centred on it, so the 8x14 ``accent`` knob with its ``border`` frame reads square.
    # The vertical pair mirrors it (wide cell, 2px groove, and the pages flipped because the
    # style maps sub-page to the handle's top for a vertical slider) -- both verified on an
    # offscreen grab (the picture lived under gitignored cache/ and cannot be opened from a
    # clone; the shipped sheet itself is what tools/check_ascii.py and this file's own radius
    # assertions read back).  What the sheet cannot do is route events: the wheel is handed
    # back to the scroll area by the widget's own wheelEvent override in advanced_render.py --
    # _ARPSlider, exactly as _ARPField, icons.ThemedComboBox and icons.ThemedDoubleSpinBox do
    # (10.53).
    # The pages below are authored for the default non-inverted slider: horizontal sub-page is
    # the left of the handle, and for a vertical handle the style maps sub-page to the strip
    # above it, so the accent lands on add-page there.
    """
QSlider { background: transparent; border: none; border-radius: 0; }
QSlider::groove:horizontal {
    height: 2px;
    background: {border_soft};
    border: none;
    border-radius: 0;
}
QSlider::sub-page:horizontal { background: {accent}; border-radius: 0; }
QSlider::add-page:horizontal { background: {border_soft}; border-radius: 0; }
QSlider::groove:vertical {
    width: 2px;
    background: {border_soft};
    border: none;
    border-radius: 0;
}
QSlider::sub-page:vertical { background: {border_soft}; border-radius: 0; }
QSlider::add-page:vertical { background: {accent}; border-radius: 0; }
QSlider::handle:horizontal {
    width: 8px;
    height: 14px;
    margin: -6px 0px;
    background: {accent};
    border: 1px solid {border};
    border-radius: 0;
}
QSlider::handle:vertical {
    width: 14px;
    height: 8px;
    margin: 0px -6px;
    background: {accent};
    border: 1px solid {border};
    border-radius: 0;
}
QSlider::handle:horizontal:hover, QSlider::handle:vertical:hover {
    background: {hover};
    border: 1px solid {border};
}
QSlider::handle:horizontal:pressed, QSlider::handle:vertical:pressed {
    background: {accent_dim};
    border: 1px solid {border};
}
QSlider::handle:horizontal:disabled, QSlider::handle:vertical:disabled {
    background: {disable};
    border: 1px solid {border_soft};
}
""",
    # ---- inputs -----------------------------------------------------------
    # No ``QComboBox::down-arrow`` rule here, deliberately, and the shape is drawn by
    # atreeviewer/ui/icons.py:ThemedComboBox instead.  Two measurements (CONTRACT.md
    # 10.32, cache/p16_probe1.log): the CSS transparent-border triangle used to land as a
    # filled 8x5 black rectangle -- the "black square" in the bug report -- and once a
    # sheet styles ``QComboBox::drop-down`` at all, QStyleSheetStyle stops delegating the
    # arrow to the base style, so deleting the rule without drawing anything leaves the
    # strip empty.  Only the widget can win that argument, so every combo box in the app is
    # built through icons.make_combo / icons.ThemedComboBox; tests/test_ui_docks.py asserts
    # that no plain QComboBox survives in the live tree.
    # The spin buttons carry the same trap one step further.  The old shared rule boxed both
    # sub-controls with ``border: 1px solid`` and no position, and QStyleSheetStyle sized each
    # to the full button column, so the pair drew as one empty box: the box glyph itself comes
    # from the base style, which the sheet suppresses for any sub-control it names.  They are
    # now placed explicitly (top right / bottom right of the padding box, 14 wide with an
    # 11px floor and the base style's even split as height, so the pair always fills and
    # touches inside the control's 34px column -- a fixed 11 left them floating apart on a
    # grab), divided by the up button's 1px ``border_soft``
    # bottom edge, and the arrow rules size a stable 7x4 box WITHOUT an ``image:`` -- a file
    # name would be an asset directory, which 10.32 forbids -- because the glyphs are painted
    # by the widget in atreeviewer/ui/icons.py, exactly as ThemedComboBox paints its arrow.
    """
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QAbstractSpinBox {
    background: {bg};
    color: {fg};
    border: 1px solid {border};
    padding: {s}px;
    min-height: {h}px;
    selection-background-color: {accent};
    selection-color: {fg_on};
    border-radius: 0;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 2px solid {accent};
}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
QComboBox:disabled {
    color: {disable};
    background: {bg_alt};
    border: 1px solid {border_soft};
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 16px;
    border-left: 1px solid {border};
    background: {bg_alt};
    border-radius: 0;
}
QComboBox QAbstractItemView {
    background: {bg};
    border: 1px solid {border};
    selection-background-color: {accent};
    selection-color: {fg_on};
    outline: 0px;
    border-radius: 0;
}
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 14px;
    min-height: 11px;
    background: {bg_alt};
    border: none;
    border-left: 1px solid {border};
    border-bottom: 1px solid {border_soft};
    border-radius: 0;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: padding;
    subcontrol-position: bottom right;
    width: 14px;
    min-height: 11px;
    background: {bg_alt};
    border: none;
    border-left: 1px solid {border};
    border-radius: 0;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background: {hover};
}
QSpinBox::up-button:pressed, QDoubleSpinBox::up-button:pressed,
QSpinBox::down-button:pressed, QDoubleSpinBox::down-button:pressed {
    background: {accent};
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow,
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    width: 7px;
    height: 4px;
    border-radius: 0;
}
""",
    # ---- labels / group boxes ---------------------------------------------
    """
QLabel { background: transparent; padding: 0px; border-radius: 0; }
QLabel[role="dim"] { color: {fg_dim}; }
QLabel[role="mono"] { font-family: {mono}; }
QLabel[role="stat"] {
    background: {bg_dark};
    color: {accent};
    border: 1px solid {accent};
    padding: 2px {s}px;
    font-family: {mono};
    border-radius: 0;
}
QGroupBox {
    border: 1px solid {border};
    margin-top: {mt}px;
    padding: {s}px;
    border-radius: 0;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: {s}px;
    padding: 0 {s}px;
    background: {accent};
    color: {fg_on};
    border-radius: 0;
}
""",
    # ---- item views -------------------------------------------------------
    """
QListWidget, QTreeWidget, QTreeView, QTableView {
    background: {bg};
    border: 1px solid {border};
    alternate-background-color: {bg_alt};
    outline: 0px;
    border-radius: 0;
}
QAbstractItemView::item { min-height: {h}px; padding: {s}px; border-radius: 0; }
QAbstractItemView::item:selected {
    background: {accent};
    color: {fg_on};
    border: 1px solid {border};
}
QHeaderView::section {
    background: {bg_alt};
    color: {fg};
    border: 1px solid {border};
    padding: {s}px;
    border-radius: 0;
}
QCheckBox, QRadioButton { background: transparent; spacing: {s}px; border-radius: 0; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 12px;
    height: 12px;
    border: 1px solid {border};
    background: {bg};
    border-radius: 0;
}
QCheckBox::indicator:checked, QRadioButton::indicator:checked { background: {accent}; }
QCheckBox::indicator:disabled { border: 1px solid {border_soft}; }
""",
    # ---- scrollbars -------------------------------------------------------
    """
QScrollBar {
    background: {bg_alt};
    border: 1px solid {border};
    width: {sw}px;
    height: {sw}px;
    margin: 0px;
    border-radius: 0;
}
QScrollBar::handle {
    background: {fg};
    min-width: {sw}px;
    min-height: {sw}px;
    border: 1px solid {border};
    border-radius: 0;
}
QScrollBar::handle:hover, QScrollBar::handle:pressed { background: {accent}; }
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0px;
    height: 0px;
    background: none;
    border: none;
    border-radius: 0;
}
QScrollBar::add-page, QScrollBar::sub-page { background: {bg_alt}; }
QAbstractScrollArea { border: 1px solid {border}; border-radius: 0; }
""",
    # ---- status bar -------------------------------------------------------
    # ``QStatusBar`` parks a ``QSizeGrip`` in the window's bottom-right corner.  The grip is a
    # plain QWidget child, so the global ``QWidget { background: ... }`` rule paints it as a
    # white square on the black bar.  Transparent keeps the corner draggable and shows nothing:
    # the style draws no glyph of its own here once the sheet owns the widget.
    """
QStatusBar {
    background: {bg_dark};
    color: {accent};
    border-top: 1px solid {border};
    border-radius: 0;
}
QStatusBar::item { border: none; }
QStatusBar QLabel { color: {accent}; background: transparent; }
QStatusBar QSizeGrip { background: transparent; }
""",
    # ---- misc -------------------------------------------------------------
    """
QToolBar {
    background: {bg};
    border-bottom: 1px solid {border};
    spacing: {s}px;
    border-radius: 0;
}
QToolBar::handle { background: {bg_alt}; border-radius: 0; }
QSplitter::handle { background: {border}; border-radius: 0; }
QProgressBar {
    border: 1px solid {border};
    text-align: center;
    height: {h}px;
    border-radius: 0;
}
QProgressBar::chunk { background: {accent}; border-radius: 0; }
""",
)


def palette_for(accent: Optional[str] = None) -> Dict[str, str]:
    """The palette roles with ``accent`` applied.

    :func:`build_qss` and :func:`build_palette` both need this derivation, and a second
    copy of the accent rule would let the sheet and the palette disagree.

    ``hover`` is authored, not derived: :data:`PALETTE` ships a light mint tint, and mixing it
    out of the accent and ``bg`` produced a saturated green instead -- so passing the *default*
    accent explicitly got a different sheet than passing none, which is two answers to "what
    color is a hovered button".  The tint is only recomputed when the caller really does retheme
    to another accent, and then it is pulled toward that accent so a red theme does not hover
    mint.
    """
    p = dict(PALETTE)
    if accent:
        p["accent"] = accent
        p["accent_dim"] = _darken(accent)
        p["selection"] = accent
        if _parse_hex(accent) != _parse_hex(PALETTE["accent"]):
            p["hover"] = _mix(accent, p["hover"], 0.25)
    return p


def build_qss(accent: Optional[str] = None) -> str:
    """Return the full stylesheet.

    ``accent`` overrides :data:`ACCENT` for every derived role so a caller can
    retheme without touching the module constants.
    """
    p = palette_for(accent)
    ctx = {
        "bg": p["bg"], "bg_alt": p["bg_alt"], "bg_dark": p["bg_dark"],
        "fg": p["fg"], "fg_dim": p["fg_dim"], "fg_on": p["fg_on_accent"],
        "border": p["border"], "border_soft": p["border_soft"],
        "accent": p["accent"], "accent_dim": p["accent_dim"],
        "hover": p["hover"], "disable": p["disable"],
        "ff": FONT_FAMILY, "mono": MONO_FAMILY, "fs": FONT_SIZE,
        "s": SPACING, "sp2": SPACING * 2, "sp3": SPACING * 3,
        "mt": SPACING * 3, "h": CONTROL_H, "sw": SCROLL_W,
        # SPACING less the 1px border a check box draws around itself, which is the white
        # that box already gets above and below in a row padded by SPACING. See the menus
        # block for the measurement this comes from.
        "inset": SPACING - 1,
    }
    parts = [UNIVERSAL]
    for block in _BLOCKS:
        parts.append(_render(block, ctx))
    qss = "\n".join(parts)
    _assert_square(qss)
    return qss


_TOKEN_RE = None


def _render(block: str, ctx: Dict[str, object]) -> str:
    """Substitute ``{name}`` tokens only, leaving CSS braces untouched.

    ``str.format`` cannot be used here: the stylesheet is full of literal ``{``
    and ``}`` pairs, and doubling them all would make the QSS unreadable.
    """
    global _TOKEN_RE
    if _TOKEN_RE is None:
        import re
        _TOKEN_RE = re.compile(r"\{([A-Za-z_][A-Za-z_0-9]*)\}")
    missing = []

    def replace(match):
        key = match.group(1)
        if key not in ctx:
            missing.append(key)
            return match.group(0)
        return str(ctx[key])

    out = _TOKEN_RE.sub(replace, block)
    if missing:
        raise KeyError("theme block references unknown roles: {0}".format(
            sorted(set(missing))))
    return out


def build_palette(accent: Optional[str] = None):
    """A QPalette that says the same thing as :func:`build_qss`.

    A stylesheet only restyles the widgets it names.  Whatever Qt still paints from the
    palette -- the window canvas, native selection inside item views, tooltips,
    placeholder text, disabled rows -- keeps the platform default, and on Windows that
    is a grey window with a blue highlight.  The brief is black, white and one accent, so
    the palette is derived from the same roles the sheet uses instead of being a second
    set of colors.

    Returns ``None`` when QtGui is unavailable, which keeps this module importable for
    headless callers that only want the sheet text.
    """
    try:
        from PySide6.QtGui import QColor, QPalette
    except Exception:  # pragma: no cover - depends on install
        return None
    p = palette_for(accent)
    bg = QColor(p["bg"])
    fg = QColor(p["fg"])
    palette = QPalette()

    def set(role, hex_value):
        palette.setColor(role, QColor(hex_value))

    set(QPalette.Window, p["bg"])
    set(QPalette.WindowText, p["fg"])
    set(QPalette.Base, p["bg"])
    set(QPalette.AlternateBase, p["bg_alt"])
    set(QPalette.Text, p["fg"])
    set(QPalette.Button, p["bg_alt"])
    set(QPalette.ButtonText, p["fg"])
    set(QPalette.ToolTipBase, p["bg_dark"])
    set(QPalette.ToolTipText, p["bg"])
    set(QPalette.BrightText, p["bg"])
    set(QPalette.Highlight, p["selection"])
    set(QPalette.HighlightedText, p["fg_on_accent"])
    set(QPalette.Link, p["accent_dim"])
    set(QPalette.PlaceholderText, p["fg_dim"])
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, QColor(p["disable"]))
    return palette


def apply_palette(app, accent: Optional[str] = None):
    """Install :func:`build_palette` on ``app``; returns what it applied or None."""
    palette = build_palette(accent)
    if palette is None or app is None:
        return palette
    try:
        if app.palette() != palette:
            app.setPalette(palette)
    except Exception:  # pragma: no cover - a stub app in a test harness
        return None
    return palette


def apply_theme(app, accent: Optional[str] = None) -> str:
    """Install the stylesheet on ``app`` and return the sheet text.

    Setting a sheet makes Qt re-polish every live widget, so re-installing an
    identical sheet is pure cost: the GUI calls this once per process and the
    test fixtures call it once per case.  The text is still returned so callers
    can assert on it either way.

    The palette travels with the sheet: a widget Qt draws natively has to land on the
    same black/white/accent set as one the sheet styles, or selection highlight comes out
    platform blue.

    Nothing here installs a style.  The two dock title glyphs are armed by
    :func:`atreeviewer.ui.icons.arm_titlebar` on the dock that owns them, because an
    application-wide style proxy would put a Python override under every style query the
    whole ui makes for the sake of two buttons (measured in ``cache/p16_paired.log``).  The
    combo arrow is painted by :class:`atreeviewer.ui.icons.ThemedComboBox`, which is why
    this sheet carries no ``QComboBox::down-arrow`` rule at all.
    """
    qss = build_qss(accent)
    if app.styleSheet() != qss:
        app.setStyleSheet(qss)
    apply_palette(app, accent)
    return qss


def accent_for(accent: Optional[str] = None) -> str:
    """Return the accent a stylesheet would use."""
    return accent or ACCENT


def _assert_square(qss: str) -> None:
    """Guard the no-rounded-corners rule at build time.

    Raises instead of shipping a sheet that quietly contradicts the brief.
    """
    import re
    for match in re.finditer(r"(?<![-a-z])border(-[a-z-]+)?-radius\s*:\s*([^;}]+)", qss):
        value = match.group(2).strip().lower()
        if value not in ("0", "0px"):
            raise ValueError("theme must not round corners, found: {0}".format(
                match.group(0)))


# ---------------------------------------------------------------------------
# display labels
# ---------------------------------------------------------------------------

#: Words a Title Case label keeps lowercase, unless one of them opens the label.
LOWER_WORDS = frozenset((
    "a", "an", "and", "as", "at", "but", "by", "for", "if", "in", "nor", "of",
    "on", "or", "per", "the", "to", "up", "via", "with", "yet", "so",
))

#: Short forms that are written in capitals, so ``bvh_box`` becomes ``BVH Box`` and
#: ``copy node id`` becomes ``Copy Node ID``.  A trailing digit is part of the short
#: form (``uv0`` -> ``UV0``), which is how the format names its channels.
#: ``rgba`` and ``hud`` join the table because both are written as initialisms everywhere else in
#: this application -- the pixel format in the report, the corner card in the rulings -- and
#: ``Rgba``/``Hud`` is the one spelling a person reads as a typo.
UPPER_WORDS = frozenset(("bvh", "id", "uv", "lod", "rgb", "rgba", "hud", "3d", "2d"))

#: Words handed back untouched.  ``atree`` is the file extension the app is named for and
#: is written lower case everywhere it is spelled out, including in ``File > Load atree``.
AS_IS_WORDS = frozenset(("atree", "usd", "wgsl", "t3d"))

#: Punctuation that may sit in front of a word without becoming part of it, so the word
#: behind an opening bracket is still the one that decides a capital.
_HEAD_PUNCT = "-([{"
_TAIL_PUNCT = "),;:.!?"


def _split_word(word: str):
    """``word`` -> (leading punctuation, core, trailing punctuation)."""
    start = 0
    while start < len(word) and word[start] in _HEAD_PUNCT:
        start += 1
    end = len(word)
    while end > start and word[end - 1] in _TAIL_PUNCT:
        end -= 1
    return word[:start], word[start:end], word[end:]


def _is_short_form(core: str) -> bool:
    """Whether ``core`` is one of :data:`UPPER_WORDS`, with an optional numeric suffix."""
    key = core.lower()
    if key in UPPER_WORDS:
        return True
    for short in UPPER_WORDS:
        tail = key[len(short):]
        if key.startswith(short) and tail and tail.isdigit():
            return True
    return False


def _capitalize_word(core: str, first: bool) -> str:
    """One word of a label, with the tables applied."""
    if not core:
        return core
    key = core.lower()
    if key in AS_IS_WORDS:
        return key
    if _is_short_form(core):
        return core.upper()
    if first or key not in LOWER_WORDS:
        return core[0].upper() + core[1:]
    return key


def _capitalize_token(core: str, first: bool) -> str:
    """A token between punctuation, which may itself hold two ids joined by a slash.

    Ruling 10.46 counts a slash separated pair as two names, so ``option_label`` has to
    capitalize both halves of ``raw/semantic`` rather than only the letters that open the run.
    """
    if "/" not in core:
        return _capitalize_word(core, first)
    return "/".join(_capitalize_word(chunk, first and position == 0)
                    for position, chunk in enumerate(core.split("/")))


def title_case(text: str) -> str:
    """The display form of a label: real words capitalized, small words left alone.

    ``Find in the Outliner``, ``Fly to the Selection``, ``Cap: 4096 Rows``.  Only display
    strings go through here -- the ids the CLI, the protocol and the controller route on are
    never renamed by it, because every caller passes the text it shows a person and keeps its
    own value for the wiring.  The function is idempotent, so a label that is already written
    this way comes back unchanged.

    "the first word" is the first word, whatever it starts with.  A digit used to leave the
    sentence un-started, so ``2 of 3 rows`` came back as ``2 Of 3 Rows``: the small word after
    a leading number was capitalized because nothing had claimed the opening slot yet.
    """
    out = []
    started = False
    for word in str(text).split():
        head, core, tail = _split_word(word)
        if not core:
            out.append(word)
            continue
        body = _capitalize_token(core, not started)
        out.append(head + body + tail)
        started = started or bool(core[0].isalnum())
    return " ".join(out)


def option_label(name) -> str:
    """The display form of an internal option name: ``vertex_normal`` -> ``Vertex Normal``.

    The underscore is a syntax marker for the shell and the protocol; on a menu it reads as a
    typo.  The value stays the underscored one everywhere -- combo boxes carry it as
    ``userData`` and actions carry it as ``QAction.data()`` -- so this is a one way map from an
    id to a label, never a map back.
    """
    return title_case(str(name).replace("_", " "))


# ---------------------------------------------------------------------------
# tiny color helpers, no external deps
# ---------------------------------------------------------------------------

def _parse_hex(value: str):
    """``(r, g, b)`` from ``#rgb``, ``#rrggbb`` or ``#rrggbbaa``.

    A length that is not one of those three is refused rather than read sideways: ``#12345``
    used to answer ``(18, 52, 5)`` by taking the first six characters of a five digit string, so
    one mistyped byte in a palette landed as a color nobody wrote and nobody could find.
    """
    v = str(value or "").strip().lstrip("#")
    if len(v) == 3:
        v = "".join(ch * 2 for ch in v)
    elif len(v) == 8:
        # The alpha half is dropped on purpose -- no role in this palette is translucent -- but it
        # is still validated, so a stray pair does not silently shift the channels.
        v = v[:6]
    if len(v) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in v):
        raise ValueError("not a hex color: {0!r}".format(value))
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def _to_hex(rgb) -> str:
    """Round, do not truncate.  ``_darken(ACCENT)`` at 0.78 is #00b37d, the authored
    ``accent_dim``; truncating each channel answered #00b27c, so the derived palette and the
    literal palette were one unit apart on every pressed control."""
    return "#{0:02x}{1:02x}{2:02x}".format(
        max(0, min(255, int(round(rgb[0])))),
        max(0, min(255, int(round(rgb[1])))),
        max(0, min(255, int(round(rgb[2])))),
    )


def _darken(value: str, factor: float = 0.78) -> str:
    r, g, b = _parse_hex(value)
    return _to_hex((r * factor, g * factor, b * factor))


def _mix(a: str, b: str, weight: float = 0.5) -> str:
    ar, ag, ab = _parse_hex(a)
    br, bg, bb = _parse_hex(b)
    return _to_hex((ar * weight + br * (1 - weight),
                    ag * weight + bg * (1 - weight),
                    ab * weight + bb * (1 - weight)))
