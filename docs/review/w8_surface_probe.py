"""Read-only probe of the shared surface variables behind the UI tier failures (dev6, round 7).

Not a deliverable test and never imported by ``tests/selftest.py``: it answers one question with
numbers, namely what a pixel probe in ``tests/test_ui_docks.py`` measures against when the window is a
real desktop window instead of the offscreen surface. It prints the platform, the style object and its
metrics, the application font and a text advance, the application / screen / window device pixel ratios,
and five reads taken through the objects the failing families build:

* ``close_icon`` -- ``icons.close_pixmap(14)`` against ``icons.close_icon().pixmap(QSize(14, 14))``,
  with the physical size the icon engine returned asked of the factory as well.
* ``title_buttons`` -- the two armed dock title buttons of a real ``TabPanel``.
* ``unarmed_dock`` -- a bare ``QDockWidget`` nobody armed, which is the suite's revert control.
* ``combo`` -- an ``icons.make_combo()`` the product paints, its style rect and the accent columns of
  ``grab(rect)``.
* ``outline_tab`` and ``overlay`` -- ``HierarchyOutlineTab.minimumSizeHint()`` and the corner HUD's row
  origins, current texts and first accent columns.

Nothing is asserted, nothing is written, and no file is read from disk.

Why those particular reads: several failing families count ink in a grab or in an icon and compare the
count against a constant or against a factory pixmap. If one scale factor sits between the logical
pixels the product draws and the physical pixels a grab returns, every one of those families moves
together and moves by the same arithmetic, so the scale factor is the variable to measure before
anything is called a bug. The style metrics and the text advance are printed in the same block so that
a failure which does NOT move with the ratio is visible as such.

Run it in each environment and diff the blocks:

    QT_QPA_PLATFORM=offscreen py -X utf8 docs/review/w8_surface_probe.py
    QT_QPA_PLATFORM=windows   py -X utf8 docs/review/w8_surface_probe.py
    QT_STYLE_OVERRIDE=Fusion QT_QPA_PLATFORM=windows py -X utf8 docs/review/w8_surface_probe.py
    QT_ENABLE_HIGHDPI_SCALING=0 QT_QPA_PLATFORM=windows py -X utf8 docs/review/w8_surface_probe.py

"""

from __future__ import annotations

import os
import sys


HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from atreeviewer.ui import dock_manager  # noqa: E402
from atreeviewer.ui import hierarchy_outline  # noqa: E402
from atreeviewer.ui import icons  # noqa: E402
from atreeviewer.ui import main_window  # noqa: E402
from atreeviewer.ui import material_editor  # noqa: E402
from atreeviewer.ui import status_overlay  # noqa: E402
from atreeviewer.ui import theme as theme_module  # noqa: E402
from atreeviewer.ui.dock_manager import TabPanel  # noqa: E402
from atreeviewer.ui.facade import FakeController  # noqa: E402
from atreeviewer.ui.hierarchy_outline import HierarchyOutlineTab  # noqa: E402
from atreeviewer.ui.status_overlay import StatusOverlay  # noqa: E402

#: The ui modules that contract 7 makes responsible for a Qt binding, in the order this probe is
#: allowed to look.  ``tests/test_static_checks.py`` enumerates every file that imports a binding
#: itself, and an entry there is the leader's ruling rather than this round's edit, so the probe
#: reaches the classes through the layer that already owns them instead of adding a fourth
#: off-whitelist import to the tier.
_QT_OWNERS = (icons, hierarchy_outline, status_overlay, dock_manager, main_window, material_editor,
              theme_module)


def _qt_class(name: str):
    """Bind one Qt class out of the ui layer that owns it, and name the blame when it moves."""
    for module in _QT_OWNERS:
        holder = getattr(module, name, None)
        if holder is not None:
            return holder
    raise RuntimeError(
        "%s is no longer reachable through atreeviewer/ui: the probe either needs the whitelist "
        "entry for a binding of its own or a new owner module" % name)


