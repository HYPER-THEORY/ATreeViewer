"""Deterministic screenshot harness for the Advanced Render panel.

What it measures
----------------
The panel is an ``AdvancedRenderTab`` whose rows live in a ``QScrollArea`` with the
horizontal scrollbar switched off.  A row can therefore demand more width than the
viewport offers and simply be cut: no scrollbar appears to say so, and nothing tells the
user that the third spin box of a colour row exists at all.  This tool turns that into
numbers plus pictures: one ``manifest.json`` and one PNG per capture.

Per requested width it emits

  * ``view_w<N>.png``  -- ``tab.grab()``: what the user actually sees at (width, height).
  * ``body_w<N>.png``  -- ``tab.host.grab()`` after ``host.adjustSize()``: the whole
    unclipped body (headings, every row, the gate and quiet notes) at its natural width.
  * ``full_w<N>.png``  -- only with ``--full``: the tab unmapped first (a shown window cannot be
    made taller than the screen on Windows, which silently loses half the panel) and then grown
    to the body's whole height, so the shot holds every row and both note lines unclipped.
  * ``row_<kind>.png`` -- only with ``--rows``: one ``2x`` close-up per parameter kind
    (bool, float, count, mode, color, dir) at the middle requested width.  Row width is a
    property of the row and not of the panel, so one width is plenty to read an arrow glyph.
  * ``popup_<kind>.png`` -- only with ``--popups``: the open list of one count row and one mode
    row.  A ``QComboBox`` list is its own top level, so it is never inside ``tab.grab()`` and
    has to be grabbed off the container widget instead.
  * ``tip_<row>.png``  -- only with ``--tooltips``: the label Qt *paints* for a row's tooltip,
    for one row of each kind (or for the rows ``--tip-rows`` names).  See the tooltip section
    below for why the string read off ``widget.toolTip()`` is not the same claim.

The manifest is the part a later run is judged against.  For every row object name it
records ``demand`` (``row.host.minimumSizeHint().width()``), ``width`` (what the row was
actually given), ``fits`` (``demand <= panel width``, the rule asked for) and the sharper
``fits_viewport`` (``demand <= scroll viewport width``, the space a row can really paint
into).  ``overflow`` names the worst row of the run, so a restyle passes when ``fits_all``
and ``fits_viewport_all`` flip to true and ``max_demand`` stops exceeding the viewport.

Device pixel ratio
------------------
This desktop runs at DPR 1.75, so a 360 px logical panel grabs a 630 px pixmap.  Image
dimensions would otherwise move with the monitor and a before/after pair would compare
sizes instead of layouts, so every saved image is normalised back to logical pixels
(device px / DPR) unless ``--raw-dpr`` is given.  Each image entry carries
``grabbed_px``, ``device_pixel_ratio``, ``logical_px`` and ``saved_px``.

Why the theme call order matters
--------------------------------
``theme.apply_theme`` installs the QSS that carries ``font-family`` and ``font-size``, and
``theme.apply_palette`` the matching palette -- the same pair the shipped app runs through
``atreeviewer.app.create_application`` plus ``install_theme``.  Widths are font metrics, so
a capture taken without the sheet measures the platform default font and proves nothing.
The resolved font of a real row label is recorded for exactly that reason, and
``QT_QPA_PLATFORM`` is forced to ``windows`` so the grab goes through the real native
style rather than the offscreen one.

The tooltip surface
-------------------
A tooltip is the one thing in this panel that no panel-level capture can show: Qt paints it in a
private top level (``QTipLabel``) that is not inside ``tab.grab()``, exactly like a combo's list.
The claim ``--tooltips`` makes is therefore about the label, and it is a different claim from the
one ``widget.toolTip()`` supports.  ``toolTip()`` is the string the panel *handed* Qt; the label
carries the string Qt *rendered*, laid out into a rectangle of a measured width and height.  A
ceiling written in characters -- ``params.HINT_LIMIT`` -- is only worth what a picture of it is
worth, and a picture only exists once the label has been painted, so this pass asks Qt to show
each tooltip through ``QToolTip.showText`` at the control's own corner, waits for the label, reads
its text, its pixel size and its font metrics, and grabs it.

Painting it needs no screen, and the pass measures that rather than assuming it.  Qt asks for the
tooltip's ``Show`` on a top level of its own; the net installed by ``install_never_map`` arms it
with ``WA_DontShowOnScreen`` during that request, and a witness filter installed afterwards -- Qt
walks filters in reverse order, so it runs first -- records what the platform window said *before*
the arming.  Measured on this desktop for an 805x32 label: one ``Show`` request, the platform window
present and saying ``isVisible() False`` / ``Visibility.Hidden``, one net trip, and afterwards the
label has no platform window at all while ``grab()`` returns its painted pixels.  So each entry
records ``mapped``, ``has_handle``, ``show_requests``, ``mapped_before_net`` and, from
``QGuiApplication.topLevelWindows()``, ``windows_visible_at_grab`` -- the window system's own count
of visible windows while the label was live.  ``label_visible`` comes back false for the same
reason and is not a problem: ``grab()`` renders the widget tree whether or not anything is mapped,
which is what ``full_w<N>.png`` has always relied on.  The trips are counted, not hidden:
``--popups`` already costs two on main, and ``never_map_caught_added`` says what this pass cost.

The two plugins answer the same question by different routes, and ``platform_name`` in the manifest
is what tells a reader which story they are reading.  Under ``windows`` the tooltip posts one
``Show`` per label, on a ``QRollEffect`` top level, and the net catches exactly that (native:
``never_map_caught_added`` 6 for the six default rows, ``net_trips_per_tip`` 1.0).  Under
``offscreen`` -- which is what a tier case gets, and what an empty font database makes worthless for
text metrics while leaving it fine for the no-map claim -- no ``Show`` is posted at all (0 added,
0 requests), the label does keep a platform window, and that window is the armed one:
``armed_dont_show_on_screen`` true, ``isVisible()`` false, ``screen()`` nameless.  Nothing maps on
either route; only the evidence differs, which is why the pass publishes the witnesses instead of a
single verdict word.

Two verdicts come back from the tooltip pass, because two different things can be wrong:
``captured`` is about this mode (every target produced a label, every label produced ink in its PNG,
nothing cut by its own bounds and nothing mapped) and ``within_limit`` is about the panel (the string
Qt painted fits under ``params.HINT_LIMIT``).  A manifest reading ``captured: true`` with
``within_limit: false`` is the instrument working and reporting a breach, which is what it was
written for.

Usage
-----
    py -3.11 tools/arp_ui_shot.py --out cache/arp_ui_fix/shots_before ^
        --widths 300,360,420 --height 780 --full --rows

    py -3.11 tools/arp_ui_shot.py --out cache/arp_ui_fix/shots_after ^
        --widths 300,360,420 --height 780 --full --rows --popups --tooltips

The second line is what a restyle run looks like: identical switches plus the combo lists and the
painted tooltips, so the two manifests differ only by what the panel did.

A probe script of your own
-------------------------
Prefer this tool: it already parks everything.  When a question needs a widget this tool does
not build, the script still may not map a window -- a frame stamped on the primary display
takes work away from whoever is sitting there.  Three lines from this module cover it::

    sys.path.insert(0, ROOT)                      # ROOT = the repository root
    from tools import arp_ui_shot as cap
    app = QtWidgets.QApplication([])
    cap.install_never_map(app)          # the net: nothing maps, even a bare widget.show()
    ...
    cap.show_on_secondary(QtGui, tab)   # or just tab.show(); the net arms it at Show time

``install_never_map`` is the one to remember for a hand-written script, because it does not
depend on remembering to park: it catches a show request on any unmapped-yet top level, arms
``WA_DontShowOnScreen`` there and then, and counts the catch.  ``--allow-map`` turns the net off
in this tool for the rare session that genuinely wants a live window to look at.

A script that hands its net to somebody else's ``QApplication`` -- a test hosting this harness
inside a tier, where the app is process-wide -- has to take it back off when it is done, because
a filter left on keeps arming every later suite's windows.  ``uninstall_never_map(app)`` is the
symmetric half: it removes the filter and returns the catch count.

Nothing under ``atreeviewer/`` is written to.  The panel is built with
``controller=None``, the documented "no session yet" state, which needs no GPU.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

#: Default panel widths to shoot, as a user drags the dock from cramped to generous.
DEFAULT_WIDTHS = "300,360,420"
#: Default capture height: tall enough that the vertical scrollbar is always engaged.
DEFAULT_HEIGHT = 780

#: One close-up per kind, and the file name it lands under.  ``direction`` is shorted to
#: ``dir`` so the names match the earlier hand-written review shots (row_dir.png).
KIND_TAGS = (
    ("bool", "bool"),
    ("float", "float"),
    ("count", "count"),
    ("mode", "mode"),
    ("color", "color"),
    ("direction", "dir"),
)
#: The close-up upscale factor: 2x keeps an 11 px arrow readable without the softening a
#: larger smooth pass would invent.
ROW_ZOOM = 2
#: The controls a restyle may move around; each is looked up defensively by attribute name,
#: so a renamed or removed control costs a SKIP line instead of a traceback.
ROW_CONTROLS = ("name_label", "check", "slider", "spin", "combo", "swatch", "reset")
#: Kinds whose list is worth an open-popup shot: the two a QComboBox answers with.
POPUP_KINDS = (("count", "count"), ("mode", "mode"))
#: How many event-loop turns a fresh top-level needs before its layout is final.
PUMP_SHOW = 14
PUMP_SETTLE = 3
PUMP_ADJUST = 4
PUMP_POPUP = 8
#: File prefix of the tooltip pass, whose one PNG per row is ``tip_<row>.png``.
TIP_PREFIX = "tip_"
#: Qt's tooltip label class.  Private, so the live one is found by walking ``allWidgets()`` for
#: this name rather than by an import that would break on the next PySide6 patch release.
TIP_CLASS = "QTipLabel"
#: Turns ``QToolTip.showText`` needs before the label exists and has been laid out, and turns
#: spent dismissing the previous one so a measurement never reads a stale label back.
PUMP_TIP_SHOW = 8
PUMP_TIP_HIDE = 3
#: The synthetic hover point inside the control: near its left edge, near its bottom, which is
#: where Qt itself would drop the label, so the anchor is not an invention of this pass.
TIP_ANCHOR_X = 4
TIP_ANCHOR_Y = 2
#: How far a sampled pixel must sit from the label's own corner colour to count as ink.  A glyph
#: is far darker (or far lighter) than this against either theme; an unpainted label is nowhere.
TIP_INK_DELTA = 48
#: Samples per axis when a grab is scanned for ink -- a tooltip strip is short, and a grid this
#: coarse still crosses every glyph in an 80-character line.
TIP_INK_GRID = 96
#: Global offset from the parked screen's origin.  A left-hand secondary has a negative x, and
#: a window at exactly that origin loses its title bar off the top on some drivers, so the
#: capture is dropped in by a margin instead of sitting flush on the corner.
PARK_MARGIN = 24


def parse_widths(text):
    """``"300,360, 420"`` -> ``[300, 360, 420]``; a bad entry is dropped with a line."""
    out = []
    for chunk in str(text).replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            value = int(chunk)
        except ValueError:
            print("SKIP ignored bad width '%s'" % chunk)
            continue
        if value >= 40:
            out.append(value)
        else:
            print("SKIP ignored absurd width %d" % value)
    return out or [360]


def parse_rows(text):
    """``"shadow.mode, light.dir"`` -> ``["shadow.mode", "light.dir"]``, order kept.

    Row keys carry dots, so a comma list needs no more than a split; blanks are dropped because a
    trailing comma in a shell is easier to type than it is to notice.
    """
    out = []
    for chunk in str(text).replace(";", ",").split(","):
        chunk = chunk.strip()
        if chunk and chunk not in out:
            out.append(chunk)
    return out


def tip_rows_default():
    """The kinds the tooltip pass covers when no rows are named: one per control shape.

    Asked of the panel rather than written as six keys, because which row is "the first float" is a
    property of the table -- naming keys here would quietly keep shooting the same six after the
    panel gains a shape, and the point of the default set is that every shape is on file.
    """
    return [kind for kind, _tag in KIND_TAGS]


def pyside_version():
    try:
        import PySide6
        return str(getattr(PySide6, "__version__", ""))
    except Exception:
        return ""


def _capture_screen(QtGui):
    """The screen a capture belongs on, with the note that says which one it actually was.

    Any secondary beats the primary; with a single screen there is nowhere to put the window,
    so the note says ``primary`` and the caller decides whether that is acceptable -- it
    usually is, because the geometry being measured does not depend on the monitor.
    """
    screens = list(QtGui.QGuiApplication.screens())
    primary = QtGui.QGuiApplication.primaryScreen()
    others = [s for s in screens if s is not primary]
    chosen = others[0] if others else primary
    if chosen is None:
        return None, "none"
    if others:
        return chosen, "secondary %s" % (chosen.name() or "?")
    return chosen, "primary %s (no secondary screen)" % (chosen.name() or "?")


def park_on_secondary(QtGui, widget):
    """Move a shown top-level onto the capture screen; return ``"secondary NAME"``.

    The half that applies after a window already exists.  Prefer ``show_on_secondary``: Qt
    maps a fresh top-level on the primary screen the moment ``show()`` runs, so parking after
    the fact relocates the flash instead of preventing it.  This remains for a script that has
    already called ``show()`` and for the harness's own re-assertion.
    """
    from PySide6 import QtCore

    chosen, note = _capture_screen(QtGui)
    if chosen is None:
        return note
    geo = chosen.geometry()
    # Parked at the screen's own origin plus a margin.  A left-hand secondary has a negative
    # x and Qt honours that, so the origin is not clamped to zero; the margin keeps the title
    # bar inside the screen, which a flush corner does not on every driver.
    widget.move(int(geo.x()) + PARK_MARGIN, int(geo.y()) + PARK_MARGIN)
    widget.setAttribute(QtCore.Qt.WA_DontShowOnScreen, True)
    handle = widget.windowHandle()
    if handle is not None:
        handle.setScreen(chosen)
    return note


def show_on_secondary(QtGui, widget, turns=PUMP_SHOW):
    """Show a capture window that never appears on any monitor, and say who owns it.

    Rule 10.114 of ``docs/CONTRACT.md`` exists because a window flashing over the primary
    display takes work away from the person whose panel is being measured.  Moving a window
    after ``show()`` does not stop that: Qt creates and maps the native window at its default
    position first, so every capture used to stamp one frame onto the main screen.  Arming
    ``WA_DontShowOnScreen`` before ``show()`` is what actually removes it -- Qt still creates
    the platform window, runs the layout and builds a backing store, so ``isVisible()`` stays
    true and the panel gets the geometry a visible panel would have, while the platform window
    reports itself unmapped and nothing is drawn anywhere.

    The platform window is then pointed at the capture screen, because that is where its device
    pixel ratio comes from: this machine's primary is DPR 1.75 and its secondary 1.0, so a
    run that skipped this step would silently grab at the wrong density and hand back numbers
    that are 1.75x away from every other run.  The note names the screen for the manifest.
    """
    from PySide6 import QtCore

    chosen, note = _capture_screen(QtGui)
    if chosen is not None:
        widget.setAttribute(QtCore.Qt.WA_DontShowOnScreen, True)
        geo = chosen.geometry()
        widget.move(int(geo.x()) + PARK_MARGIN, int(geo.y()) + PARK_MARGIN)
    widget.show()
    app = QtGui.QGuiApplication.instance()
    for _ in range(int(turns)):
        app.processEvents()
    if chosen is not None:
        handle = widget.windowHandle()
        if handle is not None:
            handle.setScreen(chosen)
            for _ in range(4):
                app.processEvents()
    return note


def install_never_map(app):
    """Refuse, process-wide, any top-level that tries to map on a screen; return the guard.

    A hand-written probe cannot be trusted to park every window it makes -- and a probe that
    forgets once steals a frame of the main screen from whoever is working there, which is the
    complaint rule 10.114 exists to stop.  This filter is the backstop: it sits on the
    application, watches for a show request on a window that has not been armed with
    ``WA_DontShowOnScreen``, arms it there and then, and counts the catch so the caller can
    report that the net was needed at all.  ``guard.caught`` staying at zero is the interesting
    number -- it says every window in the process was armed by hand before ``show()``.

    Call it directly after creating the ``QApplication``, before building any widget.  It lives
    in ``tools/`` rather than in the package on purpose: the shipped app must keep mapping its
    own windows, only measurement processes are not allowed to.

    Idempotent, because the ``QApplication`` is process-wide: a second call returns the net that is
    already on.  That is not a convenience -- Qt keeps only a raw pointer to an installed filter, so
    a second guard replacing the attribute that owns the first would leave a collected receiver
    behind and crash the next ``show()`` instead of protecting it.
    """
    from PySide6 import QtCore, QtWidgets

    existing = getattr(app, "_arp_never_map_guard", None)
    if existing is not None:
        return existing

    class _Guard(QtCore.QObject):
        def __init__(self):
            super().__init__()
            self.caught = 0

        def eventFilter(self, obj, event):
            if event.type() != QtCore.QEvent.Show:
                return False
            widget = obj if isinstance(obj, QtWidgets.QWidget) else None
            if widget is None or widget.isWindow():
                window = widget
            else:
                window = widget.window()
            if window is None or window.testAttribute(QtCore.Qt.WA_DontShowOnScreen):
                return False
            window.setAttribute(QtCore.Qt.WA_DontShowOnScreen, True)
            self.caught += 1
            return False

    guard = _Guard()
    app.installEventFilter(guard)
    # The application holds a raw pointer; without a Python owner the filter is collected and
    # Qt leaves a dangling receiver, which crashes later show calls instead of protecting them.
    app._arp_never_map_guard = guard
    return guard


def uninstall_never_map(app):
    """Take the never-map net off ``app`` and return how many windows it had caught (0 if none).

    A tool process is about to exit, so it never needs this.  Anything that hosts the harness
    inside a longer-lived process does: the filter sits on the shared ``QApplication`` and keeps
    arming ``WA_DontShowOnScreen`` on every top level that follows, which is correct for a
    measurement run and wrong as a gift to whoever runs next.  Removing it is also what makes the
    catch count readable -- a fresh net counts this run's windows and nobody else's.
    """
    guard = getattr(app, "_arp_never_map_guard", None)
    if guard is None:
        return 0
    caught = int(getattr(guard, "caught", 0))
    try:
        app.removeEventFilter(guard)
    except RuntimeError:
        pass
    try:
        del app._arp_never_map_guard
    except AttributeError:
        pass
    return caught


def find_tip_label(app, wanted=None):
    """The live ``QTipLabel`` of this process, or ``None``; optionally the one saying ``wanted``.

    ``QTipLabel`` is private, so there is nothing to import: it is found by walking the
    application's widget list for that class name.  Visibility cannot be the filter, because the net
    arms the label *during* its ``Show`` request, which leaves ``isVisible()`` false -- measured on
    this desktop as ``isVisible() False``, ``windowHandle() None``, and a ``grab()`` of 805x32
    carrying the sentence.  So the walk keys on the class name and the text, prefers a label that
    reports itself visible only as a tie-break, and the caller reads the geometry off the label it
    got.
    """
    from PySide6 import QtWidgets

    if app is None:
        return None
    found = []
    for widget in app.allWidgets():
        try:
            if widget.metaObject().className() != TIP_CLASS:
                continue
            if not str(widget.text() or ""):
                continue
        except RuntimeError:
            continue
        found.append(widget)
    if wanted is not None:
        exact = [w for w in found if str(w.text()) == str(wanted)]
        if exact:
            found = exact
    try:
        visible = [w for w in found if w.isVisible()]
    except RuntimeError:
        visible = []
    for pool in (visible, found):
        if pool:
            return pool[-1]
    return None


def mapped_toplevel_windows(app):
    """``(total, visible, hidden)`` platform windows this process has, straight off the windowing system.

    The measurement that answers "did painting a tooltip put a window on a screen?" without trusting
    any widget's opinion of itself: ``topLevelWindows()`` is the list the platform layer holds, and a
    window that is on a monitor reports ``isVisible()`` true there.  A guarded capture run has to
    return ``visible == 0`` while it paints.
    """
    from PySide6 import QtGui

    try:
        listed = list(QtGui.QGuiApplication.topLevelWindows())
    except Exception:
        return (None, None, None)
    visible = 0
    for window in listed:
        try:
            if bool(window.isVisible()):
                visible += 1
        except RuntimeError:
            continue
    return (len(listed), visible, len(listed) - visible)


def install_show_witness(app):
    """Watch every ``Show`` request and record what the platform window looked like at that instant.

    The never-map net is a claim about a moment -- it arms a window during its ``Show`` request --
    so the question a reviewer asks, "was it already mapped before that?", can only be answered by a
    filter that runs *before* the net.  Qt walks installed filters in reverse installation order, so
    installing this one after ``install_never_map`` puts it first.  Nothing is changed here: each
    request gets its class, whether a platform window existed, and whether that window said it was
    visible.

    Idempotent the way ``install_never_map`` is, because the ``QApplication`` is process-wide: a
    second call returns the witness already on instead of stacking a second filter -- a pile that
    would record every ``Show`` twice and that ``uninstall_show_witness``, which takes off the one
    filter the attribute owns, could never strip back down to none.
    """
    from PySide6 import QtCore, QtWidgets

    existing = getattr(app, "_arp_show_witness", None)
    if existing is not None:
        return existing

    class _Witness(QtCore.QObject):
        def __init__(self):
            super().__init__()
            self.rows = []

        def eventFilter(self, obj, event):
            if event.type() != QtCore.QEvent.Show:
                return False
            try:
                if not isinstance(obj, QtWidgets.QWidget) or not obj.isWindow():
                    return False
                handle = obj.windowHandle()
                self.rows.append({
                    "class": str(obj.metaObject().className()),
                    "has_handle": handle is not None,
                    "mapped": bool(handle.isVisible()) if handle is not None else False,
                    "visibility": str(handle.visibility()) if handle is not None else None,
                })
            except RuntimeError:
                return False
            return False

    witness = _Witness()
    app.installEventFilter(witness)
    app._arp_show_witness = witness
    return witness


def uninstall_show_witness(app):
    """Take the witness off ``app`` and return the rows it recorded; symmetric with its installer."""
    witness = getattr(app, "_arp_show_witness", None)
    if witness is None:
        return []
    rows = list(witness.rows)
    try:
        app.removeEventFilter(witness)
    except RuntimeError:
        pass
    try:
        del app._arp_show_witness
    except AttributeError:
        pass
    return rows


def tip_slug(key):
    """A row key as a file stem: ``shadow.mode`` -> ``shadow_mode``.

    Row keys carry dots, and a dotted name inside a file name is a second extension that image
    viewers, ``git status`` and every shell glob in the fleet read as something else.
    """
    return "".join(ch if ch.isalnum() else "_" for ch in str(key)).strip("_") or "row"


class Harness(object):
    """One process, one QApplication, the same panel at several widths."""

    def __init__(self, args, argv=None):
        self.args = args
        self.argv = list(argv if argv is not None else sys.argv[1:])
        self.skips = []
        #: Whether the capture window was actually mapped; rule 10.114 wants this False.
        self.mapped = None
        self.screen_note = None
        #: Application event filter that refuses to map anything; None with --allow-map.
        self.guard = None
        #: The ``Show``-request log of the witness filter, live during a tooltip pass only.
        self.tip_shows = []
        self.files = []
        self.app = None
        self.qss = ""
        self.palette = None
        self._import_qt()
        self._start_app()

    # ------------------------------------------------------------ environment
    def _import_qt(self):
        """Force the platform plugin, put the repo on ``sys.path``, then import Qt.

        The variable has to be written before ``QApplication`` exists: after that Qt has
        already chosen its plugin and the assignment is decoration.  Decoration with a cost,
        though -- a tier run hosts this harness inside an app the runner already fixed to
        ``offscreen``, and overwriting the variable there leaves ``windows`` behind for every
        later suite's first ``QApplication``, which is the exact disaster contract 10.114 writes
        the runner's hard write to prevent.  So the write happens only when this process has no
        app yet, which is the only case where it can still choose a plugin, and the manifest
        records which case ran.
        """
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if root not in sys.path:
            sys.path.insert(0, root)
        self.platform_applied = True
        try:
            preexisting = self._app_instance()
        except Exception:
            preexisting = None
        if preexisting is None:
            os.environ["QT_QPA_PLATFORM"] = self.args.platform
        else:
            self.platform_applied = False
        from PySide6 import QtCore, QtGui, QtWidgets
        from PySide6.QtCore import Qt
        from atreeviewer.ui import advanced_render as ar_module
        from atreeviewer.ui import theme
        self.QtCore = QtCore
        self.QtGui = QtGui
        self.QtWidgets = QtWidgets
        self.Qt = Qt
        self.theme = theme
        self.advanced_render = ar_module
        self.AdvancedRenderTab = ar_module.AdvancedRenderTab
        self.row_object_name = ar_module.row_object_name
        self.row_label_w = int(getattr(ar_module, "ROW_LABEL_W", 0))

    def _app_instance(self):
        """The application this process already has, or ``None``.

        Asking costs nothing: loading the binding does not pick a platform plugin, constructing
        the application does, so this is safe to call before ``QT_QPA_PLATFORM`` is written.
        """
        try:
            from PySide6 import QtWidgets
        except Exception:
            return None
        return QtWidgets.QApplication.instance()

    def _start_app(self):
        """The shipped boot sequence: application, then sheet, then palette."""
        self.app = self.QtWidgets.QApplication.instance() or self.QtWidgets.QApplication([])
        self.app.setApplicationName("ATreeViewer")
        # The net goes on before any widget exists, so a row that forgets to be parked cannot
        # reach the primary screen; --allow-map is the escape hatch for a deliberate live window.
        if not getattr(self.args, "allow_map", False):
            self.guard = install_never_map(self.app)
        # apply_theme already calls apply_palette; both are named so the harness spells out
        # what atreeviewer.app.install_theme(app) does in one line.  The sheet is what sets
        # font-family and font-size, which is what every width number below depends on.
        self.qss = self.theme.apply_theme(self.app)
        self.palette = self.theme.apply_palette(self.app)

    def release(self):
        """Dismiss any tooltip this process opened and take the net off the shared app.

        A tool process exits straight after its manifest, so this is a formality there.  A test
        that hosts the harness inside a tier needs it: without it the net stays on the application
        and arms every later suite's windows, and a live ``QTipLabel`` stays in the widget list
        where the next suite's ``find_tip_label`` would find it.
        """
        try:
            self.QtWidgets.QToolTip.hideText()
        except Exception:
            pass
        if self.app is None:
            return None
        uninstall_show_witness(self.app)
        self.tip_shows = []
        return uninstall_never_map(self.app)

    # ------------------------------------------------------------ plumbing
    def skip(self, what, exc=None):
        """Report something missing and keep going -- no capture is worth a traceback."""
        line = "SKIP %s" % what
        if exc is not None:
            line += " (%s: %s)" % (type(exc).__name__, exc)
        self.skips.append(line)
        print(line)

    def pump(self, count=PUMP_SETTLE):
        for _ in range(int(count)):
            self.app.processEvents()

    def park(self, widget):
        """Move a top-level onto the capture screen and record what it landed on.

        Idempotent, and safe before or after ``show()`` -- a fresh top-level should go through
        ``show_parked`` instead, because the attribute that keeps a window unmapped has to be
        set before Qt creates the native window.  The search itself lives in module-level
        ``park_on_secondary`` so a throwaway script parks identically.
        """
        try:
            note = park_on_secondary(self.QtGui, widget)
            if widget.isVisible():
                self.pump(PUMP_SHOW)
            handle = widget.windowHandle()
            self.mapped = bool(handle.isVisible()) if handle is not None else None
            self.screen_note = note
            return note
        except Exception as exc:
            self.skip("park on secondary", exc)
            return "unknown"

    def show_parked(self, widget):
        """Show a capture window the only way rule 10.114 allows: never mapped on a screen.

        Parking after ``show()`` moves the window but does not unmap it -- Qt builds the native
        window at its default position on the primary screen the instant ``show()`` runs, so
        every capture used to stamp one frame onto the desk it was meant to avoid.  Setting
        ``WA_DontShowOnScreen`` before the window exists removes the flash instead: the widget
        still becomes visible as far as Qt is concerned, so its layout runs and the grab is the
        real panel, while the platform window maps nowhere.
        """
        try:
            widget.setAttribute(self.QtCore.Qt.WA_DontShowOnScreen, True)
        except Exception as exc:
            self.skip("keep the capture window unmapped", exc)
        widget.show()
        return self.park(widget)

    def clear_focus(self, tab):
        """Drop the focus ring so two runs of one layout save the same pixels.

        A shown top-level takes keyboard focus and the style paints a rect wherever that
        lands; which widget holds it depends on activation order, not on the layout.
        """
        try:
            focused = tab.focusWidget() or self.app.focusWidget()
            if focused is not None:
                focused.clearFocus()
                return str(focused.objectName() or focused.metaObject().className())
        except Exception as exc:
            self.skip("focus clear", exc)
        return None

    def to_logical(self, pix):
        """Return ``pix`` rescaled to device-independent pixels (identity with --raw-dpr)."""
        ratio = float(pix.devicePixelRatio()) or 1.0
        if self.args.raw_dpr or abs(ratio - 1.0) < 1e-6:
            return pix
        width = max(1, int(round(pix.width() / ratio)))
        height = max(1, int(round(pix.height() / ratio)))
        out = self.QtGui.QPixmap(width, height)
        out.setDevicePixelRatio(1.0)
        painter = self.QtGui.QPainter(out)
        painter.setRenderHint(self.QtGui.QPainter.SmoothPixmapTransform, True)
        painter.drawPixmap(out.rect(), pix, pix.rect())
        painter.end()
        return out

    def zoom(self, pix, factor):
        """Nearest neighbour zoom for a close-up: faithful pixels, no invented ones."""
        if factor <= 1:
            return pix
        out = pix.scaled(int(pix.width()) * factor, int(pix.height()) * factor,
                         self.Qt.IgnoreAspectRatio, self.Qt.FastTransformation)
        out.setDevicePixelRatio(1.0)
        return out

    def save(self, pix, name, grabbed=None, **extra):
        """Write one grab under the output directory and describe it for the manifest.

        ``grabbed`` is the pixmap exactly as ``QWidget.grab()`` returned it, so the record
        keeps both truths: the device pixels Qt filled and the logical size the panel has.
        """
        path = os.path.join(self.args.out, name)
        try:
            wrote = bool(pix.save(path, "PNG"))
        except Exception as exc:
            self.skip("save %s" % name, exc)
            return None
        if not wrote:
            self.skip("save %s (Qt refused the write)" % name)
            return None
        source = grabbed if grabbed is not None else pix
        ratio = float(source.devicePixelRatio()) or 1.0
        grabbed_px = [int(source.width()), int(source.height())]
        info = {
            "file": os.path.abspath(path),
            "grabbed_px": grabbed_px,
            "device_pixel_ratio": round(ratio, 4),
            "logical_px": [int(round(grabbed_px[0] / ratio)),
                           int(round(grabbed_px[1] / ratio))],
            "saved_px": [int(pix.width()), int(pix.height())],
            "normalised_to_logical": bool(grabbed is not None and not self.args.raw_dpr),
        }
        info.update(extra)
        self.files.append(info["file"])
        print("saved %-18s grabbed %4dx%-4d  saved %4dx%-4d  dpr %s" % (
            name, grabbed_px[0], grabbed_px[1],
            info["saved_px"][0], info["saved_px"][1], info["device_pixel_ratio"]))
        return info

    def shoot(self, widget, name, zoom=1, **extra):
        """grab -> normalise to logical -> optional zoom -> save, sizes recorded."""
        if widget is None:
            self.skip("no widget to grab for %s" % name)
            return None
        try:
            grabbed = widget.grab()
        except Exception as exc:
            self.skip("grab for %s" % name, exc)
            return None
        pix = self.to_logical(grabbed)
        if zoom > 1:
            pix = self.zoom(pix, zoom)
        return self.save(pix, name, grabbed=grabbed, zoom=int(zoom), **extra)

    # ------------------------------------------------------------ measurement
    def row_entry(self, row, host, panel_width, viewport_width):
        """Everything one row's geometry says, keyed by its object name."""
        entry = {
            "object_name": str(host.objectName() or ""),
            "key": str(getattr(row, "name", "") or ""),
            "kind": str(getattr(getattr(row, "spec", None), "kind", "") or ""),
            "demand": 0,
            "hint": 0,
            "width": 0,
            "x": 0,
            "right": 0,
            "row_height": 0,
            "visible": False,
            "inert": "",
            "quiet": "",
            "fits": False,
            "fits_viewport": False,
            "overflow_px": 0,
            "clipped_right": False,
            "controls": [],
        }
        try:
            entry["demand"] = int(host.minimumSizeHint().width())
            entry["hint"] = int(host.sizeHint().width())
            entry["width"] = int(host.width())
            entry["x"] = int(host.x())
            entry["row_height"] = int(host.height())
        except Exception as exc:
            self.skip("sizes of %s" % entry["object_name"], exc)
        try:
            entry["visible"] = bool(host.isVisible())
        except Exception:
            pass
        # A row inside a collapsed section is hidden, and a hidden widget keeps a valid
        # minimumSizeHint while its geometry reads zero.  So the demand stays honest for the
        # fit claims and the positional claims -- which need a real x and width -- are only
        # made for a row the layout actually placed.  Without this a folded section reports
        # fifty rows of width zero and the overflow table becomes a lie in the safe direction.
        entry["laid_out"] = entry["visible"]
        try:
            entry["inert"] = str(host.property("arpInert") or "")
            entry["quiet"] = str(host.property("arpQuiet") or "")
        except Exception:
            pass
        entry["right"] = entry["x"] + entry["width"]
        entry["fits"] = entry["demand"] <= int(panel_width)
        entry["fits_viewport"] = entry["demand"] <= int(viewport_width)
        entry["overflow_px"] = max(0, entry["demand"] - int(viewport_width))
        # Rows start at x=0 of the body and the horizontal scrollbar is off, so the body's
        # own overhang past the viewport is what cuts a row's right hand side.
        entry["clipped_right"] = bool(entry["laid_out"] and
                                      entry["right"] > int(viewport_width))
        for control in ROW_CONTROLS:
            self._control(entry, getattr(row, control, None), control)
        for index, widget in enumerate(list(getattr(row, "axes", None) or [])[:3]):
            self._control(entry, widget, "axis%d" % index)
        return entry

    def _control(self, entry, widget, label):
        """Append one control's box, or stay quiet when this row has no such control."""
        if widget is None:
            return
        try:
            entry["controls"].append({
                "slot": label,
                "class": str(widget.metaObject().className()),
                "object_name": str(widget.objectName() or ""),
                "width": int(widget.width()),
                "demand": int(widget.minimumSizeHint().width()),
                "hint": int(widget.sizeHint().width()),
                "x": int(widget.x()),
                "squeezed": int(widget.width()) < int(widget.minimumSizeHint().width()),
            })
        except Exception as exc:
            self.skip("control %s of %s" % (label, entry["object_name"]), exc)

    def measure_rows(self, tab, panel_width, viewport_width):
        """Row entries for every parameter the panel built, keyed by object name."""
        out = {}
        rows = getattr(tab, "_rows", None) or {}
        order = getattr(tab, "_order", None) or list(rows.keys())
        if not rows:
            self.skip("the panel exposes no _rows at width %d" % panel_width)
        for key in order:
            row = rows.get(key)
            if row is None:
                self.skip("row object for key '%s' is absent" % key)
                continue
            host = getattr(row, "host", None)
            if host is None:
                self.skip("row '%s' has no host widget" % key)
                continue
            try:
                out[str(host.objectName())] = self.row_entry(
                    row, host, panel_width, viewport_width)
            except Exception as exc:
                self.skip("measurement of '%s'" % key, exc)
        if not out:
            self.skip("no rows measurable at width %d" % panel_width)
        return out

    def overflow_summary(self, rows, panel_width, viewport_width):
        """The block a fix is judged on: how many rows ask for more than they get."""
        if not rows:
            return {"rows": 0, "fits_all": None, "fits_viewport_all": None,
                    "widest_demands": [], "squeezed_controls": [],
                    "name_labels_clipped": [], "clipped_right": [],
                    "over_panel_names": [], "over_viewport_names": [],
                    "panel_width": int(panel_width),
                    "viewport_width": int(viewport_width)}
        worst = max(rows.values(), key=lambda r: r["demand"])
        over_panel = sorted(n for n, r in rows.items() if not r["fits"])
        over_view = sorted(n for n, r in rows.items() if not r["fits_viewport"])
        hidden = sorted(n for n, r in rows.items() if not r["laid_out"])
        return {
            "rows": len(rows),
            "rows_hidden": len(hidden),
            "hidden_names": hidden,
            "panel_width": int(panel_width),
            "viewport_width": int(viewport_width),
            "max_demand": int(worst["demand"]),
            "worst_row": worst["object_name"],
            "worst_key": worst["key"],
            "worst_kind": worst["kind"],
            "rows_over_panel": len(over_panel),
            "rows_over_viewport": len(over_view),
            "over_panel_names": over_panel,
            "over_viewport_names": over_view,
            "fits_all": not over_panel,
            "fits_viewport_all": not over_view,
            "clipped_right": sorted(n for n, r in rows.items() if r["clipped_right"]),
            "squeezed_controls": sorted(set(
                "%s.%s" % (r["object_name"], c["slot"])
                for r in rows.values() for c in r["controls"] if c["squeezed"])),
            # A name column is setFixedWidth, so "squeezed" there means the words themselves
            # want more than the column gives -- the row's label is cut, not just its controls.
            "name_labels_clipped": sorted(set(
                r["key"] for r in rows.values()
                for c in r["controls"] if c["slot"] == "name_label" and c["squeezed"])),
            "widest_demands": [
                {"row": r["object_name"], "key": r["key"], "kind": r["kind"],
                 "demand": r["demand"], "given": r["width"], "fits": r["fits_viewport"]}
                for r in sorted(rows.values(), key=lambda r: -r["demand"])[:8]],
        }

    # ------------------------------------------------------------ captures
    def shoot_width(self, width, height, want_full, want_rows, want_popups, middle_width,
                    want_tooltips=False, tip_rows=()):
        """One panel at one width: the visible view, the whole body, and the numbers."""
        run = {"width": int(width), "height": int(height), "images": {}, "rows": {}}
        tab = None
        try:
            tab = self.AdvancedRenderTab(controller=None)
        except Exception as exc:
            self.skip("AdvancedRenderTab would not build at width %d" % width, exc)
            run["error"] = "build failed"
            return run, {}
        try:
            tab.resize(int(width), int(height))
            run["screen"] = self.show_parked(tab)
            run["mapped"] = self.mapped
            self.pump(PUMP_SHOW)
            dpr = float(tab.devicePixelRatio()) or 1.0
            run["device_pixel_ratio"] = round(dpr, 4)
            run["cleared_focus"] = self.clear_focus(tab)
            self.pump(PUMP_SETTLE)

            viewport_width = int(tab.scroll.viewport().width())
            run["viewport_width"] = viewport_width
            run["tab"] = self.tab_block(tab, viewport_width)
            run["images"]["view"] = self.shoot(
                tab, "view_w%d.png" % width, note="visible tab, clipped to (width, height)")
            # Measured before any adjustSize(): row.width() has to be the width the panel
            # gave the row as shown, not the one a manual resize would have given it.
            run["rows"] = self.measure_rows(tab, width, viewport_width)
            run["overflow"] = self.overflow_summary(run["rows"], width, viewport_width)
            run["body"] = self.shoot_body(tab, width, viewport_width)
            if want_popups and int(width) == int(middle_width):
                # Before the row close-ups: those call adjustSize() on individual rows, and a
                # combo popup sizes itself to its combo, so a later pass would shoot a list at
                # the row's natural width instead of the 441 px the panel actually hands it.
                run["images"].update(self.shoot_popups(tab, width))
            if want_tooltips and int(width) == int(middle_width):
                # Same reason as the popups, and the same before-and-after: the tooltip label is
                # anchored to a control's corner, so it has to be measured while the row still
                # has the width the panel gave it, not the width adjustSize() would choose.
                run["tooltips"] = self.shoot_tooltips(tab, width, list(tip_rows or ()))
            if want_rows and int(width) == int(middle_width):
                run["images"].update(self.shoot_rows(tab, width))
            if want_full:
                # Last, because this is the one pass that unmaps the window; everything above is
                # shot from the panel as it stands on screen.
                run["images"]["full"] = self.shoot_full(tab, width, height)
            return run, dict(run["images"])
        except Exception as exc:
            self.skip("capture at width %d" % width, exc)
            run["error"] = "%s: %s" % (type(exc).__name__, exc)
            return run, {}
        finally:
            # A pass that died halfway would leave Qt's label on the widget list, where the next
            # suite -- or the next width -- would read it as its own answer.
            try:
                self.QtWidgets.QToolTip.hideText()
            except Exception:
                pass
            if tab is not None:
                try:
                    tab.hide()
                    tab.deleteLater()
                except Exception as exc:
                    self.skip("teardown at width %d" % width, exc)

    def tab_block(self, tab, viewport_width):
        """The panel's own requested width, plus what the scroll area actually handed out."""
        block = {
            "size": self._size(tab.size()),
            "minimum_size_hint": self._size(tab.minimumSizeHint()),
            "size_hint": self._size(tab.sizeHint()),
            "viewport_size": self._size(tab.scroll.viewport().size()),
            "viewport_width": int(viewport_width),
            "vertical_scrollbar_width": int(tab.scroll.verticalScrollBar().sizeHint().width()),
            "vertical_scrollbar_visible": bool(tab.scroll.verticalScrollBar().isVisible()),
            "horizontal_scrollbar_policy": str(
                tab.scroll.horizontalScrollBarPolicy()).split(".")[-1],
            "horizontal_scrollbar_policy_off": bool(
                tab.scroll.horizontalScrollBarPolicy() == self.Qt.ScrollBarAlwaysOff),
        }
        layout = tab.layout()
        if layout is not None:
            margins = layout.contentsMargins()
            block["root_margins"] = [margins.left(), margins.top(), margins.right(),
                                     margins.bottom()]
            block["root_spacing"] = int(layout.spacing())
        return block

    def shoot_body(self, tab, width, viewport_width):
        """(b) the FULL unclipped body: ``tab.host.grab()`` after ``adjustSize()``."""
        if getattr(tab, "host", None) is None:
            self.skip("the panel has no host body at width %d" % width)
            return None
        tab.host.adjustSize()
        self.pump(PUMP_ADJUST)
        body = {
            "size": self._size(tab.host.size()),
            "size_hint": self._size(tab.host.sizeHint()),
            "minimum_size_hint": self._size(tab.host.minimumSizeHint()),
            "requested_minimum_width": int(tab.host.minimumSizeHint().width()),
            "size_hint_width": int(tab.host.sizeHint().width()),
            "overflows_viewport_px": int(tab.host.width()) - int(viewport_width),
        }
        body["image"] = self.shoot(
            tab.host, "body_w%d.png" % width,
            note="whole body after adjustSize(), nothing clipped in either direction")
        return body

    def shoot_full(self, tab, width, height):
        """--full: the whole scrollable body in one panel image, nothing clipped.

        Two things stand in the way and both are measured rather than assumed.
        ``QAbstractScrollArea.sizeHint`` is a fixed suggestion (~408 px here), not the content
        height, so the tab's own sizeHint leaves the shot exactly as tall as the view shot: the
        number that matters is the body's height plus the root margins.  And a *shown* top level
        cannot be made taller than the screen: asking Windows for 2584 px on a 1234 px desktop
        clamps the window to 1214 px and the shot silently loses half the panel.  Hiding the tab
        first releases that clamp -- ``QWidget.grab()`` renders the widget tree whether or not it
        is mapped -- so the shot is taken from an unmapped panel at its full height.
        """
        try:
            tab.host.adjustSize()
            self.pump(PUMP_ADJUST)
            body_h = int(tab.host.sizeHint().height())
            margins = tab.layout().contentsMargins()
            chrome = int(margins.top()) + int(margins.bottom())
            wanted = body_h + chrome + 2
            tab.hide()
            tab.resize(int(width), max(int(height), wanted))
            self.pump(8)
            info = self.shoot(tab, "full_w%d.png" % width,
                              note="whole scrollable body: tab unmapped and grown to %d px"
                                   % max(int(height), wanted))
            if info:
                info["tab_size"] = self._size(tab.size())
                info["body_height"] = int(tab.host.height())
                info["wanted_height"] = int(wanted)
                info["screen_clamp_relieved"] = bool(not tab.isVisible())
                info["taller_than_screen"] = bool(
                    tab.height() > int(tab.screen().geometry().height()))
            self.show_parked(tab)
            self.pump(PUMP_SETTLE)
            return info
        except Exception as exc:
            self.skip("full grab at width %d" % width, exc)
            return None

    def shoot_rows(self, tab, width):
        """One 2x close-up per parameter kind: the first row of that kind in table order."""
        closeups = {}
        rows = getattr(tab, "_rows", None) or {}
        order = getattr(tab, "_order", None) or list(rows.keys())
        by_kind = {}
        for key in order:
            row = rows.get(key)
            host = getattr(row, "host", None) if row is not None else None
            if host is None:
                continue
            kind = str(getattr(getattr(row, "spec", None), "kind", "") or "")
            by_kind.setdefault(kind, []).append((key, host))
        for kind, tag in KIND_TAGS:
            picks = by_kind.get(kind) or []
            if not picks:
                self.skip("no row of kind '%s' to shoot" % kind)
                continue
            key, host = picks[0]
            name = "row_%s.png" % tag
            try:
                host.adjustSize()
                self.pump(PUMP_SETTLE)
                self.clear_focus(tab)
                info = self.shoot(host, name, zoom=ROW_ZOOM, key=key, kind=kind,
                                  at_width=int(width),
                                  demand=int(host.minimumSizeHint().width()),
                                  note="%dx close-up of the first '%s' row" % (ROW_ZOOM, kind))
                if info:
                    closeups[name] = info
            except Exception as exc:
                self.skip("close-up of kind '%s' (%s)" % (kind, key), exc)
        return closeups

    def shoot_popups(self, tab, width):
        """--popups: the open list of one count row and one mode row.

        A combo's list is its own top level (``QComboBoxPrivateContainer``), so it is never
        inside ``tab.grab()``: no panel-level capture shows the list a user actually reads.
        The container is grabbed directly, which is the only way to see it without a screen
        shot -- and ``isVisible()`` is False for it here anyway, because nothing is driving
        the event loop beyond processEvents.
        """
        out = {}
        rows = getattr(tab, "_rows", None) or {}
        order = getattr(tab, "_order", None) or list(rows.keys())
        for kind, tag in POPUP_KINDS:
            key = None
            combo = None
            for name in order:
                row = rows.get(name)
                if row is None:
                    continue
                if str(getattr(getattr(row, "spec", None), "kind", "") or "") != kind:
                    continue
                if getattr(row, "combo", None) is None:
                    continue
                key = name
                combo = row.combo
                break
            if combo is None:
                self.skip("no openable combo of kind '%s' for the popup pass" % kind)
                continue
            try:
                combo.showPopup()
                self.pump(PUMP_POPUP)
                view = combo.view()
                top = view.window() if view is not None else None
                if top is None or top is combo:
                    self.skip("combo '%s' exposes no popup window" % key)
                    continue
                info = self.shoot(top, "popup_%s.png" % tag, key=key, kind=kind,
                                  at_width=int(width),
                                  note="open combo list, its own top-level window")
                if info:
                    info["combo_width"] = int(combo.width())
                    info["combo_demand"] = int(combo.minimumSizeHint().width())
                    info["popup_size"] = self._size(top.size())
                    try:
                        model = view.model()
                        info["items"] = int(model.rowCount()) if model is not None else 0
                        info["widest_item_hint"] = int(max(
                            [view.sizeHintForIndex(model.index(i, 0)).width()
                             for i in range(info["items"])] or [0]))
                    except Exception as exc:
                        self.skip("item metrics of '%s'" % key, exc)
                    out["popup_%s.png" % tag] = info
            except Exception as exc:
                self.skip("popup of kind '%s' (%s)" % (kind, key), exc)
            finally:
                try:
                    combo.hidePopup()
                    self.pump(PUMP_SETTLE)
                except Exception:
                    pass
        return out

    # ------------------------------------------------------------ tooltips
    def tip_limits(self):
        """The two ceilings a painted tooltip is judged against, read from the code that applies them.

        ``params.HINT_LIMIT`` is the rule the contract quotes; ``arp_strings.TIP_LIMIT`` is the
        default the sentence builder trims to.  They are the same 80 today and they are recorded
        separately on purpose: a run that shows one moving while the other sits still is a run
        where the ceiling stopped meaning one thing.
        """
        out = {}
        try:
            out["params.HINT_LIMIT"] = int(self.advanced_render.arp_params().HINT_LIMIT)
        except Exception as exc:
            self.skip("params.HINT_LIMIT", exc)
        try:
            from atreeviewer.ui import arp_strings
            out["arp_strings.TIP_LIMIT"] = int(arp_strings.TIP_LIMIT)
        except Exception as exc:
            self.skip("arp_strings.TIP_LIMIT", exc)
        return out

    def tip_targets(self, tab, wanted):
        """The rows the tooltip pass photographs: the names given, else one row of each kind.

        The default is the representative set the row close-ups already use, because a tooltip is a
        property of a control shape as much as of a parameter: a bool row, a float row, a count
        combo, a mode combo, a colour row and a direction row cover every way this panel can put a
        sentence in front of Qt.
        """
        rows = getattr(tab, "_rows", None) or {}
        order = getattr(tab, "_order", None) or list(rows.keys())
        picked = []
        if wanted:
            for name in wanted:
                row = rows.get(name)
                if row is None:
                    # The object name is the other handle a reviewer has on a row.
                    for key in order:
                        candidate = rows.get(key)
                        host = getattr(candidate, "host", None) if candidate is not None else None
                        if host is not None and str(host.objectName()) == name:
                            row = candidate
                            break
                if row is None:
                    self.skip("no panel row named '%s' for the tooltip pass" % name)
                    continue
                picked.append(row)
            return picked
        taken = set()
        for kind, _tag in KIND_TAGS:
            for key in order:
                row = rows.get(key)
                if row is None or id(row) in taken:
                    continue
                if str(getattr(getattr(row, "spec", None), "kind", "") or "") != kind:
                    continue
                taken.add(id(row))
                picked.append(row)
                break
            else:
                self.skip("no row of kind '%s' for the tooltip pass" % kind)
        return picked

    def tip_texts(self, host):
        """Every distinct tooltip the row's widgets hand Qt, longest first.

        Longest first because the ceiling under test counts characters: the widest sentence of a
        row is that row's worst case.  The others -- the reset button's promise, an axis field's
        prefix -- are built from the same base and are recorded as a count, not as separate PNGs.
        """
        out = []
        seen = set()
        if host is None:
            return out
        try:
            widgets = [host] + list(host.findChildren(self.QtWidgets.QWidget))
        except Exception as exc:
            self.skip("the controls of row '%s'" % host.objectName(), exc)
            return out
        for widget in widgets:
            try:
                text = str(widget.toolTip() or "")
            except Exception:
                continue
            if not text or text in seen:
                continue
            seen.add(text)
            out.append((widget, text))
        out.sort(key=lambda pair: (-len(pair[1]), pair[1]))
        return out

    def paint_tip(self, widget, text):
        """Ask Qt to paint ``text`` as ``widget``'s tooltip; return ``(label or None, show rows)``.

        ``QToolTip.showText`` is the door Qt's own hover timer calls, so what arrives is the real
        label: same class, same sheet, same metrics a user reads.  No mouse is moved and no window
        is asked for -- the net from ``install_never_map`` arms whatever top level the tooltip
        machinery tries to show, which is why the caller may still read ``mapped`` back as false.
        The second half of the return value is what that arming cost: one row per ``Show`` request
        the witness saw during this call, each carrying whether a platform window already reported
        itself visible when the request arrived.
        """
        try:
            self.QtWidgets.QToolTip.hideText()
        except Exception as exc:
            self.skip("dismiss the previous tooltip", exc)
        self.pump(PUMP_TIP_HIDE)
        if widget is None or not text:
            return None, []
        mark = len(self.tip_shows)
        where = widget.mapToGlobal(self.QtCore.QPoint(
            TIP_ANCHOR_X, max(1, int(widget.height()) - TIP_ANCHOR_Y)))
        self.QtWidgets.QToolTip.showText(where, text, widget)
        label = None
        for _ in range(max(1, PUMP_TIP_SHOW // 2)):
            self.app.processEvents()
            self.app.processEvents()
            label = find_tip_label(self.app, text)
            if label is not None:
                break
        return label, list(self.tip_shows[mark:])

    def tip_ink(self, path):
        """What is actually in a saved tooltip PNG: how much of it is not its own background.

        A file name is not evidence.  The claim a tooltip shot has to support is "these are painted
        glyphs", so the bytes on disk are re-read and sampled here: a label Qt never painted is one
        flat colour, a label with a sentence in it has ink spread across every column.
        """
        try:
            image = self.QtGui.QImage(path)
        except Exception as exc:
            self.skip("re-read %s for ink" % os.path.basename(path), exc)
            return {"sampled": 0, "ink_samples": 0, "ink_fraction": 0.0, "colours": 0,
                    "blank": True}
        width = int(image.width())
        height = int(image.height())
        if width < 2 or height < 2 or image.isNull():
            return {"sampled": 0, "ink_samples": 0, "ink_fraction": 0.0, "colours": 0,
                    "blank": True}
        image = image.convertToFormat(self.QtGui.QImage.Format.Format_ARGB32)
        base = int(image.pixel(1, height // 2))
        step_x = max(1, width // TIP_INK_GRID)
        step_y = max(1, height // TIP_INK_GRID)
        sampled = 0
        ink = 0
        colours = set()
        for y in range(0, height, step_y):
            for x in range(0, width, step_x):
                value = int(image.pixel(x, y))
                red = (value >> 16) & 0xFF
                green = (value >> 8) & 0xFF
                blue = value & 0xFF
                sampled += 1
                colours.add((red >> 3, green >> 3, blue >> 3))
                delta = max(abs(red - ((base >> 16) & 0xFF)),
                            abs(green - ((base >> 8) & 0xFF)),
                            abs(blue - (base & 0xFF)))
                if delta > TIP_INK_DELTA:
                    ink += 1
        fraction = (float(ink) / sampled) if sampled else 0.0
        return {"sampled": sampled, "ink_samples": ink, "ink_fraction": round(fraction, 4),
                "colours": len(colours), "blank": bool(ink == 0)}

    def shoot_tooltips(self, tab, width, wanted):
        """--tooltips: a PNG of the label Qt paints for each selected row, plus its measurements.

        Per row the manifest gets the string Qt rendered (not the one the panel handed it), how
        many characters that string is, the label's pixel size, and whether the label mapped on any
        screen.  ``widget.toolTip()`` alone would not be a screenshot: it is the input to the
        painter, and a ceiling that only holds in the input is a ceiling nobody has seen.
        """
        limits = self.tip_limits()
        limit = limits.get("params.HINT_LIMIT")
        # Installed after the net, which Qt walks in reverse, so this one runs first and records
        # the window as it stood when the request arrived rather than after it was armed.
        witness = install_show_witness(self.app)
        self.tip_shows = witness.rows
        caught = lambda: (int(self.guard.caught) if self.guard is not None else None)
        before = caught()
        block = {
            "limits": limits,
            "rows": [],
            "images": {},
            "targets": 0,
            "painted": 0,
            "unpainted": 0,
            "over_limit": 0,
            "cut_off": 0,
            "blank": 0,
            "mapped": 0,
            "show_requests": 0,
            "mapped_before_net": 0,
            "windows_seen": None,
            "windows_visible": None,
            "net_installed": self.guard is not None,
            "longest": None,
            "never_map_caught_before": before,
        }
        targets = self.tip_targets(tab, wanted or [])
        block["targets"] = len(targets)
        for row in targets:
            host = getattr(row, "host", None)
            key = str(getattr(row, "name", "") or (host.objectName() if host else "") or "")
            kind = str(getattr(getattr(row, "spec", None), "kind", "") or "")
            texts = self.tip_texts(host)
            if not texts:
                self.skip("row '%s' hands Qt no tooltip to paint" % key)
                continue
            widget, handed = texts[0]
            name = TIP_PREFIX + tip_slug(key) + ".png"
            entry = {"key": key, "kind": kind, "file": name,
                     "handed": handed, "handed_chars": len(handed),
                     "distinct_tips_in_row": len(texts),
                     "control": str(widget.metaObject().className())}
            label, shows = self.paint_tip(widget, handed)
            entry["guard_caught_at"] = caught()
            entry["show_requests"] = len(shows)
            entry["mapped_before_net"] = sum(1 for row_ in shows if row_["mapped"])
            entry["show_classes"] = sorted(set(row_["class"] for row_ in shows))
            block["show_requests"] += len(shows)
            block["mapped_before_net"] += entry["mapped_before_net"]
            if label is None:
                # An honest miss.  Nothing here degrades to reading ``widget.toolTip()`` back as if
                # it had been painted -- the point of the pass is the pixels, so a row whose label
                # Qt refused to build is counted unpainted and says which of the two happened.
                stray = find_tip_label(self.app)
                entry["painted"] = None
                entry["painted_chars"] = None
                entry["label_px"] = None
                entry["mapped"] = None
                entry["refused"] = ("Qt built no QTipLabel for this tooltip" if stray is None
                                    else "the live QTipLabel carries another string")
                if stray is not None:
                    entry["stray_label"] = str(stray.text())
                block["unpainted"] += 1
                block["rows"].append(entry)
                continue
            painted = str(label.text() or "")
            size = label.size()
            handle = label.windowHandle()
            # The window count is taken while the label is live: it is the platform layer's own
            # list, so a tooltip that had mapped anywhere would show up here as a visible window.
            total, visible, _hidden = mapped_toplevel_windows(self.app)
            block["windows_seen"] = total
            block["windows_visible"] = visible
            metrics = self.QtGui.QFontMetricsF(label.font())
            box = metrics.boundingRect(painted)
            try:
                inner = int(label.contentsRect().width()) - 2 * int(label.indent())
            except Exception:
                inner = int(label.contentsRect().width())
            text_width = int(round(box.width()))
            fields = {
                "painted": painted,
                "painted_chars": len(painted),
                "painted_is_handed": painted == handed,
                "label_px": [int(size.width()), int(size.height())],
                "label_visible": bool(label.isVisible()),
                "label_dpr": round(float(label.devicePixelRatio()) or 1.0, 4),
                # A label armed mid-Show has no platform window at all, which is the strongest
                # possible answer to "did it map": there is nothing to map.  ``handle`` is kept
                # separate from ``mapped`` so a reader can tell the two apart.
                "has_handle": handle is not None,
                "mapped": (bool(handle.isVisible()) if handle is not None else False),
                "handle_screen": (str(handle.screen().name()) if handle is not None
                                  and handle.screen() is not None else None),
                "armed_dont_show_on_screen": bool(
                    label.testAttribute(self.QtCore.Qt.WA_DontShowOnScreen)),
                "windows_visible_at_grab": visible,
                "text_px": [text_width, int(round(box.height()))],
                "inner_px": max(0, inner),
                "word_wrap": bool(label.wordWrap()),
                "text_cut": bool(label.wordWrap() is False and text_width > inner + 1),
                "over_limit": bool(limit is not None and len(painted) > int(limit)),
                "label_wider_than_text": bool(size.width() >= text_width),
            }
            entry.update(fields)
            info = self.shoot(label, name, key=key, kind=kind, at_width=int(width),
                              note="painted tooltip label of row '%s' (%s)" % (key, kind),
                              **fields)
            entry["guard_caught_at"] = caught()
            if info is None:
                entry["refused"] = "the label grab or the PNG write failed"
                block["unpainted"] += 1
                block["rows"].append(entry)
                continue
            ink = self.tip_ink(info["file"])
            info.update(ink)
            entry.update(ink)
            entry["saved_px"] = info["saved_px"]
            entry["grabbed_px"] = info["grabbed_px"]
            block["images"][name] = info
            block["rows"].append(entry)
            block["painted"] += 1
            block["over_limit"] += 1 if fields["over_limit"] else 0
            block["cut_off"] += 1 if fields["text_cut"] else 0
            block["blank"] += 1 if ink["blank"] else 0
            block["mapped"] += 1 if fields["mapped"] else 0
            best = block["longest"]
            if best is None or entry["painted_chars"] > best["painted_chars"]:
                block["longest"] = {"key": key, "painted_chars": entry["painted_chars"],
                                    "label_px": fields["label_px"], "painted": painted}
        after = caught()
        block["never_map_caught_after"] = after
        block["never_map_caught_added"] = (after - before) if (after is not None
                                                               and before is not None) else None
        block["net_trips_per_tip"] = (
            round(float(block["never_map_caught_added"]) / block["painted"], 3)
            if (block["never_map_caught_added"] is not None and block["painted"]) else None)
        try:
            self.QtWidgets.QToolTip.hideText()
        except Exception:
            pass
        self.pump(PUMP_TIP_HIDE)
        uninstall_show_witness(self.app)
        self.tip_shows = []
        # Two verdicts, because two things can go wrong.  ``captured`` is about this mode: every
        # target got a label, every label got ink, nothing mapped and nothing was cut by its own
        # bounds.  ``within_limit`` is about the panel: the painted string respects the ceiling.
        # A run that is ``captured: true, within_limit: false`` is the instrument working and
        # reporting a breach, which is exactly what it is here to do.
        block["captured"] = bool(block["painted"] and block["targets"]
                                 and block["painted"] == block["targets"]
                                 and not block["unpainted"] and not block["cut_off"]
                                 and not block["blank"] and not block["mapped"]
                                 and not block["mapped_before_net"])
        block["within_limit"] = bool(block["painted"]
                                     and not block["over_limit"]
                                     and (limit is None or limit > 0))
        block["pass"] = bool(block["captured"] and block["within_limit"])
        if block["mapped"]:
            self.skip("REFUSED: %d tooltip label(s) mapped on a screen" % block["mapped"])
        if block["mapped_before_net"]:
            self.skip("REFUSED: %d tooltip window(s) were already mapped when Show arrived"
                      % block["mapped_before_net"])
        return block

    # ------------------------------------------------------------ report
    def environment(self, width, height):
        """DPR, screens and the font a real label resolves to.

        A fresh panel is built for this because the width runs have torn theirs down.  The
        font entry is what lets a later run prove both were measured in the same type: the
        QSS, not ``QApplication.font()``, is what the rows actually paint with.
        """
        block = {"device_pixel_ratio": None, "screens": [], "resolved_font": None,
                 #: How many windows tried to map before being parked -- the tool arms every
                 #: capture itself, so the honest reading of this is 0 for a clean run.
                 "never_map_caught": (int(self.guard.caught) if self.guard is not None else None),
                 "row_object_name_example": ""}
        tab = None
        try:
            tab = self.AdvancedRenderTab(controller=None)
            tab.resize(int(width), int(height))
            block["screen"] = self.show_parked(tab)
            block["mapped"] = self.mapped
            self.pump(10)
            block["device_pixel_ratio"] = round(float(tab.devicePixelRatio()) or 1.0, 4)
            for screen in self.QtGui.QGuiApplication.screens():
                block["screens"].append({
                    "name": str(screen.name()),
                    "dpr": round(float(screen.devicePixelRatio()), 4),
                    "logical_geometry": self._size(screen.geometry()),
                })
            order = list(getattr(tab, "_order", None) or [])
            rows = getattr(tab, "_rows", None) or {}
            if order:
                block["row_object_name_example"] = str(self.row_object_name(order[0]))
            for key in order:
                label = getattr(rows.get(key), "name_label", None)
                if label is not None:
                    block["resolved_font"] = self.font_of(label)
                    block["name_label_width"] = int(label.width())
                    break
        except Exception as exc:
            self.skip("environment probe", exc)
        finally:
            if tab is not None:
                try:
                    tab.hide()
                    tab.deleteLater()
                except Exception:
                    pass
        return block

    def font_of(self, widget):
        """The font a widget really paints with -- QSS resolved, not the application default."""
        if widget is None:
            return None
        try:
            font = widget.font()
        except Exception:
            return None
        return {"family": str(font.family()),
                "point_size": round(float(font.pointSizeF()), 2),
                "pixel_size": int(font.pixelSize()),
                "bold": bool(font.bold())}

    def run(self):
        self.args.out = os.path.abspath(self.args.out)
        try:
            os.makedirs(self.args.out, exist_ok=True)
        except OSError as exc:
            print("ERROR cannot create %s: %s" % (self.args.out, exc))
            return 2
        widths = parse_widths(self.args.widths)
        middle_width = sorted(widths)[len(sorted(widths)) // 2]
        tip_rows = parse_rows(getattr(self.args, "tip_rows", "") or "")
        want_tooltips = bool(getattr(self.args, "tooltips", False)) or bool(tip_rows)
        print("out     : %s" % self.args.out)
        print("platform: %s | widths: %s | height: %d | full=%s rows=%s popups=%s raw_dpr=%s" % (
            self.args.platform, ",".join(str(w) for w in widths), self.args.height,
            self.args.full, self.args.rows, self.args.popups, self.args.raw_dpr))
        print("tooltips: %s%s | plugin written to the environment: %s" % (
            want_tooltips, (" rows=" + ",".join(tip_rows)) if tip_rows else "",
            self.platform_applied))
        print("theme   : qss %d bytes, palette %s" % (
            len(self.qss or ""), self.palette is not None))

        runs = []
        for width in widths:
            run, _shots = self.shoot_width(width, self.args.height, self.args.full,
                                           self.args.rows, self.args.popups, middle_width,
                                           want_tooltips, tip_rows)
            runs.append(run)
        env = self.environment(widths[0], self.args.height)
        closeups = {}
        tooltips = {}
        for run in runs:
            if run.get("tooltips"):
                tooltips = run["tooltips"]
            images = run.get("images") or {}
            for name in [k for k in images if k.startswith(("row_", "popup_"))]:
                if images[name]:
                    closeups[name] = images[name]
                images.pop(name)
        # The tip PNGs live in their own block, because what they carry is a text measurement as
        # much as an image: a reviewer judging the ceiling reads rows[], not the panel run.
        for run in runs:
            if not run.get("tooltips"):
                continue
            run["tooltips"] = dict(run["tooltips"])
            run["tooltips"].pop("images", None)

        manifest = {
            "tool": "tools/arp_ui_shot.py",
            "schema": 2,
            "argv": self.argv,
            "platform": self.args.platform,
            # Whether this harness's ``--platform`` write is what the process ended up with: an
            # app that already existed keeps its own plugin, and a run must not read its numbers
            # as native ones when they came off the plugin the runner chose.
            "platform_applied": bool(self.platform_applied),
            "python": sys.version.split()[0],
            "qt": str(self.QtCore.qVersion()),
            "pyside": pyside_version(),
            "raw_dpr": bool(self.args.raw_dpr),
            "normalised_to_logical": not self.args.raw_dpr,
            "theme": {"qss_bytes": len(self.qss or ""),
                      "palette_applied": self.palette is not None,
                      # The platform plugin also picks the base QStyle, and the style is what
                      # decides a spin box's arrow column: the same panel answers 593 px wide
                      # under offscreen where it answers 468 px under windows -- the pair
                      # CONTRACT.md 10.115 reads off this tree.  Both numbers arrive through a
                      # QStyleSheetStyle, so the plugin name is recorded too
                      # and a run on the wrong plugin cannot be read as a layout change.
                      "style": str(self.app.style().metaObject().className()),
                      "platform_name": str(self.app.platformName()),
                      "app_font": self.font_of(self.app)},
            "environment": env,
            "panel": {
                "class": "AdvancedRenderTab",
                "object_name": "advancedRenderTab",
                "row_label_width": self.row_label_w,
                "row_closeup_zoom": ROW_ZOOM,
                "rows": max([len(r.get("rows") or {}) for r in runs] or [0]),
                "order_head": list((runs[0].get("rows") or {}).keys())[:6] if runs else [],
            },
            "runs": runs,
            # The five numbers per width a reviewer reads first; the detail is in runs[].
            "summary": [{
                "width": r["width"],
                "viewport_width": (r.get("overflow") or {}).get("viewport_width"),
                "body_width": ((r.get("body") or {}).get("size") or [0])[0],
                "max_demand": (r.get("overflow") or {}).get("max_demand"),
                "rows_over_panel": (r.get("overflow") or {}).get("rows_over_panel"),
                "rows_over_viewport": (r.get("overflow") or {}).get("rows_over_viewport"),
                "fits_all": (r.get("overflow") or {}).get("fits_all"),
                "fits_viewport_all": (r.get("overflow") or {}).get("fits_viewport_all"),
            } for r in runs],
            "row_closeups": closeups,
            "tooltips": tooltips,
            "warnings": self.skips,
            "files": self.files,
        }
        path = os.path.join(self.args.out, "manifest.json")
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(manifest, handle, indent=2, sort_keys=False)
        except OSError as exc:
            print("ERROR cannot write %s: %s" % (path, exc))
            return 1
        print("manifest: %s" % os.path.abspath(path))
        self.report(manifest)
        return 0 if self.files else 1

    def report(self, manifest):
        """The human-readable tail of the same numbers the JSON carries."""
        print("")
        print("overflow per width (logical px; demand = row minimumSizeHint width)")
        for run in manifest["runs"]:
            over = run.get("overflow") or {}
            if not over.get("rows"):
                print("  w%-4d nothing measured (%s)" % (run["width"], run.get("error", "-")))
                continue
            print("  w%-4d viewport %4d | max demand %4d (%s / %s) | over panel %d/%d"
                  " | over viewport %d/%d | fits_all %s | hidden %d | screen %s | mapped %s" % (
                      run["width"], over["viewport_width"], over["max_demand"],
                      over["worst_key"], over["worst_kind"], over["rows_over_panel"],
                      over["rows"], over["rows_over_viewport"], over["rows"],
                      over["fits_all"], over.get("rows_hidden", 0),
                      run.get("screen", "-"), run.get("mapped", "-")))
            for item in over["widest_demands"][:6]:
                print("        %-26s %-9s demand %4d given %4d" % (
                    item["key"], item["kind"], item["demand"], item["given"]))
            if over["squeezed_controls"]:
                print("        squeezed: %s" % ", ".join(over["squeezed_controls"][:8]))
            if over["name_labels_clipped"]:
                print("        name column too narrow for %d row(s): %s" % (
                    len(over["name_labels_clipped"]),
                    ", ".join(over["name_labels_clipped"][:6])))
            body = run.get("body") or {}
            if body:
                print("        body %s, requested minimum width %d, viewport %d" % (
                    body.get("size"), body.get("requested_minimum_width", 0),
                    over["viewport_width"]))
        self.report_tooltips(manifest.get("tooltips") or {})
        print("")
        print("images  : %d | warnings: %d" % (len(manifest["files"]),
                                               len(manifest["warnings"])))
        for warning in manifest["warnings"]:
            print("  %s" % warning)

    def report_tooltips(self, block):
        """The tooltip table: what Qt painted, how long it is, and where the pixels went."""
        if not block:
            return
        limits = block.get("limits") or {}
        print("")
        print("painted tooltips (ceiling %s / %s; label px is logical)" % (
            limits.get("params.HINT_LIMIT", "?"), limits.get("arp_strings.TIP_LIMIT", "?")))
        print("  net trips %s -> %s (%d added by this pass) | painted %d/%d | unpainted %d"
              " | mapped %d | mapped before net %d | Show requests %d"
              " | windows visible at grab %s | over ceiling %d | cut off %d | blank %d" % (
                  block.get("never_map_caught_before"), block.get("never_map_caught_after"),
                  block.get("never_map_caught_added") or 0, block.get("painted", 0),
                  block.get("targets", 0), block.get("unpainted", 0), block.get("mapped", 0),
                  block.get("mapped_before_net", 0), block.get("show_requests", 0),
                  block.get("windows_visible"), block.get("over_limit", 0),
                  block.get("cut_off", 0), block.get("blank", 0)))
        for entry in block.get("rows") or []:
            print("  %-22s %-9s chars %3d label %6s text %6s ink %5.1f%% shows %d mapped %s %s" % (
                entry.get("key", "-"), entry.get("kind", "-"),
                entry.get("painted_chars") if entry.get("painted_chars") is not None else -1,
                entry.get("label_px"), entry.get("text_px"),
                100.0 * float(entry.get("ink_fraction") or 0.0),
                entry.get("show_requests", 0), entry.get("mapped"),
                entry.get("refused") or ("OVER CEILING" if entry.get("over_limit") else "")))
        longest = block.get("longest") or {}
        if longest:
            print("        longest painted: %s, %d chars, label %s" % (
                longest.get("key"), longest.get("painted_chars", 0), longest.get("label_px")))
        print("        captured %s | within ceiling %s | verdict %s" % (
            block.get("captured"), block.get("within_limit"),
            "pass" if block.get("pass") else "FAIL"))

    @staticmethod
    def _size(value):
        return [int(value.width()), int(value.height())]


def build_parser():
    parser = argparse.ArgumentParser(
        prog="tools/arp_ui_shot.py",
        description="Screenshot the Advanced Render panel and measure its row overflow.")
    parser.add_argument("--out", required=True,
                        help="directory for the PNGs and manifest.json")
    parser.add_argument("--widths", default=DEFAULT_WIDTHS,
                        help="comma separated logical panel widths (default %s)" % DEFAULT_WIDTHS)
    parser.add_argument("--height", type=int, default=DEFAULT_HEIGHT,
                        help="logical panel height (default %d)" % DEFAULT_HEIGHT)
    parser.add_argument("--full", action="store_true",
                        help="also save full_w<N>.png: the tab at its natural height, unclipped")
    parser.add_argument("--rows", action="store_true",
                        help="also save one %dx close-up per parameter kind as row_<kind>.png"
                             % ROW_ZOOM)
    parser.add_argument("--popups", action="store_true",
                        help="also grab the open list of one count and one mode combo "
                             "(a combo popup is its own top level and never appears in a tab grab)")
    parser.add_argument("--tooltips", action="store_true",
                        help="also grab the label Qt paints for a tooltip as tip_<row>.png, one row "
                             "of each shape (%s), with the painted string, its length, the label's "
                             "pixels and whether it mapped" % ", ".join(tip_rows_default()))
    parser.add_argument("--tip-rows", default="", dest="tip_rows",
                        help="comma separated row keys (or row object names) for --tooltips; "
                             "implies the pass, and everything else keeps the default one-per-shape set")
    parser.add_argument("--allow-map", action="store_true", dest="allow_map",
                    help="let capture windows actually map on screen, which rule 10.114 forbids and only a deliberate live-window session wants")
    parser.add_argument("--platform", default="windows",
                        help="QT_QPA_PLATFORM to write before Qt loads (default windows); only "
                             "applied when this process has no QApplication yet, so a harness "
                             "hosted inside a tier keeps that tier's plugin")
    parser.add_argument("--raw-dpr", action="store_true", dest="raw_dpr",
                        help="save device pixels instead of normalising to logical pixels")
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    return Harness(build_parser().parse_args(argv), argv).run()


if __name__ == "__main__":
    sys.exit(main())
