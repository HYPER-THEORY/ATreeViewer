"""Entry point for ``python -m atreeviewer``.

Owner: dev4, and this file delegates only. Contract section 9.6 makes
``atreeviewer/app.py`` (dev3) the single place that builds ``QApplication``, installs
the theme, constructs ``MainWindow(controller=...)`` and tears the canvas down in
the order that keeps the interpreter exit clean. So the GUI branch here imports
that module and hands over the line; it never touches Qt itself, which also keeps
this module inside the no-Qt rule of contract section 7.

``--cli`` forwards to atreeviewer.cli, ``--selftest`` to tests/selftest.py, and
both pass their remaining arguments through unchanged.

``--exit-after MS`` is the automated launch switch of contract section 5 and 10.7: it
is GUI only, it is forwarded to dev3's shell as ``--exit-after MS`` (the same flag
``python -m atreeviewer.app`` parses itself), and dev3 clamps it to
``atreeviewer.app.AUTO_EXIT_MAX_MS``.  A launch without it forwards nothing, so the
shell keeps its own default of staying open.

Exit codes: 0 success, 1 a forwarded command failed, 2 a usage problem, 3 the GUI
shell is not available on this checkout.  The GUI branch returns whatever
``atreeviewer.app.main`` returns, so dev3's own codes pass through unchanged: 3 is
also its "no controller" code and 4 its "no renderer" code.
"""

from __future__ import annotations

import argparse
import sys
from typing import List, Optional, Sequence

EXIT_OK = 0
EXIT_FAILURES = 1
EXIT_USAGE = 2
EXIT_GUI_MISSING = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m atreeviewer",
        description="ATreeViewer - inspect and render baked Assembly Tree (.atree) assets.",
    )
    parser.add_argument("--load", metavar="FILE", help="asset to open at start")
    parser.add_argument("--width", type=int, default=1280, help="initial window width")
    parser.add_argument("--height", type=int, default=800, help="initial window height")
    parser.add_argument(
        "--exit-after",
        metavar="MS",
        type=int,
        help="with the GUI: close the window automatically after MS milliseconds (owner dev3 clamps it)",
    )
    parser.add_argument("--cli", action="store_true", help="run the command interface instead of the GUI")
    parser.add_argument("--json-stdio", action="store_true", help="with --cli: one JSON reply per input line")
    parser.add_argument("--command", metavar="TEXT", help="with --cli: run a single command line")
    parser.add_argument("--commands", metavar="TEXT", help="with --cli: run several ';' separated command lines")
    parser.add_argument("--stub-renderer", action="store_true", help="with --cli: opt in to the CPU placeholder renderer")
    parser.add_argument("--fallback-reader", action="store_true", help="with --cli: opt in to the bundled reader")
    parser.add_argument("--stop-on-error", action="store_true", help="with --cli: exit after the first failed command")
    parser.add_argument("--print-help", action="store_true", help="with --cli: print the command grammar and exit")
    parser.add_argument("--selftest", action="store_true", help="run tests/selftest.py and exit with its status")
    parser.add_argument("--info", action="store_true", help="print which backends this checkout provides")
    parser.add_argument("--version", action="store_true", help="print the package version and exit")
    return parser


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


def gui_argv(args: argparse.Namespace) -> List[str]:
    """Translate this parser into arguments atreeviewer.app understands.

    ``--width`` and ``--height`` are advertised here, so they have to reach dev3's
    shell: dropping them made the entry point accept a window size it ignored.  They
    carry argparse defaults, which is why they are always forwarded; dev3's own
    ``DEFAULT_WIDTH``/``DEFAULT_HEIGHT`` are the same numbers, so a launch that does
    not name a size still gets the documented 1280x800 window.

    ``--exit-after`` has no default of its own: it is the automated launch switch, and
    forwarding an invented value would take over a shell that was meant to stay open.
    """
    argv: List[str] = []
    if args.load:
        argv += ["--load", args.load]
    if getattr(args, "width", None):
        argv += ["--width", str(args.width)]
    if getattr(args, "height", None):
        argv += ["--height", str(args.height)]
    exit_after = getattr(args, "exit_after", None)
    if exit_after is not None:
        argv += ["--exit-after", str(int(exit_after))]
    return argv


def run_gui(args: argparse.Namespace) -> int:
    """Forward to the Qt shell owned by dev3 (contract section 9.6)."""
    app_module = _try_import("atreeviewer.app")
    argv: List[str] = gui_argv(args)
    if app_module is not None:
        for name in ("main", "run_gui"):
            entry = getattr(app_module, name, None)
            if not callable(entry):
                continue
            if _takes_argv(entry):
                return int(entry(argv) or 0)
            return int(entry() or 0)
        sys.stderr.write("atreeviewer.app exists but exposes no main() or run_gui() (owner dev3)\n")
        return EXIT_USAGE
    sys.stderr.write(
        "no GUI shell: atreeviewer.app is missing (owner dev3, contract 9.6); "
        "use 'python -m atreeviewer --cli --help' for the command interface\n"
    )
    return EXIT_GUI_MISSING


def cli_argv(args: argparse.Namespace, extra: Sequence[str]) -> List[str]:
    """Translate this parser into arguments atreeviewer.cli understands."""
    argv: List[str] = []
    if args.command:
        argv += ["--command", args.command]
    elif args.commands:
        argv += ["--commands", args.commands]
    elif args.json_stdio or args.cli or extra:
        argv.append("--json-stdio")
    if args.load:
        argv += ["--load", args.load]
    if args.stub_renderer:
        argv.append("--stub-renderer")
    if args.fallback_reader:
        argv.append("--fallback-reader")
    if args.stop_on_error:
        argv.append("--stop-on-error")
    if args.print_help:
        argv.append("--print-help")
    argv.extend(extra)
    return argv


def run_selftest(argv: Sequence[str]) -> int:
    """Run tests/selftest.py from this checkout and return its exit code."""
    import importlib.util
    import os

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(root, "tests", "selftest.py")
    if not os.path.isfile(script):
        sys.stderr.write("self test script not found: %s\n" % script.replace("\\", "/"))
        return EXIT_USAGE
    spec = importlib.util.spec_from_file_location("atreeviewer_selftest", script)
    if spec is None or spec.loader is None:
        sys.stderr.write("the self test script is not importable\n")
        return EXIT_USAGE
    module = importlib.util.module_from_spec(spec)
    sys.modules["atreeviewer_selftest"] = module
    spec.loader.exec_module(module)
    return int(module.main(list(argv)))


def report_info() -> int:
    """Say what this checkout can actually do, without starting anything."""
    from atreeviewer.cli.controller import HeadlessController

    controller = HeadlessController()
    for role in sorted(controller.backends()):
        sys.stdout.write("%-10s %s\n" % (role, controller.backends()[role]))
    controller.dispose()
    return EXIT_OK


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    raw = list(argv) if argv is not None else None
    args, extra = parser.parse_known_args(raw)
    if args.version:
        import atreeviewer

        sys.stdout.write("atreeviewer %s\n" % atreeviewer.__version__)
        return EXIT_OK
    if args.info:
        return report_info()
    if args.selftest:
        # anything the caller did not mean for the GUI belongs to the self test
        return run_selftest(extra)
    if extra:
        parser.error("unrecognized arguments: %s" % " ".join(extra))
    if args.cli or args.command or args.commands or args.json_stdio or args.print_help:
        from atreeviewer.cli.repl import main as cli_main

        return int(cli_main(cli_argv(args, ())))
    return run_gui(args)


if __name__ == "__main__":
    sys.exit(main())