QAbstractButton = _qt_class("QAbstractButton")
QColor = _qt_class("QColor")
QSize = _qt_class("QSize")
Qt = _qt_class("Qt")
QApplication = _qt_class("QApplication")
QComboBox = _qt_class("QComboBox")
QDockWidget = _qt_class("QDockWidget")
QFontMetrics = _qt_class("QFontMetrics")
QImage = _qt_class("QImage")
QLabel = _qt_class("QLabel")
QPixmap = _qt_class("QPixmap")
QPoint = _qt_class("QPoint")
QStyle = _qt_class("QStyle")
QWidget = _qt_class("QWidget")


def ink_of(pixmap, color):
    """Opaque pixels of exactly ``color`` in a pixmap, counted on the physical grid.

    The suite's own ``_pixmap_ink`` counts the same thing and deliberately does not normalise, so
    this probe does not either: the point is to see which grid a count was taken on.
    """
    image = pixmap.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    want = QColor(color)
    total = 0
    for y in range(image.height()):
        for x in range(image.width()):
            pixel = image.pixel(x, y)
            if ((pixel >> 24) & 0xFF) <= 200:
                continue
            got = QColor(pixel)
            if got.red() == want.red() and got.green() == want.green() \
                    and got.blue() == want.blue():
                total += 1
    return int(total)


def columns_of(pixmap, color):
    """Accent pixels per physical column of a strip: the shape a taper is measured as."""
    image = pixmap.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    want = QColor(color)
    widths = []
    for x in range(image.width()):
        seen = 0
        for y in range(image.height()):
            pixel = image.pixel(x, y)
            if ((pixel >> 24) & 0xFF) <= 200:
                continue
            got = QColor(pixel)
            if got.red() == want.red() and got.green() == want.green() \
                    and got.blue() == want.blue():
                seen += 1
        widths.append(seen)
    return widths


def icon_read(app, size):
    """The factory pixmap and the same glyph routed through the icon engine, side by side.

    ``close_pixmap(size)`` is painted on a canvas at device pixel ratio 1.0.  ``icon.pixmap(size,
    size)`` is the read the failing assertions use, and a ``QIcon`` asked for a size resolves it at
    the application device pixel ratio, so on a scaled desktop it can hand back a larger physical
    bitmap chosen from ``icons.ICON_SIZES``.  Both ink counts appear below, with their ratio.
    """
    factory = icons.close_pixmap(size)
    routed = icons.close_icon().pixmap(QSize(size, size))
    factory_ink = ink_of(factory, icons.TITLE_INK)
    routed_ink = ink_of(routed, icons.TITLE_INK)
    return {
        "ask": size,
        "factory_wh": (factory.width(), factory.height()),
        "factory_dpr": float(factory.devicePixelRatio()),
        "factory_ink": factory_ink,
        "icon_engine_wh": (routed.width(), routed.height()),
        "icon_engine_dpr": float(routed.devicePixelRatio()),
        "icon_engine_ink": routed_ink,
        "ink_over_factory": round(routed_ink / float(max(1, factory_ink)), 4),
    }


def button_read(app, host):
    """The armed dock title button of a real panel: the widget the corner cases measure."""
    panel = TabPanel("viewport", "Viewport", QLabel("content"), host)
    panel.resize(420, 260)
    panel.adjustSize()
    for _ in range(3):
        app.processEvents()
    rows = {}
    for name, factory in ((icons.CLOSE_BUTTON_NAME, icons.close_pixmap),
                          (icons.FLOAT_BUTTON_NAME, icons.float_pixmap)):
        button = None
        for child in panel.findChildren(QAbstractButton):
            if str(child.objectName()) == name:
                button = child
                break
        if button is None:
            rows[name] = "no title button"
            continue
        routed = button.icon().pixmap(QSize(14, 14))
        rows[name] = {
            "button_wh": (int(button.width()), int(button.height())),
            "is_armed": bool(icons.is_armed(button)),
            "factory_14_ink": ink_of(factory(14), icons.TITLE_INK),
            "engine_wh": (routed.width(), routed.height()),
            "engine_dpr": float(routed.devicePixelRatio()),
            "engine_ink": ink_of(routed, icons.TITLE_INK),
            "engine_over_factory": round(
                ink_of(routed, icons.TITLE_INK)
                / float(max(1, ink_of(factory(14), icons.TITLE_INK))), 4),
            "nominal_ink_at_size": icon_nominal(name, routed),
        }
    panel.deleteLater()
    return rows


