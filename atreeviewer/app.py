"""GUI entry point: QApplication bootstrap, real controller, main window.

CONTRACT.md section 9.1(5) and 9.6 assign this module to dev3 and make it the
only place outside ``atreeviewer/ui`` that may import Qt.  ``python -m
atreeviewer`` (dev4's ``__main__.py``) forwards here, and ``tests/selftest.py``
probes this module for ``run_gui``.

Import rules kept from phase 1:

* ``atreeviewer.cli`` is imported lazily, inside :func:`build_controller`, so
  importing this module never pulls the CLI, core or render stack in.
* :class:`atreeviewer.ui.facade.FakeController` is deliberately **not**
  reachable from :func:`main`: section 9.6 keeps it as a development fallback
  only.  A machine without the CLI package gets an error, not a fake tree.
* Teardown order is what keeps the interpreter from segfaulting at exit; see
  :func:`shutdown`.

The controller this module returns, and how to reach the session behind it
-------------------------------------------------------------------------

:func:`build_controller` returns ``(facade, error)``, where ``facade`` is the object
the window talks to.  CONTRACT.md section 10.2 makes ``HeadlessController`` itself the
facade, so when the real controller already satisfies ``ViewerFacade`` it is handed
back **unwrapped**, and only an incomplete controller comes back as a
:class:`atreeviewer.ui.facade.ControllerBridge`.  Callers must therefore not read
``facade.target``: that attribute exists only on the wrapper, and depending on it was
the phase 2 failure this section documents away.  The one documented accessor, correct
whether or not anything was wrapped, is::

    from atreeviewer.ui.facade import controller_target
    session = controller_target(facade)          # -> the HeadlessController

:func:`atreeviewer.ui.facade.controller_target` returns the wrapper's target when
there is a wrapper and the facade itself otherwise, so the same expression works for
the real session, for the fallback bridge and for a test double.

Automated launches: the exit-after switch is the only safe one
--------------------------------------------------------------

A GUI process that enters ``QApplication.exec()`` never comes back on its own, so any
launch from a test, a CI job or a script has to bound its own lifetime.  That is what
:data:`EXIT_AFTER_ENV` (``ATREEVIEWER_GUI_EXIT_AFTER_MS``) and ``--exit-after`` are
for, and they are the **only** supported way to start this GUI unattended:

* the value is honoured on every platform, ``offscreen`` included;
* it is clamped to at most :data:`AUTO_EXIT_MAX_MS` (5000) milliseconds, so a caller
  cannot hand itself an unbounded window;
* an ``offscreen`` session that asked for nothing still gets
  :data:`UNATTENDED_EXIT_MS`, which is why a no-argument launch under
  ``QT_QPA_PLATFORM=offscreen`` exits by itself with code 0 instead of hanging;
* a *visible* launch that asked for nothing stays open, because that is what a person
  at the keyboard expects; ``--exit-after -1`` switches the automatic close off
  explicitly on any platform.

A caller still needs its own subprocess timeout (CONTRACT.md section 10.7 caps it at
15 s): this switch shortens the child's life, it does not replace the timeout.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any, Dict, Optional, Sequence, Tuple

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .ui.main_window import (
    DEFAULT_HEIGHT, DEFAULT_WIDTH, LOAD_AWAIT_MS, MainWindow,
)
from .ui.theme import apply_theme

#: Exit codes, chosen so a caller can tell "no Qt" from "no controller".
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NO_CONTROLLER = 3
EXIT_NO_RENDERER = 4

#: CI hook: ``python -m atreeviewer`` cannot forward extra flags (dev4's parser
#: owns them), so an automated launch closes itself after this many milliseconds.
#: See the module docstring: this is the only safe switch for an unattended start.
EXIT_AFTER_ENV = "ATREEVIEWER_GUI_EXIT_AFTER_MS"

#: Hard ceiling on any requested auto-close, so no caller can build an unbounded
#: automated launch.  CONTRACT.md section 10.7 gives a child process 15 s at most;
#: the window has to be gone well before that.
AUTO_EXIT_MAX_MS = 5000

#: Auto-close applied to an offscreen launch that asked for nothing, so a bare
#: ``python -m atreeviewer`` under ``QT_QPA_PLATFORM=offscreen`` terminates.  It has to
#: cover the time an unattended start needs to build the window: measured on this
#: machine, ``make_window`` plus ``show`` plus one event loop turn is about 15 ms of
#: widget work behind a ~350 ms interpreter and import start, so 350 ms of visible
#: uptime is more than the window needs to exist and stay a tenth of the 15 second
#: budget CONTRACT.md section 10.7 gives a GUI child.  Proving that a real frame is
#: produced is not this value's job: that is what ``tests/test_ui_app.py``'s loaded
#: canvas child does, with an asset and a selection.
UNATTENDED_EXIT_MS = 350

#: Sentinel for "never close on my behalf", on any platform.
NO_AUTO_EXIT_MS = -1

APP_NAME = "ATreeViewer"
ORG_NAME = "PerLeafLab"


# ---------------------------------------------------------------------------
# argument surface
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    """Parser for the GUI shell, matching the names dev4's ``-m`` parser uses."""
    parser = argparse.ArgumentParser(
        prog="atreeviewer.app",
        description="ATreeViewer GUI shell.",
    )
    parser.add_argument("--load", metavar="FILE", help="asset to open at start")
    parser.add_argument("--width", type=int, default=DEFAULT_WIDTH)
    parser.add_argument("--height", type=int, default=DEFAULT_HEIGHT)
    parser.add_argument(
        "--layout", default=None, choices=("tabs", "split_h", "split_v", "grid"),
        help="dock arrangement to start in")
    parser.add_argument(
        "--exit-after", type=int, default=0, metavar="MS",
        help="close the window automatically (unattended launch checks)")
    parser.add_argument(
        "--no-theme", action="store_true", help="skip the application stylesheet")
    parser.add_argument(
        "--controller", default=None, metavar="DOTTED",
        help="import path of an alternative controller class (testing)")
    return parser


