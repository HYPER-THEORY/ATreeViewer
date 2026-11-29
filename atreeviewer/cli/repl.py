"""Stdin/stdout loop for the ATreeViewer CLI.

Owner: dev4. Contract section 6 defines two shapes:

    python -m atreeviewer.cli --json-stdio     one command per input line
    python -m atreeviewer.cli --command "..."   one shot, then exit

Both write exactly one JSON object per line to stdout and nothing else; all
diagnostics go to stderr. The exit code is 0 when every executed command
succeeded, 1 when a command reported an error, 2 when the REPL itself could not
run. The exit code never depends on a command that was never attempted.
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence, Tuple

from atreeviewer.cli import protocol
from atreeviewer.cli.controller import HeadlessController
from atreeviewer.cli.protocol import CommandError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m atreeviewer.cli",
        description="Interactive command interface for ATreeViewer. Commands are documented by 'help'.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json-stdio", action="store_true", help="read one command per line from stdin until EOF or quit")
    mode.add_argument("--command", metavar="TEXT", help="run one command line, print the reply and exit")
    mode.add_argument("--commands", metavar="TEXT", help="run several ';' separated command lines, print one reply per command")
    parser.add_argument("--load", metavar="FILE", help="load an .atree file before serving commands")
    parser.add_argument(
        "--stub-renderer",
        action="store_true",
        help="opt in to the CPU placeholder renderer instead of the real wgpu device",
    )
    parser.add_argument(
        "--fallback-reader",
        action="store_true",
        help="opt in to the bundled reader when atreeviewer.core.resource is missing",
    )
    parser.add_argument("--stop-on-error", action="store_true", help="exit after the first failed command")
    parser.add_argument("--print-help", action="store_true", help="print the command grammar and exit")
    return parser


def make_controller(args: argparse.Namespace) -> HeadlessController:
    """Build the session object the REPL and the GUI share (contract section 9.6).

    The default is the real stack: core resource, core camera, render device and
    ViewerRenderer. Both placeholder paths are opt in, so a self test run never
    measures them by accident (contract section 9.4).
    """
    renderer = None
    if args.stub_renderer:
        from atreeviewer.cli import _stub_renderer

        renderer = _stub_renderer.StubRenderer(None, "rgba8unorm", 64, 64)
    controller = HeadlessController(
        renderer=renderer,
        fallback_reader=bool(getattr(args, "fallback_reader", False)),
        stub_renderer=bool(args.stub_renderer),
    )
    if renderer is not None:
        controller.renderer_backend = "stub"
    return controller


def emit(reply: Tuple[bool, str, dict, float, str], stream=None) -> bool:
    ok, cmd, data, ms, err = reply
    line = protocol.envelope(ok, cmd, data, ms, err)
    target = stream if stream is not None else sys.stdout
    target.write(line + "\n")
    target.flush()
    return ok


def preload(controller: HeadlessController, path: str) -> bool:
    timer = protocol.Timer()
    try:
        data = controller.load(path)
        return emit((True, "load", data, timer.ms(), ""))
    except CommandError as exc:
        controller._errors += 1
        return emit((False, "load", {}, timer.ms(), str(exc)))


def run_line(controller: HeadlessController, line: str, stop_on_error: bool) -> Tuple[bool, bool]:
    """Execute one input line. Returns (all commands ok, quit requested)."""
    replies = controller.run_line(line)
    all_ok = True
    quit_requested = False
    for reply in replies:
        if reply[1] == "quit":
            quit_requested = True
        if not emit(reply):
            all_ok = False
            if stop_on_error:
                return all_ok, quit_requested
        all_ok = all_ok and reply[0]
        if quit_requested:
            break
    return all_ok, quit_requested


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    if args.print_help:
        sys.stdout.write(protocol.help_text() + "\n")
        return 0

    controller = make_controller(args)
    ok_all = True
    try:
        if args.load:
            ok_all = preload(controller, args.load) and ok_all
            if not ok_all and args.stop_on_error:
                return 1

        if args.command is not None:
            ok, _quit = run_line(controller, args.command, args.stop_on_error)
            ok_all = ok and ok_all
        elif args.commands is not None:
            for chunk in protocol.split_lines(args.commands):
                ok, quit_now = run_line(controller, chunk, args.stop_on_error)
                ok_all = ok and ok_all
                if quit_now or (not ok and args.stop_on_error):
                    break
        else:
            stream = sys.stdin
            while True:
                try:
                    line = stream.readline()
                except UnicodeDecodeError as exc:
                    sys.stderr.write("stdin is not valid text: %s\n" % exc)
                    return 2
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                ok, quit_now = run_line(controller, line, args.stop_on_error)
                ok_all = ok and ok_all
                if quit_now or (not ok and args.stop_on_error):
                    break
    except KeyboardInterrupt:
        sys.stderr.write("interrupted\n")
        return 2
    except BrokenPipeError:  # pragma: no cover - the reader went away
        sys.stderr.write("stdout closed\n")
        return 2
    finally:
        controller.dispose()

    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