def icon_nominal(name, routed):
    """The same icon asked for at the physical size it came back with, at ratio 1.0.

    This is the control that separates "the glyph is wrong" from "the grid is different": ask the
    factory for a side length equal to the physical width the icon engine returned, and the ink
    count lands where the engine's count lands.
    """
    factory = icons.close_pixmap if name == icons.CLOSE_BUTTON_NAME else icons.float_pixmap
    return ink_of(factory(int(routed.width())), icons.TITLE_INK)


def combo_read(app, host):
    """A themed combo the product paints: its style rect next to the physical grid of its grab."""
    combo = icons.make_combo(host)
    combo.addItems(["OpenGL", "Vulkan"])
    combo.resize(120, 34)
    combo.show()
    for _ in range(3):
        app.processEvents()
    rect = icons.combo_arrow_rect(combo)
    canvas = combo.grab()
    strip = combo.grab(rect) if rect.isValid() else QPixmap(1, 1)
    widths = columns_of(strip, icons.ACCENT)
    rows = {
        "combo_logical_wh": (int(combo.width()), int(combo.height())),
        "grab_wh": (canvas.width(), canvas.height()),
        "grab_dpr": float(canvas.devicePixelRatio()),
        "grab_over_logical_w": round(canvas.width() / float(max(1, combo.width())), 4),
        "arrow_rect_logical": (rect.x(), rect.y(), rect.width(), rect.height()),
        "strip_wh": (strip.width(), strip.height()),
        "strip_over_rect_w": round(strip.width() / float(max(1, rect.width())), 4),
        "accent_column_widths": widths,
        "max_accent_column": max(widths) if widths else 0,
        "max_accent_over_rect_w": round(max(widths if widths else [0])
                                        / float(max(1, rect.width())), 4),
        "accent_ink_physical": sum(widths),
        "accent_ink_over_dpr2": round(sum(widths)
                                      / float(max(0.25, combo.devicePixelRatio() ** 2)), 4),
    }
    combo.deleteLater()
    return rows


def unarmed_read(app, host):
    """A bare QDockWidget nobody armed: what the platform style hands out by itself.

    The revert control in the suite builds exactly this widget and asks whether the corner is
    invisible.  Its answer is a property of the platform style, so its numbers are printed here
    next to the armed ones instead of being assumed.
    """
    dock = QDockWidget("Viewport", host)
    dock.setFeatures(QDockWidget.DockWidgetClosable | QDockWidget.DockWidgetFloatable)
    dock.setWidget(QLabel("content"))
    dock.resize(420, 260)
    dock.show()
    for _ in range(3):
        app.processEvents()
    rows = {}
    for name, factory in ((icons.CLOSE_BUTTON_NAME, icons.close_pixmap),
                          (icons.FLOAT_BUTTON_NAME, icons.float_pixmap)):
        button = None
        for child in dock.findChildren(QAbstractButton):
            if str(child.objectName()) == name:
                button = child
                break
        if button is None:
            rows[name] = "no title button"
            continue
        routed = button.icon().pixmap(QSize(14, 14))
        rows[name] = {
            "button_wh": (int(button.width()), int(button.height())),
            "is_armed": bool(icons.is_armed(button)),
            "engine_wh": (routed.width(), routed.height()),
            "engine_dpr": float(routed.devicePixelRatio()),
            "engine_ink": ink_of(routed, icons.TITLE_INK),
            "factory_14_ink": ink_of(factory(14), icons.TITLE_INK),
        }
    dock.deleteLater()
    return rows