def _requested_exit_after_ms(args: argparse.Namespace) -> Optional[int]:
    """The delay someone asked for, or ``None`` when nobody asked for one.

    The flag wins over the environment.  A flag of exactly ``0`` is argparse's
    "not given" default, so it is not a request; a negative value is an explicit
    refusal and stays negative all the way to :func:`_exit_after_ms`.
    """
    flag = getattr(args, "exit_after", 0)
    try:
        flag = int(flag or 0)
    except (TypeError, ValueError):
        flag = 0
    if flag < 0:
        return flag
    if flag > 0:
        return flag
    raw = os.environ.get(EXIT_AFTER_ENV, "").strip()
    if not raw:
        return None
    try:
        value = int(float(raw))
    except ValueError:
        # Junk is not a request.  Under offscreen the unattended default still
        # applies, which is what keeps a mis-set variable from hanging a suite.
        return None
    if value == 0:
        # Zero is this switch's own "not given" marker, the same one argparse
        # uses for the flag: a caller that writes the empty default into the
        # environment must still get the unattended close, not a 1 ms abort.
        return None
    return value


def _platform_is_offscreen() -> bool:
    """True when Qt is drawing to the offscreen integration (no visible window)."""
    return "offscreen" in str(os.environ.get("QT_QPA_PLATFORM", "")).lower()


def _exit_after_ms(args: argparse.Namespace) -> int:
    """Milliseconds until the window closes itself, 0 meaning "never"".

    Rules, all of them documented in the module docstring: an explicit request wins
    over the environment, a negative request disables the automatic close, and any
    positive delay is clamped to :data:`AUTO_EXIT_MAX_MS` so an unattended launch
    cannot outlive a test timeout.  An offscreen launch with no request at all still
    gets :data:`UNATTENDED_EXIT_MS`, because a GUI nobody can see has no reason to
    stay open.
    """
    requested = _requested_exit_after_ms(args)
    if requested is None:
        return UNATTENDED_EXIT_MS if _platform_is_offscreen() else 0
    if requested < 0:
        return 0
    return max(1, min(int(requested), AUTO_EXIT_MAX_MS))


