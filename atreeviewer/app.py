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
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any, Dict, Optional, Sequence, Tuple

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .ui.main_window import DEFAULT_HEIGHT, DEFAULT_WIDTH, MainWindow
from .ui.theme import apply_theme

#: Exit codes, chosen so a caller can tell "no Qt" from "no controller".
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NO_CONTROLLER = 3
EXIT_NO_RENDERER = 4

#: CI hook: ``python -m atreeviewer`` cannot forward extra flags (dev4's parser
#: owns them), so an automated launch closes itself after this many milliseconds.
EXIT_AFTER_ENV = "ATREEVIEWER_GUI_EXIT_AFTER_MS"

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


def _exit_after_ms(args: argparse.Namespace) -> int:
    """Flag first, then the CI environment hook."""
    if args.exit_after and args.exit_after > 0:
        return int(args.exit_after)
    raw = os.environ.get(EXIT_AFTER_ENV, "").strip()
    if not raw:
        return 0
    try:
        value = int(float(raw))
    except ValueError:
        return 0
    return value if value > 0 else 0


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
        dispose = getattr(window, "dispose", None)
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
    built by the same code path the Load button uses.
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
    }
    if controller is None:
        return result
    window = make_window(controller, args.width, args.height, settings=settings)
    if args.load:
        window.open_path(args.load)
    if error:
        window.report_status(error)
    if args.layout:
        window.set_layout_mode(args.layout)
    result["window"] = window
    result["error"] = window.last_error() or error
    result["messages"] = window.status_messages()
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