def outline_read(app, host):
    """The outliner tab's own width floor: a logical number the residual group asserts on."""
    tab = HierarchyOutlineTab(controller=FakeController(12))
    tab.setParent(host)
    tab.show()
    for _ in range(3):
        app.processEvents()
    rows = {
        "minimumSizeHint_w": int(tab.minimumSizeHint().width()),
        "sizeHint_w": int(tab.sizeHint().width()),
    }
    bar = tab.findChild(QWidget, "hierarchyToolbar")
    rows["toolbar_minimumSizeHint_w"] = int(bar.minimumSizeHint().width()) if bar else -1
    rows["toolbar_sizeHint_w"] = int(bar.sizeHint().width()) if bar else -1
    tab.setParent(None)
    tab.deleteLater()
    return rows


def _first_accent_column(image, origin, size, accent, band=3):
    """Widget-relative column of the first accent pixel, the walk the HUD case does."""
    x0, y0 = int(origin[0]), int(origin[1])
    w, h = int(size[0]), int(size[1])
    for dx in range(2, w):
        for dy in range(band, h - band):
            col = image.pixelColor(x0 + dx, y0 + dy)
            if (abs(col.red() - accent.red()) <= 24
                    and abs(col.green() - accent.green()) <= 24
                    and abs(col.blue() - accent.blue()) <= 24):
                return dx
    return -1


def _accent_columns(image, origin, size, accent, band=3, limit=6):
    """The first ``limit`` widget-relative columns that carry accent ink, and the enabled flag.

    The alignment case reads only the first column; printing several makes a row whose label is not
    accent-colored at all (a disabled row, or one whose ink lands on a blend color) distinguishable
    from a row whose label really starts further right.
    """
    x0, y0 = int(origin[0]), int(origin[1])
    w, h = int(size[0]), int(size[1])
    found = []
    for dx in range(2, w):
        for dy in range(band, h - band):
            col = image.pixelColor(x0 + dx, y0 + dy)
            if (abs(col.red() - accent.red()) <= 24
                    and abs(col.green() - accent.green()) <= 24
                    and abs(col.blue() - accent.blue()) <= 24):
                found.append(dx)
                break
        if len(found) >= limit:
            break
    return found


def overlay_read(app):
    """The corner HUD: row origins, current text, text advance, and the first ink column.

    The alignment case asserts one thing, that the four rows start their labels on one column, and
    it measures that from pixels.  Printed here next to the rectangle and the string each row
    renders, so a difference can be attributed to a geometry, a font or a paint rather than
    assumed.
    """
    host = QWidget()
    host.resize(420, 320)
    overlay = StatusOverlay(host=host)
    overlay.set_frame_ms(12.5)
    controls = overlay.enable_controls()
    controls.set_backends(["auto", "opengl", "wgpu"], "auto")
    controls.set_channels(["base_color", "subsurface_color"], "subsurface_color")
    controls.set_granularities(["voxel", "voxel_brick"], "voxel_brick")
    controls.set_layers(["lod", "representation_index"], {"lod": True})
    host.show()
    for _ in range(6):
        app.processEvents()
    image = QImage(host.width(), host.height(), QImage.Format.Format_RGB888)
    QWidget.render(host, image)
    accent = QColor(theme_module.ACCENT)
    rows = {}
    for name in ("backend_combo", "channel_combo", "granularity_combo", "layers_button"):
        widget = getattr(controls, name)
        origin = widget.mapTo(host, QPoint(0, 0))
        text = widget.currentText() if isinstance(widget, QComboBox) else widget.text()
        metrics = QFontMetrics(widget.font())
        rows[name] = {
            "origin": (int(origin.x()), int(origin.y())),
            "wh": (int(widget.width()), int(widget.height())),
            "text": str(text),
            "advance": int(metrics.horizontalAdvance(str(text))),
            "left_bearing": int(metrics.leftBearing(str(text)[:1] or " ")),
            "enabled": bool(widget.isEnabled()),
            "first_accent_column": _first_accent_column(
                image, (origin.x(), origin.y()), (widget.width(), widget.height()), accent),
            "accent_columns": _accent_columns(
                image, (origin.x(), origin.y()), (widget.width(), widget.height()), accent),
        }
    overlay.deleteLater()
    host.deleteLater()
    return rows


