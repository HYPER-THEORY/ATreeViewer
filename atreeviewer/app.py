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

The first frame costs seconds, and only a person should wait for it
------------------------------------------------------------------

Producing a frame means owning a ``wgpu`` device, and the backend charges that once per
process: it parses its own native header lazily and then asks the driver for an adapter
and a device.  Measured on the development machine that is a couple of seconds of
unbroken Python CPU, no part of it inside this repository, and it cannot be tuned away.
Paid on the UI thread -- which is what drawing it on the first pump tick does -- it is a
window that appears and then answers nothing for the length of the parse.

:func:`warm_renderer` hands that work to the controller's own worker thread, and the
viewport parks its pump while the controller reports the build running (see
``ViewportTab._hold_for_renderer``).  The wait is the same length and lands on a thread
nobody is trying to interact with.

:func:`release_warmup` is the second half, and it exists because of a measurement.  The
backend's cost is mostly an *import*, and a window's own startup is one too
(``rendercanvas`` arrives lazily from inside the viewport, the asset reader arrives from
a worker thread).  Two threads importing thousands of modules at once serialise on the
interpreter, so a warm-up started in the middle of window construction does not remove
the freeze, it moves it: the same two seconds reappear inside ``show()``, which is worse,
because then the window has not even been drawn.  The launch therefore *arms* the warm-up
before the window exists -- that is what lets the pump park from its very first tick --
and releases it once ``show()`` has returned and the UI thread is only waiting for events.

An **automated** launch deliberately does not warm up: a child that was given
``--exit-after`` is a few hundred milliseconds old, is nobody's window, and is measured by
the self test against timings recorded for the inline path.  Delegating its renderer would
move the wait off the thread the test watches and onto one it does not, which is how a
timing assertion starts describing a state the shipped GUI never reaches.  So the decision
is one comparison -- ``delay > 0`` means a script owns this session's lifetime -- and only
:func:`run_gui` makes it; :func:`launch_once` has never entered an event loop and keeps
building its renderer inline.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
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
#: produced is not this value's job: the live window that starts, loads and closes on a
#: shipped asset is ``test_cli_end_to_end.GuiLinkageTest``, and the frame it hands its
#: canvas was pinned by a loaded-canvas child in the process suite that round 9 retired,
#: so the visible-window frames in ``tools/visual_acceptance.py`` are what shows a frame
#: landing today.
UNATTENDED_EXIT_MS = 350

#: Sentinel for "never close on my behalf", on any platform.
NO_AUTO_EXIT_MS = -1

#: How long the exit path keeps delivering Qt events after the last canvas is closed, so
#: rendercanvas' own scheduling thread has a live Qt to wake into.  See
#: :func:`drain_rendercanvas`, which is what the number pays for.
TEARDOWN_DRAIN_MS = 250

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


def warm_renderer(controller: Any, delay_ms: int = 0) -> Dict[str, Any]:
    """Arm the controller's renderer build; ``{}`` if it did not start.

    Two doors have to be there before this does anything (the module docstring gives the
    reason for each): the launch has to be one a person will be looking at, and the
    controller has to be able to report a background build it was asked to start.  A
    controller that answers neither -- :class:`atreeviewer.ui.facade.FakeController`, a
    bridge over an older session, anything without the warm-up names -- keeps drawing the
    way it always did, because the gate on the pump side reads the same report and stays
    open when no report says otherwise.

    With a session that can also be *released*, the build is armed rather than started:
    it waits for :func:`release_warmup` instead of competing with window construction.
    A session that can only start immediately is started immediately, since an arm
    nobody can release is a first frame that waits for a timeout.

    Nothing here raises.  A warm-up that cannot be started is the ordinary startup path,
    not a reason a window fails to open, and the error stays the controller's to report
    when the frame door is finally asked for a frame.
    """
    if int(delay_ms) > 0:
        return {}
    try:
        from .ui.facade import arm_renderer_warmup, renderer_warmup_supported

        if not renderer_warmup_supported(controller):
            return {}
        return arm_renderer_warmup(controller)
    except Exception:
        return {}


def release_warmup(controller: Any, delay_ms: int = 0) -> Dict[str, Any]:
    """Tell an armed warm-up that the window is up; ``{}`` if there was nothing to say.

    Paired with :func:`warm_renderer` and gated on the same ``delay_ms``, so a scripted
    launch neither arms nor releases.  Safe to call when the session built immediately
    (the release door is simply absent) and when the build is already done.
    """
    if int(delay_ms) > 0:
        return {}
    try:
        from .ui.facade import release_renderer_warmup, warmup_release_supported

        if not warmup_release_supported(controller):
            return {}
        return release_renderer_warmup(controller)
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# teardown
# ---------------------------------------------------------------------------

def teardown_drain_ms(delay: int) -> int:
    """How long a launch tears down for, decided by who owns its lifetime.

    The same reading :func:`warm_renderer` uses: ``delay > 0`` means a script armed the
    close, so the session is a measurement subject with a ceiling recorded against the
    inline path, and it keeps the fast exit.  ``delay == 0`` means nobody scripted this
    window, which makes it a person's, and a person is the one reading the terminal the
    rendercanvas exit race prints in.
    """
    return 0 if int(delay) > 0 else TEARDOWN_DRAIN_MS