# ---------------------------------------------------------------------------
# collaborators
# ---------------------------------------------------------------------------

def build_controller(path: Optional[str] = None,
                     controller_class: Optional[str] = None) -> Tuple[Any, str]:
    """Create the real session controller, wrapped for the UI.

    Returns ``(facade, error)``.  ``error`` is a single ASCII line when the CLI
    package is unavailable, which is the honest outcome: the UI must not fall
    back to a fabricated asset.
    """
    from .ui.facade import wrap_controller

    dotted = controller_class or "atreeviewer.cli.controller.HeadlessController"
    try:
        module_name, _, class_name = dotted.rpartition(".")
        if not module_name:
            return None, "controller path '%s' is not importable" % dotted
        module = __import__(module_name, fromlist=[class_name])
        factory = getattr(module, class_name)
    except Exception as exc:
        return None, "controller '%s' unavailable: %s: %s" % (
            dotted, type(exc).__name__, exc)
    try:
        instance = factory()
    except Exception as exc:
        return None, "controller '%s' failed to build: %s: %s" % (
            dotted, type(exc).__name__, exc)
    if path:
        try:
            instance.load(path)
        except Exception as exc:
            # The window still opens: a bad path must be reportable, not fatal,
            # and the user can load a different file from the menu.
            return wrap_controller(instance), "load '%s' failed: %s: %s" % (
                path, type(exc).__name__, exc)
    return wrap_controller(instance), ""


def create_application(argv: Optional[Sequence[str]] = None) -> QApplication:
    """Return the process wide QApplication, installing the theme once."""
    app = QApplication.instance()
    created = app is None
    if created:
        app = QApplication(list(argv) if argv else [])
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORG_NAME)
    app.setApplicationDisplayName(APP_NAME)
    return app


def install_theme(app: QApplication) -> str:
    """Apply the shared stylesheet; returns the QSS actually installed."""
    return apply_theme(app)


def make_window(controller: Any, width: int = DEFAULT_WIDTH,
                height: int = DEFAULT_HEIGHT, title: str = APP_NAME,
                settings: Any = None, restore_layout: bool = True) -> MainWindow:
    """Build the shell around an already constructed controller."""
    window = MainWindow(controller=controller, settings=settings,
                        restore_layout=restore_layout, title=title)
    window.resize(int(width), int(height))
    # A viewport only produces pixels once a canvas is attached, and no other launch
    # path attaches one: without this the shipped window shows the tab's placeholder
    # text where the model should be.  ``ensure_render_canvas`` is lazy, idempotent and
    # returns None when rendercanvas is missing, so a headless install still builds.
    # The tab records that it created the widget, so ``window.dispose()`` releases it in
    # the CONTRACT.md section 9.2 order before the controller drops the renderer.
    window.attach_viewport_canvas()
    return window


# ---------------------------------------------------------------------------
# teardown
# ---------------------------------------------------------------------------

def shutdown(window: Optional[Any] = None, controller: Optional[Any] = None) -> None:
    """Tear down in the one order that keeps the process exit at code 0.

    A ``rendercanvas`` Qt widget that is still parented when the interpreter
    unwinds makes the process segfault (exit 139): dev3 reproduced that with a
    probe containing no project code, and CONTRACT.md section 9.2 froze the rule.
    So the canvas has to be released by the window *before* the controller drops
    the renderer that owns the device, and both before Qt unwinds.
    """
    if window is not None:
        try:
            dispose = getattr(window, "dispose", None)
        except Exception:  # pragma: no cover - C++ object already delivered
            # dispose() flushes the deferred deletes, so a window that was already
            # shut down through this function is a dead wrapper by now.  Reading the
            # attribute is what raises, and there is nothing left to release.
            dispose = None
        if callable(dispose):
            try:
                dispose()
            except Exception:
                pass
        else:  # pragma: no cover - defensive for foreign windows
            try:
                window.close()
            except Exception:
                pass
    if controller is not None:
        dispose = getattr(controller, "dispose", None)
        if callable(dispose):
            try:
                dispose()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------

