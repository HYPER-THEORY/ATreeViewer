"""Entry point for ``python -m atreeviewer``.

Owner: dev4. The default shape is the GUI, which belongs to dev3:
``python -m atreeviewer --load FILE``. The CLI flags hand the line over to
atreeviewer.cli unchanged, so one binary serves both the interactive GUI and the
scripted self test.

The GUI is imported lazily and defensively: on this branch atreeviewer.app and
atreeviewer.ui do not exist yet, and a missing GUI must produce one clear line on
stderr plus exit code 3, never a traceback at import time of the package.
"""

from __future__ import annotations

import argparse
import sys
from typing import List, Optional, Sequence

EXIT_GUI_MISSING = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m atreeviewer",
        description="ATreeViewer - inspect and render baked Assembly Tree (.atree) assets.",
    )
    parser.add_argument("--load", metavar="FILE", help="asset to open at start")
    parser.add_argument("--width", type=int, default=1280, help="initial window width")
    parser.add_argument("--height", type=int, default=800, help="initial window height")
    parser.add_argument("--cli", action="store_true", help="run the command interface instead of the GUI")
    parser.add_argument("--json-stdio", action="store_true", help="imply --cli with one JSON reply per input line")
    parser.add_argument("--command", metavar="TEXT", help="imply --cli and run a single command line")
    parser.add_argument("--stub-renderer", action="store_true", help="with --cli, render on the CPU placeholder")
    parser.add_argument("--selftest", action="store_true", help="run tests/selftest.py and exit with its status")
    parser.add_argument("--version", action="store_true", help="print the package version and exit")
    return parser


def _cli_argv(args: argparse.Namespace) -> List[str]:
    argv = ["--json-stdio"] if args.json_stdio else []
    if args.command:
        argv = ["--command", args.command]
    if args.load:
        argv += ["--load", args.load]
    if args.stub_renderer:
        argv += ["--stub-renderer"]
    return argv


def run_gui(args: argparse.Namespace) -> int:
    """Hand over to the Qt shell owned by dev3, whichever entry it exposes."""
    app_module = _try_import("atreeviewer.app")
    if app_module is not None:
        for name in ("run_gui", "main"):
            entry = getattr(app_module, name, None)
            if callable(entry):
                if _takes_argv(entry):
                    # contract section 6: the GUI shell is started with --load FILE
                    return int(entry(["--load", args.load] if args.load else []) or 0)
                return int(entry() or 0)
    ui_module = _try_import("atreeviewer.ui.main_window")
    qt_core = _try_import("PySide6.QtWidgets")
    if ui_module is not None and hasattr(ui_module, "MainWindow") and qt_core is not None:
        from atreeviewer.cli.controller import HeadlessController

        controller = HeadlessController()
        if args.load:
            controller.load(args.load)
        qt_app = qt_core.QApplication.instance() or qt_core.QApplication([])
        window = ui_module.MainWindow(controller)
        if hasattr(window, "resize"):
            window.resize(args.width, args.height)
        window.show()
        return int(qt_app.exec())
    sys.stderr.write(
        "the GUI shell (atreeviewer.app / atreeviewer.ui) is not available on this branch; "
        "use 'python -m atreeviewer --cli' or run the GUI from an integrated checkout\n"
    )
    return EXIT_GUI_MISSING


def _try_import(dotted: str):
    try:
        __import__(dotted)
        return sys.modules.get(dotted)
    except Exception:
        return None


def _takes_argv(entry) -> bool:
    try:
        import inspect

        signature = inspect.signature(entry)
    except (TypeError, ValueError):  # pragma: no cover - builtin entry point
        return False
    for parameter in signature.parameters.values():
        if parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD, parameter.VAR_POSITIONAL):
            return True
    return False


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    raw = list(argv) if argv is not None else None
    args, extra = parser.parse_known_args(raw)
    if args.version:
        import atreeviewer

        sys.stdout.write("atreeviewer %s\n" % atreeviewer.__version__)
        return 0
    if args.selftest:
        import importlib.util
        import os

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        script = os.path.join(root, "tests", "selftest.py")
        if not os.path.isfile(script):
            sys.stderr.write("self test script not found: %s\n" % script.replace("\\", "/"))
            return 2
        spec = importlib.util.spec_from_file_location("atreeviewer_selftest", script)
        if spec is None or spec.loader is None:
            sys.stderr.write("the self test script is not importable\n")
            return 2
        module = importlib.util.module_from_spec(spec)
        sys.modules["atreeviewer_selftest"] = module
        spec.loader.exec_module(module)
        # everything the caller did not mean for the GUI belongs to the self test
        return int(module.main(extra))
    if extra:
        parser.error("unrecognized arguments: %s" % " ".join(extra))
    if args.cli or args.json_stdio or args.command:
        from atreeviewer.cli.repl import main as cli_main

        return int(cli_main(_cli_argv(args)))
    return run_gui(args)


if __name__ == "__main__":
    sys.exit(main())