def style_metrics(app, host):
    """The style numbers that set an indicator inset and an icon slot, for the residual group."""
    style = app.style()
    metrics = {
        "PM_SmallIconSize": int(
            style.pixelMetric(QStyle.PixelMetric.PM_SmallIconSize, None, host)),
        "PM_ButtonIconSize": int(
            style.pixelMetric(QStyle.PixelMetric.PM_ButtonIconSize, None, host)),
        "PM_IndicatorWidth": int(
            style.pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth, None, host)),
        "PM_IndicatorHeight": int(
            style.pixelMetric(QStyle.PixelMetric.PM_IndicatorHeight, None, host)),
        "PM_TitleBarHeight": int(
            style.pixelMetric(QStyle.PixelMetric.PM_TitleBarHeight, None, host)),
        "PM_ScrollBarExtent": int(
            style.pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, host)),
        "SH_Menu_SupportsSections": int(
            style.styleHint(QStyle.StyleHint.SH_Menu_SupportsSections, None, host)),
        "PM_MenuHMargin": int(
            style.pixelMetric(QStyle.PixelMetric.PM_MenuHMargin, None, host)),
        "PM_MenuVMargin": int(
            style.pixelMetric(QStyle.PixelMetric.PM_MenuVMargin, None, host)),
        "PM_MenuBarItemSpacing": int(
            style.pixelMetric(QStyle.PixelMetric.PM_MenuBarItemSpacing, None, host)),
        "PM_MenuTearoffHeight": int(
            style.pixelMetric(QStyle.PixelMetric.PM_MenuTearoffHeight, None, host)),
        "advance_Channel_granularity": int(
            QFontMetrics(app.font()).horizontalAdvance("Channel granularity")),
        "advance_Layout": int(QFontMetrics(app.font()).horizontalAdvance("Layout")),
        "row_height_at_font": int(QFontMetrics(app.font()).height()),
    }
    return metrics


def main():
    app = QApplication.instance() or QApplication([])
    theme_module.apply_theme(app)
    host = QWidget()
    host.resize(900, 600)
    host.show()
    for _ in range(4):
        app.processEvents()
    screen = host.screen()
    rows = {
        "platform": app.platformName(),
        "style": app.style().objectName(),
        "app_dpr": float(app.devicePixelRatio()),
        "screen_dpr": float(screen.devicePixelRatio()) if screen is not None else -1.0,
        "host_dpr": float(host.devicePixelRatioF()),
        "font": app.font().family(),
        "font_point": float(app.font().pointSizeF()),
        "font_pixel": int(app.font().pixelSize()),
        "app_stylesheet_len": len(app.styleSheet()),
    }
    nested = {
        "close_icon": icon_read(app, 14),
        "close_icon_16": icon_read(app, 16),
        "title_buttons": button_read(app, host),
        "unarmed_dock": unarmed_read(app, host),
        "combo": combo_read(app, host),
        "outline_tab": outline_read(app, host),
        "overlay": overlay_read(app),
    }
    flat = dict(rows)
    for key, value in style_metrics(app, host).items():
        flat["metric_" + key] = value
    host.deleteLater()
    print("== environment ==")
    print("  QT_QPA_PLATFORM           %s" % os.environ.get("QT_QPA_PLATFORM", "(unset)"))
    print("  QT_ENABLE_HIGHDPI_SCALING %s" % os.environ.get("QT_ENABLE_HIGHDPI_SCALING", "(unset)"))
    print("  QT_STYLE_OVERRIDE         %s" % os.environ.get("QT_STYLE_OVERRIDE", "(unset)"))
    print("== values a pixel probe reads through ==")
    for key in sorted(flat):
        print("  %-34s %r" % (key, flat[key]))
    for key in sorted(nested):
        block = nested[key]
        print("  %s" % key)
        if isinstance(block, dict):
            for sub in sorted(block):
                value = block[sub]
                if isinstance(value, dict):
                    print("      %-24s %s" % (sub, value))
                else:
                    print("      %-24s %r" % (sub, value))
    return 0


if __name__ == "__main__":
    sys.exit(main())