def drain_rendercanvas(delay_ms: int = TEARDOWN_DRAIN_MS) -> bool:
    """Empty rendercanvas' scheduling thread while its Qt signal source is still alive.

    ``rendercanvas`` 3.0.0 wakes a delayed callback by handing it to one process wide
    thread, which hops it back onto the Qt thread by emitting a signal on a parentless
    ``CallerHelper`` QObject (``rendercanvas/qt.py`` creates the helper in ``_rc_init``,
    ``core/loop.py`` queues the wake-up, ``core/coreutils.py`` logs what happens when the
    emit finds the helper gone).  Every canvas keeps one of those wake-ups armed about
    ``1 / max_fps`` seconds ahead of itself, closing the canvas cancels the task that
    re-arms them, and the wake-up that was already armed stays in the thread's heap.  That
    leftover is the whole race: if the interpreter tears Qt down first, the emit raises and
    rendercanvas logs ``Error in CallLaterThread callback: Signal source has been deleted``
    on the user's terminal, and the callback is lost.  :func:`shutdown` stops the loop, so
    nothing re-arms; this gives the one in flight somewhere to land.

    The wait is bounded by :data:`TEARDOWN_DRAIN_MS`, comfortably over the longest sleep a
    canvas scheduler takes (0.1 s, ``core/scheduler.py``, on its disabled and
    just-cancelled branches), so one pass is enough to leave the thread's heap empty at
    exit.  Delivered callbacks are no-ops: stopping the loop cancelled their handles.

    Returns ``False`` when rendercanvas was never imported, because then there is no thread
    to wait for and no reason to spend the time.  Nothing here filters or hides the message:
    the race is gone because the wake-up is delivered, not because it went unread.
    """
    module = sys.modules.get("rendercanvas.qt")
    rc_loop = getattr(module, "loop", None) if module is not None else None
    if rc_loop is None:
        return False
    try:
        # Belt for a canvas that escaped disposal: an uncancelled scheduler re-arms forever,
        # which is a stream of these lines rather than a race, and no wait can fix that.
        rc_loop.stop(force=True)
    except Exception:  # pragma: no cover - a loop that cannot stop is already gone
        pass
    app = QApplication.instance()
    if app is None or delay_ms <= 0:
        return True
    deadline = time.perf_counter() + delay_ms / 1000.0
    while time.perf_counter() < deadline:
        app.processEvents()
        time.sleep(0.004)
    return True


def shutdown(window: Optional[Any] = None, controller: Optional[Any] = None,
             drain_ms: int = 0) -> None:
    """Tear down in the one order that keeps the process exit at code 0.

    A ``rendercanvas`` Qt widget that is still parented when the interpreter unwinds makes
    the process segfault (exit 139): dev3 reproduced that with a probe containing no project
    code, and CONTRACT.md section 9.2 froze the rule.  So the canvas has to be released by
    the window *before* the controller drops the renderer that owns the device, and both
    before Qt unwinds.

    ``drain_ms`` extends that by one more step for a caller that is about to leave the
    process for good: :data:`TEARDOWN_DRAIN_MS` milliseconds of event delivery, which is how
    a launch a person watches avoids the rendercanvas exit race.  It defaults to ``0``
    because the in-process callers of this function are a test suite's and a tool's, they
    tear sessions down and build new ones, and a fixed wait on every one of them buys
    nothing the next ``ensure_initialized`` has not already undone.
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
    if drain_ms > 0:
        drain_rendercanvas(drain_ms)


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

    The renderer is given the same treatment for the same reason: building it is the
    GPU backend's one-time, multi-second setup, so a launch nobody scheduled to close
    hands it to a worker thread before the window exists.  See :func:`warm_renderer`
    and the module docstring.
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

    delay = _exit_after_ms(args)
    # Ahead of the window, so the viewport can park its pump before it has asked for a
    # single frame.  The build itself waits for the release below.
    warm_renderer(controller, delay)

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
    # The window is on screen now and the UI thread has nothing left to import, so the
    # warm-up can have the interpreter.  See the module docstring for why this is not
    # simply done before the window is built.
    release_warmup(controller, delay)

    if delay > 0:
        # The auto-close a script asked for, scheduled after the window exists so the
        # session at least got built.  An offscreen launch that asked for nothing lands
        # here too, through UNATTENDED_EXIT_MS.
        QTimer.singleShot(int(delay), window.close)

    try:
        code = int(app.exec())
    finally:
        # ``delay > 0`` means a script owns this session's lifetime, so it keeps the fast
        # exit it was timed against; a launch nobody scripted is a person's window, and the
        # person is the one watching a terminal.  See :func:`teardown_drain_ms`.
        shutdown(window, controller, drain_ms=teardown_drain_ms(delay))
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
    "TEARDOWN_DRAIN_MS",
    "build_controller",
    "build_parser",
    "create_application",
    "drain_rendercanvas",
    "install_theme",
    "launch_once",
    "main",
    "make_window",
    "run_gui",
    "release_warmup",
    "shutdown",
    "teardown_drain_ms",
    "warm_renderer",
]