def run_gui(argv: Optional[Sequence[str]] = None) -> int:
    """Start the GUI and return the process exit code.

    Accepts the argument list dev4's ``__main__`` hands over (``--load FILE`` or
    empty), so ``python -m atreeviewer`` reaches exactly this function.  The file
    is opened by the window, not by the controller, so the docks and tabs are
    built by the same code path the Load button uses -- and, per CONTRACT.md
    section 5, the decode itself runs on the controller's worker thread while the
    event loop below is already turning, so ``--load`` cannot freeze the very
    window it is meant to fill.
    """
    parser = build_parser()
    args, unknown = parser.parse_known_args(list(argv) if argv is not None else None)
    if unknown:
        sys.stderr.write("atreeviewer.app: ignoring unknown arguments: %s\n"
                         % " ".join(str(item) for item in unknown))

    app = create_application()
    if not args.no_theme:
        install_theme(app)

    controller, error = build_controller(None, args.controller)
    if controller is None:
        sys.stderr.write("atreeviewer.app: %s\n" % error)
        return EXIT_NO_CONTROLLER

    window = make_window(controller, args.width, args.height)
    if args.load:
        # Entry point 3 of 3 (command line start).  The load is started here and
        # finished by the event loop below, exactly like a menu load or a drop, so a
        # person who passed --load sees the window first and the asset when it is
        # decoded instead of getting a frozen shell.
        window.open_path(args.load)
    if error:
        window.report_status(error)

    if args.layout:
        window.set_layout_mode(args.layout)
    window.show()

    delay = _exit_after_ms(args)
    if delay > 0:
        QTimer.singleShot(int(delay), window.close)

    try:
        code = int(app.exec())
    finally:
        shutdown(window, controller)
    return code


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Module entry point used by ``python -m atreeviewer`` and by tests."""
    return run_gui(argv)


if __name__ == "__main__":  # pragma: no cover - process entry point
    # ``python -m atreeviewer.app --load FILE --exit-after MS``: the only supported
    # way to start this GUI from a script.  ``python -m atreeviewer`` (dev4's launcher)
    # has its own parser and does not forward ``--exit-after`` yet, so an automated
    # launch of that form relies on ATREEVIEWER_GUI_EXIT_AFTER_MS instead.
    raise SystemExit(main())


def launch_once(argv: Optional[Sequence[str]] = None,
                settings: Any = None) -> Dict[str, Any]:
    """Build the shell without entering the event loop and report what happened.

    Used by the test suite: it needs the same construction path as a real start
    (controller, theme, window, teardown) while staying inside one process.
    ``settings`` lets a caller keep the dock state in a scratch store instead of
    the real PerLeafLab one.
    """
    parser = build_parser()
    args, _unknown = parser.parse_known_args(list(argv) if argv is not None else None)
    app = create_application()
    if not args.no_theme:
        install_theme(app)
    controller, error = build_controller(None, args.controller)
    result: Dict[str, Any] = {
        "app": app,
        "window": None,
        "controller": controller,
        "error": error,
        "size": (int(args.width), int(args.height)),
        # The background loading report, empty when no controller could be built.
        "load": {},
    }
    if controller is None:
        return result
    window = make_window(controller, args.width, args.height, settings=settings)
    if args.load:
        # Same background load as a real start; this caller never enters exec(), so the
        # readiness poll is driven by hand for a bounded time and the outcome is part of
        # the report below.  The decoding is still the controller worker thread's.
        window.open_path(args.load, wait_ms=LOAD_AWAIT_MS)
    if error:
        window.report_status(error)
    if args.layout:
        window.set_layout_mode(args.layout)
    result["window"] = window
    result["error"] = window.last_error() or error
    result["messages"] = window.status_messages()
    result["load"] = window.load_state()
    return result


__all__ = [
    "APP_NAME",
    "DEFAULT_HEIGHT",
    "DEFAULT_WIDTH",
    "EXIT_AFTER_ENV",
    "EXIT_NO_CONTROLLER",
    "EXIT_OK",
    "EXIT_USAGE",
    "build_controller",
    "build_parser",
    "create_application",
    "install_theme",
    "launch_once",
    "main",
    "make_window",
    "run_gui",
    "shutdown",
]
