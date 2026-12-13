"""GUI entry point self tests (owner: dev3).

Run directly, no pytest:

    set QT_QPA_PLATFORM=offscreen
    python tests/test_ui_app.py

This suite owns the phase 2 acceptance items that are about the *process* rather
than about a widget:

* ``atreeviewer.app`` bootstraps a QApplication, the real controller and a
  1280x800 window, and tears everything down again (CONTRACT.md section 9.1(5)).
* :class:`atreeviewer.ui.facade.FakeController` is unreachable from ``app.main``
  (section 9.6): a machine without the CLI gets an error and a non zero code.
* The canvas lifetime probe section 9.2 froze is a committed test here, not a
  throwaway script: a child process builds a real ``rendercanvas``, releases it
  and must exit with code 0 instead of 139.
* The same loaded probe is where a *real* frame is proven: frames counted, elapsed
  milliseconds above zero, pixel evidence, an image pushed to the widget and an
  overlay naming the channel and that frame time (phase 3 item 4).
* ``python -m atreeviewer`` and ``python -m atreeviewer.app`` return 0 when told to
  close themselves, by flag or by ``ATREEVIEWER_GUI_EXIT_AFTER_MS``, and a bare
  offscreen launch closes itself without being asked (section 10.7).
* The idle pump is gated on visibility: a viewport nobody can see produces no frames,
  and the work it skipped is picked up when it comes back (``ViewportTab`` module
  docstring).  This is also what keeps the in-process cases from paying for GPU work
  that no test intends to look at.

Child processes are what make the exit-code assertions honest, so each one is kept
for a guarantee no other test carries.  The expensive part is not the interpreter: it
is mounting a real rendercanvas that has something to draw, measured here at about 3.0
s for the first frame and 25 ms for every frame after.  That cost is paid once, by the
loaded canvas probe, and every other frame assertion in this suite runs against frame
sources the suite owns.
"""

from __future__ import annotations

import ast
import inspect
import logging
import os
import subprocess
import sys
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from PySide6.QtCore import QEvent, QTimer, QSettings, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from atreeviewer import app as app_module  # noqa: E402
from atreeviewer.ui import status_text  # noqa: E402
from atreeviewer.ui.facade import (  # noqa: E402
    REPRESENTATION_KEYS, ControllerBridge, FakeController, assets_dir,
    boundary_shape_note, controller_target, default_representation, facade_value,
    missing_representation_keys, representation_items, representation_space,
    render_triples, reset_boundary_shape_note, satisfies_facade, supports_async_load,
)
from atreeviewer.ui.main_window import (  # noqa: E402
    DEFAULT_HEIGHT, DEFAULT_WIDTH, LOAD_AWAIT_MS, MainWindow,
)
from atreeviewer.ui.viewport_tab import (  # noqa: E402
    DEFAULT_IDLE_MS, FIRST_FRAME_ATTEMPTS, ViewportTab,
)

# dev4's harness owns the BLOCKED convention of CONTRACT.md section 9.4: a gate whose
# subject has not landed yet keeps its assertions and stops with a greppable line, so
# the debt shows up in the summary instead of being quietly deleted.
try:
    from tests import harness as _harness
except ImportError:  # pragma: no cover - direct run from inside tests/
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import harness as _harness

_APP_PY = os.path.join(_PKG_ROOT, "atreeviewer", "app.py")
#: The self test asset lives in the shared checkout, resolved the same way the
#: UI resolves it (worktrees are nested under the repository root).
_ASSET = os.path.join(assets_dir(), "Tree_Yoshino_Cherry_01_D.atree")


def _largest_asset() -> str:
    """The biggest ``.atree`` in the self test asset directory, by size on disk.

    The async responsiveness proof wants a load window longer than the tick interval it
    watches, and which file gives that is a property of the checkout rather than a name
    to remember here (section 10.9): the directory is listed and the largest asset wins.
    With nothing checked out it falls back to the standard self test asset, and the
    assertions adapt to the window that load actually measures.
    """
    folder = assets_dir()
    best_size = -1
    best_path = ""
    try:
        names = [name for name in os.listdir(folder)
                 if name.endswith(".atree")]
    except OSError:  # pragma: no cover - the asset dir ships with the repo
        names = []
    for name in names:
        path = os.path.join(folder, name)
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        if size > best_size:
            best_size = size
            best_path = path
    return best_path or _ASSET


#: A load slow enough for a 20 ms timer to be seen firing inside it, live derived.
_BIG_ASSET = _largest_asset()
#: Child scripts import the package from this checkout, not from site-packages.
_CHILD_BOOT = "import os, sys\nsys.path.insert(0, %r)\n" % _PKG_ROOT
_TEST_ORG = "ATreeViewerAppSelfTest"
_SETTINGS_SEQ = [0]


def _has_asset() -> bool:
    return os.path.isfile(_ASSET)


def _run_child(code: str, env: dict = None,
               timeout: float = 45.0) -> subprocess.CompletedProcess:
    """Run ``code`` in a fresh interpreter on the offscreen platform."""
    return _spawn([sys.executable, "-c", _CHILD_BOOT + code], env, timeout)


def _run_module(args, env: dict = None,
                timeout: float = 15.0) -> subprocess.CompletedProcess:
    """Run ``python -m atreeviewer`` the way dev4's launcher is meant to work.

    CONTRACT.md section 10.7 caps a GUI child at 15 seconds, and the app closes
    itself far sooner because ``_spawn`` always sets the offscreen platform; the
    timeout is a backstop, never the mechanism that ends the run.
    """
    return _spawn([sys.executable, "-m", "atreeviewer"] + list(args), env,
                  timeout)


def _run_app_module(args, env: dict = None,
                    timeout: float = 15.0) -> subprocess.CompletedProcess:
    """Run ``python -m atreeviewer.app``, the entry point this suite owns.

    dev4's ``__main__`` parser does not forward ``--exit-after`` yet (recorded as a
    cross-boundary request), so the flag form is proved against the app module,
    which parses it itself and is the documented automated start.
    """
    return _spawn([sys.executable, "-m", "atreeviewer.app"] + list(args), env,
                  timeout)


def _spawn(argv, env: dict, timeout: float) -> subprocess.CompletedProcess:
    child_env = dict(os.environ)
    child_env["QT_QPA_PLATFORM"] = "offscreen"
    child_env["PYTHONIOENCODING"] = "utf-8"
    # Unbuffered, because a hard process abort (a Windows fast fail is exit code
    # 3221226505) never flushes a block buffered pipe, which would turn a real
    # crash into an empty and therefore undiagnosable report.
    child_env["PYTHONUNBUFFERED"] = "1"
    if env:
        child_env.update(env)
    return subprocess.run(
        argv, cwd=_PKG_ROOT, env=child_env, stdin=subprocess.DEVNULL,
        timeout=timeout, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


#: CONTRACT.md section 10.7 gives a GUI child 15 seconds.  Nothing registered below
#: is meant to live anywhere near that, so the limit is a kill and a loud failure.
CHILD_LIFETIME_S = 25.0

#: What each registered child costs on this machine: one warm run of each, offscreen
#: platform, measured while phase 8 re-cut the timing gates.  A ceiling that is only a number
#: cannot be judged on a slower box -- nobody can tell a 16x margin from a 1.2x one -- so the
#: gates below name the measurement they sit above and print it, with the observed value,
#: when they trip.  Read these as roughly the standalone cost of one child.  ``setUpModule``
#: fires all five together, and a contended run of the same five measured 4.17-4.26 s for the
#: four children that only build a window and 4.94 s for the canvas child -- that is the box
#: floor for a PySide process here, not a per-test cost -- which is why the written bounds
#: below are the operative number and ``measured * CHILD_SLOWDOWN_NAMED`` only ever *raises* a
#: ceiling, never lowers one: raising ``exit_environment`` from its measured 0.52 to the 4.17
#: it costs in contention would lift its ceiling from 8 s to 16 s and let a child that hangs
#: for a quarter of the suite budget pass.  That is why only ``launch_switches`` moved when its
#: child changed in phase 9 (a 350 ms fixed settle window -- which lost the async decode on a
#: cold cache, the real flake this round fixed -- then a poll until the load reaches a terminal
#: phase) and ``canvas_loaded`` when the re-ask grew: they got measurably more work to do, so
#: the recorded launch_switches figure went 2.52 -> 4.11 -> 4.26 s.  ``canvas_loaded`` stays at
#: its written 4.49 even though it now costs 4.94 in contention, because a canvas teardown that
#: genuinely needs 4.94 s is exactly the regression that bound is there to notice.
#:
#: Phase 15 re-measured the five on this box, and the record says so rather than leaving the
#: phase 8 figures to be read as current.  Started together by :func:`_start_shared_children`
#: they now take 3.04-4.48 s for the three window launches, 3.19-4.59 s for ``launch_switches``
#: and 3.97-5.44 s for the canvas child; started one at a time, 2.77-3.98 s.  The three exit
#: figures below (0.52/0.74/0.52) do not describe any of those shapes: they match a launch that
#: closes before the driver warm up is reached (``ATREEVIEWER_GUI_EXIT_AFTER_MS=1`` measures
#: 0.37-0.54 s here, two quiet rounds apart), which is what a bare launch cost before CONTRACT.md
#: 10.22 made it build a device and present a frame.  Two consequences, both measured:
#:
#: * ``measured * CHILD_SLOWDOWN_NAMED`` is 3.12/4.44/3.12 s for the exit children, i.e. below
#:   their written 8.0/12.0/9.0 bounds, so the adaptive branch is inert for all three and the
#:   written number is the only one that can trip.  Against a real 4.48 s child that leaves the
#:   ``app_flag`` gate with 2.0x and ``exit_environment`` with 1.8x of room on a quiet box, and
#:   none at all on a saturated one (30.67 s measured for ``exit_environment`` while a
#:   teammate's run held the cores: a correct build, red).
#: * the branch is *live* for ``launch_switches``, which is how its ceiling reached 24.0 s.  The
#:   figures are therefore not raised below -- the point of this dict is to describe a bound, not
#:   to move one -- and the widening path is closed at the helper instead, by
#:   :data:`CHILD_HANG_ALLOWANCE_S`.
#: ``canvas_loaded`` is the one entry no gate reads: :func:`_child_ceiling_s` is called for
#: ``exit_environment``, ``exit_bare``, ``app_flag`` and ``launch_switches`` only.  Its figure
#: is kept because :func:`_child_gpu_tail` spends the same child's lifetime on the module budget
#: and a reader of the failure line needs to know what the child cost.
#: Two things about ``exit_environment`` changed in phase 15, and the figure is deliberately not
#: moved for either.  The launch is now :func:`child_exit_session`, a ``-c`` form that imports
#: this module so the child can time its own window; measured on a quiet schedule (witness 1.5x)
#: that costs 2.80/2.96/4.45 s at the registered 150ms, against 0.53-0.66 s for the same child
#: asked to close after 1ms and 0.50-0.54 s for the old literal ``python -m atreeviewer`` at 1ms
#: -- the module import costs a tenth of a second, and the window lifetime costs the rest.  The
#: figure stays at 0.52 anyway, because 2.80 x 6.0 would push the adaptive term to 16.8s and the
#: ceiling from the written 8.0s to :data:`CHILD_HANG_ALLOWANCE_S`: re-cutting a calibration
#: upward can only ever widen a gate, and widening this one is the failure direction this file
#: exists to prevent.  The child costs the suite no wall clock either: :func:`_start_shared_children`
#: fires all five together, so a 4.45s child hides inside the 4.94-5.44s canvas child, and the
#: gate that reads it is no longer a stopwatch -- it is the four report assertions in
#: :meth:`TestProcessExitCodes.test_environment_switch_closes_an_empty_window`, which hold at
#: whatever wall clock the box hands them.
CHILD_SECONDS_MEASURED = {
    "exit_environment": 0.52,
    "app_flag": 0.52,
    "exit_bare": 0.74,
    "launch_switches": 4.26,
    "canvas_loaded": 4.49,
}
#: How many times slower than that measurement a ceiling is willing to call a hang.  Used to
#: *describe* the margin, never to move a bound: a measured slowdown may raise a ceiling up to
#: twice its written value (so a legitimately slower machine is not told it regressed), and a
#: fast machine never gets to tighten one.
CHILD_SLOWDOWN_NAMED = 6.0

#: The highest ceiling the adaptive raise is allowed to reach, and it is a contract number
#: rather than a multiple: CONTRACT.md section 10.7 gives a GUI child 15 seconds, which is the
#: same figure the comment above :data:`CHILD_LIFETIME_S` quotes when it says nothing registered
#: here should live anywhere near the limit.  ``2.0 * written_s`` is not a cap in practice,
#: because it is relative to the written bound: ``launch_switches`` is written 12.0, so its
#: measured 4.26 x 6.0 = 25.6 s saturated at 24.0 s, one second under the reaper kill.  A
#: ceiling with a one second margin cannot be observed -- :func:`_reap_child` ends the child
#: first, so a 20 second regression is reported as a killed process with a non-zero exit code
#: instead of the named slow child this file exists to print, and a bound nobody can reach is
#: not a bound.  The same arithmetic applies to any exit child whose figure is ever re-cut at
#: its measured cost (4.26 x 6.0 saturates the written 12.0 exactly the same way), so the
#: allowance is written into the helper instead of being left to the calibration dict.
#: It only ever *lowers* a raised ceiling: ``max(written_s, ...)`` below keeps every written
#: bound, and a written bound above the allowance stays in force.
CHILD_HANG_ALLOWANCE_S = 15.0


def _child_ceiling_s(key: str, written_s: float) -> float:
    """The seconds this run allows child ``key``, given what the child actually took."""
    measured = float(CHILD_SECONDS_MEASURED.get(key, 0.0))
    raise_to = min(2.0 * written_s, measured * CHILD_SLOWDOWN_NAMED,
                   max(written_s, CHILD_HANG_ALLOWANCE_S))
    return max(written_s, raise_to)


def _load_condition() -> str:
    """What the machine was doing while this child ran, for a timing failure line.

    CONTRACT.md 10.31 makes every recorded tier second name the condition it was measured
    under, and a child timing failure is the same claim: ``exit_environment`` breaching 8 s on
    a box whose scheduler is stalling 60x is a different finding from a 30 ms launch switch
    regression, and the line has to say which one the reader is looking at.

    The witness belongs to dev4's :mod:`tests.harness` and its shape is still moving, so this
    calls into it rather than copying it, and degrades to a sentence that says there is no
    reading instead of turning a timing failure into an attribute error.
    """
    describe = getattr(_harness, "describe_witness", None)
    measure = getattr(_harness, "load_witness", None)
    if not callable(describe) or not callable(measure):
        return "load witness: tests.harness exposes no load_witness/describe_witness"
    try:
        return describe(measure())
    except Exception as exc:  # pragma: no cover - a failure line must not raise
        return "load witness unreadable: %s: %s" % (type(exc).__name__, exc)


def _child_slow_message(key: str, elapsed: float, written_s: float, tail: str = "") -> str:
    """A timing failure that says what was observed and how much room was allowed."""
    ceiling = _child_ceiling_s(key, written_s)
    measured = CHILD_SECONDS_MEASURED.get(key)
    margin = "ceiling %.1fs is %.1fx the %.2fs this box measured" % (
        ceiling, ceiling / measured, measured) if measured else "no measurement recorded"
    return ("%s child took %.2fs (limit %.2fs; %s); %s; tail %r"
            % (key, elapsed, ceiling, margin, _load_condition(), tail[-400:]))

#: The one foreign line a GUI child is allowed to print, and the whole reason it is
#: allowed.  rendercanvas 3.0.0 wakes its process wide ``CallLaterThread`` to hop a
#: delayed callback onto the Qt thread by emitting a signal on a parentless
#: ``CallerHelper`` QObject (``rendercanvas/qt.py:293`` creates it, ``qt.py:331-333``
#: emits, ``core/loop.py:569`` queues it); when that QObject has already lost its C++
#: side -- which is what interpreter teardown does -- the emit raises and rendercanvas
#: logs exactly this.  The reproduction needs no ATreeViewer object at all: a bare
#: ``QApplication``, ``from rendercanvas.qt import loop``, ``loop._ensure_initialized()``,
#: ``loop.call_later(0.35, cb)``, then ``shiboken6.delete(loop._caller)`` and spin the Qt
#: loop for a second, which prints this line and drops the callback.  The child sees it at
#: interpreter teardown, when no in-test wait can catch it, but the same demolition is
#: reproducible while the test process is alive:
#: :meth:`TestCanvasTeardownOrder.test_the_exit_race_reproduces_inside_rendercanvas_alone`
#: does exactly that and asserts the record, the dropped callback and the recovery.  What our
#: own close path owes is pinned by
#: :meth:`TestCanvasTeardownOrder.test_the_close_path_makes_rendercanvas_log_nothing`.
#: The assertion in :func:`_exit_noise_findings` excuses this exact text, and only after the
#: child's own :data:`PROBE_MARKER` line, so a real error cannot hide behind it.  Its rules
#: are proven on purpose -- including the ones no green run ever reaches -- by
#: :class:`TestExitNoiseClassifier`.
RC_EXIT_RACE = "Error in CallLaterThread callback: Signal source has been deleted"

#: The literal every canvas child prints once its own work is done.  The noise filter orders
#: the child's output against this line, so it is one constant shared by the child body and
#: the parent's assertion instead of a copy of the string on each side -- a marker only the
#: child knows is a filter that can never find it, which is how the previous version of this
#: gate read ``self.probe_ok``, an attribute nothing ever set.
PROBE_MARKER = "probe_ok"

#: How many times one child may lose a queued callback at exit.  Two is the observed worst
#: case: a session with canvases in two tabs tears the loop down twice.  A third hit is a
#: different story, so the filter says so instead of excusing it.
RC_EXIT_RACE_MAX_HITS = 2

#: Registered launches, by key.  Filled by :func:`_register_children`.
_CHILD_LAUNCHES = {}
#: Started children, by key, with their recorded result.
_CHILD_SLOTS = {}


def _popen(argv, env: dict):
    """Start a child with the environment :func:`_spawn` builds, without waiting."""
    child_env = dict(os.environ)
    child_env["QT_QPA_PLATFORM"] = "offscreen"
    child_env["PYTHONIOENCODING"] = "utf-8"
    child_env["PYTHONUNBUFFERED"] = "1"
    if env:
        child_env.update(env)
    return subprocess.Popen(
        argv, cwd=_PKG_ROOT, env=child_env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace")


def _start_child(key: str) -> dict:
    """Launch a registered child in the background and return its slot."""
    if key not in _CHILD_LAUNCHES:
        _register_children()
    argv, env = _CHILD_LAUNCHES[key]
    slot = {"proc": _popen(argv, env), "start": time.perf_counter(), "done": False,
            "text": "", "code": None, "elapsed": 0.0}
    slot["thread"] = threading.Thread(target=_reap_child, args=(slot,), daemon=True,
                                      name="ui-child-" + key)
    _CHILD_SLOTS[key] = slot
    slot["thread"].start()
    return slot


def _reap_child(slot: dict) -> None:
    """Collect one started child off the test thread and record how long it lived.

    The read has to happen as soon as the child ends, not when a test eventually asks
    for it, because the whole point of starting a child early is that its lifetime
    overlaps the work of every other test.
    """
    try:
        text, _extra = slot["proc"].communicate(timeout=CHILD_LIFETIME_S)
    except subprocess.TimeoutExpired:  # pragma: no cover - a hung child is a failure
        slot["proc"].kill()
        text, _extra = slot["proc"].communicate()
        # The kill is the only bound a child that ignores its close timer can reach, so the
        # line has to carry the bound and the machine condition: an unattended launch that
        # hangs because the box is oversubscribed is a different finding from one that hangs
        # because the switch was never applied, and the exit code alone cannot tell them apart.
        text = (text or "") + chr(10) + (
            "CHILD TIMEOUT: the child did not close itself within %.1fs (kill bound is "
            "CHILD_LIFETIME_S); %s" % (CHILD_LIFETIME_S, _load_condition()))
    slot["code"] = slot["proc"].returncode
    slot["elapsed"] = time.perf_counter() - slot["start"]
    slot["text"] = text or ""
    slot["done"] = True


def _child(key: str, wait_s: float = 90.0) -> subprocess.CompletedProcess:
    """The outcome of a registered child, started on first use and shared after.

    ``elapsed`` is the child's own lifetime rather than the time a test spent looking
    at it, so an early start cannot invent a slow launch or hide a fast one.
    """
    slot = _CHILD_SLOTS.get(key)
    if slot is None:
        slot = _start_child(key)
    slot["thread"].join(wait_s)
    if not slot["done"]:
        raise AssertionError("child '%s' did not finish within %.0fs" % (key, wait_s))
    result = subprocess.CompletedProcess(slot["proc"].args, slot["code"],
                                         slot["text"], "")
    result.elapsed = slot["elapsed"]
    return result


def _start_shared_children() -> None:
    """Fire every registered child now so the cheap in process work overlaps them.

    The suite's cost is dominated by waiting on interpreters and on one driver warm up
    frame, none of which gets faster because an assertion runs in between.  Starting the
    children up front is the setup half of CONTRACT.md section 10.8's "trim setup cost
    rather than assertions": the assertions below are the same ones, on the same
    children, with the same measured lifetimes.
    """
    _register_children()
    for key in sorted(_CHILD_LAUNCHES):
        if key not in _CHILD_SLOTS:
            _start_child(key)


def setUpModule() -> None:
    """Give every runner the pre start that :func:`main` gives itself.

    ``main`` is not the only way this suite runs: ``tests/selftest.py`` loads the module
    through :mod:`unittest` and never calls it, so the registered children started one at a
    time inside whichever test asked for them.  On the run this phase opened with that cost
    7.1 s of serial waiting in :class:`TestProcessExitCodes` and 2.6 s more in the canvas
    probe, while five interpreters that were going to run anyway sat idle behind every other
    class.  The fixture is the setup half of CONTRACT.md section 10.8's "trim setup cost
    rather than assertions" -- no assertion moved, no child was dropped, and every number the
    gates read is still the child's own measured lifetime rather than a test's wait.
    """
    _start_shared_children()


def _register_children() -> None:
    """Declare the launches this suite needs, once, against the real entry points."""
    if _CHILD_LAUNCHES:
        return
    # The environment switch is proved from inside the process it starts
    # (:func:`child_exit_session`): a parent holding a stopwatch cannot separate a window that
    # was up for the 150ms it asked for from one closed after 1ms, because both outlive the
    # interpreter start they are compared against.  ``exit_bare`` below stays the literal
    # ``python -m atreeviewer`` form, which is what CONTRACT.md 10.7's 120 second hang was, and
    # what dev4's own suite launches verbatim.
    _register_child("exit_environment",
                    [sys.executable, "-c", _CHILD_BOOT + _EXIT_CHILD],
                    {app_module.EXIT_AFTER_ENV: "150"})
    _register_child("exit_bare", [sys.executable, "-m", "atreeviewer"],
                    {app_module.EXIT_AFTER_ENV: ""})
    _register_child("app_flag",
                    [sys.executable, "-m", "atreeviewer.app",
                     "--exit-after", "150", "--nonsense"],
                    {app_module.EXIT_AFTER_ENV: ""})
    if _has_asset():
        _register_child("canvas_loaded",
                        [sys.executable, "-c",
                         _CHILD_BOOT + ("sys.argv = ['probe', %r]" + chr(10)) % _ASSET
                         + _CANVAS_PROBE])
    else:  # pragma: no cover - the asset ships with the repository
        _register_child("canvas_empty",
                        [sys.executable, "-c", _CHILD_BOOT + _CANVAS_PROBE])
    # The launch switches go through dev4's parser, in a process of their own: which
    # size the shell was asked for, which size the widget became, and whether the asset
    # named on the command line was handed to the background load.
    _register_child("launch_switches",
                    [sys.executable, "-c",
                     _CHILD_BOOT
                     + ("sys.argv = ['probe', %r]" + chr(10))
                     % (_ASSET if _has_asset() else "")
                     + _SIZE_SWITCH_CHILD])


def _register_child(key: str, argv, env: dict = None) -> None:
    _CHILD_LAUNCHES[key] = (list(argv), dict(env or {}))


def _app() -> QApplication:
    return app_module.create_application([])


def _live_tops() -> int:
    instance = QApplication.instance()
    if instance is None:
        return 0
    return len(instance.topLevelWidgets())


def _live_top_names(limit: int = 8) -> str:
    """Class names of the live top level widgets, for the leak report."""
    instance = QApplication.instance()
    if instance is None:
        return ""
    names = [type(widget).__name__ for widget in instance.topLevelWidgets()]
    return ", ".join(names[:limit]) + (" ..." if len(names) > limit else "")


def _flush_deletes() -> None:
    instance = QApplication.instance()
    if instance is not None:
        instance.sendPostedEvents(None, QEvent.DeferredDelete)


def _pump(times: int = 4) -> None:
    for _ in range(times):
        QApplication.processEvents()


def _open(window, path, wait_ms: int = 2000):
    """``open_path`` plus the bounded hand driven wait, for a finished load.

    CONTRACT.md section 5 makes loading asynchronous, so a test that needs the asset in
    place has to say so explicitly.  A test that wants the *loading window* calls
    ``open_path`` directly and watches the event loop; only the polling driver differs.
    """
    result = window.open_path(str(path), wait_ms=int(wait_ms))
    _pump(2)
    return result


def _beat_report(marks, window_ms: float, tick_ms: int) -> dict:
    """Summarise when tick callbacks actually landed, on the clock that recorded them.

    Every number is relative to the same ``time.perf_counter()`` base as ``marks``, so
    the report can be compared with a measured interval without mixing clocks -- which
    is what the arithmetic in :func:`_spin_load`'s callers used to do wrong.
    """
    marks = sorted(marks)
    gaps = [(b - a) * 1000.0 for a, b in zip(marks, marks[1:])]
    ordered = sorted(gaps)
    return {
        "count": len(marks),
        "window_ms": float(window_ms),
        "covered_ms": (marks[-1] - marks[0]) * 1000.0 if len(marks) > 1 else 0.0,
        "mean_gap_ms": (sum(gaps) / len(gaps)) if gaps else float(window_ms),
        "median_gap_ms": ordered[len(ordered) // 2] if ordered else float(window_ms),
        "max_gap_ms": ordered[-1] if ordered else float(window_ms),
        "tick_ms": int(tick_ms),
    }


_BEAT_MS: dict = {}


def _idle_beat_ms(tick_ms: int, sample_ms: float = 160.0) -> float:
    """How often a ``tick_ms`` QTimer really lands in this process with nothing loading.

    A timing bound has to scale with the interval the event loop can deliver, not with the
    number handed to ``setInterval``: that number is a request, and the honest reference for
    it is a measurement taken here, now, on this machine and this GPU contention.  Measured
    once per process and cached, because the answer is a property of the platform.
    """
    cached = _BEAT_MS.get(int(tick_ms))
    if cached is not None:
        return cached
    from PySide6.QtCore import QTimer

    app = _app()
    marks = []
    timer = QTimer()
    timer.setInterval(int(tick_ms))
    timer.timeout.connect(lambda: marks.append(time.perf_counter()))
    timer.start()
    started = time.perf_counter()
    while (time.perf_counter() - started) * 1000.0 < max(tick_ms * 8.0, sample_ms):
        QApplication.processEvents()
        time.sleep(0.001)
    timer.stop()
    gaps = [(b - a) * 1000.0 for a, b in zip(marks, marks[1:])]
    if len(gaps) < 3:
        raise AssertionError(
            "this process delivered %i timer callbacks of %i ms in %.0f ms with no load "
            "running, so no timing claim made here can be measured"
            % (len(marks), int(tick_ms), sample_ms))
    beat = sum(gaps) / len(gaps)
    _BEAT_MS[int(tick_ms)] = beat
    return beat


def _beat_line(beat: dict) -> str:
    """One ASCII line describing a tick report, so an assertion message carries its own data."""
    return ("count=%i window=%.1f ms covered=%.1f ms mean=%.2f ms median=%.2f ms "
            "max=%.2f ms" % (beat["count"], beat["window_ms"], beat["covered_ms"],
                             beat["mean_gap_ms"], beat["median_gap_ms"],
                             beat["max_gap_ms"]))


def _spin_load(window, tick_ms: int = 20, deadline_ms: float = 6000.0):
    """Turn the event loop across a whole load, timing every tick and where it ended.

    The loop keeps spinning for two tick intervals *after* the load reports, so ticks
    that a blocked UI thread would only deliver afterwards are visible as a late burst
    instead of passing as concurrency.  Returns ``(inside, after, spin_ms, state, beat)``:
    ``inside`` counts the callbacks that landed while the load was still running,
    ``after`` the ones after it finished, ``state`` the window's own load report, and
    ``beat`` the :func:`_beat_report` of the inside ticks, whose ``window_ms`` is the
    loading window measured on the *timer's* clock -- the only window the tick count can
    honestly be divided by.  The worker's ``elapsed_ms`` starts before this timer is armed
    and ends before the readiness poll notices, so it is reported, never used as the
    denominator.
    """
    from PySide6.QtCore import QTimer

    marks = []
    timer = QTimer()
    timer.setInterval(int(tick_ms))
    timer.timeout.connect(lambda: marks.append(time.perf_counter()))
    timer.start()
    started = time.perf_counter()
    deadline = started + max(0.0, float(deadline_ms)) / 1000.0
    finished = None
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        if finished is None:
            if window.load_state().get("phase") != "running":
                finished = time.perf_counter()
        elif time.perf_counter() - finished >= 2 * tick_ms / 1000.0:
            break
        time.sleep(0.001)
    if finished is None:
        finished = time.perf_counter()
    QApplication.processEvents()
    timer.stop()
    state = window.load_state()
    inside = [mark for mark in marks if mark < finished]
    after = [mark for mark in marks if mark >= finished]
    beat = _beat_report(inside, (finished - started) * 1000.0, int(tick_ms))
    return inside, after, (time.perf_counter() - started) * 1000.0, state, beat


def _fresh_settings() -> QSettings:
    """A scratch dock-state store, so the suite never writes the real one."""
    _SETTINGS_SEQ[0] += 1
    settings = QSettings(_TEST_ORG, "run{0}".format(_SETTINGS_SEQ[0]))
    settings.clear()
    settings.sync()
    return settings


def _probe_value(stdout: str, key: str) -> str:
    for line in stdout.splitlines():
        if line.startswith(key + " "):
            return line.split(None, 1)[1].strip()
    return ""


def _parse_row(text: str) -> list:
    """The inverse of :func:`_row_text`, for a parent reading its child's report.

    A row the child could not measure comes back as an empty list, and
    :func:`assert_gradient_rows` fails on that instead of skipping it: "none" on the wire has to
    be a failed gate, because the startup frame this phase retired printed real rows.
    """
    parts = [part.strip() for part in str(text or "").split(",")]
    if len(parts) < 3:
        return []
    try:
        return [int(part) for part in parts[:3]]
    except ValueError:
        return []


def _asset_name(reply) -> str:
    """The ``asset`` field of a frame reply as a bare file name.

    :func:`_asset_text` caps a path at 60 characters so a stdout line stays readable, and a
    Windows asset path is longer than that, so a gate that has to *name* the asset reads its
    basename instead.  ``"none"`` and ``"missing"`` pass through: they are the two answers a
    loaded session must not give, and truncating them would hide the difference.
    """
    if not isinstance(reply, dict) or "asset" not in reply:
        return "missing"
    value = reply.get("asset")
    if value is None:
        return "none"
    return os.path.basename(str(value).replace("\\", "/"))


def _probe_fields(stdout: str, key: str) -> dict:
    """Parse a ``key name=value name=value`` probe line into a dict."""
    fields = {}
    for token in _probe_value(stdout, key).split():
        name, sep, value = token.partition("=")
        if sep:
            fields[name] = value
    return fields


def _asset_text(reply) -> str:
    """One printable word for the ``asset`` field of a frame reply.

    ``"none"`` is the empty session -- the value the controller publishes when it holds no
    resource -- ``"missing"`` is a frame source that does not answer the field at all, and any
    other word is the path the frame was drawn from.  The gate has to tell all three apart: the
    first is what makes the viewport say "no asset loaded", the second sends it back to the
    facade query, and a path is the state in which the sentence must be gone.
    """
    if not isinstance(reply, dict) or "asset" not in reply:
        return "missing"
    value = reply.get("asset")
    return "none" if value is None else str(value)[:60]


def _row_text(value) -> str:
    """One RGB row as a printable triple ("189,195,199"), or ``"none"`` for no evidence.

    A child process reports its picture on stdout, so the pixel gate needs a transport that
    survives print/parse: comma separated keeps the row in one field for :func:`_probe_value`,
    and ``"none"`` stays distinguishable from a real row -- ``"0,0,0"`` is the retired all
    black startup frame, and it has to arrive as a row the tolerance can reject, not as absent
    evidence the gate could read either way.
    """
    if not isinstance(value, (list, tuple)) or len(value) < 3:
        return "none"
    return ",".join(str(int(v)) for v in list(value)[:3])


def _exit_noise_findings(stdout: str, marker: str = PROBE_MARKER,
                         limit: int = RC_EXIT_RACE_MAX_HITS) -> list:
    """Why a child's rendercanvas teardown noise is not excusable, as a list of reasons.

    Pure: it reads the child's captured stdout and never touches a canvas, an event loop or
    the clock, so it is the half of the canvas-lifetime gate that can be tested on purpose
    instead of waiting for the exit race to appear in one run out of ten.  An empty list
    means "nothing needs excusing" or "everything that appeared is the recorded race, in the
    recorded order, under the cap"; every non-empty entry is a sentence explaining the
    exception the filter refused to swallow, and
    :meth:`TestCanvasLifetimeProbe._assert_only_known_exit_noise` turns the list into the
    assertion failure verbatim.

    Three properties are required together, because a filter that only counts is a filter
    that hides: the line has to be exactly :data:`RC_EXIT_RACE` (a different
    ``CallLaterThread`` failure is a real error wearing the race's coat), it has to arrive
    after the child printed ``marker`` (before it, work the child owns failed), and the count
    has to stay under ``limit`` (a stream of them is a scheduler that was never stopped, which
    is ours).  A child that never reaches its marker cannot be ordered at all, so that is a
    finding too rather than a licence to excuse whatever arrived.
    """
    hits = [(start, body) for start, body in _numbered_lines(stdout)
            if "Error in CallLaterThread callback" in body]
    if not hits:
        return []
    # rendercanvas logs through the root logger with no handler of ours, so what lands in the
    # child's captured output is the bare message: a line carrying this text but not equal to
    # it is a different failure wearing the race's coat, and it is not excusable anywhere.
    impostors = [body for _, body in hits if body != RC_EXIT_RACE]
    findings = []
    if impostors:
        findings.append(
            "%d CallLaterThread failure(s) are not the recorded rendercanvas exit race, so "
            "they are real errors rather than teardown noise: %r"
            % (len(impostors), impostors))
    races = [body for body in [line for _, line in hits] if body == RC_EXIT_RACE]
    marker_at = -1
    for start, body in _numbered_lines(stdout):
        if body == marker:
            marker_at = start
            break
    if marker_at < 0:
        findings.append(
            "the child never printed its %r marker, so its teardown noise cannot be ordered "
            "against its own work" % marker)
        return findings
    early = [body for start, body in hits
             if body == RC_EXIT_RACE and start < marker_at]
    if early:
        findings.append(
            "%d rendercanvas exit race(s) appeared before the child finished, so they are "
            "not teardown noise: %r" % (len(early), early))
    if len(races) > limit:
        findings.append(
            "%d rendercanvas exit races in one child (cap %d): a live scheduler is still "
            "queueing work at exit: %r" % (len(races), limit, races))
    return findings


def _numbered_lines(stdout: str) -> list:
    """``[(offset, stripped line)]`` for a child's captured output.

    The exit-noise filter needs positions, not matches: the race line repeats verbatim, and
    ``stdout.find(line)`` scores every copy at the position of the first one, so a single
    early hit is reported as several and a hit that follows an identical earlier copy reads as
    arriving before the marker it actually arrived after.
    """
    rows = []
    cursor = 0
    for raw in stdout.splitlines(True):
        rows.append((cursor, raw.strip()))
        cursor += len(raw)
    return rows


def _pixels_have_content(pixels) -> bool:
    """Live derived pixel evidence: any of several documented shapes.

    The frame reply's pixel block is dev2's readback report, and its shape is not
    frozen: a count, a buffer length, a coverage string or an array shape all say the
    same thing, which is that a frame was sampled.  Nothing here invents a number.
    """
    values = list(dict(pixels or {}).values())
    if any(isinstance(value, (int, float)) and not isinstance(value, bool)
           and value > 0 for value in values):
        return True
    return any(isinstance(value, (bytes, bytearray, str)) and value
               for value in values)


class _StubController(object):
    """Enough of a session for the ``--controller`` override to be exercised.

    Deliberately *not* a :class:`FakeController`: the app must hand the window
    whatever the caller asked for, so the test can tell the two apart.
    """

    def __init__(self) -> None:
        self.loaded = ""
        self.dispose_count = 0

    def load(self, path):
        if not os.path.isfile(str(path)):
            raise FileNotFoundError(str(path))
        self.loaded = str(path)
        return {"ok": True, "nodes": 0}

    def nodes(self):
        return []

    def dispose(self):
        self.dispose_count += 1


_STUB_PATH = "{0}._StubController".format(__name__)

#: Which submenu reads which controller accessor.  The names are the documented
#: ones from CONTRACT.md section 10.2 (either a method or a plain attribute is
#: accepted); the *values* are read live by the test, never written here.
_MENU_SOURCES = {
    "channel": (("available_channels",), ("channel",)),
    "backend": (("voxel_backends",), ("voxel_backend",)),
    # Ruling 10.67: what one drawn voxel box stands for.  Same submenu shape as the
    # backend -- the controller offers the names, the menu shows exactly those.
    "granularity": (("voxel_granularities",), ("voxel_granularity",)),
    "color": (("color_modes", "vertex_color_modes"),
              ("color_mode", "vertex_color_mode")),
    "layers": (("debug_layers_offered", "debug_layers"), ()),
}
_MENU_ATTRS = {"channel": "channel_menu", "backend": "backend_menu",
               "granularity": "granularity_menu",
               "color": "color_menu", "layers": "layers_menu"}


def entry_id(action) -> str:
    """The controller id one menu entry switches, however its text is spelled.

    Ruling 10.46 title-cases what a person reads, so ``str(action.text())`` is no longer the id
    a submenu was built from: the entries carry it in ``setData`` and the label is display only.
    The text stays as the fallback, because a group whose controller already reports the name it
    shows (the debug layers) needs no data, and an entry without either is the bug worth naming.
    """
    data = action.data()
    return str(data) if data is not None else str(action.text())


def layers_state_map(session) -> dict:
    """The controller's own on/off answer for every layer it offers (section 10.2).

    ``debug_state()`` is allowed to answer with the layer map directly or to nest it under
    ``layers``; both spellings are read here, and the result is restricted to the names the
    controller itself offered.  That way the menu can be compared against the live probe
    entry by entry without this file deciding what a layer state *is* -- which names exist
    and whether each is on are both read out of the running controller.
    """
    raw: dict = {}
    for probe in ("debug_state", "debug_layers_state", "debug_layers"):
        value = getattr(session, probe, None)
        if callable(value):
            try:
                value = value()
            except Exception:
                continue
        if isinstance(value, dict):
            raw = value
            break
    nested = raw.get("layers")
    if isinstance(nested, dict):
        raw = nested
    names: list = []
    for probe in ("debug_layers_offered", "debug_layers"):
        value = getattr(session, probe, None)
        if callable(value):
            try:
                value = value()
            except Exception:
                continue
        if isinstance(value, (list, tuple, set)):
            names = [str(item) for item in value]
            break
    keys = names or sorted(str(name) for name in raw)
    return dict((name, bool(raw.get(name, False))) for name in keys)


class _BrokenRenderer(object):
    """A frame source whose every draw fails, for the render error path.

    ``set_renderer`` is the documented injection hook, so the UI can be driven into
    a genuine render failure without touching dev2's package.  ``last_frame_ms``
    deliberately still answers: the point under test is that a failing draw keeps the
    last real frame's number and produces one status line, not none and not twelve.
    """

    def __init__(self) -> None:
        self.calls = 0
        self.disposes = 0

    def render(self, *args, **kwargs):
        self.calls += 1
        raise RuntimeError("boom")

    def last_frame_ms(self):
        return 12.5

    def dispose(self):
        self.disposes += 1


class _TupleRepresentationSession(object):
    """A live session whose representation boundary was changed to tuples.

    Section 10.1 is dev4's to own, so the UI cannot test it by fixing a shape in
    place; it can only prove that a *violation* is reported and survived.  This proxy
    forwards everything to the real controller and deforms only the two representation
    replies, into the tuple form that broke the phase 2 run.
    """

    def __init__(self, session, nodes, rows) -> None:
        self._session = session
        tuples = []
        for row in rows:
            if isinstance(row, dict):
                tuples.append(tuple(row.get(key) for key in REPRESENTATION_KEYS))
            elif isinstance(row, (tuple, list)) and row:
                # The boundary already answers with a sequence (this build does), so
                # the violation is handed on unchanged: what is under test is that the
                # UI survives and reports it, not how the sequence was made.
                tuples.append(tuple(row))
        self._tuples = tuples
        self._by_node = {}
        for index, node in enumerate(nodes):
            if index < len(tuples):
                self._by_node[int(node)] = tuples[index]

    def __getattr__(self, name):
        return getattr(self._session, name)

    def default_representation(self, node):
        return self._by_node.get(int(node)) or (
            self._tuples[0] if self._tuples else None)

    def representations(self, node):
        row = self.default_representation(node)
        return [row] if row else []


class _NoDrawListSession(object):
    """The same session with its ``render_items`` door taken away.

    Ruling 10.36 makes the session answer for the draw list, and :func:`render_triples`
    only rebuilds it per selected node when that door is missing.  This wrapper is how a
    test gets forced down the degraded route without editing the product.
    """

    def __init__(self, session) -> None:
        self._session = session

    def __getattr__(self, name):
        if name in ("render_items", "draw_list"):
            raise AttributeError(name)
        return getattr(self._session, name)


class _NoAsyncLoad(object):
    """A live session with its background load taken away.

    CONTRACT.md section 5 only allows the window to decode inline when the controller
    cannot do it itself, and even then the mode has to be reported rather than quietly
    assumed.  That branch is otherwise unreachable against the real session, so this proxy
    forwards every name except the async command and readiness spellings: the window then
    has to discover the missing capability from the surface it was handed, which is the
    behaviour under test, and not from a controller class name written down in the UI.
    """

    hidden = ("load_async", "start_load", "load_background",
              "wait", "wait_for_load", "await_load",
              "pending_load", "load_pending", "can_async_load")

    def __init__(self, session) -> None:
        self._session = session

    def __getattr__(self, name):
        if name in _NoAsyncLoad.hidden:
            raise AttributeError(name)
        return getattr(self._session, name)


# ---------------------------------------------------------------------------
# public surface of atreeviewer.app
# ---------------------------------------------------------------------------

class TestAppSurface(unittest.TestCase):

    def test_module_exports_the_entry_points(self):
        for name in ("main", "run_gui", "launch_once", "build_controller",
                     "create_application", "install_theme", "make_window",
                     "shutdown", "build_parser"):
            self.assertTrue(callable(getattr(app_module, name, None)),
                            "atreeviewer.app.%s is missing" % name)
            self.assertIn(name, app_module.__all__)

    def test_exit_codes_are_distinct(self):
        codes = [app_module.EXIT_OK, app_module.EXIT_USAGE,
                 app_module.EXIT_NO_CONTROLLER, app_module.EXIT_NO_RENDERER]
        self.assertEqual(codes[0], 0)
        self.assertEqual(len(set(codes)), len(codes))

    def test_parser_defaults_to_the_brief_window_size(self):
        args = app_module.build_parser().parse_args([])
        self.assertEqual(args.width, DEFAULT_WIDTH)
        self.assertEqual(args.height, DEFAULT_HEIGHT)
        self.assertEqual((DEFAULT_WIDTH, DEFAULT_HEIGHT), (1280, 800))
        self.assertFalse(args.no_theme)
        self.assertEqual(args.exit_after, 0)
        self.assertIsNone(args.load)

    def test_parser_accepts_the_launch_line_contract(self):
        args = app_module.build_parser().parse_args(
            ["--load", "a.atree", "--width", "900", "--height", "500",
             "--layout", "grid", "--exit-after", "120", "--no-theme",
             "--controller", _STUB_PATH])
        self.assertEqual(args.load, "a.atree")
        self.assertEqual((args.width, args.height), (900, 500))
        self.assertEqual(args.layout, "grid")
        self.assertEqual(args.exit_after, 120)
        self.assertTrue(args.no_theme)
        self.assertEqual(args.controller, _STUB_PATH)

    def test_exit_after_prefers_the_flag_then_the_environment(self):
        """Section 10.7: the auto close switch works on every platform.

        The offscreen default is what keeps a bare ``python -m atreeviewer`` from
        hanging a suite, so the platform is part of the input and is read live here
        rather than assumed.
        """
        parser = app_module.build_parser()
        previous = os.environ.get(app_module.EXIT_AFTER_ENV)
        previous_platform = os.environ.get("QT_QPA_PLATFORM")
        offscreen = "offscreen"
        try:
            os.environ["QT_QPA_PLATFORM"] = offscreen
            os.environ[app_module.EXIT_AFTER_ENV] = "400"
            self.assertEqual(
                app_module._exit_after_ms(parser.parse_args([])), 400)
            self.assertEqual(
                app_module._exit_after_ms(parser.parse_args(
                    ["--exit-after", "60"])), 60)
            # Junk is not a request, but under offscreen an unattended launch still
            # has to terminate on its own.
            for junk in ("", "abc", "0"):
                os.environ[app_module.EXIT_AFTER_ENV] = junk
                self.assertEqual(
                    app_module._exit_after_ms(parser.parse_args([])),
                    app_module.UNATTENDED_EXIT_MS,
                    "environment value %r must fall back to the unattended close"
                    % junk)
            # A negative request is an explicit refusal, on every platform.
            for refusal in ("-1", "-5"):
                os.environ[app_module.EXIT_AFTER_ENV] = refusal
                self.assertEqual(
                    app_module._exit_after_ms(parser.parse_args([])), 0,
                    "environment value %r must not schedule a close" % refusal)
                self.assertEqual(
                    app_module._exit_after_ms(parser.parse_args(
                        ["--exit-after", refusal])), 0)
            # Anything positive is clamped: no caller may build an unbounded
            # automated launch out of this switch.
            os.environ.pop(app_module.EXIT_AFTER_ENV, None)
            self.assertEqual(
                app_module._exit_after_ms(parser.parse_args(
                    ["--exit-after", "900000"])), app_module.AUTO_EXIT_MAX_MS)
            self.assertEqual(
                app_module._exit_after_ms(parser.parse_args(
                    ["--exit-after", "1"])), 1)
            # A visible launch that asked for nothing stays open.
            os.environ["QT_QPA_PLATFORM"] = "windows"
            self.assertEqual(
                app_module._exit_after_ms(parser.parse_args([])), 0)
            self.assertEqual(
                app_module._exit_after_ms(parser.parse_args(
                    ["--exit-after", "300"])), 300)
        finally:
            os.environ.pop(app_module.EXIT_AFTER_ENV, None)
            if previous is not None:
                os.environ[app_module.EXIT_AFTER_ENV] = previous
            if previous_platform is not None:
                os.environ["QT_QPA_PLATFORM"] = previous_platform

    def test_run_gui_and_main_both_take_argv(self):
        # __main__.py (dev4) probes for a positional parameter before handing the
        # --load line over, so both entry points must accept one.
        for entry in (app_module.run_gui, app_module.main):
            parameters = list(inspect.signature(entry).parameters.values())
            self.assertTrue(any(
                parameter.kind in (parameter.POSITIONAL_ONLY,
                                   parameter.POSITIONAL_OR_KEYWORD,
                                   parameter.VAR_POSITIONAL)
                for parameter in parameters),
                "%s must accept an argv list" % entry.__name__)

    def test_source_is_pure_ascii_and_parses_as_python_310(self):
        with open(_APP_PY, "rb") as handle:
            raw = handle.read()
        offending = [index for index, byte in enumerate(raw) if byte > 127]
        self.assertEqual(offending, [],
                         "atreeviewer/app.py must stay ASCII only")
        text = raw.decode("ascii")
        tree = ast.parse(text, filename=_APP_PY)
        # Qt may be imported at module scope here, the CLI must not be: dev4 owns
        # that package and importing it early would couple the whole app to it.
        for node in tree.body:
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for name in names:
                self.assertFalse(
                    name.split(".")[0] in ("core", "render", "cli")
                    or name.startswith("atreeviewer.core")
                    or name.startswith("atreeviewer.render")
                    or name.startswith("atreeviewer.cli"),
                    "module scope import of %s belongs to another owner" % name)
        self.assertIn("def run_gui", text)
        self.assertIn("def main", text)


# ---------------------------------------------------------------------------
# controller selection (section 9.6)
# ---------------------------------------------------------------------------

class TestControllerSelection(unittest.TestCase):

    def test_default_controller_is_the_real_session(self):
        """CONTRACT.md section 10.2: the session controller *is* the facade.

        The phase 2 version of this test read ``facade.target``, which only exists
        on :class:`ControllerBridge`.  Section 10.2 makes ``HeadlessController``
        itself the facade, so as soon as dev4 closed the name gap the wrapper
        disappeared and the assertion broke on a passing build.  What is documented
        is two facts, not one attribute: the object the UI talks to satisfies
        ViewerFacade, and the session behind it is the real controller, reached
        through :func:`controller_target`, the accessor app.py documents as working
        wrapped or not.
        """
        facade, error = app_module.build_controller()
        self.addCleanup(self._dispose, facade)
        self.assertEqual(error, "")
        self.assertIsNotNone(facade)
        self.assertNotIsInstance(facade, FakeController)
        self.assertTrue(satisfies_facade(facade),
                        "the UI would silently lose controller capability")
        session = controller_target(facade)
        self.assertEqual(type(session).__name__, "HeadlessController")
        if isinstance(facade, ControllerBridge):
            self.assertIsNot(session, facade)
        else:
            # Unwrapped is the documented end state, and it must stay idempotent:
            # asking the session for its own target returns the session.
            self.assertIs(session, facade)
            self.assertIs(controller_target(session), session)

    def test_app_docstring_documents_the_session_accessor_and_auto_exit(self):
        """The two cross-boundary rules have to be readable where callers look.

        Section 10.2 asks for one documented way to reach the session (the phase 2
        failure was a test reading a wrapper-only attribute), and section 10.7 asks
        for one safe way to start the GUI unattended.  Both belong in the module
        docstring, so a grep for the names finds the rule instead of the folklore.
        """
        doc = (app_module.__doc__ or "")
        for token in ("controller_target", app_module.EXIT_AFTER_ENV,
                      "--exit-after"):
            self.assertIn(token, doc, "app.py docstring must document %s" % token)
        self.assertLessEqual(app_module.AUTO_EXIT_MAX_MS, 5000,
                             "section 10.7: an automated launch cannot outlive 5s")
        self.assertGreater(app_module.UNATTENDED_EXIT_MS, 0)
        self.assertLessEqual(app_module.UNATTENDED_EXIT_MS,
                             app_module.AUTO_EXIT_MAX_MS)
        self.assertLess(app_module.NO_AUTO_EXIT_MS, 0)

    def test_unreachable_controller_reports_instead_of_faking(self):
        facade, error = app_module.build_controller(
            None, "atreeviewer.cli.controller.NotAController")
        self.assertIsNone(facade)
        self.assertIn("NotAController", error)
        self.assertNotIn("Traceback", error)

    def test_bad_dotted_path_is_rejected(self):
        facade, error = app_module.build_controller(None, "no-dot-name")
        self.assertIsNone(facade)
        self.assertIn("not importable", error)

    def test_controller_override_reaches_the_window(self):
        facade, error = app_module.build_controller(None, _STUB_PATH)
        self.assertEqual(error, "")
        self.assertIsInstance(facade, ControllerBridge)
        window = app_module.make_window(facade, restore_layout=False,
                                        settings=_fresh_settings())
        try:
            self.assertIs(window.controller, facade)
            self.assertNotIsInstance(window.controller, FakeController)
            # Same accessor as the real path above: a stub is wrapped, the session
            # controller is not, and the caller should not have to know which.
            self.assertIs(controller_target(window.controller),
                          controller_target(facade))
            self.assertIsInstance(controller_target(window.controller),
                                  _StubController)
        finally:
            app_module.shutdown(window, facade)

    def test_load_failure_is_a_message_not_an_exception(self):
        facade, error = app_module.build_controller(
            "Z:/definitely/not/here.atree", _STUB_PATH)
        self.assertIsNotNone(facade)
        self.assertIn("load", error)
        self.assertIn("failed", error)

    @staticmethod
    def _dispose(facade) -> None:
        dispose = getattr(facade, "dispose", None)
        if callable(dispose):
            dispose()

    def test_cli_blocked_falls_back_to_nothing_at_all(self):
        """With no ``atreeviewer.cli`` the app must refuse, never fabricate.

        The finder uses ``find_spec`` (``find_module`` is ignored from 3.12 on) and
        the child always carries the auto close hook, so a mistaken fall through
        to the event loop costs a fraction of a second instead of hanging.
        """
        code = (
            "import sys\n"
            "class Blocker(object):\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        parts = name.split('.')\n"
            "        if parts[:2] == ['atreeviewer', 'cli']:\n"
            "            raise ImportError('blocked by test ' + name)\n"
            "        return None\n"
            "for name in list(sys.modules):\n"
            "    if name.split('.')[:2] == ['atreeviewer', 'cli']:\n"
            "        del sys.modules[name]\n"
            "sys.meta_path.insert(0, Blocker())\n"
            "from atreeviewer import app\n"
            "facade, error = app.build_controller()\n"
            "print('facade', facade)\n"
            "print('error', bool(error))\n"
            "code = app.run_gui([])\n"
            "print('code', code)\n"
            "sys.exit(code)\n"
        )
        result = _run_child(code, env={app_module.EXIT_AFTER_ENV: "50"},
                            timeout=45.0)
        self.assertEqual(result.returncode, app_module.EXIT_NO_CONTROLLER,
                         result.stdout)
        self.assertIn("facade None", result.stdout)
        self.assertIn("error True", result.stdout)
        self.assertNotIn("FakeController", result.stdout)
        self.assertIn("atreeviewer.app:", result.stdout)


# ---------------------------------------------------------------------------
# bootstrap and teardown inside one process
# ---------------------------------------------------------------------------

class _UnstatedRowsController(object):
    """A session whose node rows leave the LOD columns out, or fill them with noise.

    The bridge's own docstring promises that what it cannot serve comes back as ``None``.
    These are the two ways a real controller row fails to state a number: the key is absent,
    or it holds text that is not a number.  Both have to read as "unanswered", because a
    substituted ``0`` says the node is a leaf at full precision, which is an answer the
    asset never gave.
    """

    rows = {
        0: {"node": 0, "children": [1]},
        1: {"node": 1, "mip_level": "2", "lod_error": "0.25", "children": []},
        2: {"node": 2, "mip_level": "coarse", "lod_error": "", "children": []},
    }
    #: Node 2 is the one the degraded path can reach: the listing door is broken, but the
    #: controller still knows which representation it would draw.
    chosen = {2: 7}

    def nodes(self, limit=None):
        return {"items": [dict(row) for row in self.rows.values()]}

    def node_row(self, node):
        return dict(self.rows.get(int(node), {}))

    def summary(self):
        return {}

    def representations(self, node):
        raise RuntimeError("this controller cannot list representations")

    def chosen_representation(self, node):
        return self.chosen.get(int(node))


class TestBridgeUnstatedFields(unittest.TestCase):

    def setUp(self):
        self.bridge = ControllerBridge(_UnstatedRowsController())

    def test_an_unstated_number_stays_unstated(self):
        absent = self.bridge.node_info(0)
        self.assertIsNone(absent["mip_level"], absent)
        self.assertIsNone(absent["lod_error"], absent)
        unreadable = self.bridge.node_info(2)
        self.assertIsNone(unreadable["mip_level"], unreadable)
        self.assertIsNone(unreadable["lod_error"], unreadable)

    def test_a_stated_number_still_comes_through_as_a_number(self):
        """The refusal is about absence, not about distrusting the row."""
        stated = self.bridge.node_info(1)
        self.assertEqual(stated["mip_level"], 2, stated)
        self.assertEqual(stated["lod_error"], 0.25, stated)

    def test_the_representation_count_is_counted_not_assumed(self):
        # No representation door and no chosen representation, so the honest answer is zero --
        # and it is zero because the list was empty, not because a default was written.
        info = self.bridge.node_info(0)
        self.assertEqual(info["representations"], [], info)
        self.assertEqual(info["representation_count"], 0, info)
        # The same field on a node the controller does have a representation for: the row never
        # states a count, so it is counted off the representations the bridge returned.
        self.assertEqual(self.bridge.node_info(2)["representation_count"], 1, info)

    def test_a_degraded_representation_entry_keeps_the_missing_edge_unstated(self):
        """The badge menu reads ``lod_error`` off the entry, so an absent column stays absent."""
        self.assertEqual(self.bridge.representations(0), [])
        entries = self.bridge.representations(2)
        self.assertEqual(len(entries), 1, entries)
        self.assertEqual(entries[0]["representation_index"], 7, entries)
        self.assertIsNone(entries[0]["lod_error"], entries)


class _SwitchSession(object):
    """A session that publishes the corner's switch surface and can refuse a verb.

    ``refuse`` names the verbs that answer by raising, which is what
    ``HeadlessController`` does for a switch its renderer will not take (section
    10.73).  The read doors keep answering from this object's own state, so a row that
    rolls back after a refusal rolls back to what the session publishes -- which is the
    only way the test can tell a re-read apart from a reset to row zero.

    ``readable`` is the other half: a session that lists the options it would accept but
    says nothing about which one it draws -- no accessor answer and no ``stats()["state"]``
    entry either, which is the only case where the corner has nothing to read back.
    """

    def __init__(self, refuse=(), readable=True):
        self.refuse = set(refuse)
        self.readable = readable
        self.state_backend = "hardware"
        self.state_granularity = "voxel"
        self.state_color_mode = "raw"
        self.layers = ["normals", "grid"]
        self.on = {}
        self.calls = []

    def _take(self, verb, field, value):
        self.calls.append((verb, value))
        if verb in self.refuse:
            raise RuntimeError("the renderer refused %s: %s" % (verb, value))
        setattr(self, field, value)
        return {"applied": True, "pending": False, "renderer": "stub"}

    # ------------------------------------------------------------------ reads
    def voxel_backends(self):
        return ["hardware", "compute"]

    def voxel_backend(self):
        return self.state_backend if self.readable else None

    def voxel_granularities(self):
        return ["voxel", "voxel_brick"]

    def voxel_granularity(self):
        return self.state_granularity if self.readable else None

    def color_modes(self):
        return ["raw", "semantic"]

    def color_mode(self):
        return self.state_color_mode

    def debug_layers(self):
        return list(self.layers)

    def debug_state(self):
        return dict((name, bool(self.on.get(name))) for name in self.layers)

    # ---------------------------------------------------------------- writes
    def set_voxel_backend(self, name):
        return self._take("voxel_backend", "state_backend", str(name))

    def set_voxel_granularity(self, name):
        return self._take("voxel_granularity", "state_granularity", str(name))

    def set_color_mode(self, mode):
        return self._take("color_mode", "state_color_mode", str(mode))

    def set_debug_layer(self, layer, enabled):
        layer = str(layer)
        self.calls.append(("debug_layer", (layer, bool(enabled))))
        if "debug_layer" in self.refuse:
            raise RuntimeError("the renderer refused the overlay")
        self.on[layer] = bool(enabled)
        return {"applied": True, "pending": False, "renderer": "stub"}

    def stats(self):
        if not self.readable:
            # No accessor and no published state table either: the one shape where the
            # corner has nothing to read the switch off.
            return {}
        return {"state": {"requested_voxel_backend": self.state_backend,
                          "requested_voxel_granularity": self.state_granularity}}


class TestSwitchDoorsRollBack(unittest.TestCase):
    """A switch the session refuses has to leave the corner as it found it.

    Section 10.73: the dropdown is moved by the click *before* the controller is
    asked, so the ask either sticks or is undone.  Both doors used to keep their
    ``mark_dirty()`` and their re-read inside the ``if not self._switch_error``
    branch, so a refusal left the refused value on screen and the next frame was
    drawn with what the session had said no to.
    """

    def setUp(self):
        self.app = _app()
        self.tab = None

    def tearDown(self):
        tab = self.tab
        self.tab = None
        if tab is not None:
            if not tab.is_disposed():
                tab.dispose()
            tab.hide()
            tab.setParent(None)
            tab.deleteLater()
        _flush_deletes()
        _pump(2)

    def _attach(self, **session):
        """The bridge is the door the corner actually uses (section 9.6)."""
        stub = _SwitchSession(**session)
        tab = ViewportTab()
        self.tab = tab
        tab.set_controller(ControllerBridge(stub))
        self.assertIsNotNone(tab.controls)
        _pump(2)
        return tab, stub

    def _pick(self, combo, value):
        index = combo.findData(value)
        self.assertGreaterEqual(index, 0, [combo.itemData(i)
                                          for i in range(combo.count())])
        combo.setCurrentIndex(index)
        _pump(1)

    def test_a_refused_backend_is_moved_back_and_asks_for_no_frame(self):
        tab, stub = self._attach(refuse=["voxel_backend"])
        self.assertEqual(tab.controls.backend(), "hardware", tab.switch_state())
        tab._needs_render = False  # the refusal below is the only thing allowed to dirty it
        self._pick(tab.controls.backend_combo, "compute")
        state = tab.switch_state()
        self.assertEqual([c for c in stub.calls if c[0] == "voxel_backend"],
                         [("voxel_backend", "compute")], state)
        self.assertEqual(state["backend"], "hardware", state)
        self.assertTrue(state["error"], "a refusal has to reach the status line: %s" % state)
        self.assertFalse(tab._needs_render,
                         "a switch nobody took must not ask the pump for frames")
        self.assertEqual(stub.state_backend, "hardware",
                         "the refusal must not have moved the session either")

    def test_an_accepted_backend_stays_where_the_user_put_it(self):
        tab, stub = self._attach()
        tab._needs_render = False
        self._pick(tab.controls.backend_combo, "compute")
        state = tab.switch_state()
        self.assertEqual(state["backend"], "compute", state)
        self.assertEqual("", state["error"], state)
        self.assertTrue(tab._needs_render, state)
        self.assertEqual(stub.state_backend, "compute", state)

    def test_a_refused_granularity_leaves_the_box_unit_alone(self):
        tab, stub = self._attach(refuse=["voxel_granularity"])
        self._pick(tab.controls.granularity_combo, "voxel_brick")
        state = tab.switch_state()
        self.assertEqual(state["granularity"], "voxel", state)
        self.assertTrue(state["error"], state)
        self.assertEqual(stub.state_granularity, "voxel", state)

    def test_a_refused_layer_leaves_the_menu_check_box_as_the_session_has_it(self):
        tab, stub = self._attach(refuse=["debug_layer"])
        self.assertTrue(tab.toggle_layer("normals", True))
        self.assertEqual(tab.controls.layer_state().get("normals"), False,
                         tab.switch_state())
        self.assertEqual(stub.on.get("normals"), None, tab.switch_state())

    def test_a_row_the_session_cannot_read_back_is_left_alone_not_snapped(self):
        """``_fill`` parks an unmatched value on item 0, so a blank read must not reach it.

        The list is still offered -- the session would accept either unit -- so the row
        cannot be emptied either.  Keeping the shown value is the only reading that says
        "this is what the corner last had"; rewriting the row to item 0 would have the
        corner name a unit the session never reported, which is the same class of error
        as the metrics fallback section 10.73 removes.
        """
        tab, stub = self._attach(refuse=["voxel_granularity"], readable=False)
        self.assertEqual(tab.switch_state()["granularity"], "voxel", tab.switch_state())
        self._pick(tab.controls.granularity_combo, "voxel_brick")
        state = tab.switch_state()
        self.assertTrue(state["error"], state)
        self.assertEqual(state["granularities"], ["voxel", "voxel_brick"], state)
        self.assertEqual(state["granularity"], "voxel_brick", state)
        # The same door on a session that *can* say what it draws puts the row back.
        stub.readable = True
        tab.select_granularity("voxel")
        self.assertEqual(tab.switch_state()["granularity"], "voxel", tab.switch_state())


class TestBootstrapTeardown(unittest.TestCase):

    def setUp(self):
        self.app = _app()
        self.settings = _fresh_settings()
        self.window = None
        self.facade = None

    def tearDown(self):
        app_module.shutdown(self.window, self.facade)
        self.window = None
        self.facade = None
        _flush_deletes()
        _pump(2)
        self.settings.clear()
        self.settings.sync()

    def launch(self, argv):
        info = app_module.launch_once(list(argv) + ["--controller", _STUB_PATH],
                                       settings=self.settings)
        self.window = info["window"]
        self.facade = info["controller"]
        return info

    def test_launch_once_builds_app_window_and_controller(self):
        before = _live_tops()
        info = app_module.launch_once([], settings=self.settings)
        self.window = info["window"]
        self.facade = info["controller"]
        self.assertIs(info["app"], self.app)
        self.assertEqual(info["error"], "")
        self.assertIsNotNone(self.window)
        self.assertEqual(self.window.size().width(), DEFAULT_WIDTH)
        self.assertEqual(self.window.size().height(), DEFAULT_HEIGHT)
        self.assertEqual(self.window.windowTitle(), app_module.APP_NAME)
        self.assertGreater(_live_tops(), before)

    def test_launch_once_without_a_controller_has_no_window(self):
        info = app_module.launch_once(["--controller", "no.such.Class"],
                                      settings=self.settings)
        self.window = info["window"]
        self.assertIsNone(self.window)
        self.assertIn("no.such.Class", info["error"])

    def test_shutdown_disposes_window_and_controller(self):
        info = self.launch([])
        target = self.facade.target
        self.assertIsInstance(target, _StubController)
        tops_before = _live_tops()
        self.assertGreaterEqual(tops_before, 1)
        app_module.shutdown(self.window, self.facade)
        _flush_deletes()
        self.assertEqual(target.dispose_count, 1)
        self.assertLess(_live_tops(), tops_before)
        # Both handles are dead to the teardown now.
        self.window = None
        self.facade = None

    def test_shutdown_is_idempotent_and_tolerates_missing_parts(self):  # naming:keep
        info = self.launch([])
        app_module.shutdown(self.window, self.facade)
        app_module.shutdown(self.window, self.facade)
        app_module.shutdown(None, None)
        self.assertTrue(self.window.is_disposed())
        self.assertEqual(info["window"].is_disposed(), True)

    def test_theme_is_installed_and_can_be_skipped(self):
        qss = app_module.install_theme(self.app)
        self.assertIn("QWidget", qss)
        self.assertIn("#00E5A0", qss.upper())
        self.assertEqual(app_module.install_theme(self.app), qss)
        info = self.launch(["--no-theme"])
        self.assertIsNotNone(info["window"])
        self.assertEqual(info["error"], "")

    def test_layout_argument_selects_a_dock_arrangement(self):
        info = self.launch(["--layout", "grid"])
        self.assertEqual(info["window"].docks.layout_mode(), "grid")
        # The arrangement belongs to the scratch store handed to the window, which
        # is the only place this suite is allowed to persist dock state.
        self.window.docks.persist()
        self.assertEqual(str(self.settings.value("dock/layout_mode", "")), "grid")

    def test_window_reuses_one_qapplication_per_process(self):
        first = app_module.create_application([])
        second = app_module.create_application([])
        self.assertIs(first, second)
        self.assertEqual(first.applicationName(), app_module.APP_NAME)
        self.assertEqual(first.organizationName(), app_module.ORG_NAME)

    def test_unknown_arguments_are_ignored_not_fatal(self):
        """A caller that passes a flag the shell does not know still gets a window.

        In process: what matters here is that ``parse_known_args`` leaves the launch
        intact, and ``run_gui``'s reportable warning line comes from the flag child in
        ``TestProcessExitCodes``.
        """
        info = self.launch(["--width", "700", "--cli"])
        self.assertEqual(info["window"].size().width(), 700)
        self.assertIsNotNone(info["window"].viewport_tab())
        self.assertEqual(info["error"], "")
        self.assertEqual(info["window"].last_error(), "")


# ---------------------------------------------------------------------------
# real asset through the real controller
# ---------------------------------------------------------------------------

@unittest.skipUnless(_has_asset(), "self test asset is not checked out")
class TestRealAssetLaunch(unittest.TestCase):

    def setUp(self):
        self.window = None
        self.facade = None

    def tearDown(self):
        app_module.shutdown(self.window, self.facade)
        self.window = None
        self.facade = None
        _flush_deletes()
        _pump(2)

    def launch(self, argv):
        settings = _fresh_settings()
        info = app_module.launch_once(argv, settings=settings)
        self.window = info["window"]
        self.facade = info["controller"]
        self.addCleanup(settings.clear)
        return info

    def test_open_path_populates_the_panels(self):
        info = self.launch(["--load", _ASSET])
        window = info["window"]
        snap = window.snapshot()
        self.assertEqual(snap["path"].replace("\\", "/"), _ASSET.replace("\\", "/"))
        # Ruling 10.42: a load populates the tree, it does not decide what is on the frame.
        self.assertEqual(list(snap["render_items"]), [], snap["status"])
        self.assertTrue(snap["selected_nodes"], snap["status"])
        outline = self.window.hierarchy_tab()
        self.assertIsNotNone(outline)
        self.assertGreater(int(outline.scene_stats()["rows"]), 1)
        self.assertEqual(self.window.last_error(), "")
        self.assertEqual(info["error"], "")
        self.assertEqual(snap["viewport"]["items"], 0, snap["viewport"])
        # An empty start is a rule rather than a broken path: asking for the frame fills it,
        # and the viewport's own item count follows the same list.
        outline.draw_everything()
        _pump(4)
        drawn = window.snapshot()["render_items"]
        self.assertTrue(drawn, window.snapshot()["status"])
        self.assertEqual(window.snapshot()["viewport"]["items"], len(drawn))
        self.assertGreaterEqual(len(drawn), 1, drawn)

    def test_bad_path_is_reported_and_the_window_still_works(self):
        info = self.launch(["--load", "Z:/missing.atree"])
        error = info["window"].last_error().replace("\\", "/")
        self.assertIn("missing.atree", error)
        self.assertEqual(info["window"].snapshot()["path"], "")
        self.assertFalse(self.window.is_disposed())
        # A failed load must not poison the session: a good path still works.
        _open(self.window, _ASSET)
        self.assertEqual(self.window.snapshot()["path"].replace("\\", "/"),
                         _ASSET.replace("\\", "/"))

    def test_multi_selection_accumulates_independent_representations(self):
        """CONTRACT 5 plus 10.1: one RenderItem per node, dicts inside the UI.

        Section 10.1 freezes the boundary shape dev4 owns: a dict carrying
        :data:`REPRESENTATION_KEYS`.  The phase 2 run broke with
        ``'tuple' object has no attribute 'get'`` far from where the shape changed, so
        this case proves three things at once: the outliner only ever handles dicts, the
        accumulation is independent per node, and a non dict reply is reported loudly
        rather than swallowed.  Which of the two reporting branches applies is read
        from the live controller (section 10.9), so the case gets stricter the moment
        dev4's dict form reaches this base.
        """
        info = self.launch(["--load", _ASSET])
        window = info["window"]
        reset_boundary_shape_note()
        session = controller_target(window.controller)
        nodes = [int(n) for n in session.node_ids()]
        self.assertGreaterEqual(len(nodes), 3, nodes)
        # Two nodes whose defaults differ, so the accumulation is observable.
        chosen = []
        raw_shapes = set()
        raw_missing = set()
        for node in nodes[:12]:
            raw = session.default_representation(node)
            if raw is None and not session.representations(node):
                continue
            if raw is not None:
                raw_shapes.add(type(raw).__name__)
                raw_missing.update(missing_representation_keys(raw))
            # What the UI uses is the facade reply, and that is always a dict: the
            # outliner must never see the sequence form, whatever the boundary does.
            rep = default_representation(window.controller, node)
            self.assertIsInstance(
                rep, dict,
                "the facade handed %r to the outliner, which calls .get on it"
                % type(rep).__name__)
            chosen.append((node, int(rep.get("representation_index", -1)),
                           str(rep.get("kind", ""))))
        self.assertGreaterEqual(len(chosen), 2, chosen)
        pairs = [(node, representation_index) for node, representation_index, _ in chosen]
        distinct = [index for index in range(1, len(pairs))
                    if pairs[index] != pairs[index - 1]]
        picked = [chosen[0][0]]
        for index in distinct[:1]:
            picked.append(chosen[index][0])
        if len(picked) < 2:
            picked = [node for node, _representation, _kind in chosen[:2]]
        window.set_selected_nodes(picked)
        # Ruling 10.42 keeps selecting and drawing apart, so the accumulation this case is
        # about has to be asked for; the frame the next lines read is the drawn set.
        window.hierarchy_tab().draw_selection()
        _pump(4)
        items = window.viewport_tab().render_items()
        self.assertEqual([int(item[0]) for item in items], picked, items)
        self.assertTrue(all(len(item) == 3 for item in items), items)
        # Independent representations, not one pair repeated: the (node, representation)
        # triples are exactly what the boundary dicts said for those nodes.
        expected = [(node, representation_index) for node, representation_index in pairs if node in picked]
        self.assertEqual([(int(item[0]), int(item[1])) for item in items],
                         expected, items)
        self.assertEqual([str(item[2]) for item in items],
                         [kind for node, _representation, kind in chosen if node in picked],
                         items)
        # Loudness branch, derived from what the boundary actually returned above.
        note = boundary_shape_note()
        if raw_shapes - {"dict"} or raw_missing:
            detail = "shapes %s, missing keys %s" % (sorted(raw_shapes),
                                                     sorted(raw_missing))
            self.assertIn("CONTRACT 10.1", note,
                          "boundary violation %s was not reported: %r"
                          % (detail, window.snapshot().get("boundary")))
            self.assertTrue(note.isascii(), note)
            reported = [line for line in window.status_messages()
                        if "CONTRACT 10.1" in line]
            self.assertTrue(reported,
                            "%s never reached the status bar: %r"
                            % (detail, window.status_messages()))
            # And the UI never fabricated the missing data: a row without a space
            # reports no space, it does not guess one.
            for node, _representation, _kind in chosen:
                rep = default_representation(window.controller, node)
                if "space" in missing_representation_keys(rep):
                    self.assertEqual(representation_space(rep), "", rep)
        else:
            self.assertEqual(note, "", window.snapshot().get("boundary"))

    def test_boundary_replies_carry_the_frozen_representation_keys(self):
        """Section 10.1 shape gate for the controller itself: dev4's to land.

        The UI-facing half lives in the case above and always runs.  This one is the
        strict boundary assertion, kept intact, and it stops with the harness BLOCKED
        line while the controller in this base still answers ``default_representation``
        with a sequence: section 9.4 forbids deleting the assertion, and it forbids a
        red suite that only says another owner owes a change.
        """
        info = self.launch(["--load", _ASSET])
        session = controller_target(info["window"].controller)
        nodes = [int(n) for n in session.node_ids()[:12]]
        rows = [(node, session.default_representation(node)) for node in nodes]
        rows = [(node, row) for node, row in rows if row is not None]
        self.assertTrue(rows, nodes)
        problems = []
        for node, row in rows:
            if not isinstance(row, dict):
                problems.append("default_representation(%d) is %s"
                                % (node, type(row).__name__))
                continue
            missing = missing_representation_keys(row)
            if missing:
                problems.append("node %d lacks %s" % (node, ",".join(missing)))
        listed = [(node, session.representations(node)) for node in nodes[:3]]
        for node, group in listed:
            for row in group or []:
                if not isinstance(row, dict):
                    problems.append("representations(%d) row is %s"
                                    % (node, type(row).__name__))
                elif missing_representation_keys(row):
                    problems.append("representations(%d) row lacks %s"
                                    % (node, ",".join(missing_representation_keys(row))))
        if problems:
            _harness.skip_blocked(
                "dev4", "10.1",
                "%d boundary replies are not dicts with keys %s, first: %s"
                % (len(problems), ",".join(REPRESENTATION_KEYS), problems[0]))
        # Once the boundary is compliant the key set is checked node by node, and a
        # missing space must stay missing rather than being invented in the UI.
        for node, row in rows:
            self.assertEqual(missing_representation_keys(row), [], row)
            self.assertTrue(representation_space(row), row)
        for node, group in listed:
            for row in group:
                self.assertEqual(missing_representation_keys(row), [], row)

    def test_tuple_at_the_boundary_is_reported_and_survived(self):
        """A non dict reply must be loud, not an AttributeError inside a widget.

        Section 10.1 belongs to dev4, so the UI may not enforce it by crashing and
        may not quietly invent a representation either: it keeps the dict rows,
        records what it saw, and reports it through the status surface.  This is the
        branch that used to fail the suite with ``'tuple' object has no attribute
        'get'``.

        Ruling 10.36 moved the draw list behind the session's own ``render_items`` door, so
        the outliner no longer consults the representation boundary to decide what to draw;
        the read that does consult it is the row's representation list, reached from the row's
        context menu (ruling 10.42 took the badge out of the row).  Selection is not drawing
        either, so this case has to ask for the frame explicitly.  The case therefore drives
        both routes and expects different answers on each: a violation is reported where the UI
        asks, and only the degraded per node rebuild -- a session with no draw list door -- is
        allowed to come back empty.
        """
        info = self.launch(["--load", _ASSET])
        session = controller_target(info["window"].controller)
        nodes = [int(n) for n in session.node_ids()[:4]]
        rows = []
        for node in nodes:
            rows.extend(session.representations(node) or [])
        if not any(isinstance(row, dict) for row in rows):
            # Nothing dict shaped to deform: use whatever the boundary does return,
            # the violation under test is the sequence form itself.
            rows = [session.default_representation(node) for node in nodes]
        self.assertTrue(rows, (nodes, rows))
        broken = _TupleRepresentationSession(session, nodes, rows)
        reset_boundary_shape_note()
        window = app_module.make_window(broken, restore_layout=False,
                                        settings=_fresh_settings())
        try:
            self.assertGreaterEqual(len(nodes), 3, nodes)
            window.set_selected_nodes(nodes[:2])
            window.hierarchy_tab().draw_selection()
            _pump(3)
            # Survived first, because that is the phase 2 symptom: no exception escaped
            # the selection path, and the window is still there to be read.
            self.assertFalse(window.is_disposed())
            # A tuple cannot corrupt the draw list, because the UI no longer assembles it
            # from representation replies: the drawn nodes still reach the frame, with the
            # representation the controller chose for them rather than one the UI worked out.
            drawn = window.viewport_tab().render_items()
            self.assertEqual(sorted(int(item[0]) for item in drawn),
                             sorted(nodes[:2]), drawn)
            self.assertTrue(all(len(item) == 3 and int(item[1]) >= 0
                                for item in drawn), drawn)
            # The read that does hit the boundary is the row's representation list, and a
            # sequence answer has to be named there rather than swallowed.
            view = window.hierarchy_tab().view
            target = view.model.rows_of_nodes(nodes[:1])
            self.assertTrue(target, nodes[:1])
            row = int(target[0])
            asked = int(view.model.node_at(row))
            menu = view.build_representation_menu(row)
            note = boundary_shape_note()
            self.assertIn("CONTRACT 10.1", note, window.snapshot().get("boundary"))
            self.assertIn("tuple", note, note)
            # No fabricated representation: the row reports that nothing came back, and the
            # one entry it has is disabled instead of a guessed representation.
            entries = menu.actions()
            self.assertEqual([a.text() for a in entries],
                             ["node %d: no representation reported" % asked], entries)
            self.assertFalse(entries[0].isEnabled())
            # And the reason reaches the user instead of staying inside the widget: the
            # next status pass reads the recorded note.
            window.set_selected_nodes(nodes[2:3])
            _pump(3)
            reported = [line for line in window.status_messages()
                        if "CONTRACT 10.1" in line]
            self.assertTrue(reported, window.status_messages())
            self.assertTrue(reported[0].isascii(), reported[0])
            # The degraded route is the one that must stay empty: rebuilding per selected
            # node from a sequence reply would be a guess handed to the renderer, and the
            # status line says which door was missing rather than quietly picking a shape.
            blocked, degraded = render_triples(_NoDrawListSession(broken))
            self.assertEqual(blocked, [], degraded)
            self.assertIn("render_items", degraded)
        finally:
            reset_boundary_shape_note()
            # Only the window goes away here: the session underneath belongs to the
            # launched window above, which disposes it in tearDown.
            app_module.shutdown(window, None)

    def test_render_menu_reflects_controller_capabilities(self):
        """Every entry is derived from the live controller, nothing is hardcoded.

        Section 10.9: the branches are read while the test runs, so this case gets
        stricter when dev4 lands the remaining accessors instead of freezing what
        this build happens to offer.  An accessor that is absent has to be *reported*
        unavailable: a silently empty submenu was the phase 2 symptom.
        """
        info = self.launch(["--load", _ASSET])
        window = info["window"]
        tab = window.viewport_tab()
        session = controller_target(window.controller)
        # Deliberately no canvas and no forced frame here: the capability lists this
        # section is about are readable without a renderer, and mounting a real frame
        # costs seconds that CONTRACT.md section 10.8 does not have to spare twice.
        # The switches that only a live renderer can answer are proven end to end by the
        # loaded child process, which draws one real frame anyway.  What is proven here
        # is that every entry comes from the live controller and that a switch either
        # reaches it or is reported: a pre renderer refusal is a reportable outcome, a
        # silent one is not.
        window.refresh_render_menu()
        state = window.render_menu_state()
        unavailable = state.get("unavailable")
        self.assertIsInstance(unavailable, dict,
                              "the menu must say which groups it could not fill")
        exercised = []
        for key, (name_probe, _current_probe) in _MENU_SOURCES.items():
            live = [str(value) for value in (facade_value(session, name_probe) or [])]
            entries = state[key]
            self.assertIsInstance(entries, dict, state)
            if not live:
                self.assertEqual(
                    entries, {},
                    "%s: the controller offers no names (%r) but the menu has %r"
                    % (key, name_probe, sorted(entries)))
                self.assertEqual(
                    unavailable.get(key), "controller",
                    "%s: an empty submenu has to be reported as not offered" % key)
                continue
            self.assertNotIn(key, unavailable,
                             "%s: controller offers %r, menu calls it unavailable"
                             % (key, live))
            self.assertEqual(sorted(entries), sorted(live),
                             "%s: menu entries must be the controller list %r"
                             % (key, live))
            current = self._controller_value(session, key)
            if key == "layers":
                # Section 10.2 answers this group with a dict, and the group is a
                # multi select: any number of entries may be on at once, so the scalar
                # "exactly one checked entry" rule below must not be applied to it.
                # What has to hold instead is an entry by entry agreement with the
                # controller's own on/off map.
                self.assertIsInstance(
                    current, dict,
                    "%s: the live probe has to answer a mapping, got %r"
                    % (key, current))
                self.assertEqual(set(entries), set(live),
                                 "%s: menu keys %r must be the controller layers %r"
                                 % (key, sorted(entries), sorted(live)))
                self.assertEqual(entries, current,
                                 "%s: the checked state must equal debug_state() "
                                 "entry by entry: menu %r, controller %r"
                                 % (key, entries, current))
                checked = sorted(name for name, on in entries.items() if on)
                self.assertEqual(
                    checked, sorted(name for name, on in current.items() if on),
                    "%s: the checked list must be the controller's on list" % key)
                self.assertTrue(all(isinstance(on, bool) for on in entries.values()),
                                "%s: a checked state is a boolean per entry: %r"
                                % (key, entries))
                # And the menu itself has to be capable of two on at once: a checkable
                # action inside an exclusive QActionGroup could not be, which is the
                # difference between a multi select submenu and a radio one.
                menu = getattr(window, _MENU_ATTRS[key], None)
                self.assertIsNotNone(menu, key)
                for action in menu.actions():
                    self.assertTrue(action.isCheckable(),
                                    "%s: %r is not a checkable entry"
                                    % (key, str(action.text())))
                    getter = getattr(action, "actionGroup", None)
                    group = getter() if callable(getter) else None
                    self.assertTrue(group is None or not group.isExclusive(),
                                    "%s: %r sits in an exclusive group, so the "
                                    "multi select submenu cannot show two layers"
                                    % (key, str(action.text())))
            elif current:
                self.assertIn(current, entries,
                              "%s: controller value %r is not in the menu" % (key, current))
                self.assertTrue(entries[current],
                                "%s: %r must be the checked entry" % (key, current))
                self.assertEqual([name for name, on in entries.items() if on],
                                 [current], "%s: exactly one checked entry" % key)
            exercised.append((key, live, current))
        self.assertTrue(exercised, state)
        for key, live, current in exercised:
            self._switch_reaches_controller(window, session, key, live, current)
        self.assertTrue(state["idle_stop"], state)

    def _switch_reaches_controller(self, window, session, key, names, current):
        """Trigger one real menu entry and prove the controller answered.

        Going through the ``QAction`` (not a private method) is the point: the
        acceptance is that the menu item exists *and switches the renderer*, which a
        state-only comparison cannot show.  A controller that rejects the change is
        acceptable only when the rejection is reported and the menu keeps telling the
        truth.
        """
        tab = window.viewport_tab()
        menu = getattr(window, _MENU_ATTRS[key], None)
        self.assertIsNotNone(menu, key)
        if key == "layers" and isinstance(current, dict):
            # A multi select group is switched to something the controller says is off,
            # otherwise "it is still on" proves nothing.
            target = next((name for name in names if not current.get(name)), names[0])
        else:
            target = next((name for name in names if name != current), names[0])
        action = next((item for item in menu.actions()
                       if entry_id(item) == target), None)
        self.assertIsNotNone(action,
                             "%s: menu %r lacks the controller entry %r (%r)"
                             % (key, [str(a.text()) for a in menu.actions()],
                                target, names))
        before = self._controller_value(session, key)
        action.trigger()
        _pump(2)
        after = self._controller_value(session, key)
        error = tab.switch_error()
        if key == "layers":
            reached = bool(after.get(target)) if isinstance(after, dict) else False
        else:
            reached = after == target
        if not reached:
            self.assertTrue(
                error,
                "%s: triggering %r changed nothing (%r -> %r) and reported no "
                "rejection" % (key, target, before, after))
            self.assertTrue(error.isascii(), error)
            window.refresh_render_menu()
            refreshed = window.render_menu_state()[key]
            if key == "layers":
                self.assertEqual(refreshed, after if isinstance(after, dict) else {},
                                 "%s: a rejected switch must leave the menu on the "
                                 "controller's map" % key)
            elif current:
                self.assertTrue(refreshed.get(current),
                                "%s: a rejected switch must leave %r checked"
                                % (key, current))
            return
        window.refresh_render_menu()
        refreshed = window.render_menu_state()[key]
        if key == "layers":
            self.assertTrue(refreshed.get(target),
                            "%s: controller state says %r on, menu says otherwise"
                            % (key, target))
            self.assertEqual(refreshed, after,
                             "%s: after accepting %r the menu must equal the "
                             "controller map %r" % (key, target, after))
            # The requirement this group exists for: two layers on at the same time.
            # One accepted switch is a single check, so ask for a second one and demand
            # the menu carry both -- a radio group could not, and the assertion below is
            # what tells the two apart.
            second = next((name for name in names
                           if name != target and not after.get(name)), "")
            if not second:
                # Every other layer is on already, so the group is demonstrably holding
                # more than one check right now.
                checked = sorted(name for name, on in refreshed.items() if on)
                self.assertGreater(len(checked), 1,
                                   "%s: two layers on was the point: %r"
                                   % (key, refreshed))
                return
            second_action = next((item for item in menu.actions()
                                  if entry_id(item) == second), None)
            self.assertIsNotNone(second_action,
                                 "%s: %r is not a menu action (%r)"
                                 % (key, second, [str(a.text()) for a in menu.actions()]))
            second_action.trigger()
            _pump(2)
            both = self._controller_value(session, key)
            window.refresh_render_menu()
            refreshed = window.render_menu_state()[key]
            if both.get(target) and both.get(second):
                self.assertTrue(refreshed.get(target) and refreshed.get(second),
                                "%s: the controller has %r and %r on, the menu has %r"
                                % (key, target, second, refreshed))
                self.assertEqual(refreshed, both,
                                 "%s: two layers on must show in the menu map" % key)
                checked = sorted(name for name, on in refreshed.items() if on)
                self.assertGreater(len(checked), 1,
                                   "%s: the submenu collapsed a multi select into one "
                                   "checked entry: %r" % (key, refreshed))
            else:
                # The controller refused the second layer: reported, and the menu keeps
                # telling the truth about what is actually on.
                self.assertTrue(tab.switch_error(),
                                "%s: the second layer %r changed nothing and reported "
                                "nothing (%r)" % (key, second, both))
                self.assertEqual(refreshed, both,
                                 "%s: menu must follow the refused controller map" % key)
        else:
            self.assertTrue(refreshed.get(target),
                            "%s: menu must check %r after the controller accepted it"
                            % (key, target))

    @staticmethod
    def _controller_value(session, key):
        """Current value of one submenu, read live and either way round (10.2)."""
        _names, probes = _MENU_SOURCES[key]
        if key == "layers":
            return layers_state_map(session)
        for probe in probes:
            value = getattr(session, probe, None)
            if value is None:
                continue
            if callable(value):
                try:
                    value = value()
                except Exception:
                    continue
            if value:
                return str(value)
        return ""

    @staticmethod
    def _wait_wall(seconds):
        """Real elapsed time, event loop turning: what a QTimer can actually see.

        ``processEvents`` does not advance the clock, so an idle timeout can only be
        proven by waiting for real.  The waits here are a fraction of a second, which
        is what keeps the suite inside the section 10.8 budget.
        """
        deadline = time.perf_counter() + float(seconds)
        while time.perf_counter() < deadline:
            time.sleep(0.008)
            _pump(1)

    def test_an_untouched_window_reads_as_an_empty_session(self):
        """Ruling R10 plus CONTRACT.md 10.22 against the real controller.

        ``launch_once([])`` is the mandated startup -- a window, the real controller, no
        asset handed to it.  Every line of that window used to say
        ``render failed: RuntimeError: controller offers no render path``, so the first
        thing a person saw reported that the renderer had broken.  The status bar, the
        reported message log, the tab's own error field and the exit report all have to
        agree that nothing is loaded, and the tab has to stay ready to draw the moment
        something is.

        10.22 added the other half, and the two halves only coexist because of where each
        sentence now comes from: the window *draws* requirement 4.3's gradient and still
        says nothing is loaded, because the statement is read from the session (the frame
        reply's ``asset`` field) instead of from a refusal.  So this case gates a frame and
        its pixels and the hint together, and an empty ``frame_error`` alongside them --
        which is the proof the hint was not bought by suppressing a failure.
        """
        info = self.launch([])
        window = info["window"]
        window.show()
        _pump(3)
        tab = window.viewport_tab()
        self.assertIsNotNone(tab)
        tab.step(2)
        _pump(3)
        snap = tab.snapshot()
        self.assertEqual(tab.frame_error(), "", snap)
        self.assertEqual(snap["frame_error"], "", snap)
        self.assertEqual(tab.idle_note(), status_text.NO_ASSET_HINT, snap)
        self.assertEqual(snap["idle_note"], status_text.NO_ASSET_HINT, snap)
        # 10.22: the empty session is a renderable state, so a frame landed and reached the
        # widget.  Where it came from is recorded too: the documented target door.
        self.assertGreaterEqual(snap["frames"], 1, snap)
        self.assertGreaterEqual(snap["presented"], 1, snap)
        self.assertEqual(tab.frame_source(), "render_to_target", snap)
        # The reply itself is the source of the sentence above: ``asset`` is the session
        # state dev4 publishes, and ``None`` is the only value that means "nothing loaded".
        self.assertIsNone(snap["frame"].get("asset"), snap)
        # 10.32: the pump presents, it does not measure, so the snapshot's pixel tail is empty for
        # an interactive frame.  The gate below still wants the bytes, so it asks for them through
        # the one door that gets them: ``last_pixels`` is the reporter's ask (``pixel_evidence``
        # True on the frame door), which is the same route a real pixel report takes.  The frame
        # count and the presentation above are what say a frame landed; this is what says what
        # landed was requirement 4.3's gradient and not a flat fill.
        assert_gradient_rows(self, tab.last_pixels(), "untouched window")
        messages = list(window.status_messages())
        joined = " | ".join(messages)
        self.assertNotIn(status_text.RENDER_FAILED, joined, messages)
        self.assertNotIn(status_text.RENDER_FAILED, window.last_error(), messages)
        self.assertIn(status_text.NO_ASSET, window.statusBar().currentMessage(),
                      window.statusBar().currentMessage())
        self.assertNotIn(status_text.RENDER_FAILED,
                         window.statusBar().currentMessage())
        # ``snapshot()["status"]`` is the reported-message log: an untouched window has
        # nothing in it, because there was nothing to report.  The empty session is stated
        # by the status bar, and only a change of state may add a line.
        self.assertEqual([line for line in window.snapshot()["status"]
                          if status_text.RENDER_FAILED in line], [], window.snapshot())
        # An empty session is a state the pump has to survive: a tab that stopped here
        # would need somebody to re-arm it before the first frame of the next load.
        self.assertTrue(tab.pump_active(), snap)
        self.assertEqual(window.dispose_errors(), [], window.snapshot())

    def test_a_load_in_flight_is_not_reported_as_a_render_failure(self):
        """The window between asking and getting is the second place the old wording lied.

        dev4's refusal for a decode that has not finished names the same missing asset, and
        it arrives inside the tick window every load passes through.  Reporting it as a
        failed render while the worker is still running is the R10 defect on a shorter
        timescale, so the in-flight window is gated here rather than trusted to the double.
        """
        info = self.launch([])
        window = info["window"]
        window.show()
        _pump(3)
        tab = window.viewport_tab()
        summary = window.open_path(_ASSET, wait_ms=0)
        phase = str(window.load_state().get("phase", ""))
        tab.step(2)
        _pump(3)
        messages = list(window.status_messages())
        joined = " | ".join(messages)
        self.assertNotIn(status_text.RENDER_FAILED, joined, messages)
        self.assertEqual(tab.frame_error(), "", tab.snapshot())
        if phase == "running":
            self.assertTrue(summary.get("pending"), summary)
            self.assertEqual(tab.idle_note(), status_text.ASSET_LOADING,
                             tab.snapshot())
            self.assertNotIn("load atree", tab.idle_note(), "a waiting user is not being told to load")
            self.assertTrue(tab.pump_active(), tab.snapshot())
        else:
            # Nothing was refused: the worker reported and the tab adopted the asset, which
            # is the only other legitimate outcome of this window.
            self.assertEqual(phase, "ready", window.load_state())
            self.assertGreaterEqual(tab.snapshot()["frames"], 1, tab.snapshot())
            self.assertEqual(tab.idle_note(), "", tab.snapshot())
        self.assertFalse(window.is_disposed())

    def test_a_real_render_failure_degrades_to_one_status_line(self):
        """A broken frame source is a message, not a stack or a message storm.

        ``set_renderer`` is the documented injection hook, so this drives the real
        error path without touching dev2's package: one failure line for one
        distinct failure, the canvas left alone, and the window still usable.
        """
        info = self.launch(["--load", _ASSET])
        window = info["window"]
        tab = window.viewport_tab()
        tab.ensure_render_canvas()
        _pump(2)
        broken = _BrokenRenderer()
        tab.set_renderer(broken)
        before = len(window.status_messages())
        tab.step(1)
        _pump(3)
        messages = list(window.status_messages())
        failures = [line for line in messages[before:] if "render failed" in line]
        self.assertEqual(len(failures), 1,
                         "one distinct failure must produce one status line: %r"
                         % messages[before:])
        self.assertIn("boom", failures[0])
        self.assertTrue(failures[0].isascii(), failures[0])
        # The tab reports the failure, and the pump gave up instead of retrying in a
        # loop: further forced draws may ask again, real time must not.
        self.assertIn("boom", tab.frame_error())
        self.assertFalse(tab.pump_active(), tab.snapshot())
        self.assertEqual(tab.snapshot()["frames"], 0, tab.snapshot())
        self.assertFalse(window.is_disposed())
        tab.step(3)
        _pump(3)
        stalled = broken.calls
        self.assertGreater(stalled, 0, broken.calls)
        self.assertEqual([line for line in window.status_messages()[before:]
                          if "render failed" in line], failures,
                         "a repeated identical failure must not add status lines")
        self._wait_wall(tab.pump_interval_ms() / 1000.0 * 3.0 + 0.10)
        self.assertEqual(broken.calls, stalled,
                         "the pump stopped, nothing may keep re-drawing")
        # The renderer the tab was handed is the tab's to dispose, but only at
        # teardown: detaching a mounted source mid session would be a surprise.
        app_module.shutdown(window, None)
        self.window = None
        self.assertEqual(broken.disposes, 1, broken.calls)

    def test_a_representation_choice_survives_clicking_another_row(self):
        """Ruling 10.70 on the path a user actually takes: two rows of the outliner.

        The badge is what the row claims it draws and ``render_items`` is what the session
        was told to draw.  Both were re-read from a map that selecting any other row had
        just emptied, so a pick made from the context menu silently reverted the moment the
        pointer moved -- the frame went back to the default LOD and the badge with it.
        """
        if not _has_asset():
            self.skipTest("the shipped tier D asset is not on disk")
        info = self.launch(["--load", _ASSET])
        window = info["window"]
        outline = window.hierarchy_tab()
        view = outline.view
        model = view.model
        found = None
        for candidate in range(40):
            row = model.row_of_node(candidate)
            if row < 0:
                continue
            reps = view.representations_of(row)
            representations = [int(rep.get("representation_index", -1)) for rep in reps]
            shown = [int(rep.get("representation_index", -1)) for rep in reps if rep.get("selected")]
            if len(set(representations)) > 1 and shown:
                found = (candidate, row, representations, int(shown[0]))
                break
        self.assertIsNotNone(found, "no node in the first 40 offers a representation choice")
        node, row, representations, shown = found
        target = [c for c in representations if c != shown][0]
        other = next(n for n in range(40) if n != node and model.row_of_node(n) >= 0)
        outline.set_selected_nodes([node])
        outline.draw_selection()
        _pump(3)
        reply = view.choose_representation(row, target)
        _pump(3)
        self.assertFalse(reply["refusal"], reply)
        badge = model.badge(row)
        drawn = {int(n): int(c) for n, c, _kind in outline.render_items()}
        self.assertEqual(drawn.get(node), target,
                         "the pick never reached the draw list: %r" % (drawn,))
        self.assertEqual(model.representation_ref(row), target, badge)
        outline.set_selected_nodes([other])
        _pump(3)
        self.assertEqual(model.badge(row), badge,
                         "selecting row %d repainted row %d's badge: %r -> %r"
                         % (other, node, badge, model.badge(row)))
        self.assertEqual(model.representation_ref(row), target,
                         "selecting row %d moved row %d back to another representation"
                         % (other, node))
        after = {int(n): int(c) for n, c, _kind in outline.render_items()}
        self.assertEqual(after.get(node), target,
                         "the frame disagrees with the badge after a click: %r" % (after,))

    def test_the_way_back_and_a_hidden_band_reach_the_shipped_session(self):
        """Ruling 10.77 on the asset a person opens: the menu's default entry and a search.

        10.70's own diagnosis was that ``facade.FakeController`` was "more faithful to section 3
        than the controller was", and it still is: the fake answers a bare ``choose`` with the
        default and counts ``set_selection`` calls, so a case built on it could not see either
        half of this.  On the real session a pick could not be given back -- the "Controller
        Default" entry re-picked whatever the row already held -- and a search that hid the
        chosen rows left them published, so ``describe``, the material editor and the CLI kept
        answering for nodes the panel no longer showed.
        """
        if not _has_asset():
            self.skipTest("the shipped tier D asset is not on disk")
        info = self.launch(["--load", _ASSET])
        window = info["window"]
        outline = window.hierarchy_tab()
        view = outline.view
        model = view.model
        found = None
        for candidate in range(40):
            row = model.row_of_node(candidate)
            if row < 0:
                continue
            representations = [int(rep.get("representation_index", -1)) for rep in view.representations_of(row)]
            if len(set(representations)) < 2:
                continue
            rows = view.representations_of(row)
            default = [int(r["representation_index"]) for r in rows if r.get("default")]
            if default:
                found = (candidate, row, int(default[0]))
                break
        self.assertIsNotNone(found, "no node in the first 40 states a default it can return to")
        node, row, default = found
        others = [int(rep.get("representation_index", -1)) for rep in view.representations_of(row)
                  if int(rep.get("representation_index", -1)) != default]
        outline.set_selected_nodes([node])
        outline.draw_selection()
        _pump(3)
        self.assertTrue(others, "node %d has one representation only" % node)
        moved = view.choose_representation(row, others[0])
        _pump(3)
        self.assertFalse(moved["refusal"], moved)
        self.assertEqual(model.representation_ref(row), others[0],
                         "the fixture never left the default")
        entry = [a for a in view.build_representation_menu(row).actions()
                 if a.text() == "Controller Default"]
        self.assertEqual(len(entry), 1, [a.text() for a in view.build_representation_menu(row).actions()])
        entry[0].trigger()
        _pump(3)
        self.assertEqual(model.representation_ref(row), default,
                         "the default entry left node %d on representation %s"
                         % (node, model.representation_ref(row)))
        drawn = {int(n): int(c) for n, c, _kind in outline.render_items()}
        self.assertEqual(drawn.get(node), default,
                         "the badge came back and the frame did not: %r" % (drawn,))
        # The other half: the session holds what the panel shows.  One row is selected, then a
        # search that matches nothing hides it, and the published band has to follow.
        self.assertEqual(window.snapshot()["selected_nodes"], [node], window.snapshot()["status"])
        view.set_filter("zzzznomatch")
        _pump(3)
        self.assertEqual(view.selected_nodes(), [])
        self.assertEqual(window.snapshot()["selected_nodes"], [],
                         "the panel hid every chosen row and the session still reports them")


# ---------------------------------------------------------------------------
# CONTRACT.md section 5: the load runs on a worker thread
# ---------------------------------------------------------------------------

#: Scratch space for the failure paths.  ``cache/`` is gitignored and inside the
#: worktree, so the suite never writes outside its own checkout.
_SCRATCH_DIR = os.path.join(_PKG_ROOT, "cache", "ui_async_selftest")


class TestAsyncLoad(unittest.TestCase):
    """Loading may not block the UI thread, and it has to report what it is doing.

    CONTRACT.md section 5 is the requirement: the decode runs on a background thread while
    the window shows a loading state.  Before phase 4 :meth:`MainWindow.open_path` called
    the synchronous ``load`` command, so every entry point -- the Load action, a drag and
    drop, ``--load`` -- froze the event loop for the whole decode.  These cases own the five
    observable halves of the guarantee: the loop keeps ticking *during* a load, a second
    load cannot produce a second half built state, the finished UI is identical to the old
    synchronous route, closing mid load leaves nothing behind, and a failing asset still
    degrades to exactly one readable line.  Nothing here decodes anything: the windows are
    driven through their own entry points, and where a real ``.atree`` is involved it is the
    committed asset.
    """

    #: 10 ms is small enough that a real decode spans several intervals, so "a tick landed
    #: inside the load window" is an observation rather than a hope.  No bound below is
    #: written against this number, though: each one scales with :func:`_idle_beat_ms`, the
    #: interval this event loop was measured delivering in this process.
    TICK_MS = 10

    #: The loading window leg (b) fixes for itself.  A constant of the suite, not of the
    #: machine, which is why that leg is where the strict cadence claim lives.
    LONG_LOAD_S = 0.30

    #: Whole intervals a leg is allowed to miss when a window is counted out against the
    #: measured beat: one the timer needs to arm, one the readiness poll costs, and two for
    #: a box that is busy.  The quiet machine this was written on needs none of them.
    BEAT_SLOP = 4

    def setUp(self):
        self.app = _app()
        self.settings = _fresh_settings()
        self.window = None
        self.facade = None
        self._extra = []
        # Cleanups run last added first, so this order is: release the windows and their
        # controllers, drop the scratch settings, and only then count what is left alive.
        # The check is a baseline diff because the QApplication is shared with every other
        # class in this suite, and a bare tab somebody else owns is not this one's leak.
        self._tops_before = _live_tops()
        self.addCleanup(self._check_no_leftover_windows)
        self.addCleanup(self.settings.clear)
        self.addCleanup(self._close_extra)

    def _check_no_leftover_windows(self):
        self.assertEqual(_live_tops(), self._tops_before, _live_top_names())

    def _close_extra(self):
        extra, self._extra = self._extra, []
        for window, controller in extra:
            app_module.shutdown(window, controller)
        _flush_deletes()
        _pump(2)

    def tearDown(self):
        window, facade = self.window, self.facade
        self.window = None
        self.facade = None
        app_module.shutdown(window, facade)
        _flush_deletes()
        _pump(2)

    def real_window(self):
        """One real shell over the real controller, built without ``--load``.

        Built through :func:`atreeviewer.app.launch_once` so the load under test goes
        through the same shell the application builds, and deliberately *not* given the
        asset on the command line: the point is to call ``open_path`` while the event loop is
        already turning.  It stays unshown -- a visible real viewport mounts a wgpu canvas,
        and the 2 to 3 s driver warm up that costs belongs to the loaded child, which measures
        the same responsiveness with the same assertions and runs in parallel with this one.
        """
        if self.window is None:
            info = app_module.launch_once([], settings=self.settings)
            self.assertEqual(info["error"], "")
            self.window = info["window"]
            self.facade = info["controller"]
            _pump(4)
        return self.window

    def fake_window(self, load_delay_s: float, node_count: int = 21):
        """A window over :class:`FakeController`, whose worker really sleeps."""
        controller = FakeController(node_count, load_delay_s=load_delay_s)
        window = app_module.make_window(controller, settings=self.settings,
                                        restore_layout=False)
        self._extra.append((window, controller))
        window.show()
        _pump(3)
        return window

    # ---- (a) the UI thread keeps running ---------------------------------
    def test_a_real_asset_loads_without_the_ui_thread_waiting_for_it(self):
        """``open_path`` returns while the committed asset is still decoding.

        The committed ``--load`` asset is used first for the structural half (the call
        comes back with the load *running*, and no asset panel exists yet), then the
        largest asset in the directory for the timed half, because staying responsive is
        only observable across a window long enough to tick in.
        """
        self.assertTrue(_has_asset(), _ASSET)
        window = self.real_window()
        self.assertNotIn("Hierarchy Outliner", window.tab_titles())
        started = time.perf_counter()
        reply = window.open_path(_ASSET)
        call_ms = (time.perf_counter() - started) * 1000.0
        state = window.load_state()
        # A load that has not reported yet is reported as pending, never as a summary the
        # window has not earned: the reply is the controller's own pending shape.
        self.assertEqual(reply.get("pending"), True, reply)
        self.assertEqual(reply.get("mode"), "async", reply)
        self.assertEqual(state.get("phase"), "running", state)
        self.assertTrue(state.get("pending"), state)
        self.assertEqual(state.get("mode"), "async", state)
        self.assertEqual(state.get("worker"), "atreeviewer-load", state)
        self.assertTrue(state.get("polling"), state)
        # No half built state is visible: the dependent tabs arrive with the report.
        self.assertNotIn("Hierarchy Outliner", window.tab_titles())
        self.assertIsNone(window.hierarchy_tab())
        self.assertEqual(window.load_state().get("rejections"), 0, state)
        line = window.statusBar().currentMessage()
        self.assertIn("loading", line.lower(), line)
        self.assertTrue(line.isascii(), line)
        # The wait is not a block: the asset is adopted from the readiness poll, and the
        # thread that decoded it is the controller's, not this one.
        inside, after, spin_ms, done, _beat = _spin_load(window, tick_ms=self.TICK_MS)
        self.assertEqual(done.get("phase"), "ready", done)
        self.assertFalse(done.get("pending"), done)
        self.assertEqual(os.path.basename(str(done.get("loaded_path"))),
                         os.path.basename(_ASSET), done)
        self.assertGreaterEqual(int(done.get("polls") or 0), 1, done)
        self.assertIn("Hierarchy Outliner", window.tab_titles())
        big = window.open_path(_BIG_ASSET)
        self.assertEqual(big.get("mode"), "async", big)
        inside, after, spin_ms, done, beat = _spin_load(window, tick_ms=self.TICK_MS)
        window_ms = float(done.get("elapsed_ms") or 0.0)
        self.assertEqual(done.get("phase"), "ready", done)
        self.assertGreater(window_ms, 0.0, done)
        # The bound is the loop's measured beat applied to the window the ticks were
        # sampled inside -- never to the worker's own report.  Dividing ``elapsed_ms`` by
        # the nominal interval and subtracting two, as this line used to, has no solution:
        # that window starts before this timer is armed and ends before the readiness poll
        # sees the finish, so the demand could exceed what the timer was ever in the room
        # for.  dev4 measured it fail (a 93.4 ms worker window asked for 7 ticks and the
        # loop had answered 6), and the arithmetic, not the product, was wrong.
        interval = _idle_beat_ms(self.TICK_MS)
        expected = min(window_ms, beat["window_ms"]) / interval
        self.assertGreaterEqual(
            len(inside), max(2, int(expected * 0.5)),
            "worker window %.1f ms, tick window %.1f ms, measured beat %.2f ms: %.1f ticks"
            " fit the part of the load this timer could have seen, %i landed inside and %i"
            " after (%s) -- the loading window did not stay responsive"
            % (window_ms, beat["window_ms"], interval, expected, len(inside), len(after),
               _beat_line(beat)))
        self.assertGreaterEqual(len(after), 1, done)
        self.assertEqual(inside, sorted(inside), inside)
        if len(inside) > 1:
            # Separate beats, not one burst: two callbacks a full measured interval apart
            # is the most a real decode -- whose adoption work lands in this same window --
            # can be asked to prove, and it is still the claim that distinguishes a loop
            # that turned from one that came back once.
            self.assertGreaterEqual(beat["covered_ms"], interval, _beat_line(beat))
        self.assertEqual(window.load_state().get("rejections"), 0,
                         window.load_state())
        if VERBOSITY >= 2:
            print("async (a) real asset: open_path returned in %.1f ms, worker window "
                  "%.1f ms, tick window %.1f ms, %i ticks inside spread over %.1f ms "
                  "(beat %.2f ms, median gap %.2f ms, max gap %.2f ms), %i after, "
                  "%s readiness polls"
                  % (call_ms, window_ms, beat["window_ms"], len(inside),
                     beat["covered_ms"], interval, beat["median_gap_ms"],
                     beat["max_gap_ms"], len(after), done.get("polls")))

    def test_the_event_loop_keeps_answering_through_a_long_load(self):
        """The strict timing claim, on a loading window this suite fixes itself.

        ``FakeController(load_delay_s=...)`` runs a real worker thread that really waits,
        so the window is a constant of the suite rather than of the machine, and this is the
        leg where the tick count, the tick *interval* and the tick *spread* are all asserted
        at once.  A UI thread that decoded inline would deliver every callback in one burst
        after the load, which :func:`_spin_load` counts separately and the interval and
        spread bounds below refuse.
        """
        window = self.fake_window(self.LONG_LOAD_S)
        fired = []
        shot_ms = 40
        QTimer.singleShot(shot_ms, lambda: fired.append(time.perf_counter()))
        started = time.perf_counter()
        window.open_path("C:/data/Tree_Yoshino_Cherry_01_A.atree")
        state = window.load_state()
        self.assertEqual(state.get("phase"), "running", state)
        self.assertEqual(state.get("mode"), "async", state)
        inside, after, spin_ms, done, beat = _spin_load(window, tick_ms=self.TICK_MS)
        window_ms = float(done.get("elapsed_ms") or 0.0)
        self.assertEqual(done.get("phase"), "ready", done)
        # The delay the suite asked for is the delay that happened, so every bound below is
        # derived from a window that is this test's own choice.
        self.assertGreaterEqual(window_ms, self.LONG_LOAD_S * 800.0, done)
        interval = _idle_beat_ms(self.TICK_MS)
        expected = int(window_ms / interval)
        # Count: the whole loading window has to be answerable, minus the interval the timer
        # needed to arm, the poll that reports the finish, and the slop a contended box
        # costs.  Measured on a quiet machine this leg answers 30 of 30.
        self.assertGreaterEqual(
            len(inside), max(2, expected - self.BEAT_SLOP),
            "window %.1f ms at a measured %.2f ms beat wants ~%i ticks, %i landed inside "
            "and %i after (%s): the event loop was not turning during the load"
            % (window_ms, interval, expected, len(inside), len(after), _beat_line(beat)))
        # Cadence, the actual claim: the average gap between inside ticks *is* the beat.
        # This is what a count cannot say -- callbacks queued while the thread was stuck and
        # released when it came back produce a count, and they cannot produce an interval.
        self.assertLessEqual(
            abs(beat["mean_gap_ms"] - interval), 0.4 * interval,
            "the loop answered every %.2f ms without a load but drifted to %.2f ms during "
            "one (%s)" % (interval, beat["mean_gap_ms"], _beat_line(beat)))
        # No *systematic* stall inside the window: the middle callback may not be slower
        # than two beats.  One long gap at the very end is allowed and measured separately
        # below, because that gap is the asset adoption the readiness report triggers in
        # this thread -- real work the loop hands itself, not a block the worker imposed.
        self.assertLessEqual(
            beat["median_gap_ms"], 2.0 * interval,
            "half the inside ticks were slower than two beats (%.2f ms median against a %.2f"
            " ms idle beat): %s" % (beat["median_gap_ms"], interval, _beat_line(beat)))
        # A single gap may not eat a quarter of the loading window.  This is the shape of
        # the blocked case -- one stall, then the burst -- expressed so that the length of
        # the window, not a constant, sets the limit.
        self.assertLessEqual(beat["max_gap_ms"], 0.25 * beat["window_ms"], _beat_line(beat))
        # Spread, not just a count: the inside ticks have to cover the window they were
        # sampled in instead of clustering at one edge of the load.
        self.assertGreaterEqual(beat["covered_ms"], 0.6 * beat["window_ms"],
                                "%i ticks inside a %.1f ms window were a burst, not a loop:"
                                " %s" % (len(inside), window_ms, _beat_line(beat)))
        self.assertGreaterEqual(len(after), 1, done)
        # A timer armed *before* the load still fires during it: that is what a user
        # interaction looks like to the shell, and it cannot happen on a blocked thread.
        self.assertEqual(len(fired), 1, fired)
        self.assertLess(fired[0] - started, window_ms / 1000.0,
                        "the single shot armed for %d ms was delivered %.0f ms in, against a "
                        "%.1f ms loading window (%s): the loop only answered after the load"
                        % (shot_ms, (fired[0] - started) * 1000.0, window_ms,
                           _beat_line(beat)))
        # The loading state is a report the user can read: the window names the asset it is
        # waiting for, in its own status log, before the result is in.
        loading = [line for line in window.status_messages() if "loading" in line.lower()]
        self.assertTrue(loading, window.status_messages())
        self.assertIn("Tree_Yoshino_Cherry_01_A.atree", loading[0], loading)
        self.assertTrue(all(line.isascii() for line in window.status_messages()),
                        window.status_messages())
        self.assertEqual(window.load_state().get("rejections"), 0, window.load_state())
        if VERBOSITY >= 2:
            print("async (b) fixed window: worker window %.1f ms, %i ticks inside a %.1f ms"
                  " tick window spread over %.1f ms (beat %.2f ms, mean gap %.2f ms, median"
                  " gap %.2f ms, max gap %.2f ms), %i after, single shot delivered %.0f ms in"
                  % (window_ms, len(inside), beat["window_ms"], beat["covered_ms"],
                     interval, beat["mean_gap_ms"], beat["median_gap_ms"],
                     beat["max_gap_ms"], len(after), (fired[0] - started) * 1000.0))

    # ---- (b) one load at a time -----------------------------------------
    def test_a_second_load_during_one_is_refused_and_reported(self):
        """Two overlapping loads must never coexist, and the refusal has to be visible."""
        window = self.fake_window(0.30)
        first = "C:/data/Tree_Yoshino_Cherry_01_A.atree"
        second = "C:/data/Tree_Yoshino_Cherry_01_D.atree"
        window.open_path(first)
        self.assertEqual(window.load_state().get("phase"), "running")
        before = len(window.status_messages())
        reply = window.open_path(second)
        state = window.load_state()
        # A refused load hands back nothing at all: the documented "no summary, it did not
        # start" reply, so a caller cannot mistake it for a loaded asset.
        self.assertEqual(reply, {}, reply)
        self.assertEqual(state.get("path"), first, state)
        self.assertEqual(state.get("phase"), "running", state)
        self.assertEqual(state.get("rejections"), 1, state)
        self.assertIn("load refused", str(state.get("rejected")), state)
        self.assertEqual(state.get("rejected_path"), second, state)
        new = window.status_messages()[before:]
        self.assertEqual(len(new), 1, new)
        self.assertIn("load refused", new[0], new)
        self.assertNotIn("\n", new[0], new)
        self.assertTrue(new[0].isascii(), new[0])
        self.assertEqual(window.load_state().get("polling"), True, state)
        # The refused path never reached the controller, so there is no second worker and
        # no second half state waiting to be adopted.
        controller = controller_target(window.controller)
        self.assertEqual(controller.async_load_count, 1, controller.async_load_count)
        self.assertEqual(controller.load_count, 0, "the refusal fell back to a sync load")
        self.assertNotIn("Hierarchy Outliner", window.tab_titles())
        window.wait_for_load(4000)
        done = window.load_state()
        self.assertEqual(done.get("phase"), "ready", done)
        self.assertEqual(done.get("loaded_path"), first, done)
        self.assertIn("Hierarchy Outliner", window.tab_titles())
        # The refusal was about the overlap, not a latched lock: once the first load has
        # reported, a new one is taken.
        again = window.open_path(second, wait_ms=4000)
        self.assertTrue(again, "the follow-up load returned no summary")
        self.assertEqual(again.get("pending"), False, again)
        after = window.load_state()
        self.assertEqual(after.get("mode"), "async", after)
        self.assertEqual(after.get("loaded_path"), second, after)
        self.assertEqual(after.get("phase"), "ready", after)
        self.assertEqual(after.get("rejections"), 1, after)
        if VERBOSITY >= 2:
            print("async (b) reentrancy: %s" % new[0])

    # ---- (c) async and sync agree ---------------------------------------
    def test_the_async_route_leaves_the_same_ui_as_the_sync_route(self):
        """Same asset, same shell, two load routes: every reported value must agree.

        The synchronous route is still reachable (see
        :meth:`test_a_session_without_a_background_load_says_so`), so the parity has to be
        asserted rather than assumed: the outliner rows, the row badge and the draw list, the
        material page, the selection, the derived submenus and the status line are read from
        both windows and compared as one dictionary.
        """
        self.assertTrue(_has_asset(), _ASSET)
        async_info = app_module.launch_once(["--load", _ASSET], settings=self.settings)
        async_window = async_info["window"]
        self.window = async_window
        self.facade = async_info["controller"]
        self.assertEqual(async_info["error"], "")
        # Both windows stay unshown on purpose: the comparison is about what the load put
        # into the panels, and a visible real viewport would spend seconds on GPU warm up
        # that CONTRACT.md section 10.8 does not have to pay twice.
        _pump(4)
        self.assertEqual(async_window.load_state().get("mode"), "async",
                         async_window.load_state())
        async_view = self.panel_values(async_window)

        facade, error = app_module.build_controller()
        self.assertEqual(error, "")
        self.assertIsNotNone(facade)
        # Built the same way launch_once builds it (same factory, same settings store), so
        # the only difference between the two windows is which load command ran.
        sync_window = app_module.make_window(_NoAsyncLoad(facade), settings=self.settings)
        self._extra.append((sync_window, facade))
        sync_window.open_path(_ASSET)
        _pump(3)
        state = sync_window.load_state()
        self.assertEqual(state.get("mode"), "sync", state)
        self.assertEqual(state.get("phase"), "ready", state)
        self.assertEqual(state.get("worker"), "", state)
        sync_view = self.panel_values(sync_window)
        self.assertEqual(async_view, sync_view,
                         "the background load left a different UI than the synchronous "
                         "one on the same asset")
        self.assertGreater(int(async_view["rows"]), 1, async_view)
        self.assertTrue(async_view["status"], async_view)

    @staticmethod
    def panel_values(window) -> dict:
        """Everything section 5 says a finished load owes the user, as comparable data.

        Each value comes from the widget that shows it, so a route that refreshed one panel
        and skipped another cannot pass by comparing a single field.
        """
        outline = window.hierarchy_tab()
        view = None if outline is None else outline.view
        materials = window.material_tab()
        stats = {} if view is None else view.stats()
        focused = -1 if view is None else int(view.current_row())
        # The row badge and the draw list are what the retired picker used to report through
        # its own dropdown: one is the representation the row says it draws, the other is the
        # list the session actually got.
        badge = ""
        reps: list = []
        if view is not None and focused >= 0:
            badge = view.model.badge(focused)
            reps = [[str(rep.get("kind") or ""), int(rep.get("representation_index", -1))]
                    for rep in view.representations_of(focused)]
        draw = [] if outline is None else outline.render_items()
        menu = window.render_menu_state()
        rows = [] if materials is None else list(materials.materials() or [])
        current = None if materials is None else materials.current_material()
        snapshot = window.snapshot()
        return {
            "path": str(window.load_state().get("loaded_path") or ""),
            "titles": list(window.tab_titles()),
            "rows": -1 if view is None else int(stats.get("rows", -1)),
            "selected": [int(node) for node in (snapshot.get("selected_nodes") or [])],
            "outline_selection": [int(node) for node in (stats.get("selected") or [])],
            "focused_row": focused,
            "row_badge": badge,
            "row_representations": reps,
            "draw_list": [list(item) for item in draw],
            "bundle_source": str(stats.get("source") or ""),
            "bundle_note": str(stats.get("note") or ""),
            "drawn_rows": int(stats.get("drawn", -1)),
            "visible_rows": int(stats.get("visible", -1)),
            "material_rows": len(rows),
            "material_names": sorted(str(row.get("name", "")) for row in rows
                                     if isinstance(row, dict)),
            "material_current": None if current is None else str(current),
            "channel": dict(menu.get("channel") or {}),
            "backend": dict(menu.get("backend") or {}),
            "color": dict(menu.get("color") or {}),
            "layers": dict(menu.get("layers") or {}),
            "unavailable": sorted((menu.get("unavailable") or {})),
            "status": str(window.statusBar().currentMessage()),
            "last_error": str(window.last_error()),
        }

    # ---- (d) closing during a load --------------------------------------
    def test_closing_the_window_mid_load_leaves_nothing_behind(self):
        """A worker that outlives its window must not refresh it, nor keep it alive."""
        window = self.fake_window(0.40)
        path = "C:/data/Tree_Yoshino_Cherry_01_A.atree"
        window.open_path(path)
        state = window.load_state()
        self.assertEqual(state.get("phase"), "running", state)
        self.assertEqual(state.get("polling"), True, state)
        before = _live_tops()
        self.assertGreater(before, self._tops_before,
                           "the window is not on screen to be closed")
        window.close()
        _pump(4)
        state = window.load_state()
        self.assertEqual(state.get("phase"), "abandoned", state)
        self.assertEqual(state.get("polling"), False, state)
        self.assertEqual(window.is_disposed(), True)
        self.assertEqual(_live_tops(), self._tops_before, _live_top_names())
        # Let the worker finish *after* the window is gone: nothing may be refreshed,
        # re-reported or resurrected by that report.
        self._wait_wall(0.55)
        _pump(4)
        after = window.load_state()
        self.assertEqual(after.get("phase"), "abandoned", after)
        self.assertEqual(after.get("loaded_path"), "", after)
        self.assertEqual(_live_tops(), self._tops_before, _live_top_names())
        self.window = None
        self.facade = None

    def _wait_wall(self, seconds: float) -> None:
        """Real time with the loop turning, so a QTimer can actually expire."""
        deadline = time.perf_counter() + max(0.0, float(seconds))
        while time.perf_counter() < deadline:
            _pump(1)
            time.sleep(0.002)

    # ---- (e) failure paths ----------------------------------------------
    def test_a_failed_load_reports_one_line_and_keeps_the_loaded_asset(self):
        """A missing and a truncated asset each get one readable line, not a stack of them.

        The phase 3 symptom was a dozen lines for one failure.  Where the controller refuses
        the command outright, or the worker reports a decode failure, the window has to say
        it once, in ASCII, on one line -- and keep showing the asset that is actually loaded.
        """
        self.assertTrue(_has_asset(), _ASSET)
        window = self.real_window()
        window.open_path(_ASSET, wait_ms=LOAD_AWAIT_MS)
        ready = window.load_state()
        self.assertEqual(ready.get("phase"), "ready", ready)
        outline = window.hierarchy_tab()
        self.assertIsNotNone(outline)
        good_rows = int(outline.scene_stats()["rows"])
        self.assertGreater(good_rows, 1, good_rows)
        truncated = self._truncated_asset()
        try:
            for label, target in (("missing", "C:/data/no_such_atreeviewer_asset.atree"),
                                  ("truncated", truncated)):
                before = len(window.status_messages())
                rejections = int(window.load_state().get("rejections") or 0)
                window.open_path(target, wait_ms=LOAD_AWAIT_MS)
                state = window.load_state()
                new = window.status_messages()[before:]
                # Section 5's loading state is allowed to speak ("loading x ...") and the
                # failure is allowed one line: a dozen lines for one bad file was the
                # phase 3 symptom this case exists to keep out.
                complaints = [item for item in new if not item.startswith("loading ")]
                self.assertEqual(len(complaints), 1, (label, new))
                self.assertEqual(len(new), len(complaints) + 1, (label, new))
                line = complaints[0]
                self.assertNotIn("\n", line, (label, new))
                self.assertTrue(line.isascii(), line)
                self.assertLessEqual(len(line), 300,
                                     "%s: one folded line: %r" % (label, line))
                # The report is in the state as well as on the bar, so it can be read back,
                # and the window's own last error is the text it showed.
                self.assertTrue(str(state.get("error") or "") or
                                str(state.get("rejected") or ""), state)
                self.assertTrue(window.last_error(), new)
                self.assertIn(window.last_error(), line,
                              (label, new, window.last_error()))
                if state.get("phase") == "failed":
                    self.assertTrue(str(state.get("error")), state)
                    self.assertTrue(line.startswith("load failed: "), (label, line))
                else:
                    # The controller refused the command outright: nothing started, the
                    # loaded asset still owns the report, and the refusal is counted.
                    self.assertEqual(state.get("phase"), "ready", (label, state))
                    self.assertEqual(int(state.get("rejections")), rejections + 1, state)
                    self.assertTrue(line.startswith("load refused: "), (label, line))
                # The loaded asset is untouched by a load that never finished.
                self.assertEqual(int(window.hierarchy_tab().scene_stats()["rows"]),
                                 good_rows, label)
                self.assertEqual(os.path.basename(str(state.get("loaded_path"))),
                                 os.path.basename(_ASSET), (label, state))
                self.assertEqual(window.load_state().get("polling"), False, (label, state))
        finally:
            if os.path.isfile(truncated):
                os.remove(truncated)

    def _truncated_asset(self) -> str:
        """A real ``.atree`` name over bytes that stop mid header."""
        os.makedirs(_SCRATCH_DIR, exist_ok=True)
        target = os.path.join(_SCRATCH_DIR, "truncated_header.atree")
        with open(target, "wb") as handle:
            handle.write(b"ATRE")
        return target

    # ---- the documented fallback ----------------------------------------
    def test_a_session_without_a_background_load_says_so(self):
        """The synchronous route is explicit: reported mode, reported reason, no silence.

        A controller that offers no ``load_async`` is a legitimate session (and the only way
        the UI can be asked to decode inline).  It must still load, and it must state that
        the background command was missing, because section 5's guarantee is only useful if a
        reader can tell which route ran.
        """
        facade, error = app_module.build_controller()
        self.assertEqual(error, "")
        proxy = _NoAsyncLoad(facade)
        self.assertFalse(supports_async_load(proxy), "the proxy still offers a load_async")
        window = app_module.make_window(proxy, settings=self.settings,
                                        restore_layout=False)
        self._extra.append((window, facade))
        # Never shown: the loading state does not depend on a visible viewport, and a shown
        # one would pay for GPU warm up that this assertion is not about.
        _pump(2)
        before = len(window.status_messages())
        window.open_path(_ASSET if _has_asset() else "C:/data/Tree_D.atree")
        state = window.load_state()
        self.assertEqual(state.get("mode"), "sync", state)
        self.assertEqual(state.get("phase"), "ready", state)
        self.assertEqual(state.get("worker"), "", state)
        new = window.status_messages()[before:]
        fallback = [line for line in new if "no background load" in line]
        self.assertEqual(len(fallback), 1, new)
        self.assertTrue(fallback[0].isascii(), fallback[0])
        self.assertIn("loading synchronously", fallback[0], fallback[0])
        self.assertIn("Hierarchy Outliner", window.tab_titles())
        self.assertGreater(int(window.hierarchy_tab().scene_stats()["rows"]), 1, state)

    def test_no_ui_side_decoder_is_reachable_from_a_load(self):
        """Section 5's other half: the UI asks, it never decodes.

        The window may only hand a path over and read reports back.  This is asserted by
        taking the synchronous command away entirely: a shell that still loaded the asset
        inline would have needed it, and a shell that loads in the background does not.
        """
        facade, error = app_module.build_controller()
        self.assertEqual(error, "")
        session = controller_target(facade)
        proxy = _NoSyncLoad(session)
        window = app_module.make_window(proxy, settings=self.settings,
                                        restore_layout=False)
        self._extra.append((window, facade))
        _pump(2)
        self.assertTrue(supports_async_load(window.controller),
                        "the window lost the background route it is supposed to use")
        reply = window.open_path(_ASSET if _has_asset() else "C:/data/Tree_D.atree")
        self.assertEqual(reply.get("mode"), "async", reply)
        inside, after, spin_ms, done, _beat = _spin_load(window, tick_ms=self.TICK_MS)
        self.assertEqual(done.get("phase"), "ready", done)
        self.assertGreaterEqual(int(done.get("polls") or 0), 1, done)
        self.assertEqual(proxy.load_calls, 0,
                         "the UI thread asked for the synchronous load command")
        self.assertGreater(int(window.hierarchy_tab().scene_stats()["rows"]), 1, done)


class _NoSyncLoad(object):
    """A session whose synchronous ``load`` command has been taken away.

    If any part of the shell still decoded inline it would raise here instead of loading,
    which is the only way to prove the UI thread no longer touches the asset at all.  Every
    other name is forwarded, and the counters record what the UI actually called.
    """

    sync_names = ("load", "open_file", "open_path", "load_file")

    def __init__(self, session) -> None:
        self._session = session
        self.load_calls = 0

    def __getattr__(self, name):
        if name in _NoSyncLoad.sync_names:
            def counted(*args, **kwargs):
                self.load_calls += 1
                raise AssertionError(
                    "the UI thread asked for the synchronous '%s' command" % name)

            return counted
        return getattr(self._session, name)


# ---------------------------------------------------------------------------
# canvas teardown order
# ---------------------------------------------------------------------------

class _OrderRenderer(object):
    """A frame source that records the teardown sequence against canvas liveness.

    dev2's constraint is not testable by catching an exception: a wgpu-native submit
    that references a texture the canvas already destroyed ends the process, and
    Python never sees it.  So the ordering gate uses a frame source this test owns and
    notes, at every step, whether the real canvas widget is still a live C++ object.
    """

    def __init__(self, canvas_probe) -> None:
        self._canvas_probe = canvas_probe
        self.calls = []
        self.canvas = None
        self.disposes = 0

    # -- canvas wiring -------------------------------------------------------
    def attach_canvas(self, canvas, *rest):
        self.canvas = canvas
        self.calls.append(("attach_canvas", self._alive()))

    def render_to_canvas(self, canvas):
        self.canvas = canvas
        self.calls.append(("render_to_canvas", self._alive()))
        return 12.5

    def stats(self):
        return {"pixels": {"covered_pixels": 7, "format": "rgba8"}}

    # -- teardown ------------------------------------------------------------
    def detach_target(self):
        self.calls.append(("detach_target", self._alive()))

    def mark_target_destroyed(self):
        self.calls.append(("mark_target_destroyed", self._alive()))

    def dispose(self):
        self.disposes += 1
        self.calls.append(("dispose", self._alive()))

    def _alive(self):
        import shiboken6
        canvas = self.canvas
        return bool(canvas is not None and shiboken6.isValid(canvas))

    def order(self):
        return [name for name, _alive in self.calls]

    def alive_at(self, name):
        return [alive for step, alive in self.calls if step == name]


class TestCanvasTeardownOrder(unittest.TestCase):
    """dev2's hard rule, as a regression gate (CONTRACT.md sections 9.2, 10.7).

    Before the canvas widget is closed, unparented and deleted, every frame source
    that could still hold its texture has to be told to let go.  The tab also has to
    leave the *controller's* renderer alone: disposal belongs to whoever built it.
    """

    def setUp(self):
        self.app = _app()
        self.tab = None

    def tearDown(self):
        tab = self.tab
        self.tab = None
        if tab is not None:
            if not tab.is_disposed():
                tab.dispose()
            # A bare ViewportTab is a top level window of its own, and the suite counts
            # those at the end: dispose releases the canvas and the renderer, but only
            # Qt's own deletion takes the widget out of that tally.
            tab.hide()
            tab.setParent(None)
            tab.deleteLater()
        _flush_deletes()
        _pump(2)

    def test_targets_are_released_before_the_canvas_is_destroyed(self):
        tab = ViewportTab()
        self.tab = tab
        recorder = _OrderRenderer(None)
        tab.set_renderer(recorder)
        canvas = tab.ensure_render_canvas()
        if canvas is None:
            self.skipTest("rendercanvas unavailable: %s" % tab.canvas_error())
        recorder._canvas_probe = lambda: True
        _pump(2)
        # The canvas must be known to the frame source and actually drawing, or the
        # ordering below would be about a widget nobody ever rendered into.
        self.assertEqual(recorder.order().count("attach_canvas"), 1, recorder.calls)
        self.assertTrue(tab.snapshot()["canvas_hooked"], tab.snapshot())
        self.assertEqual(tab.step(1), 1, tab.snapshot())
        self.assertEqual(recorder.alive_at("render_to_canvas"), [True], recorder.calls)
        before = _live_tops()
        tab.dispose()
        order = recorder.order()
        for name in ("detach_target", "mark_target_destroyed", "dispose"):
            self.assertIn(name, order,
                          "teardown never reached %s: %r" % (name, recorder.calls))
        self.assertLess(order.index("detach_target"),
                        order.index("mark_target_destroyed"),
                        "detach_target must drop the attachment first: %r" % order)
        self.assertLess(order.index("mark_target_destroyed"),
                        order.index("dispose"),
                        "a renderer must be told the texture is gone before it dies: %r"
                        % order)
        self.assertEqual(recorder.alive_at("detach_target"), [True], recorder.calls)
        self.assertEqual(recorder.alive_at("mark_target_destroyed"), [True],
                         recorder.calls)
        # Both release calls ran while the widget was still alive, and the widget is
        # gone once the deferred deletes are flushed: that is the window wgpu reads.
        _flush_deletes()
        _pump(2)
        import shiboken6
        self.assertFalse(shiboken6.isValid(canvas),
                         "the tab created this canvas, so it must delete it")
        self.assertEqual(recorder.disposes, 1, recorder.calls)
        self.assertTrue(tab.is_disposed())
        self.assertEqual(tab.canvas(), None)
        self.assertLessEqual(_live_tops(), before)
        self.assertEqual(
            tab.released_targets(),
            ["_OrderRenderer.detach_target", "_OrderRenderer.mark_target_destroyed"],
            tab.released_targets())

    def test_the_close_path_makes_rendercanvas_log_nothing(self):
        """Our teardown may not add to the third party exit race (CONTRACT 9.2, 10.7).

        rendercanvas 3.0.0 moves a delayed callback onto the Qt thread by emitting a
        signal on a parentless ``CallerHelper`` QObject: :class:`rendercanvas.qt.QtLoop`
        creates it in ``_rc_init`` (``qt.py:293``), ``_rc_call_later`` routes it through
        the process wide ``CallLaterThread`` (``core/loop.py:569`` -> ``qt.py:331-333``),
        and if that QObject's C++ side is gone when the thread wakes, the emit raises and
        rendercanvas itself logs ``Error in CallLaterThread callback: Signal source has
        been deleted`` (``core/coreutils.py:222``).  That record is produced while the
        interpreter is already leaving, after ``sys.exit``; it is reproduced in a process
        holding nothing but ``QApplication`` and ``rendercanvas.qt.loop``, with no
        ATreeViewer object in it, so it is not our lifetime and a test cannot honestly
        wait for it.

        What a test can pin is the part that is ours: a tab that owns a live canvas has
        to release it without making rendercanvas warn at all.  A warning captured here
        would mean our own close path queued work the loop could not run, which is a
        different bug from the exit race and has to be distinguishable from it.
        """
        tab = ViewportTab()
        self.tab = tab
        canvas = tab.ensure_render_canvas()
        if canvas is None:
            self.skipTest("rendercanvas unavailable: %s" % tab.canvas_error())
        import shiboken6
        self.assertTrue(shiboken6.isValid(canvas))
        _pump(3)
        captured = []

        class _Grab(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.WARNING:
                    captured.append("%s %s" % (record.levelname,
                                               record.getMessage()))

        handler = _Grab()
        logger = logging.getLogger("rendercanvas")
        logger.addHandler(handler)
        try:
            tab.dispose()
            _flush_deletes()
            _pump(3)
        finally:
            logger.removeHandler(handler)
        self.assertEqual(captured, [],
                         "the close path made rendercanvas log: %r" % captured)
        self.assertFalse(shiboken6.isValid(canvas))
        self.assertTrue(tab.is_disposed())

    def test_the_exit_race_reproduces_inside_rendercanvas_alone(self):
        """In-process reproduction: the owner is the library's, and nothing of ours is near it.

        Four facts, each one asserted rather than narrated:

        * the owner is ``rendercanvas.qt.QtLoop._caller`` -- a ``CallerHelper`` QObject that
          ``qt.py:293`` creates with no parent, so nothing in this repository owns its
          lifetime and Qt cannot delete it with a widget;
        * the callback is the runnable that ``QtLoop._rc_call_later`` handed to the process
          wide ``CallLaterThread`` (``core/loop.py:569``), which hops it back onto the Qt
          thread by emitting ``_caller.call`` (``qt.py:333``) -- a queued wake-up, not a
          frame and not a widget;
        * the record comes from the library's own logger, so the module that must change is
          ``rendercanvas`` (guard the emit, or keep the helper alive while a callback is
          queued).  It is a site-packages dependency: no file of this repository, and no
          branch of any team member, is where that fix lives;
        * deleting the receiver while a wake-up is in flight loses the callback silently --
          ``ran`` stays empty -- and prints the line, which is the whole complaint.

        The demolition is done on a throwaway twin installed for the duration of the case, so
        the shared loop's own receiver is never harmed and is restored unconditionally; the
        last two assertions show the loop still delivers afterwards.  Nothing here touches
        ``sys.stderr`` or filters a logger: the record is caught by a handler registered for
        this case only, so the message keeps reaching the console everywhere else.
        """
        import shiboken6
        from rendercanvas import qt as rc_qt
        from rendercanvas.qt import loop as rc_loop

        if not getattr(rc_loop, "_use_call_later_via_thread", False):
            self.skipTest("this rendercanvas does not wake a CallLaterThread, so the "
                          "documented race cannot occur here")
        # Idempotent, and the same call the first canvas makes, so the case stands on its own
        # whatever ran before it.
        rc_loop._ensure_initialized()
        real = getattr(rc_loop, "_caller", None)
        self.assertIsNotNone(real, "the Qt loop has no CallerHelper to attribute the race "
                                   "to: rendercanvas changed its call_later route")
        self.assertIsInstance(real, rc_qt.CallerHelper)
        self.assertIsNone(real.parent(), "a parented receiver would be owned by Qt, and the "
                                         "defect would be ours to fix in ui/**")
        self.addCleanup(setattr, rc_loop, "_caller", real)

        line = "WARNING " + RC_EXIT_RACE
        captured = []

        class _Grab(logging.Handler):
            def emit(self, record):
                captured.append("%s %s" % (record.levelname, record.getMessage()))

        logger = logging.getLogger("rendercanvas")
        handler = _Grab()
        logger.addHandler(handler)
        probe = rc_qt.CallerHelper()
        ran = []
        try:
            rc_loop._caller = probe
            rc_loop.call_later(0.02, lambda: ran.append(1))
            shiboken6.delete(probe)
            _settle_pump(QApplication, 110.0)
        finally:
            logger.removeHandler(handler)
            rc_loop._caller = real
        self.assertEqual(ran, [], "the callback ran, so nothing was dropped and this "
                                  "reproduction would prove nothing")
        # The shared loop can still be carrying wake-ups queued by the cases before this one,
        # and they fail the same way, so the count is not pinned -- the text is.  Anything the
        # library logs here besides the documented line has to be a new problem.
        self.assertIn(line, captured, "deleting the caller did not produce the recorded "
                                      "line: %r" % (captured,))
        self.assertEqual(set(captured), {line}, "unexpected rendercanvas records: %r"
                                                % (captured,))
        # And the loop is usable again afterwards, which is the point of running this here
        # rather than in a child process.
        after = []
        rc_loop.call_later(0.02, lambda: after.append(1))
        _settle_pump(QApplication, 90.0)
        self.assertEqual(after, [1], "the shared loop stopped delivering callbacks")
        self.assertTrue(shiboken6.isValid(real),
                        "the loop's own receiver did not survive the case")

    def test_the_drain_delivers_the_wake_up_the_race_leaves_behind(self):
        """What the exit path owes the scheduling thread, read off the thread's own delivery.

        The line itself cannot gate this: it only prints when the interpreter wins the race,
        so a case that waited for it would run once in ten and pass every other time for the
        wrong reason.  The deterministic input is delivery.  A raw ``_rc_call_later`` hands its
        callback to the thread without a loop handle in front of it, so the callback running
        at all proves the whole chain fired: the thread woke, found a live ``CallerHelper``,
        emitted, and Qt ran the slot.  Arming one 0.2 s ahead puts its due time past any
        dispose, which is exactly the state a closing window leaves behind -- and a wake-up
        still armed when the process starts leaving is the race, whether or not this run prints
        its message.

        Read twice: ``drain_ms=0`` must leave it armed (the case would prove nothing if an
        ordinary teardown already outran it), and the drain must land it inside its bound.
        The tolerances elsewhere in this class stay valid: a scripted child still takes the
        fast exit and still gets the library's excuse.
        """
        from rendercanvas.qt import loop as rc_loop

        rc_loop._ensure_initialized()
        plain, drained = [], []
        rc_loop._rc_call_later(0.2, lambda: plain.append(1))
        app_module.shutdown(None, None, drain_ms=0)
        _settle_pump(QApplication, 20.0)
        self.assertEqual(plain, [],
                         "the wake-up landed without the drain, so nothing here measures a "
                         "race and this case would pass whatever the teardown did")
        rc_loop._rc_call_later(0.2, lambda: drained.append(1))
        started = time.perf_counter()
        app_module.shutdown(None, None, drain_ms=app_module.TEARDOWN_DRAIN_MS)
        cost = time.perf_counter() - started
        self.assertEqual(drained, [1],
                         "the drain did not deliver the wake-up it exists to deliver")
        self.assertLess(cost, 2.0,
                        "the drain ran %.2fs against a %dms bound, so it is not bounded by "
                        "the number it is given" % (cost, app_module.TEARDOWN_DRAIN_MS))

    def test_the_drain_costs_nothing_when_rendercanvas_was_never_used(self):
        """A headless checkout must not pay a wait for a thread that was never started.

        ``drain_rendercanvas`` reads ``sys.modules`` instead of importing, both because
        importing Qt during teardown can create a ``QApplication`` nobody asked for and
        because an absent module already answers the question.  The entry is hidden for the
        duration rather than faked, so the answer comes from the same lookup production uses.
        """
        saved = sys.modules.pop("rendercanvas.qt", None)
        try:
            self.assertFalse(app_module.drain_rendercanvas())
        finally:
            if saved is not None:
                sys.modules["rendercanvas.qt"] = saved

    def test_only_a_launch_nobody_scripts_pays_the_drain(self):
        """The decision, and the ``run_gui`` wiring that turns it into a teardown step.

        CONTRACT.md 10.7 times a scripted child against ceilings recorded for the inline
        path, so a fixed wait added to every automated launch is a red line waiting to be
        crossed by arithmetic rather than by a defect.  A launch with no scripted lifetime is
        a person's window and a person's terminal, and that is the one the wait is for.  The
        pure half reads :func:`atreeviewer.app.teardown_drain_ms` on the shapes
        ``_exit_after_ms`` returns; the wiring half runs ``run_gui`` with its controller,
        window and ``exec`` replaced, so the ``finally`` that does the teardown is reached
        without building a session or waiting for one to close.
        """
        self.assertEqual(app_module.teardown_drain_ms(0), app_module.TEARDOWN_DRAIN_MS)
        self.assertEqual(app_module.teardown_drain_ms(app_module.AUTO_EXIT_MAX_MS), 0)
        self.assertGreater(app_module.TEARDOWN_DRAIN_MS, 0)

        class _NullWindow(object):
            def show(self):
                pass

            def report_status(self, message):
                pass

            def set_layout_mode(self, mode):
                pass

            def close(self):
                pass

        original = (QApplication.exec, app_module.build_controller,
                    app_module.make_window, app_module.shutdown)
        seen = []
        try:
            QApplication.exec = lambda self: 0
            app_module.build_controller = lambda *a, **k: (object(), "")
            app_module.make_window = lambda *a, **k: _NullWindow()
            app_module.shutdown = lambda window=None, controller=None, drain_ms=0: (
                seen.append(int(drain_ms)))
            app_module.run_gui(["--exit-after", str(app_module.NO_AUTO_EXIT_MS)])
            app_module.run_gui(["--exit-after", "300"])
        finally:
            (QApplication.exec, app_module.build_controller,
             app_module.make_window, app_module.shutdown) = original
        self.assertEqual(seen, [app_module.TEARDOWN_DRAIN_MS, 0],
                         "a refusal to be closed on someone's timer is a person's launch and "
                         "has to drain; a scripted one has to keep its measured exit: %r" % seen)

    def test_the_race_is_reported_not_hushed(self):
        """CONTRACT.md 10.19: naming the line is not the same as hiding it.

        The suite now reproduces the exit race, which makes it tempting to make the line stop
        appearing.  Two things keep that honest: no module under ``atreeviewer/`` may install
        a stderr shim, a logging filter or a warnings filter, and the record must still be on
        its way to the process' real standard error.  If a later change raises the level above
        WARNING or reroutes the stream, this case fails -- so the fix has to land in
        ``rendercanvas``, not in our test output.
        """
        package = os.path.join(_PKG_ROOT, "atreeviewer")
        installed = []
        for root, dirs, files in os.walk(package):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(root, name)
                with open(path, "r", encoding="utf-8") as handle:
                    source = handle.read()
                for banned in ("sys.stderr =", "addFilter(", "logging.Filter",
                               "filterwarnings", "setLogRecordFactory"):
                    if banned in source:
                        installed.append("%s installs %s" % (
                            os.path.relpath(path, _PKG_ROOT), banned))
        self.assertEqual(installed, [], installed)
        logger = logging.getLogger("rendercanvas")
        self.assertTrue(logger.isEnabledFor(logging.WARNING),
                        "a WARNING from rendercanvas no longer escapes, so the exit race is "
                        "being silenced here instead of reported upstream")
        self.assertTrue(logger.propagate,
                        "the rendercanvas logger stopped propagating")
        self.assertIs(sys.stderr, sys.__stderr__,
                      "stderr has been replaced while the suite runs, which is exactly how a "
                      "filter would hide the race")
        routes = [handler for handler in logging.getLogger().handlers
                  if getattr(handler, "stream", None) is sys.stderr]
        self.assertTrue(routes or getattr(logging.lastResort, "stream", None) is sys.stderr,
                        "nothing routes logging to the real stderr any more")

    def test_a_controller_owned_renderer_is_released_but_not_disposed(self):
        """Section 10.2 keeps the renderer controller owned: the tab must not kill it.

        The release calls still have to happen (the canvas is the tab's), but
        ``dispose`` belongs to the controller, which ``atreeviewer.app`` shuts down
        after the window.
        """
        class Owned(object):
            def __init__(self):
                self.detaches = 0
                self.marks = 0
                self.disposes = 0

            def detach_target(self):
                self.detaches += 1

            def mark_target_destroyed(self):
                self.marks += 1

            def dispose(self):
                self.disposes += 1

        class Facade(object):
            def __init__(self):
                self.renderer = Owned()

            def render_to_target(self, width, height):
                return {"ms": 4.0, "pixels": {"covered_pixels": 3}}

            def dispose(self):
                pass

        facade = Facade()
        tab = ViewportTab(controller=facade)
        self.tab = tab
        canvas = tab.ensure_render_canvas()
        if canvas is None:
            self.skipTest("rendercanvas unavailable: %s" % tab.canvas_error())
        _pump(2)
        tab.dispose()
        _flush_deletes()
        _pump(2)
        self.assertEqual(facade.renderer.detaches, 1, tab.released_targets())
        self.assertEqual(facade.renderer.marks, 1, tab.released_targets())
        self.assertEqual(facade.renderer.disposes, 0,
                         "the tab must not dispose a renderer it does not own")
        import shiboken6
        self.assertFalse(shiboken6.isValid(canvas))


# ---------------------------------------------------------------------------
# how frames reach the widget (CONTRACT.md sections 9.2, 10.2)
# ---------------------------------------------------------------------------

class _FakeDevice(object):
    """A published wgpu device.

    ``create_texture`` is the only thing the tab checks to recognise one, and the
    counter proves the UI never built a GPU resource of its own: CONTRACT.md section
    10.2 keeps device ownership inside the renderer, so a tab that started creating
    textures would be doing the renderer's job for it.
    """

    def __init__(self) -> None:
        self.adapter = object()
        self.textures = 0

    def create_texture(self, *args, **kwargs):
        self.textures += 1
        raise AssertionError("the UI must not create GPU resources")


class _FakeWgpuContext(object):
    """The canvas side of a direct surface: configure first, then draw."""

    def __init__(self) -> None:
        self.configures = []
        self.preferred_calls = 0
        self.refuse = ""
        self._configuration = None

    def get_configuration(self):
        return self._configuration

    def get_preferred_format(self, adapter):
        self.preferred_calls += 1
        return "bgra8unorm"

    def configure(self, **kwargs):
        self.configures.append(kwargs)
        if self.refuse:
            raise RuntimeError(self.refuse)
        device = kwargs.get("device")
        if device is None or not callable(getattr(device, "create_texture", None)):
            raise RuntimeError("configure wants a real device")
        self._configuration = {"format": kwargs.get("format")}


class _FakeBitmapContext(object):
    """The canvas side of a bitmap present: it is fed an image, not a texture."""

    def __init__(self) -> None:
        self.bitmaps = []
        self.images: list = []
        self.refuse = ""

    def set_bitmap(self, array):
        if self.refuse:
            raise RuntimeError(self.refuse)
        shape = tuple(getattr(array, "shape", ()))
        if len(shape) < 2 or str(getattr(array, "dtype", "")) != "uint8":
            raise RuntimeError("set_bitmap wants a uint8 image")
        self.bitmaps.append(shape)
        # The shapes say a frame arrived; the pixels say what it looks like, which is what
        # CONTRACT.md 10.22 needs.  The copy is deliberate: the gate then reads the image the
        # canvas was handed, not whatever the source double holds at assert time.
        self.images.append(array.copy())

    def last_image(self):
        return self.images[-1] if self.images else None


class _FakeCanvas(QWidget):
    """A canvas widget offering exactly the contexts named for it.

    rendercanvas hands out one context per widget for the life of that widget, so
    which of these a canvas offers decides the route the tab has to pick up.  The ask
    counters are the point: asking a bitmap canvas for its wgpu context would burn the
    widget, and a later, capable renderer could never present to it.
    """

    def __init__(self, wgpu_context=None, bitmap_context=None,
                 parent=None) -> None:
        super().__init__(parent)
        self.wgpu_context = wgpu_context
        self.bitmap_context = bitmap_context
        self.wgpu_asks = 0
        self.bitmap_asks = 0
        self.handlers = []

    def get_physical_size(self):
        return (8, 6)

    def get_wgpu_context(self):
        self.wgpu_asks += 1
        if self.wgpu_context is None:
            raise RuntimeError("this canvas offers no wgpu context")
        return self.wgpu_context

    def get_bitmap_context(self):
        self.bitmap_asks += 1
        if self.bitmap_context is None:
            raise RuntimeError("this canvas offers no bitmap context")
        return self.bitmap_context

    def request_draw(self, handler):
        self.handlers.append(handler)


class _CanvasRenderer(object):
    """A frame source shaped by what it offers, so each route can be isolated.

    ``take_widget`` adds ``attach_canvas`` (the best route), ``device`` the accessor a
    canvas context needs, ``pixels`` a uint8 readback and ``draw`` a
    ``render_to_canvas``.  A name left out is a name the tab must not invent.
    """

    def __init__(self, device=None, pixels=None, draw=False,
                 take_widget=False, refuse_draw=False) -> None:
        if device is not None:
            self.device = device
        self.sample_format = "rgba8unorm-srgb"
        self._pixels = pixels
        self._draw = draw
        self._take_widget = take_widget
        self._refuse_draw = refuse_draw
        self.canvases = []
        self.frames = 0
        self.disposes = 0

    def attach_canvas(self, canvas, *rest):
        if not self._take_widget:
            raise TypeError("attach_canvas is not offered")
        self.canvases.append(canvas)

    def render(self):
        self.frames += 1
        return {"ms": 2.5, "pixels": {"covered_pixels": 4}}

    def render_to_canvas(self, canvas):
        if not self._draw:
            raise AttributeError("render_to_canvas is not offered")
        if self._refuse_draw:
            raise RuntimeError("the canvas stopped taking frames")
        self.canvases.append(canvas)
        self.frames += 1
        return {"ms": 4.5, "pixels": {"covered_pixels": 9}}

    def read_pixels(self):
        return self._pixels

    def detach_target(self):
        pass

    def mark_target_destroyed(self):
        pass

    def dispose(self):
        self.disposes += 1


class TestCanvasPresentation(unittest.TestCase):
    """Every route a frame can take to the widget, and the loud failure of none.

    The phase 2 defect was a black viewport with a climbing frame counter: the tab
    drew into the renderer's own target and never presented.  A real asset launch
    proves one route on one platform, so the alternatives are pinned here with frame
    sources this suite owns -- including the canvas that cannot be fed at all, which
    has to say so instead of sitting there quietly.
    """

    def setUp(self):
        self.app = _app()
        self.tab = None

    def tearDown(self):
        tab = self.tab
        self.tab = None
        if tab is not None:
            if not tab.is_disposed():
                tab.dispose()
            # A bare ViewportTab is a top level window of its own, and the suite counts
            # those at the end: dispose releases the canvas and the renderer, but only
            # Qt's own deletion takes the widget out of that tally.
            tab.hide()
            tab.setParent(None)
            tab.deleteLater()
        _flush_deletes()
        _pump(2)

    def test_a_published_device_routes_the_canvas_through_its_context(self):
        device = _FakeDevice()
        context = _FakeWgpuContext()
        canvas = _FakeCanvas(wgpu_context=context)
        renderer = _CanvasRenderer(device=device, draw=True)
        tab = ViewportTab()
        self.tab = tab
        tab.set_renderer(renderer)
        tab.attach_canvas(canvas)
        self.assertEqual(tab.canvas_route(), "wgpu", tab.canvas_note())
        self.assertEqual(tab.canvas_note(), "", tab.canvas_note())
        # The context was configured with the renderer's device, not one the UI made.
        self.assertEqual(len(context.configures), 1, context.configures)
        self.assertIs(context.configures[0]["device"], device)
        self.assertEqual(context.configures[0]["format"], renderer.sample_format)
        self.assertEqual(device.textures, 0, "the UI built a GPU resource")
        self.assertEqual(len(canvas.handlers), 1, "no draw handler was installed")
        self.assertEqual(tab.step(1), 1, tab.snapshot())
        self.assertEqual(tab.frame_source(), "render_to_canvas", tab.snapshot())
        self.assertEqual(renderer.frames, 1, renderer.canvases)
        # A canvas that stops taking frames is a presentation limitation: the frame
        # still has to be drawn and counted, the refusal is reported once, and the
        # route retires instead of raising again on every tick.
        renderer._refuse_draw = True
        tab.mark_dirty()
        tab.step(1)
        self.assertEqual(tab.frame_error(), "", tab.snapshot())
        self.assertGreaterEqual(tab.frame_count(), 2, tab.snapshot())
        self.assertEqual(tab.canvas_route(), "none", tab.snapshot())
        self.assertEqual(tab.canvas_note(),
                         "render_to_canvas refused: RuntimeError: the canvas stopped "
                         "taking frames", tab.canvas_note())
        self.assertEqual(len(canvas.handlers), 1,
                         "a refused route may not be reinstalled: %r" % canvas.handlers)
        before = renderer.frames
        tab.mark_dirty()
        tab.step(2)
        self.assertGreater(renderer.frames, before, "the pump must keep drawing")
        self.assertEqual(len(renderer.canvases), 1,
                         "a retired route must not be tried again: %r" % renderer.canvases)

    def test_a_readback_only_source_feeds_the_bitmap_context(self):
        import numpy as np
        pixels = np.zeros((6, 8, 4), dtype="uint8")
        pixels[2:4, 3:5, 0] = 200
        context = _FakeBitmapContext()
        canvas = _FakeCanvas(bitmap_context=context)
        renderer = _CanvasRenderer(pixels=pixels)
        tab = ViewportTab()
        self.tab = tab
        tab.set_renderer(renderer)
        tab.attach_canvas(canvas)
        self.assertEqual(tab.canvas_route(), "bitmap", tab.canvas_note())
        self.assertEqual(canvas.wgpu_asks, 0,
                         "asking for a wgpu context burns the bitmap route")
        self.assertEqual(tab.step(1), 1, tab.snapshot())
        self.assertEqual(tab.frame_source(), "render", tab.snapshot())
        self.assertEqual(context.bitmaps, [(6, 8, 4)], context.bitmaps)
        self.assertEqual(tab.presented_frames(), 1, tab.snapshot())
        self.assertEqual(tab.presented_shape(), [6, 8, 4], tab.snapshot())
        # One frame is never pushed twice: the pump and a canvas handler together
        # still cost a single readback.
        tab.mark_dirty()
        tab.step(1)
        self.assertGreaterEqual(tab.frame_count(), 2, tab.snapshot())
        self.assertEqual(len(context.bitmaps), tab.frame_count(), context.bitmaps)
        self.assertEqual(tab.presented_frames(), tab.frame_count(), tab.snapshot())
        # A source that stops publishing pixels retires the route with a reason,
        # rather than presenting a stale image forever.
        renderer._pixels = None
        tab.mark_dirty()
        tab.step(1)
        self.assertEqual(tab.canvas_route(), "none", tab.snapshot())
        self.assertIn("no uint8 pixel readback", tab.canvas_note(),
                      tab.canvas_note())

    def test_the_pump_enters_the_blit_once_per_frame(self):
        """No frame is handed to the presentation path twice (CONTRACT.md 10.32).

        ``_apply_frame`` feeds the bitmap context on the way out of every draw, and ``_draw`` used
        to call the same method again on the way back.  Nothing was *pushed* twice: the second entry
        returned on the already-blitted guard inside :meth:`_blit_bitmap`, which is what the gate
        above keeps honest, so the live drag's 252 entries over 126 frames were 126 real pushes and
        126 early returns (measured: ``cache/r2_blit_cost.log`` -- 400 ticks cost the same with the
        guard and without it).  This case still counts entries rather than pushes, because the
        counters are what the phase-16 evidence story reads and a pump that asks twice per frame
        makes them mean less than they say.  Re-installing the unconditional second call is the
        control that turns it red (``cache/r2_controls.log``: ``[1, 1, 2, 2, 3, 3, 4, 4] !=
        [1, 2, 3, 4]``), and the push count asserted below is what shows no presentation semantic
        moved with it.
        """
        import numpy as np
        context = _FakeBitmapContext()
        canvas = _FakeCanvas(bitmap_context=context)
        renderer = _CanvasRenderer(pixels=np.zeros((6, 8, 4), dtype="uint8"))
        tab = ViewportTab()
        self.tab = tab
        tab.set_renderer(renderer)
        tab.attach_canvas(canvas)
        self.assertEqual(tab.canvas_route(), "bitmap", tab.canvas_note())
        entries: list = []
        original = tab._blit_bitmap

        def counted():
            entries.append(int(tab.frame_count()))
            return original()

        tab._blit_bitmap = counted
        for _ in range(4):
            tab.mark_dirty()
            tab.step(1)
        frames = tab.frame_count()
        presented = tab.presented_frames()
        self.assertGreaterEqual(frames, 4, tab.snapshot())
        # The semantics this case must not disturb: one push per frame, one presentation per frame.
        self.assertEqual(len(context.bitmaps), frames, context.bitmaps)
        self.assertEqual(presented, frames, tab.snapshot())
        # And the economy: no frame is entered twice, and the entries never outrun the frames by
        # more than the single route-deciding frame the pump can produce.  A per-frame double blit
        # sits at 2 * frames, which fails both assertions below.
        self.assertEqual(sorted(entries), list(range(1, frames + 1)), entries)
        self.assertLessEqual(len(entries), presented + 1,
                             "blit entries %r against %r presentations" % (len(entries), presented))

    def test_a_context_that_refuses_the_image_is_reported_not_retried(self):
        import numpy as np
        context = _FakeBitmapContext()
        context.refuse = "platform refused the present"
        canvas = _FakeCanvas(bitmap_context=context)
        renderer = _CanvasRenderer(pixels=np.zeros((4, 4, 4), dtype="uint8"))
        tab = ViewportTab()
        self.tab = tab
        tab.set_renderer(renderer)
        tab.attach_canvas(canvas)
        self.assertEqual(tab.canvas_route(), "bitmap", tab.canvas_note())
        tab.step(1)
        self.assertEqual(tab.canvas_route(), "none", tab.snapshot())
        self.assertIn("platform refused the present", tab.canvas_note(),
                      tab.canvas_note())
        self.assertEqual(tab.frame_error(), "", tab.snapshot())
        self.assertEqual(tab.presented_frames(), 0, tab.snapshot())
        before = renderer.frames
        tab.mark_dirty()
        tab.step(1)
        self.assertEqual(canvas.bitmap_asks, 1, "the retired context may not be reused")
        self.assertGreater(renderer.frames, before, "the pump must keep drawing")

    def test_a_canvas_nothing_can_feed_says_so(self):
        """The black viewport bug, turned into a message a test can fail on."""
        plain = QWidget()
        try:
            renderer = _CanvasRenderer()
            tab = ViewportTab()
            self.tab = tab
            tab.set_renderer(renderer)
            tab.attach_canvas(plain)
            self.assertEqual(tab.canvas_route(), "none", tab.canvas_note())
            note = tab.canvas_note()
            self.assertIn("no frame source can present", note, note)
            self.assertIn("device", note, note)
            self.assertIn("bitmap", note, note)
            self.assertEqual(tab.step(1), 1, tab.snapshot())
            self.assertEqual(tab.frame_error(), "", tab.snapshot())
        finally:
            plain.setParent(None)
            plain.deleteLater()

    def test_the_overlay_and_idle_pump_follow_the_frame_source(self):
        """Overlay content and the idle stop, without spending a GPU on either.

        The real frame numbers belong to the loaded child process (that is where a
        genuine millisecond cost comes from); what is checked here is the contract the
        overlay and the pump keep with whatever produced the frame: the overlay names
        the channel and repeats that frame's milliseconds, the pump halts after the
        idle window and says so, and turning the halt off is honoured.

        The tab is shown because the pump is gated on visibility: a widget nobody can
        see must not be handed GPU time, so driving the *real* ``QTimer`` needs a
        widget the platform considers on screen.  Under ``offscreen`` that costs
        milliseconds.
        """
        import numpy as np
        tab = ViewportTab()
        self.tab = tab
        context = _FakeBitmapContext()
        canvas = _FakeCanvas(parent=tab, bitmap_context=context)
        renderer = _CanvasRenderer(pixels=np.zeros((6, 8, 4), dtype="uint8"))
        tab.show()
        _pump(1)
        tab.set_renderer(renderer)
        tab.attach_canvas(canvas)
        tab.set_idle_ms(80.0)
        tab.set_pump_interval_ms(8.0)
        self.assertTrue(tab.isVisible(), tab.snapshot())
        self.assertEqual(tab.step(1), 1, tab.snapshot())
        overlay = tab.snapshot()["overlay"]
        self.assertAlmostEqual(overlay["frame_ms"], tab.last_frame_ms(), places=2)
        self.assertIn(tab.channel(), overlay["text"], overlay)
        self.assertIn("ms", overlay["text"], overlay)
        self.assertFalse(overlay["idle"], overlay)
        self.assertTrue(tab.idle_stop_enabled())
        self.assertTrue(tab.pump_active(), tab.snapshot())
        # Nothing is being touched, so after the idle window the pump has to stop on
        # its own and the overlay has to switch to the idle wording.
        self.assertGreater(tab.idle_ms(), 0.0)
        self.assertTrue(tab.wait_idle(tab.idle_ms() + 900.0),
                        "the pump must stop after %sms of stillness" % tab.idle_ms())
        self.assertFalse(tab.pump_active(), tab.snapshot())
        self.assertTrue(tab.is_idle(), tab.snapshot())
        self.assertTrue(tab.snapshot()["overlay"]["idle"], tab.snapshot())
        self.assertEqual(tab.presented_frames(), tab.frame_count(), tab.snapshot())
        # And the halt is a choice: with the idle stop off a live pump keeps drawing
        # through the same real elapsed time that just stopped it.
        tab.set_idle_stop_enabled(False)
        self.assertFalse(tab.idle_stop_enabled())
        tab.mark_dirty()
        tab.step(1)
        drawn = tab.frame_count()
        self.assertTrue(tab.pump_active(), tab.snapshot())
        self._wait_wall(tab.idle_ms() / 1000.0 + 0.12)
        self.assertTrue(tab.pump_active(),
                        "idle stop was disabled, the pump must not halt itself")
        self.assertGreater(tab.frame_count(), drawn, tab.snapshot())
        self.assertFalse(tab.is_disposed())
        tab.set_idle_stop_enabled(True)

    def test_a_hidden_viewport_is_not_handed_gpu_time(self):
        """The pump is gated on visibility, and the skipped work is not lost.

        CONTRACT.md section 10.8 spends its budget on frames somebody can see: a tab
        that is off screen (another tab is current, the window is closed) must not run
        the pump, and a tab that comes back has to pick up what it skipped.  The frame
        source here is a fake, so this is about the pump contract alone and costs
        milliseconds.
        """
        renderer = _CanvasRenderer()
        tab = ViewportTab()
        self.tab = tab
        tab.set_renderer(renderer)
        tab.set_pump_interval_ms(8.0)
        tab.set_idle_ms(40.0)
        self.assertFalse(tab.isVisible(), "the gate is about a widget nobody can see")
        tab.mark_dirty()
        self.assertFalse(tab.pump_active(), tab.snapshot())
        self.assertEqual(tab.frame_count(), 0, tab.snapshot())
        # step() is the forced door and stays open: hidden does not mean dead.
        self.assertEqual(tab.step(1), 1, tab.snapshot())
        self.assertEqual(renderer.frames, 1, renderer.frames)
        # And the hold is real over wall clock time, not just a flag nobody polls.
        self._wait_wall(0.05)
        self.assertEqual(renderer.frames, 1, renderer.frames)
        self.assertFalse(tab.pump_active(), tab.snapshot())
        # Coming back on screen restarts the pump and produces the frames that were
        # requested while it was hidden.
        tab.show()
        _pump(1)
        self.assertTrue(tab.isVisible(), tab.snapshot())
        self.assertTrue(tab.pump_active(), tab.snapshot())
        self._wait_wall(0.05)
        self.assertGreater(renderer.frames, 1, tab.snapshot())
        self.assertGreater(tab.frame_count(), 1, tab.snapshot())
        # The other half of the gate: a pump that is already live and drawing has to
        # stop when the tab goes off screen, not keep producing frames for nothing.
        # The idle halt is switched off here so the only reason to stop is visibility.
        tab.set_idle_stop_enabled(False)
        tab.mark_dirty()
        self.assertTrue(tab.pump_active(), tab.snapshot())
        self._wait_wall(0.04)
        running = renderer.frames
        self.assertGreater(running, 1, tab.snapshot())
        tab.hide()
        self._wait_wall(0.05)
        self.assertFalse(tab.pump_active(), tab.snapshot())
        frozen = renderer.frames
        self._wait_wall(0.05)
        self.assertEqual(renderer.frames, frozen,
                         "a hidden tab kept drawing: %r -> %r" % (running, frozen))
        self.assertTrue(tab.snapshot()["idle"], tab.snapshot())
        # And it comes back to life on its own: showing the tab re-asks for frames,
        # which is what keeps a tab switch from showing a stale image.
        tab.set_idle_stop_enabled(True)
        tab.show()
        _pump(1)
        self.assertTrue(tab.pump_active(), tab.snapshot())
        self._wait_wall(0.05)
        self.assertGreater(renderer.frames, frozen, tab.snapshot())

    @staticmethod
    def _wait_wall(seconds):
        """Real elapsed time with the event loop turning: what a QTimer can see."""
        deadline = time.perf_counter() + float(seconds)
        while time.perf_counter() < deadline:
            time.sleep(0.008)
            _pump(1)


# ---------------------------------------------------------------------------
# CONTRACT.md section 10.20: the frame a target is owed
# ---------------------------------------------------------------------------

#: #bdc3c7 and #2c3e50: the two endpoints CONTRACT.md requirement 4.3 fixes for the empty
#: viewport background, named once here so the ui gate and the numbers cannot drift apart.
#: ``atreeviewer/render/renderer.py`` paints them and
#: ``tests/test_render_channels.py::EmptyViewportFrameTest`` pins that paint; what this layer
#: owns is that the frame which reaches the canvas *is* that gradient, so the same tolerance
#: style dev2 uses in ``assert_gradient_frame`` is restated here rather than imported across
#: suites (the render tests are not an importable module of this one).
GRADIENT_TOP_RGB = (189, 195, 199)
GRADIENT_BOTTOM_RGB = (44, 62, 80)
#: Per channel slack for a float shader, a uint8 store and an 8 bit readback.  The all black
#: frame this phase retired measures 11.2 against the top endpoint and 189 against the bottom
#: one, so the tolerance cannot be what lets a flat fill through -- the span below is.
GRADIENT_CHANNEL_TOLERANCE = 12
#: The two rows have to be this far apart in the sum of channel differences, which is what
#: makes "a gradient" a claim about the picture instead of a coincidence of two endpoints.
GRADIENT_MIN_SPAN = 60.0


def gradient_pixels(height: int = 24, width: int = 16):
    """A ``(height, width, 4)`` uint8 image running 4.3's top colour into its bottom one.

    Used as the frame source of an empty session: the ui gate below asks whether the tab
    delivers *this* picture to the canvas, which is the pixel half of CONTRACT.md 10.22.
    """
    import numpy as np

    steps = np.linspace(0.0, 1.0, max(2, int(height)))[:, None, None]
    top = np.array(GRADIENT_TOP_RGB, dtype=float)
    bottom = np.array(GRADIENT_BOTTOM_RGB, dtype=float)
    image = np.zeros((max(2, int(height)), max(1, int(width)), 4), dtype="uint8")
    image[..., :3] = np.rint(top + (bottom - top) * steps).astype("uint8")
    image[..., 3] = 255
    return image


def assert_gradient_rows(case, pixels, label=""):
    """Gate requirement 4.3's two endpoints on a frame reply's ``pixels`` block.

    :meth:`atreeviewer.ui.viewport_tab.ViewportTab.snapshot` republishes the readback the frame
    source measured (``atreeviewer/cli/controller.py::_frame_stats``), which is the only pixel
    evidence an in-process ui gate gets from a real session.  The rule is dev2's tolerance style
    restated for a dict instead of a buffer: the top row within :data:`GRADIENT_CHANNEL_TOLERANCE`
    per channel of the band the camera is supposed to show, the bottom row of its own end of that
    band, and the two rows at least :data:`GRADIENT_MIN_SPAN` apart in summed channel distance.
    That last clause is what makes
    this a gradient gate rather than a colour gate: the all black startup frame this phase
    retired is 11.2 away from the top endpoint and 189 from the bottom one, and a flat fill of
    either colour fails the span.

    A block without rows is a failure, never a skip: 10.23 forbids a gate that quietly stops
    measuring, and a frame that will not report its pixels has not been shown to draw anything.
    """
    case.assertTrue(isinstance(pixels, dict) and bool(pixels),
                    "%s: the frame reply carries no pixel block: %r" % (label, pixels))
    # The gradient is the elevation of each pixel's world ray, so the bytes the top and
    # bottom rows carry depend on the camera, and no pose a normal viewer sits in shows
    # either contract literal at a frame edge. ``_frame_stats`` reports the two it means
    # (background_top / background_bottom) as row medians for the exact view the viewport
    # drew with; the literals stay in play as the constants of the mix. A block without
    # the model (a hand built dict) falls back to a literal ramp between the constants.
    want_top = list(pixels.get("background_top") or GRADIENT_TOP_RGB)
    want_bottom = list(pixels.get("background_bottom") or GRADIENT_BOTTOM_RGB)
    rows = {}
    for key, want in (("top_row_rgb", want_top),
                      ("bottom_row_rgb", want_bottom)):
        case.assertIn(key, pixels, "%s: pixel block names %r" % (label, sorted(pixels)))
        got = [int(value) for value in list(pixels[key])[:3]]
        rows[key] = got
        drift = [abs(a - b) for a, b in zip(got, want)]
        case.assertTrue(all(one <= GRADIENT_CHANNEL_TOLERANCE for one in drift),
                        "%s: the %s row of the viewport is %r, %r away from the contract band %r "
                        "(tolerance %d per channel)" % (label, key, got, drift,
                                                           [int(v) for v in want],
                                                           GRADIENT_CHANNEL_TOLERANCE))
    span = float(sum(abs(a - b) for a, b in
                     zip(rows["top_row_rgb"], rows["bottom_row_rgb"])))
    model_span = float(sum(abs(a - b) for a, b in zip(want_top, want_bottom)))
    case.assertGreaterEqual(model_span, GRADIENT_MIN_SPAN,
                            "%s: the model band itself is flat: top %r bottom %r are %r apart"
                            % (label, [int(v) for v in want_top], [int(v) for v in want_bottom],
                               round(model_span, 1)))
    case.assertGreaterEqual(span, model_span - 3.0 * GRADIENT_CHANNEL_TOLERANCE,
                            "%s: the viewport frame is flatter than its band: top %r and bottom %r "
                            "are %r apart, the model wanted %r, and a uniform fill is the accident "
                            "this gate exists to catch"
                            % (label, rows["top_row_rgb"], rows["bottom_row_rgb"],
                               round(span, 1), round(model_span, 1)))
    return span


class _LateRenderer(object):
    """A frame source that says no a fixed number of times, then draws.

    The obligation 10.20 puts on the ui is about *asking*, so the double has to be able to
    refuse: an empty session whose controller only builds its renderer later is exactly the
    shape that used to leave a black viewport with a quiet pump.  ``pixels`` is the readback
    the bitmap route feeds the widget with, and ``None`` means the source can draw but never
    show, which is the other half of the contract: report it, do not count it.
    """

    def __init__(self, refusals: int = 0, pixels=None) -> None:
        self.refusals = int(refusals)
        self.render_count = 0
        self._pixels = pixels
        self.sizes: list = []

    def render(self):
        self.render_count += 1
        if self.render_count <= self.refusals:
            raise RuntimeError("no asset loaded, run 'load <path>' first")
        return 3.5

    def read_pixels(self):
        return self._pixels

    def resize(self, width, height):
        self.sizes.append((int(width), int(height)))

    def dispose(self):
        return None


class TestFirstFrameObligation(unittest.TestCase):
    """A mounted canvas is shown a frame; the idle halt is allowed back afterwards.

    The phase 6 acceptance shot of the empty 1280x800 window was black with
    ``RENDER 0.00 ms``: the tab asked for nothing after the canvas appeared, so a pump that
    had never produced a frame simply stopped.  10.20 splits the fix -- the renderer has to
    answer an empty draw list with the gradient, and this layer has to *request and present*
    at least one frame after a target is attached and after the last tab closes.  What is
    pinned here is the ui half: the ask, the bound on a source that never answers, and since
    phase 8 the picture itself, which is CONTRACT.md 10.22's ruled empty session: gradient
    first (see :meth:`test_an_empty_session_presents_the_gradient_then_stands_down`), then the
    idle stand-down.  Pixels are gated on the image the canvas is handed rather than on a
    screenshot, because a screenshot cannot tell "the ui never asked" from "the renderer had
    nothing to draw".
    """

    def setUp(self):
        self.app = _app()
        self.tab = None

    def tearDown(self):
        tab = self.tab
        self.tab = None
        if tab is not None:
            if not tab.is_disposed():
                tab.dispose()
            # Same rule as the presentation suite: dispose releases the canvas and the
            # renderer, but only Qt's own deletion takes the widget out of the top level
            # tally the suite counts at the end.
            tab.hide()
            tab.setParent(None)
            tab.deleteLater()
        _flush_deletes()
        _pump(2)

    def _tab(self, renderer, canvas_parent=True, show=False):
        """A tab with a bitmap-capable canvas and ``renderer`` as its frame source."""
        canvas = _FakeCanvas(bitmap_context=_FakeBitmapContext(),
                             parent=self.tab if (canvas_parent and self.tab) else None)
        tab = self.tab
        tab.set_renderer(renderer)
        tab.attach_canvas(canvas)
        return tab, canvas

    def test_a_mounted_canvas_is_owed_one_presented_frame(self):
        import numpy as np
        self.tab = ViewportTab()
        tab = self.tab
        renderer = _LateRenderer(pixels=np.zeros((6, 8, 4), dtype="uint8"))
        tab, canvas = self._tab(renderer)
        # The ask exists before anything is drawn: attaching a target opens a debt of
        # exactly one frame, and no frame has reached the widget yet.
        state = tab.base_frame_state()
        self.assertEqual(state["owed"], 1, state)
        self.assertEqual(state["reason"], "canvas attached", state)
        self.assertEqual(state["route"], "bitmap", state)
        self.assertEqual(tab.presented_frames(), 0, tab.snapshot())
        self.assertEqual(tab.frame_requests(), 0, tab.snapshot())
        self.assertEqual(tab.canvas_route(), "bitmap", tab.canvas_note())
        # One tick: the frame is drawn and pushed to the widget, which discharges it.
        self.assertEqual(tab.step(1), 1, tab.snapshot())
        state = tab.base_frame_state()
        self.assertEqual(state["owed"], 0, state)
        self.assertEqual(state["settled"], "presented", state)
        self.assertEqual(state["note"], "", state)
        self.assertEqual(state["presented"], 1, state)
        self.assertEqual(state["settled_count"], 1, state)
        self.assertEqual(state["unmet_count"], 0, state)
        self.assertEqual(tab.presented_frames(), tab.frame_count(), tab.snapshot())
        self.assertEqual(tab.presented_shape(), [6, 8, 4], tab.snapshot())
        self.assertGreaterEqual(tab.frame_requests(), 1, tab.snapshot())
        # The snapshot carries the same numbers the accessors do, so the acceptance
        # report and this test cannot be reading two different claims.
        snap = tab.snapshot()
        self.assertEqual(snap["base_frame"], state, snap)
        self.assertEqual(snap["presented"], tab.presented_frames(), snap)
        self.assertEqual(snap["frame_requests"], tab.frame_requests(), snap)
        self.assertEqual(snap["presented_blits"], 1, snap)
        # A second canvas is a new target and is owed its own frame: the counter that
        # says "this widget has been shown something" has to reset with the widget.
        second = _FakeCanvas(bitmap_context=_FakeBitmapContext(), parent=tab)
        tab.attach_canvas(second)
        state = tab.base_frame_state()
        self.assertEqual(state["owed"], 1, state)
        self.assertEqual(tab.presented_frames(), 0, tab.snapshot())
        self.assertEqual(tab.presented_shape(), [], tab.snapshot())
        self.assertEqual(tab.step(1), 2, tab.snapshot())
        self.assertEqual(tab.base_frame_state()["settled"], "presented", tab.snapshot())
        self.assertEqual(tab.presented_frames(), 1, tab.snapshot())
        self.assertEqual(tab.base_frame_state()["settled_count"], 2, tab.snapshot())
        second.setParent(None)
        second.deleteLater()

    def test_an_empty_session_presents_the_gradient_then_stands_down(self):
        """CONTRACT.md 10.22, in process and without a GPU device: renders, then stops.

        The phase 7 delivery proved the *ask* (above) and the *bound on a refusal* (below),
        and left the picture itself to a screenshot -- which is how an all black startup frame
        ended up archived as the expected state.  This gate closes that hole where it belongs:
        a source that publishes requirement 4.3's background pass is mounted on an empty
        session, and the frame the canvas is handed has to be that gradient, after which the
        idle budget is allowed to halt the pump and a settled viewport has to stop asking.  The
        tolerance is dev2's style: both endpoints within :data:`GRADIENT_CHANNEL_TOLERANCE` per
        channel, opaque, and separated by at least :data:`GRADIENT_MIN_SPAN`, so a flat fill of
        any colour -- including the retired black -- cannot satisfy it.
        """
        self.tab = ViewportTab()
        tab = self.tab
        image = gradient_pixels(24, 16)
        context = _FakeBitmapContext()
        canvas = _FakeCanvas(bitmap_context=context, parent=tab)
        tab.set_renderer(_LateRenderer(pixels=image))
        tab.attach_canvas(canvas)
        armed = tab.base_frame_state()
        self.assertEqual(armed["owed"], 1, armed)
        self.assertEqual(armed["reason"], "canvas attached", armed)
        self.assertEqual(tab.presented_frames(), 0, tab.snapshot())
        # Renders: the first tick after the target exists lands a frame, and the debt is
        # discharged by a presentation rather than by the bound running out.
        self.assertEqual(tab.step(1), 1, tab.snapshot())
        state = tab.base_frame_state()
        self.assertEqual(state["settled"], "presented", state)
        self.assertEqual(state["unmet_count"], 0, state)
        self.assertEqual(tab.frame_error(), "", tab.snapshot())
        # And what it lands is the requirement, not merely some pixels: read the image the
        # canvas was actually handed, the only pixel evidence a bitmap route gives a test.
        pushed = context.last_image()
        self.assertIsNotNone(pushed, context.bitmaps)
        self.assertEqual(tuple(pushed.shape), (24, 16, 4), context.bitmaps)
        column = 16 // 2
        rows = {}
        for label, row in (("top", 0), ("bottom", pushed.shape[0] - 1)):
            got = [int(value) for value in pushed[row, column][:3]]
            rows[label] = got
            self.assertEqual(int(pushed[row, column][3]), 255,
                             "the empty viewport frame is not opaque at the %s row" % label)
            want = (GRADIENT_TOP_RGB if label == "top" else GRADIENT_BOTTOM_RGB)
            drift = [abs(a - b) for a, b in zip(got, want)]
            self.assertTrue(all(one <= GRADIENT_CHANNEL_TOLERANCE for one in drift),
                            "the %s row of the frame the canvas got is %r, %r away from "
                            "requirement 4.3's %r (tolerance %d per channel)"
                            % (label, got, drift, want, GRADIENT_CHANNEL_TOLERANCE))
        span = float(sum(abs(a - b) for a, b in zip(rows["top"], rows["bottom"])))
        self.assertGreaterEqual(span, GRADIENT_MIN_SPAN,
                                "the frame is flat: top %r and bottom %r are %r apart, and a "
                                "uniform fill is the accident this gate replaces"
                                % (rows["top"], rows["bottom"], round(span, 1)))
        # Stops: the debt is closed, so the idle budget is allowed to halt the pump, and a
        # settled empty viewport asks no more.  This is the half that must survive the ruling --
        # rendering the background is not licence to keep the GPU busy.
        tab.set_idle_ms(0.0)
        tab.step(1)
        self.assertFalse(tab.pump_active(), tab.snapshot())
        self.assertTrue(tab.is_idle(), tab.snapshot())
        asks = tab.frame_requests()
        presented = tab.presented_frames()
        tab.step(3)
        self.assertLessEqual(tab.frame_requests(), asks + 1, tab.snapshot())
        self.assertEqual(tab.presented_frames(), presented, tab.snapshot())
        self.assertEqual(tab.base_frame_state()["owed"], 0, tab.snapshot())
        canvas.setParent(None)
        canvas.deleteLater()

    def test_a_refused_first_frame_is_reported_and_bounded(self):
        import numpy as np
        self.tab = ViewportTab()
        tab = self.tab
        renderer = _LateRenderer(refusals=99, pixels=np.zeros((6, 8, 4), dtype="uint8"))
        tab.show()
        _pump(1)
        tab, canvas = self._tab(renderer)
        self.assertTrue(tab.isVisible(), tab.snapshot())
        self.assertTrue(tab.pump_active(), "the ask has to arm the pump")
        self.assertEqual(tab.step(FIRST_FRAME_ATTEMPTS), 0, tab.snapshot())
        self.assertEqual(tab.frame_requests(), FIRST_FRAME_ATTEMPTS, tab.snapshot())
        self.assertEqual(tab.presented_frames(), 0, tab.snapshot())
        self.assertEqual(tab.presented_shape(), [], tab.snapshot())
        state = tab.base_frame_state()
        self.assertEqual(state["owed"], 0, state)
        self.assertEqual(state["settled"], "refused", state)
        self.assertEqual(state["attempts"], FIRST_FRAME_ATTEMPTS, state)
        self.assertIn("no asset loaded", state["note"], state)
        self.assertEqual(state["unmet_count"], 1, state)
        # An empty session is a state, not a broken renderer: 10.20 must not turn the
        # reported debt into the failure line every reader treats as "rendering broke".
        self.assertEqual(tab.frame_error(), "", tab.snapshot())
        self.assertTrue(status_text.is_not_loaded(tab.idle_note()), tab.idle_note())
        # And the idle detector gets the pump back: the debt is closed, so a tick after
        # the idle window halts instead of spinning on an unfeedable canvas.
        tab.set_idle_ms(0.0)
        tab.step(1)
        self.assertFalse(tab.pump_active(), tab.snapshot())
        self.assertTrue(tab.is_idle(), tab.snapshot())

    def test_the_idle_halt_waits_for_the_frame_a_target_is_owed(self):
        """The ordering 10.20 asks for: first the frame, then the idle stop."""
        import numpy as np
        self.tab = ViewportTab()
        tab = self.tab
        renderer = _LateRenderer(refusals=2, pixels=np.zeros((6, 8, 4), dtype="uint8"))
        tab.show()
        _pump(1)
        tab, canvas = self._tab(renderer)
        tab.set_idle_ms(0.0)
        # Ask one is refused.  The idle window has already elapsed, and the pump still
        # runs, because the frame the canvas is owed outranks the halt.
        tab.step(1)
        self.assertEqual(tab.presented_frames(), 0, tab.snapshot())
        self.assertTrue(tab.base_frame_state()["owed"], tab.snapshot())
        self.assertTrue(tab.pump_active(), "the halt must wait for the owed frame")
        # Asks two and three: the third one draws, and that is what settles the debt.
        self.assertEqual(tab.step(2), 1, tab.snapshot())
        self.assertEqual(tab.presented_frames(), 1, tab.snapshot())
        self.assertEqual(tab.base_frame_state()["settled"], "presented", tab.snapshot())
        # Nothing is owed now, so the very next tick is allowed to stop the pump.
        tab.step(1)
        self.assertFalse(tab.pump_active(), tab.snapshot())
        self.assertTrue(tab.is_idle(), tab.snapshot())

    def test_a_canvas_nothing_can_show_says_so_instead_of_going_quiet(self):
        """A source that draws into its own target has not fed the widget.

        This is the phase 2 black viewport with the frame counter climbing -- the route is
        "none", so no number of frames counts as a presentation, and the debt has to end as
        a reported refusal rather than as a silently satisfied obligation.
        """
        self.tab = ViewportTab()
        tab = self.tab
        renderer = _LateRenderer(pixels=None)
        plain = QWidget(parent=tab)
        try:
            tab.set_renderer(renderer)
            tab.attach_canvas(plain)
            self.assertEqual(tab.canvas_route(), "none", tab.canvas_note())
            tab.step(FIRST_FRAME_ATTEMPTS + 2)
            self.assertGreaterEqual(tab.frame_count(), 1, tab.snapshot())
            self.assertEqual(tab.presented_frames(), 0, tab.snapshot())
            state = tab.base_frame_state()
            self.assertEqual(state["owed"], 0, state)
            self.assertEqual(state["settled"], "refused", state)
            self.assertLessEqual(state["attempts"], FIRST_FRAME_ATTEMPTS, state)
            self.assertIn("no frame source can present", state["note"], state)
            self.assertEqual(tab.snapshot()["presented"], 0, tab.snapshot())
        finally:
            plain.setParent(None)
            plain.deleteLater()

    def test_a_closed_tab_stops_owing_a_frame(self):
        """Teardown must not leave a live debt that a late tick could try to pay."""
        self.tab = ViewportTab()
        tab = self.tab
        renderer = _LateRenderer(refusals=99)
        tab.set_renderer(renderer)
        canvas = _FakeCanvas(bitmap_context=_FakeBitmapContext())
        tab.attach_canvas(canvas)
        self.assertEqual(tab.base_frame_state()["owed"], 1, tab.snapshot())
        asked = tab.frame_requests()
        tab.dispose()
        state = tab.base_frame_state()
        self.assertEqual(state["owed"], 0, state)
        self.assertEqual(state["settled"], "disposed", state)
        self.assertIn("closed", state["note"], state)
        self.assertFalse(tab.pump_active(), tab.snapshot())
        self.assertEqual(tab.step(3), 0, tab.snapshot())
        self.assertEqual(tab.frame_requests(), asked, "a disposed tab asked again")
        canvas.setParent(None)
        canvas.deleteLater()

    def test_a_hidden_tab_owes_a_frame_it_is_not_allowed_to_ask_for(self):
        """10.8 and 10.20 together: the debt opens, the GPU time does not.

        A tab nobody can see must not be handed frames, so the obligation records the gate
        as the reason nothing was asked and waits for ``showEvent`` -- which is the same
        reason a real startup window shows the tree only after it is on screen.
        """
        import numpy as np
        self.tab = ViewportTab()
        tab = self.tab
        renderer = _LateRenderer(pixels=np.zeros((6, 8, 4), dtype="uint8"))
        tab.set_renderer(renderer)
        canvas = _FakeCanvas(bitmap_context=_FakeBitmapContext())
        tab.attach_canvas(canvas)
        self.assertFalse(tab.isVisible(), tab.snapshot())
        state = tab.base_frame_state()
        self.assertEqual(state["owed"], 1, state)
        self.assertIn("not on screen", state["gate"], state)
        self.assertEqual(tab.frame_requests(), 0, tab.snapshot())
        self.assertFalse(tab.pump_active(), tab.snapshot())
        tab.show()
        _pump(1)
        state = tab.base_frame_state()
        self.assertEqual(state["gate"], "", state)
        # The reason still names the event that created the obligation, not the one that
        # unblocked it: the canvas mount owed the frame, showing the tab only made the debt
        # payable.  What the show has to change is the gate and the window, both above.
        self.assertEqual(state["reason"], "canvas attached", state)
        self.assertTrue(tab.pump_active(), "showing the tab has to arm the ask")
        self.assertEqual(tab.step(1), 1, tab.snapshot())
        self.assertGreaterEqual(tab.frame_requests(), 1, tab.snapshot())
        self.assertEqual(tab.base_frame_state()["settled"], "presented", tab.snapshot())
        self.assertGreaterEqual(tab.presented_frames(), 1, tab.snapshot())
        canvas.setParent(None)
        canvas.deleteLater()


# ---------------------------------------------------------------------------
# canvas lifetime (CONTRACT.md section 9.2), probe turned into a real test
# ---------------------------------------------------------------------------

def _clean_pixels(block) -> dict:
    """Keep the pixel evidence printable as a Python literal.

    Numbers stay numbers, buffers and arrays report how big they are, anything else
    reports its type name.  The child process only has to describe the frame; the
    parent holds the assertions.
    """
    out = {}
    for key, value in dict(block or {}).items():
        if isinstance(value, bool):
            out[str(key)] = bool(value)
        elif isinstance(value, (int, float)):
            out[str(key)] = float(value)
        elif isinstance(value, (bytes, bytearray)):
            out[str(key)] = "bytes:%i" % len(value)
        elif isinstance(value, str):
            out[str(key)] = value[:40]
        elif getattr(value, "shape", None) is not None:
            out[str(key)] = "shape:%s" % (tuple(value.shape),)
        else:
            out[str(key)] = type(value).__name__
    return out


def _settle_pump(qt, milliseconds: float = 90.0) -> None:
    """Real elapsed time in the child, with the event loop turning.

    ``processEvents`` does not advance the clock, so a pump interval that has not expired
    cannot fire: this waits instead, which is how the loaded child lets the visibility
    gated timer produce the frames the parent counts.
    """
    deadline = time.perf_counter() + max(0.0, float(milliseconds)) / 1000.0
    while time.perf_counter() < deadline:
        time.sleep(0.004)
        qt.processEvents()


def child_loaded_session(asset: str = "") -> int:
    """Child body of the loaded canvas gate: a real session, real frames, real menu.

    Runs in a fresh interpreter (see :data:`_CANVAS_PROBE`) and prints one line per
    observation so the parent can assert on data instead of trusting a status bar.  It
    lives here rather than in a code string because it needs the same submenu table the
    parent uses, and because CONTRACT.md section 10.8 pays the two UI suites 16 s of the
    45 s default run together (phase 8 re-cut: core 4 s, render 4 s, ui 16 s, cli 16 s,
    static 3 s, steps 2 s; requirement 8.2's ceiling for the whole default run is 60 s):
    what costs is the first frame that really reaches the widget (measured here: interpreter,
    imports and window 0.23 s, that frame 1.9 to 3.0 s, about 25 ms for every frame after,
    and a further session in the same process only 32 ms), so the suite pays it exactly
    once, in this process, for the lifetime proof, the frame proof, the empty session
    proof, the renderer switch proof and -- because this is the only launch with a canvas
    mounted and the window on screen -- the visible half of the section 5 load proof
    together.

    The window is shown before anything is loaded, which is also the order a launch happens
    in: the lines printed at that point are the empty session gate CONTRACT.md 10.22 rules on
    -- MainWindow attaches the canvas as the window comes up, so an empty session already owes
    one frame and has already asked for it -- and the lines after the explicit
    ``ensure_render_canvas()`` are the same obligation read through the door the probe owns.
    The frames below come from ``ViewportTab.step``, the forced door that ignores the
    visibility gate, plus the timer ticks that follow it.
    """
    qt = app_module.create_application([])
    facade, error = app_module.build_controller()
    if facade is None:
        print("no controller", error)
        return app_module.EXIT_NO_CONTROLLER
    # The child writes what it archives, so it archives a scratch store: the product's own
    # PerLeafLab/ATreeViewer keys are the arrangement the next person's launch reads back.
    window = app_module.make_window(facade, 640, 480, restore_layout=False,
                                    settings=_fresh_settings())
    tab = window.viewport_tab()
    print("viewport_tab", tab is not None)
    window.show()
    _settle_pump(qt, 90.0)
    print("visible", window.isVisible())
    print("tab_visible", bool(tab and tab.isVisible()))
    print("pump_visible", bool(tab and tab.pump_active()))
    print("pump_idle", bool(tab and tab.is_idle()))
    if tab is not None:
        # Bounded wait rather than a fixed sleep: the ask 10.20 opens is discharged the moment a
        # frame lands, so waiting for the debt to close makes the empty-session reading below a
        # property of the build instead of a coincidence of scheduling.  FIRST_FRAME_ATTEMPTS
        # caps the asks, so this always leaves; what it must leave with is the parent's gate.
        deadline = time.perf_counter() + 0.6
        while time.perf_counter() < deadline:
            _settle_pump(qt, 20.0)
            if not int((tab.base_frame_state() or {}).get("owed") or 0):
                break
    print("empty_frames", -1 if tab is None else int(tab.frame_count()))
    print("empty_debt", -1 if tab is None else
          int((tab.base_frame_state() or {}).get("owed") or 0))
    print("empty_word", "none" if tab is None else
          str((tab.base_frame_state() or {}).get("settled") or "open"))
    print("empty_presented", -1 if tab is None else int(tab.presented_frames()))
    # Ruling R10 on a real launch: the empty session is a state, so the tab reports it in
    # its own field and leaves the failure field empty.  Before that ruling the only reason
    # the pump was standing down below was a bogus "render failed", which is why the wording
    # and the pump are now proven separately.  The two rows and ``empty_asset`` are the 10.22
    # half: the debt above is closed by a presentation, and the picture that presentation put
    # on the widget is requirement 4.3's gradient, which is what the hint is now read beside.
    print("empty_error", (tab.frame_error() or "none") if tab is not None else "no tab")
    print("empty_note", (tab.idle_note() or "none") if tab is not None else "no tab")
    if tab is not None:
        early = tab.snapshot()
        # CONTRACT.md 10.32: an interactive frame carries no pixel block, so the snapshot tail
        # below is {} on a healthy build.  The empty-session gradient is still the evidence the
        # parent gates, so it is *asked* for here through the reporter's door rather than read
        # off the pump; the frame itself is reported by ``empty_frames``/``empty_presented``.
        early_pixels = tab.last_pixels() or {}
        print("empty_asset", _asset_text(early.get("frame")))
        print("empty_pixels_top", _row_text(early_pixels.get("top_row_rgb")))
        print("empty_pixels_bottom", _row_text(early_pixels.get("bottom_row_rgb")))
        print("empty_pixels_band_top", _row_text(early_pixels.get("background_top")))
        print("empty_pixels_band_bottom", _row_text(early_pixels.get("background_bottom")))
    else:
        print("empty_asset no-tab")
        print("empty_pixels_top none")
        print("empty_pixels_bottom none")
        print("empty_pixels_band_top none")
        print("empty_pixels_band_bottom none")
    if tab is not None:
        # "An idle empty window must not keep asking the GPU for work" is the pump's idle
        # budget doing its job, not a render failure doing it.  The budget is driven to zero
        # so the stand-down is measurable without spending DEFAULT_IDLE_MS of the ui quota on
        # every run; the default itself is pinned in the in-process cases.
        tab.set_idle_ms(0.0)
        _settle_pump(qt, 90.0)
        print("pump_after_idle", bool(tab.pump_active()))
        print("idle_after_idle", bool(tab.is_idle()))
        print("frames_after_idle", int(tab.frame_count()))
        print("error_after_idle", tab.frame_error() or "none")
        # A second sample of the same halted pump, because the honest statement of "then
        # stops" is that nothing arrives afterwards -- not that the count matched a reading
        # taken before the frame had its chance to land, which is a race with the scheduler.
        _settle_pump(qt, 90.0)
        print("frames_after_idle_again", int(tab.frame_count()))
        tab.set_idle_ms(DEFAULT_IDLE_MS)
    canvas = tab.ensure_render_canvas() if tab is not None else None
    print("canvas_widget", canvas is not None)
    print("canvas_type", type(canvas).__name__)
    print("parented", canvas is not None and canvas.parentWidget() is not None)
    if tab is not None and canvas is not None:
        # CONTRACT.md 10.22 on a real launch: the canvas is the target, so the empty session has
        # owed exactly one frame since the shell attached it -- often already settled by now.
        # Three of the four facts that follow belong to the ui and are gated by the parent: it
        # asks, the debt closes instead of staying open, the closure is bounded, and the pump
        # then stands down.  The fourth -- whether the frame actually lands -- is the
        # controller's half, so it is reported rather than asserted away: an empty build whose
        # frame source publishes no background pass answers "refused", and that is a finding
        # about dev4's side, not a licence for the viewport to keep asking or to word a refusal
        # as a broken render.
        armed = tab.base_frame_state()
        print("target_reason", str(armed.get("reason") or "none").replace("\n", " ")[:70])
        print("target_owed", int(armed.get("owed") or 0))
        asks_before = int(tab.frame_requests())
        shown_before = int(tab.presented_frames())
        print("target_asks_before", asks_before)
        closed = tab.base_frame_state()
        if int(closed.get("owed") or 0):
            # The shell had not answered the ask yet, so drive it through the same door the
            # timer uses: the closure is then a fact of this run instead of a race against
            # scheduler luck.
            print("target_ticks", int(tab.step(FIRST_FRAME_ATTEMPTS + 2)))
            closed = tab.base_frame_state()
        else:
            # Already settled by the time the probe looked: the shell asked and answered (or
            # was refused) on its own, which is the behaviour 10.22 wants and needs no push.
            print("target_ticks", 0)
        print("target_settled", str(closed.get("settled") or "open"))
        print("target_owed_after", int(closed.get("owed") or 0))
        print("target_presented", int(tab.presented_frames()) - shown_before)
        print("target_asks_after", int(tab.frame_requests()) - asks_before)
        print("target_unmet", int(closed.get("unmet_count") or 0))
        print("target_note", str(closed.get("note") or "none").replace("\n", " ")[:140])
        print("target_error", tab.frame_error() or "none")
        print("target_route", str(tab.canvas_route() or "none"))
        # The 10.22 evidence, absolute rather than a delta, so the parent can gate the
        # presentation without knowing when the shell landed it.  ``target_asset`` is the reply
        # field the "no asset loaded" sentence is now read from, and the two rows are the
        # picture: an empty session that draws requirement 4.3's background shows them, and a
        # frame source that publishes no readback shows "none" (which the parent fails on).
        totals = tab.snapshot()
        print("target_presented_total", int(tab.presented_frames()))
        print("target_asks_total", int(tab.frame_requests()))
        print("target_frames_total", int(totals.get("frames") or 0))
        print("target_idle_note", (tab.idle_note() or "none").replace("\n", " ")[:80])
        print("target_asset", _asset_text(totals.get("frame")))
        # The 10.22 picture, asked for through the reporter's door: with the pump no longer
        # measuring its frames (CONTRACT.md 10.32) ``totals["pixels"]`` would be {} here and the
        # parent's gradient gate would be reading a switch instead of a picture.  This ask costs
        # one entry into the frame door and changes nothing the counters above record.
        block = tab.last_pixels() or {}
        print("target_pixels_top", _row_text(block.get("top_row_rgb")))
        print("target_pixels_bottom", _row_text(block.get("bottom_row_rgb")))
        print("target_pixels_band_top", _row_text(block.get("background_top")))
        print("target_pixels_band_bottom", _row_text(block.get("background_bottom")))
        physical = tab.physical_size()
        try:
            print("target_physical", [int(physical[0]), int(physical[1])])
        except Exception:
            print("target_physical", [0, 0])
        # Then the stand-down, measured the same way as before the target existed: the idle
        # budget goes to zero, the pump halts, and a settled empty viewport asks no more.
        asks_at_debt = int(tab.frame_requests())
        tab.set_idle_ms(0.0)
        _settle_pump(qt, 90.0)
        print("target_pump_after_idle", bool(tab.pump_active()))
        print("target_asks_quiet", int(tab.frame_requests()) - asks_at_debt)
        tab.set_idle_ms(DEFAULT_IDLE_MS)
    if asset and tab is not None:
        # CONTRACT.md section 5 on a real platform: the asset is handed to the
        # controller's worker thread, the call returns while the load is still running,
        # and a 20 ms timer is watched across the whole window.  This is the loaded
        # launch's own responsiveness evidence, with a canvas mounted and the window on
        # screen, so it does not depend on the in-process offscreen fixture.
        t0 = time.perf_counter()
        window.open_path(asset)
        start_ms = (time.perf_counter() - t0) * 1000.0
        inside, late, spin_ms, load_state, beat = _spin_load(window, tick_ms=5)
        print("load_start_ms", round(start_ms, 3))
        print("load_window_ms", round(float(load_state.get("elapsed_ms") or 0.0), 3))
        print("load_mode", load_state.get("mode") or "none")
        print("load_phase", load_state.get("phase") or "none")
        print("load_worker", load_state.get("worker") or "none")
        print("load_polls", int(load_state.get("polls") or 0))
        print("load_ticks_inside", len(inside))
        print("load_ticks_after", len(late))
        # The loading window on the clock the ticks were sampled with.  ``load_window_ms``
        # above is the worker's own report; the two are not the same span, which is exactly
        # the mistake that made the in-process bound unsatisfiable, so the child prints both.
        print("load_tick_window_ms", round(beat["window_ms"], 3))
        # How the inside ticks were spread, because a shown window can stall the loop on
        # its first presented frame: six callbacks sampled microseconds apart are a burst
        # delivered when a blocked loop came back, six callbacks five milliseconds apart
        # are the event loop answering while somebody else decoded.  The count alone
        # cannot tell those apart, the spread can.
        print("load_tick_spread_ms",
              round((inside[-1] - inside[0]) * 1000.0, 3) if len(inside) > 1 else 0.0)
        print("load_tick_max_gap_ms", round(beat["max_gap_ms"], 3))
        print("load_tick_mean_gap_ms", round(beat["mean_gap_ms"], 3))
        print("load_spin_ms", round(spin_ms, 3))
        print("load_rejections", int(load_state.get("rejections") or 0))
        session = controller_target(window.controller)
        nodes = [int(n) for n in session.node_ids()]
        window.set_selected_nodes(nodes[:1])
        tab.fit_to_bounds()
        tab.step(1)
        # Ask for another frame the way an interaction does: the forced draw above proves
        # the frame itself, and everything the pump adds below it has to come from the
        # visibility gated timer rather than from this test reaching for the door.
        tab.mark_dirty()
        _settle_pump(qt, 90.0)
        print("pump_loaded", bool(tab.pump_active()))
        print("idle_loaded", bool(tab.is_idle()))
        snap = tab.snapshot()
        print("nodes", len(nodes))
        print("frames", snap["frames"])
        print("frame_ms", snap["last_ms"])
        print("frame_source", snap["frame_source"] or "none")
        print("frame_error", snap["frame_error"] or "none")
        print("present_route", snap["canvas_present"] or "none")
        print("present_note", snap["canvas_note"] or "none")
        print("presented", snap["presented"])
        print("presented_shape",
              "x".join(str(int(d)) for d in snap["presented_shape"]) or "none")
        print("size", "%ix%i" % tuple(int(d) for d in snap["size"]))
        # The loaded frame's bytes, through the reporter's door rather than off the pump: 10.32
        # took the pixel block out of an interactive frame, and this is the one line of this
        # probe that is *about* pixels.  ``_clean_pixels`` keeps the block printable, so the
        # parent's content gate sees the same shape it saw before the switch existed.
        print("pixels", _clean_pixels(tab.last_pixels()))
        # The residue gate: this is the same tab that had to say "no asset loaded" while the
        # session was empty, and the frame below is drawn from a loaded asset with geometry in
        # it, so the sentence has to be gone.  It is printed here rather than inferred from the
        # status bar because the bar also carries the asset name and the node count.
        print("loaded_note", (tab.idle_note() or "none").replace("\n", " ")[:80])
        print("loaded_asset", _asset_name(snap.get("frame")))
        print("camera_path", tab.camera_path() or "none")
        print("channel", tab.channel())
        print("overlay_text", snap["overlay"]["text"].replace("\n", " | "))
        print("overlay_frame_ms", snap["overlay"]["frame_ms"])
        print("overlay_idle", snap["overlay"]["idle"])
        _child_menu_evidence(window, tab, qt)
        # dev1 severe item 3, the phase 4 "VRAM after closing a tab" gap: closing the
        # visualization tab has to release the GPU side in the section 9.2 order, and the
        # process still has to leave cleanly afterwards.  This is the only launch with a
        # real controller, a real ViewerRenderer and a real canvas, so it is the only
        # place where a close that leaves a renderer holding a destroyed texture would
        # show up as anything other than a passing in-process test.
        renderer = facade_value(window.controller, ("renderer",))
        print("close_renderer", type(renderer).__name__)

        def _attached() -> str:
            # dev2 publishes this as a property; read it either way rather than
            # assuming the shape, which is what section 10.2 warns about.
            probe = getattr(renderer, "target_attached", None)
            if probe is None:
                return "unknown"
            return str(bool(probe() if callable(probe) else probe))

        print("close_attached_before", _attached())
        print("close_disposed_before", bool(tab.is_disposed()))
        viewport_ids = window.docks.find_by_kind("viewport")
        print("close_target_tab", viewport_ids[0] if viewport_ids else "none")
        if viewport_ids:
            window.close_tab(viewport_ids[0])
        _settle_pump(qt, 60.0)
        print("close_disposed_after", bool(tab.is_disposed()))
        print("close_attached_after", _attached())
        print("close_released", ",".join(tab.released_targets()) or "none")
        print("close_canvas", "none" if tab.canvas() is None else "held")
        print("close_cache_cleared", window.viewport_tab() is None)
        print("close_dispose_errors",
              (window.dispose_errors() or ["none"])[0][:120])
        print("close_close_errors",
              (window.docks.close_errors() or ["none"])[0][:120])
        # The user visible half: a closed tab has to come back as a working viewport,
        # not as a Python wrapper whose C++ side Qt already deleted.
        fresh = window.add_tab("viewport", "3D Viewport")
        _settle_pump(qt, 60.0)
        print("reopen_kind", type(fresh).__name__)
        print("reopen_is_new", fresh is not tab)
        print("reopen_canvas", type(fresh.ensure_render_canvas()).__name__)
        _settle_pump(qt, 60.0)
        fresh.step(1)
        _settle_pump(qt, 60.0)
        reopen_snap = fresh.snapshot()
        print("reopen_frames", int(reopen_snap["frames"]))
        print("reopen_attached", _attached())
        print("reopen_error", (reopen_snap["frame_error"] or "none")[:120])
    print("tops_before", len(qt.topLevelWidgets()))
    print("disposed_before", window.is_disposed())
    app_module.shutdown(window, facade)
    print("tops_after", len(qt.topLevelWidgets()))
    print("canvas_released", tab is None or tab.canvas() is None)
    print(PROBE_MARKER)
    return 0


def _child_menu_evidence(window, tab, qt) -> None:
    """Trigger every derived submenu entry against the live renderer and report.

    The submenu entries have to exist *and* switch the renderer (phase 3 item 2), which
    only becomes testable once the controller has a renderer: it is built on the first
    real frame, so this runs after the child has drawn one.  A group whose switch the
    controller refuses is reported through ``switch_error``; what must never happen is a
    menu that quietly changes nothing and says nothing.
    """
    window.refresh_render_menu()
    before = window.render_menu_state()
    first_layers_target = ""
    for key in _MENU_SOURCES:
        entries = dict(before.get(key) or {})
        menu = getattr(window, _MENU_ATTRS[key], None)
        checked_before = sorted(name for name, on in entries.items() if on)
        target = next((name for name in sorted(entries) if not entries[name]), "")
        action = None
        if menu is not None and target:
            action = next((item for item in menu.actions()
                           if entry_id(item) == target), None)
        print("menu_%s entries=%i target=%s action=%s checked=%s"
              % (key, len(entries), target or "none", action is not None,
                 ",".join(checked_before) or "none"))
        if action is not None:
            action.trigger()
            if key == "layers":
                first_layers_target = target
            for _ in range(2):
                qt.processEvents()
        # Read the refusal per group: ``switch_error`` is a latch, so a later accepted
        # switch clears it and a single shared line could hide an earlier silence.
        print("error_%s %s" % (key, (tab.switch_error() or "none")
                               .replace("\n", " ")[:160]))
    for _ in range(3):
        qt.processEvents()
    window.refresh_render_menu()
    after = window.render_menu_state()
    for key in _MENU_SOURCES:
        entries = dict(after.get(key) or {})
        checked = sorted(name for name, on in entries.items() if on)
        print("after_%s entries=%i checked=%s"
              % (key, len(entries), ",".join(checked) or "none"))
    _child_layers_multi(window, qt, after, first_layers_target)
    print("switch_error", (tab.switch_error() or "none").replace("\n", " ")[:200])
    print("unavailable",
          ",".join(sorted((before.get("unavailable") or {}))) or "none")


def _child_layers_multi(window, qt, after, first_target) -> None:
    """Second layer through the same menu, reported as the multi select evidence.

    ``layers`` is the one derived group that CONTRACT.md describes as a set, so one
    accepted trigger is not enough to tell a checkable submenu from a radio group.  This
    asks the live menu for another entry the controller still reports off, triggers it, and
    prints what the menu and the controller both say afterwards.  Everything is derived
    from the running probe: no layer name is written down here.
    """
    entries = dict(after.get("layers") or {})
    menu = getattr(window, _MENU_ATTRS["layers"], None)
    if menu is None or not entries:
        print("layers_multi skip=menu")
        return
    second = next((name for name in sorted(entries)
                   if not entries[name] and name != first_target), "")
    if not second:
        checked = sorted(name for name, on in entries.items() if on)
        print("layers_multi skip=no_second checked=%s count=%i"
              % (",".join(checked) or "none", len(checked)))
        return
    action = next((item for item in menu.actions() if entry_id(item) == second), None)
    print("layers_multi second=%s action=%s checked=%s"
          % (second, action is not None,
             ",".join(sorted(n for n, on in entries.items() if on)) or "none"))
    if action is None:
        return
    action.trigger()
    for _ in range(3):
        qt.processEvents()
    window.refresh_render_menu()
    both = window.render_menu_state()
    live = dict(both.get("layers") or {})
    controller = controller_target(window.controller)
    controller_layers = layers_state_map(controller)


    print("layers_multi_after second=%s checked=%s count=%i equals_state=%s"
          % (second,
             ",".join(sorted(n for n, on in live.items() if on)) or "none",
             len([n for n, on in live.items() if on]),
             live == controller_layers))
    tab = window.viewport_tab()
    print("error_layers_multi %s" % ((tab.switch_error() if tab is not None else "")
                                      or "none").replace("\n", " ")[:160])


_CANVAS_PROBE = (
    "import sys\n"
    "import tests.test_ui_app as _child\n"
    "sys.exit(_child.child_loaded_session(sys.argv[1] if len(sys.argv) > 1 else ''))\n"
)


#: What :func:`child_loaded_session` prints about the section 5 load, in the order the
#: report reads best.  The assertions in ``assert_real_frames`` own the verdict; this list
#: only decides which of the child's own numbers are worth echoing to the console.
_LOAD_EVIDENCE_KEYS = ("load_start_ms", "load_window_ms", "load_tick_window_ms",
                       "load_mode", "load_phase",
                       "load_worker", "load_polls", "load_ticks_inside",
                       "load_tick_spread_ms", "load_tick_mean_gap_ms",
                       "load_tick_max_gap_ms", "load_ticks_after", "load_spin_ms",
                       "load_rejections")


def _print_load_evidence(out: str) -> None:
    """Echo the loaded child's own responsiveness numbers so a run carries its evidence.

    CONTRACT.md section 5 is a timing claim, and the process that can make it is the one
    with a canvas mounted and the window on screen -- a child.  Without this line the
    parent reports only that the child's numbers passed their gates, and a reader has no
    way to see how wide the margin was or how long the loading window really was.
    """
    if VERBOSITY < 2:
        return
    found = [(key, _probe_value(out, key)) for key in _LOAD_EVIDENCE_KEYS]
    found = [(key, value) for key, value in found if value]
    if not found:
        print("async load evidence: the loaded child reported no load lines")
        return
    print("async load evidence (visible child): "
          + "  ".join("%s=%s" % (key, value) for key, value in found))


class TestEmptySessionCameraDrag(unittest.TestCase):
    """An empty viewport still has to answer the mouse, because its sky is a camera.

    10.20 makes an empty session a renderable state and requirement 4.3 anchors the
    background of that state to world up, so the first thing a user does with a window that
    holds no asset is drag it and watch the horizon move. Two doors used to say no: the
    controller's ``drive_camera`` demanded a loaded asset, and the tab's route probe kept
    whatever refusal it got first for the life of the tab. Together they left the pointer
    turning a camera no frame reads, which is the bug these cases are the guard for.
    """

    def setUp(self):
        _app()
        from atreeviewer.cli import controller as controller_module
        self.controller = controller_module.HeadlessController()
        self.tab = ViewportTab(controller=self.controller)

    def tearDown(self):
        self.tab.dispose()
        self.tab.deleteLater()
        _flush_deletes()

    def _drag(self, dx: float, dy: float) -> None:
        """One left button press, drag and release through the filter the canvas installs."""
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication

        start = QPointF(200.0, 150.0)
        mid = QPointF(200.0 + dx * 0.5, 150.0 + dy * 0.5)
        end = QPointF(200.0 + dx, 150.0 + dy)

        def event(kind, at, held):
            return QMouseEvent(kind, at, at, Qt.LeftButton, held, Qt.NoModifier)

        self.assertTrue(self.tab.eventFilter(self.tab.host,
                                             event(QEvent.MouseButtonPress, start, Qt.LeftButton)),
                        "the viewport filter ignored the press, so no drag can start")
        self.tab.eventFilter(self.tab.host, event(QEvent.MouseMove, mid, Qt.LeftButton))
        self.tab.eventFilter(self.tab.host,
                             event(QEvent.MouseButtonRelease, end, Qt.NoButton))
        QApplication.processEvents()

    def test_a_drag_of_an_empty_viewport_moves_the_session_camera(self):
        """The route probe must find the controller's camera with nothing loaded."""
        self.assertNotEqual(self.tab.camera_path(), "local",
                            "the tab latched a UI-only camera on an empty session")
        before = self.controller.camera_state()
        self._drag(120.0, -60.0)
        after = self.controller.camera_state()
        self.assertIsNotNone(after.get("yaw"), "the session camera reports no yaw to move")
        self.assertNotAlmostEqual(before["yaw"], after["yaw"], places=5,
                                  msg="dragging an empty viewport left the session yaw alone")
        self.assertNotAlmostEqual(before["pitch"], after["pitch"], places=5,
                                  msg="dragging an empty viewport left the session pitch alone")
        self.assertGreater(after["revision"], before["revision"],
                           "the frame the user dragged never counted a camera change")

    def test_zoom_and_pan_reach_the_same_camera_as_the_drag(self):
        """Every relative verb, not just the one the bug report named."""
        before = self.controller.camera_state()
        self.tab.zoom(3)
        self.tab.pan(-40.0, 20.0)
        after = self.controller.camera_state()
        self.assertNotAlmostEqual(before["distance"], after["distance"], places=4,
                                  msg="zooming an empty viewport left the distance alone")
        self.assertNotEqual(before["target"], after["target"],
                            "panning an empty viewport left the target alone")
        self.assertGreater(after["revision"], before["revision"] + 1,
                           "zoom and pan on an empty session moved nothing")

    def test_framing_a_missing_asset_still_refuses(self):
        """Opening the relative verbs must not pretend a fit has geometry to frame.

        ``fit`` places the camera from the asset's bounds, so with no asset it says so.
        ``focus`` is not in that group: it already answers an empty session with the default
        box, which is why the drag fix left it alone.
        """
        from atreeviewer.cli.controller import CommandError
        with self.assertRaises(CommandError):
            self.controller.drive_camera("fit", [])
        self.controller.drive_camera("focus", [0.0, 0.0, 0.0, 1.0, 1.0, 1.0])
        self.assertGreater(self.controller.camera_state()["revision"], 0,
                           "the one framing verb an empty session answers moved nothing")

    def test_a_refusal_delays_the_route_probe_instead_of_latching_it(self):
        """One no is not forever: the probe retries, so a later session wins the camera."""
        from atreeviewer.ui import viewport_tab as viewport_tab_module

        class RefusingOnce(object):
            def __init__(self, camera_state=None):
                self.calls = 0

            def drive_camera(self, action, args):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("no asset loaded")
                return {"action": action, "via": "camera"}

        session = RefusingOnce()
        tab = ViewportTab(controller=session)
        delay = viewport_tab_module.CAMERA_PROBE_RETRY_SECONDS
        viewport_tab_module.CAMERA_PROBE_RETRY_SECONDS = 0.0
        try:
            self.assertEqual(tab.camera_path(), "local",
                             "a refused probe should fall back for this call")
            self.assertIsNone(tab._camera_path,
                              "the probe latched a route it never proved")
            self.assertEqual(tab.camera_path(), "camera",
                             "the probe kept the refusal instead of retrying the session")
            self.assertEqual(session.calls, 2, "the retry did not reach the controller")
        finally:
            viewport_tab_module.CAMERA_PROBE_RETRY_SECONDS = delay
            tab.dispose()
            tab.deleteLater()
            _flush_deletes()


class TestBoundaryNoteLane(unittest.TestCase):
    """Contract 10.72: the boundary lane accumulates per session instead of holding one line.

    ``_BOUNDARY_NOTE`` was a single module level string, so the disclosure it exists to make
    was the thing that got lost: a sweep over an asset that refuses twelve nodes reported the
    twelfth, a second viewport tab's violation replaced the first one's, and the first window
    then read out the other window's defect as its own.  The lane is a bounded, deduplicated,
    ordered list per session, and a read that names no session says so by covering them all.
    """

    class _TupleRows(object):
        """A session whose representations cross the boundary as sequences (section 10.1)."""

        def default_representation(self, node):
            return None

        def representations(self, node):
            return [("mesh", int(node)), ("voxel", int(node))]

    def tearDown(self):
        reset_boundary_shape_note()

    def test_a_sweep_names_every_refusing_node(self):
        reset_boundary_shape_note()
        session = self._TupleRows()
        for node in range(6):
            self.assertEqual(representation_items(session, node), [])
        note = boundary_shape_note()
        self.assertIn("CONTRACT 10.1", note, note)
        for node in range(3):
            self.assertIn(
                "representations(%d)" % node, note,
                "the lane kept one node of a six node sweep: %r" % note,
            )
        self.assertNotIn("representations(5)", note, note)
        self.assertIn("3 further boundary note(s) not shown", note, note)
        self.assertTrue(note.isascii(), note)
        self.assertNotIn("\n", note, note)

    def test_one_session_does_not_overwrite_another(self):
        reset_boundary_shape_note()
        first, second = self._TupleRows(), self._TupleRows()
        boundary_shape_note("CONTRACT 10.1: the first tab refused", facade=first)
        boundary_shape_note("CONTRACT 10.1: the second tab refused", facade=second)
        mine = boundary_shape_note(facade=first)
        self.assertIn("first tab", mine, mine)
        self.assertNotIn("second tab", mine, mine)
        theirs = boundary_shape_note(facade=second)
        self.assertIn("second tab", theirs, theirs)
        self.assertNotIn("first tab", theirs, theirs)
        # A duplicate is not a new disclosure, and it may not push the tail off the line.
        boundary_shape_note("CONTRACT 10.1: the first tab refused", facade=first)
        self.assertEqual(boundary_shape_note(facade=first), mine, mine)
        # Reading without a session is the process wide view, not a guess at one of them.
        both = boundary_shape_note()
        self.assertIn("first tab", both, both)
        self.assertIn("second tab", both, both)
        # Reset is scoped the same way the writes are.
        reset_boundary_shape_note(facade=second)
        self.assertEqual(boundary_shape_note(facade=second), "")
        self.assertIn("first tab", boundary_shape_note(facade=first), both)
        reset_boundary_shape_note()
        self.assertEqual(boundary_shape_note(), "")

    def test_a_second_bundle_failure_keeps_the_first_note(self):
        """Two holes in one bundle are two disclosures, not the later one only.

        The projection path wrote its bounds refusal with a bare assignment onto the note
        field the column shortfall had just appended to, so a table that was short a column
        *and* had no bounds reported the bounds alone -- and the outline's fly-to row is the
        only reason either sentence exists.
        """
        import numpy as np

        from atreeviewer.ui import facade as facade_module

        class _ShortProjection(object):
            row_count = 3
            node_at_row = np.array([0, 1, 2], np.int32)
            parent_row = np.array([-1, 0, 1], np.int32)
            #: Deliberately one row short: the shortfall note is the first disclosure.
            depth = np.array([0], np.int32)
            leaf = np.array([False, True, True], np.bool_)
            subtree_size = np.array([3, 1, 1], np.int32)
            child_indptr = np.array([0, 2, 2, 2], np.int32)
            child_rows = np.array([1, 2], np.int32)
            rep_index = np.array([0, 0, 0], np.int32)

            def rep_kind_name(self, row):
                return "mesh"

        class _NoBoundsResource(object):
            representations = None
            material_names = []
            material_ranges = None
            #: A node table with rows and neither bounds column nor a mip column.
            nodes = np.zeros(3, dtype=[("label", "U8")])

        bundle = facade_module._bundle_from_projection(_ShortProjection(), _NoBoundsResource())
        self.assertIsNotNone(bundle)
        note = bundle["note"]
        self.assertIn("the projection answered no depth column", note, note)
        self.assertIn("has no bounds columns", note, note)
        self.assertEqual(
            bundle["bounds_min"], [],
            "the bounds failure stopped the bundle from being honest about its rows",
        )


class TestEmptySessionStatusLine(unittest.TestCase):
    """The session line reports an empty session; it never commands one (ruling 10.69).

    ``_update_status`` asked the session for ``node_ids()`` when its ``stats`` carried no node
    count -- and the real session's ``stats`` never has one, only :class:`FakeController`'s does.
    ``node_ids`` is a node verb, so an empty session refused it with a ``CommandError``, which is
    the right reply to a typed command and a traceback in a Qt slot here: this line runs on
    routes an empty session has, and the timed note expiring right after startup is one of them.
    """

    def setUp(self):
        _app()
        from atreeviewer.cli import controller as controller_module

        self.settings = QSettings("ATreeViewerEmptyStatusLine", "ATreeViewerEmptyStatusLine")
        self.settings.clear()
        self.addCleanup(self.settings.clear)
        self.controller = controller_module.HeadlessController()
        self.window = app_module.make_window(self.controller, 1000, 700,
                                             settings=self.settings, restore_layout=False)
        self.addCleanup(self._teardown)

    def _teardown(self):
        window, controller = self.window, None
        self.window = None
        app_module.shutdown(window, controller)
        _flush_deletes()
        _pump(2)

    def _line(self) -> str:
        return str(self.window.statusBar().currentMessage())

    def _swap_controller(self, replacement) -> None:
        original = self.window._controller
        self.window._controller = replacement
        self.addCleanup(setattr, self.window, "_controller", original)

    def test_an_empty_session_states_its_line_on_every_route(self):
        """No route an empty session has may raise, and each one states the same line.

        The four are the ones the window can reach with nothing loaded: the direct refresh, a
        layout switch, a selection in an outliner with no rows, and the status note expiring --
        the last is the one a person meets without touching anything, because the note the
        empty session shows is a timed one.
        """
        self.assertIsNone(self.controller.resource)
        self.assertNotIn("nodes", self.controller.stats(),
                         "the real session has no node count in stats, which is the shape at fault")
        routes = (
            ("_update_status", self.window._update_status),
            ("layout mode", lambda: self.window._on_layout_mode("split_h")),
            ("outline selection", lambda: self.window._on_outline_selection([])),
            ("note expiry", lambda: self.window._on_status_message_expired("")),
        )
        for tag, route in routes:
            route()
            line = self._line()
            self.assertIn(status_text.NO_ASSET, line, "%s left %r" % (tag, line))
            self.assertIn("nodes 0", line, "%s left %r" % (tag, line))
            self.assertTrue(line.isascii(), line)

    def test_the_published_node_state_is_read_before_the_node_verb(self):
        """``draw_state`` is the door the controller names for the status line, so it wins."""

        class _Published(object):
            def stats(self):
                return {}

            def draw_state(self):
                return {"drawn": [], "drawn_count": 0, "nodes": 7}

            def node_ids(self):
                raise AssertionError("the verb a loaded session answers is not the count door")

        self._swap_controller(_Published())
        self.window._update_status()
        self.assertIn("nodes 7", self._line(), self._line())

    def test_a_session_publishing_neither_is_asked_and_a_refusal_reads_as_none(self):
        """The fallback still counts what it can reach, and a refusal is nothing to report as.

        A session that publishes no state dict is asked for its node list -- an older controller
        or a bridged one -- and the answer is the length of that list.  A session that refuses
        the question never answered it, and contract 10.72 says the line reports that rather
        than printing ``nodes 0``: zero is a count of an empty asset, and a refusal measured
        nothing.  The reason is not that a report has nobody to hand an error back to -- the
        status line is the place an unanswered question gets said out loud.
        """
        from atreeviewer.cli.protocol import CommandError

        class _VerbOnly(object):
            def __init__(self, answer=None):
                self.answer = answer

            def stats(self):
                return {}

            def node_ids(self):
                if self.answer is None:
                    raise CommandError("no asset loaded, run 'load <path>' first")
                return list(range(self.answer))

        for answer, expected in ((3, "nodes 3"), (None, "nodes not reported")):
            self._swap_controller(_VerbOnly(answer))
            self.window._update_status()
            self.assertIn(expected, self._line(), self._line())

        class _NoDoorAtAll(object):
            """Publishes nothing and cannot be asked: neither route answers at all."""

            def stats(self):
                return {}

        self._swap_controller(_NoDoorAtAll())
        self.window._update_status()
        self.assertIn(
            "nodes not reported", self._line(),
            "a session with no node door at all printed a count it never stated",
        )

    def test_a_published_count_that_is_not_a_count_reads_as_unreported(self):
        """``nodes 0`` is a measurement of an empty asset, and nothing else earns it.

        A session that answers the node question with a string, a list or a bare ``None``
        has not reported a count.  Coercing that to zero on the fast path would print a
        number the session never stated, which is the claim contract 10.72 exists to stop;
        the fallback door is asked first, and only two silent doors print "not reported".
        """
        class _Uncoercible(object):
            def __init__(self, value):
                self.value = value

            def stats(self):
                return {"nodes": self.value}

            def draw_state(self):
                return {"nodes": self.value}

            def node_ids(self):
                return [0, 1]

        for value in ("many", [1, 2, 3], None):
            self._swap_controller(_Uncoercible(value))
            self.window._update_status()
            if value is None:
                self.assertIn("nodes 2", self._line(), self._line())
            else:
                self.assertIn("nodes not reported", self._line(), self._line())


class TestExitNoiseClassifier(unittest.TestCase):
    """The canvas-exit filter, fed child output on purpose instead of by coincidence.

    :class:`TestCanvasLifetimeProbe` runs real children whose captured stdout only contains
    the rendercanvas exit race when the teardown coincidence lands, so on a green run the
    filter's own rules were never exercised -- and when the race did land, the filter reached
    for an attribute nothing sets and turned tolerated noise into an error.  Both halves are
    closed here: these cases hand the filter the exact output shapes the race produces and
    assert what each one has to say, so every rule runs on every pass of the suite.

    Nothing here touches Qt, a canvas or a clock, so the cases cost microseconds and cannot
    become the flake they are written to pin down.
    """

    def _after_marker(self, *lines) -> str:
        """A child that finished its own work, then printed ``lines`` on the way out.

        This is the shape the filter exists for: the last thing the probe prints is its
        marker, and anything rendercanvas logs after that is interpreter teardown, where the
        race lives.
        """
        return "\n".join([PROBE_MARKER, "tops_after 3"] + list(lines)) + "\n"

    def test_silence_needs_no_excusing(self):
        self.assertEqual(_exit_noise_findings("visible True\n" + PROBE_MARKER + "\n"), [])
        self.assertEqual(_exit_noise_findings(""), [])

    def test_race_after_the_marker_within_the_cap_passes(self):
        """Case 1: the recorded race, twice, after the child said it was done."""
        stdout = self._after_marker(RC_EXIT_RACE, RC_EXIT_RACE)
        self.assertEqual(_exit_noise_findings(stdout), [])

    def test_race_before_the_marker_fails_saying_so(self):
        """Case 2: the same line early is a failed callback, not teardown noise."""
        stdout = (RC_EXIT_RACE + "\nvisible True\n" + PROBE_MARKER + "\n")
        findings = _exit_noise_findings(stdout)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("before the child finished", findings[0])
        self.assertIn("1 rendercanvas exit race", findings[0])

    def test_other_calllater_failure_fails_saying_so(self):
        """Case 3: a different reason wearing the race's coat is not excused."""
        stdout = self._after_marker("Error in CallLaterThread callback: division by zero")
        findings = _exit_noise_findings(stdout)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("are not the recorded rendercanvas exit race", findings[0])
        self.assertIn("division by zero", findings[0])

    def test_more_than_the_cap_fails_saying_so(self):
        """Case 4: three hits means a scheduler that was never stopped."""
        stdout = self._after_marker(*([RC_EXIT_RACE] * (RC_EXIT_RACE_MAX_HITS + 1)))
        findings = _exit_noise_findings(stdout)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("in one child (cap %d)" % RC_EXIT_RACE_MAX_HITS, findings[0])
        self.assertIn("still queueing work at exit", findings[0])

    def test_a_run_without_the_marker_cannot_be_excused_at_all(self):
        """Ordering noise against the child's own work needs the marker to exist."""
        findings = _exit_noise_findings(RC_EXIT_RACE + "\n", marker="never_printed")
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("never printed", findings[0])

    def test_a_repeated_line_is_ordered_by_its_own_position(self):
        """Two identical races, one early: only the early one is counted as early.

        Position, not text matching: ``stdout.find(line)`` scores both copies at the first
        one's offset, which would report this shape as two violations and hide the mirror
        shape (an early copy in front of an identical later one) altogether.
        """
        stdout = RC_EXIT_RACE + "\n" + PROBE_MARKER + "\n" + RC_EXIT_RACE + "\n"
        findings = _exit_noise_findings(stdout)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("before the child finished", findings[0])
        self.assertIn("1 rendercanvas exit race", findings[0])

    def test_the_child_and_the_filter_share_one_marker_spelling(self):
        """A marker only one side knows is a filter that silently excuses nothing.

        The child body imports this module, so both sides can read :data:`PROBE_MARKER`; a
        literal left in either place means a rename splits them, and the split only shows up
        as an error on the runs where the race happens -- which is the bug this class exists
        to keep from coming back.
        """
        with open(__file__, "r", encoding="utf-8") as handle:
            source = handle.read()
        spelling = '"' + PROBE_MARKER + '"'
        self.assertEqual(source.count(spelling), 1,
                         "PROBE_MARKER must be the only literal spelling of the marker")
        self.assertIn("    print(PROBE_MARKER)\n", source,
                      "the child body has to print the shared constant, not a copy")


class TestCanvasLifetimeProbe(unittest.TestCase):
    """A real ``rendercanvas`` must survive process exit when released first.

    The phase 2 blocker was exit code 139: a Qt widget holding wgpu resources
    that is still parented when the interpreter unwinds crashes the process.
    Section 9.2 fixes the release order (``close()``, then ``setParent(None)``,
    then ``deleteLater()``) and this test is the regression gate for it: exit
    code 0, no top level window left behind, canvas detached from its tab.
    """

    def assert_clean(self, result, expect_canvas: bool = True) -> None:
        out = result.stdout
        self.assertEqual(result.returncode, 0, out)
        self.assertIn(PROBE_MARKER, out)
        self.assertIn("disposed_before False", out)
        self.assertIn("canvas_released True", out)
        # A shown window is what the pump gate reads, and the viewport really is on
        # screen for it.  An empty session's pump ends up stopped because its frame debt
        # closed -- presented, or bounded and reported (CONTRACT.md 10.22) -- not because the
        # tab owns no frame source, which is the claim this phase retired.  A loaded one has
        # to be running, and is.
        self.assertIn("visible True", out, out)
        self.assertIn("tab_visible True", out, out)
        self.assertIn("pump_", out)
        self.assertNotIn("Traceback", out)
        self.assertNotIn("Segmentation", out)
        self._assert_only_known_exit_noise(out)
        if expect_canvas:
            self.assertIn("canvas_widget True", out, out)
            self.assertIn("parented True", out, out)
            self.assertNotIn("canvas_type NoneType", out)
        before = _probe_value(out, "tops_before")
        after = _probe_value(out, "tops_after")
        self.assertTrue(before and after, out)
        self.assertLess(int(after), int(before))

    def _assert_only_known_exit_noise(self, out: str) -> None:
        """Let the rendercanvas exit race through, and nothing that wears its coat.

        The three rules -- exact text, after the child's own marker, under the cap -- live in
        :func:`_exit_noise_findings`, which is pure so that
        :class:`TestExitNoiseClassifier` can hand it child output on purpose.  That matters:
        the race itself is a teardown coincidence that shows up in a minority of runs, so a
        filter whose checks only run when it appears is a filter nobody has ever seen assert
        anything.  Two runs of the same merged commit proved it: one was green, the other
        turned this tolerated noise into three errors, because the line it reached for read
        ``self.probe_ok`` -- an attribute no code in this file ever set.
        """
        findings = _exit_noise_findings(out)
        self.assertEqual(findings, [],
                         "rendercanvas printed teardown noise this child is not allowed to "
                         "print, so the filter refused to excuse it: observed %r"
                         % (findings,))

    @classmethod
    def _loaded_probe(cls):
        """One loaded child per run: it is the only thing that pays for a real frame.

        ``_child`` memoises by key, so both tests below read the same process and the
        driver warm up is billed once whoever gets there first.
        """
        return _child('canvas_loaded')

    def test_offscreen_launch_with_canvas_exits_clean(self):
        """A launch owns a canvas, draws the empty session, says so, and stands down.

        The viewport exists from startup, so a window with nothing loaded still has a
        real canvas widget that has to be released before the process leaves (section
        9.2).  Ruling R10 split what that proof rests on: an empty session is a *state*, so
        the pump is no longer stopped by a fake failure -- it stands down on its own idle
        budget, and the tab has to stay ready to draw the first real frame without anybody
        re-arming it.  CONTRACT.md 10.22 then closed the remaining gap, and both of its halves
        are gated here rather than reported: a launched empty session has to *draw* the frame it
        owes (settled as "presented", never as "refused"), and the picture it draws has to be
        requirement 4.3's gradient, which is read off the frame reply's own pixel rows.  The
        startup frame is now also the thing that carries requirement 1's sentence -- the hint is
        derived from the session state in that same reply -- so the gate reads the frame, the
        hint and an empty failure field together, which is what proves the hint was not bought by
        reporting a failure that no longer happens.

        Only the ask itself is reported instead of asserted: MainWindow attaches the canvas as
        the window comes up, so ``empty_debt`` may already read zero because the shell both asked
        and landed the frame, and that is the same outcome as a still open debt seen a tick
        earlier.  What is pinned outright is that between the two readings at least one ask
        happened, that the ask is bounded by ``FIRST_FRAME_ATTEMPTS``, that it closes without a
        failure word, and that the pump then goes quiet and stays quiet.  TestFirstFrameObligation's
        :meth:`test_an_empty_session_presents_the_gradient_then_stands_down` keeps the same rule
        without a GPU device; this is the version that runs against a real controller on a real
        window.  With the asset present the loaded child below goes through exactly that state on
        its way to a real frame (it shows the window before it loads anything), so CONTRACT.md
        section 10.8's ui budget is not spent on a second interpreter for the same evidence;
        without it that child is skipped and this one runs the probe on its own.
        """
        result = (self._loaded_probe() if _has_asset() else _child('canvas_empty'))
        out = result.stdout
        self.assert_clean(result, expect_canvas=_has_asset())
        self.assertIn("pump_visible True", out, out)
        self.assertIn("pump_after_idle False", out, out)
        self.assertIn("idle_after_idle True", out, out)
        self.assertEqual(_probe_value(out, "empty_error"), "none", out)
        self.assertEqual(_probe_value(out, "error_after_idle"), "none", out)
        self.assertEqual(_probe_value(out, "empty_note"),
                         status_text.NO_ASSET_HINT, out)
        # CONTRACT.md 10.22, on the launch that really owns a target: the child waits (bounded,
        # by FIRST_FRAME_ATTEMPTS) for the debt the shell opened to settle, so what follows is the
        # build's behaviour and not a race against the scheduler.  An empty session draws.
        self.assertEqual(_probe_value(out, "empty_word"), "presented", out)
        self.assertGreaterEqual(int(_probe_value(out, "empty_frames")), 1, out)
        self.assertGreaterEqual(int(_probe_value(out, "empty_presented")), 1, out)
        self.assertEqual(_probe_value(out, "empty_debt"), "0", out)
        self.assertEqual(_probe_value(out, "empty_asset"), "none", out)
        assert_gradient_rows(self, {
            "top_row_rgb": _parse_row(_probe_value(out, "empty_pixels_top")),
            "bottom_row_rgb": _parse_row(_probe_value(out, "empty_pixels_bottom")),
            "background_top": _parse_row(_probe_value(out, "empty_pixels_band_top")),
            "background_bottom": _parse_row(_probe_value(out, "empty_pixels_band_bottom")),
        }, "launched empty window")
        # "Then stops": no frame arrives after the halted pump, and the count the halt was read
        # at is the count a second later.  The frame itself is not in that pair, because it had
        # already landed -- the gate above owns it.
        self.assertEqual(_probe_value(out, "frames_after_idle_again"),
                         _probe_value(out, "frames_after_idle"), out)
        self.assertGreaterEqual(int(_probe_value(out, "frames_after_idle")),
                                int(_probe_value(out, "empty_frames")), out)
        # The same settled state read through the door this probe owns, after it mounted its own
        # target: asked, closed by a presentation, bounded, and not worded as a broken render.
        self.assertEqual(_probe_value(out, "target_settled"), "presented", out)
        self.assertIn("canvas attached", _probe_value(out, "target_reason"), out)
        self.assertGreaterEqual(int(_probe_value(out, "target_asks_total")), 1, out)
        self.assertLessEqual(int(_probe_value(out, "target_asks_before")),
                             FIRST_FRAME_ATTEMPTS, out)
        self.assertLessEqual(int(_probe_value(out, "target_asks_after")),
                             FIRST_FRAME_ATTEMPTS + 2, out)
        self.assertLessEqual(int(_probe_value(out, "target_asks_total")),
                             2 * FIRST_FRAME_ATTEMPTS + 2, out)
        self.assertGreaterEqual(int(_probe_value(out, "target_presented_total")), 1, out)
        self.assertEqual(_probe_value(out, "target_owed_after"), "0", out)
        self.assertEqual(_probe_value(out, "target_unmet"), "0", out)
        self.assertEqual(_probe_value(out, "target_error"), "none", out)
        self.assertEqual(_probe_value(out, "target_asset"), "none", out)
        self.assertEqual(_probe_value(out, "target_idle_note"),
                         status_text.NO_ASSET_HINT, out)
        assert_gradient_rows(self, {
            "top_row_rgb": _parse_row(_probe_value(out, "target_pixels_top")),
            "bottom_row_rgb": _parse_row(_probe_value(out, "target_pixels_bottom")),
            "background_top": _parse_row(_probe_value(out, "target_pixels_band_top")),
            "background_bottom": _parse_row(_probe_value(out, "target_pixels_band_bottom")),
        }, "launched empty session, probe target")
        self.assertIn("target_pump_after_idle False", out, out)
        self.assertEqual(_probe_value(out, "target_asks_quiet"), "0", out)

    @unittest.skipUnless(_has_asset(), "self test asset is not checked out")
    def test_canvas_with_real_asset_exits_clean(self):
        """The real session proof, in the one process that pays for a real frame.

        The first frame that reaches the widget costs 1.9 to 3.0 s here while every frame
        after it costs about 25 ms (measured, and measured again: a second session in the
        same process draws its first frame in 32 ms), so CONTRACT.md section 10.8's ui
        budget spends it once and asserts four things off the same launch: the empty
        session standing its pump down, the frame itself (elapsed milliseconds above zero,
        pixel evidence, an image that reached the widget, an overlay naming the channel
        and that frame time), the submenu entries switching the live renderer, and the
        canvas leaving the process cleanly instead of taking the interpreter down with it
        (the phase 2 exit code 139).
        """
        result = self._loaded_probe()
        self.assert_clean(result)
        self.assert_real_frames(result.stdout)
        self.assert_menu_switches(result.stdout)
        _print_load_evidence(result.stdout)

    @unittest.skipUnless(_has_asset(), "self test asset is not checked out")
    def test_closing_the_viewport_tab_releases_the_renderer_and_exits_clean(self):
        """The close-tab dispose gate, on the launch that really holds GPU memory.

        dev1's severe item 3: ``close_tab`` unmounted the dock and left the release to
        ``deleteLater``, so the viewport's section 9.2 chain (detach the canvas
        attachment, mark the target destroyed, dispose) never ran -- and the window's own
        teardown did know that order, which is how the gap stayed invisible for a phase.
        The in-process gate in ``tests/test_ui_docks.py`` pins the call order against a
        double; this one pins the only two things a double cannot show: that the live
        ``ViewerRenderer`` still reports no attached canvas target afterwards, and that
        the process still exits 0 instead of 139 (or the Windows fast fail code), which
        is the same hard-abort check the canvas lifetime gate above uses.
        """
        result = self._loaded_probe()
        out = result.stdout
        self.assert_clean(result)
        # The renderer the controller built is the object the tab had to release.
        self.assertNotIn("close_renderer NoneType", out, out)
        # This build presents bitmaps: the renderer never takes the canvas widget, so
        # ``frame_source`` is ``render_to_target`` and no external texture view is held
        # at any point.  The pair is pinned together on purpose -- if a later phase
        # starts attaching, this fails and the 139 abort risk has to be re-verified.
        self.assertIn("frame_source render_to_target", out, out)
        self.assertIn("close_attached_before False", out, out)
        self.assertIn("close_disposed_before False", out, out)
        self.assertIn("close_disposed_after True", out, out)
        self.assertIn("close_attached_after False", out, out)
        self.assertIn("close_released ViewerRenderer.detach_target,"
                      "ViewerRenderer.mark_target_destroyed", out, out)
        self.assertIn("close_canvas none", out, out)
        self.assertIn("close_cache_cleared True", out, out)
        self.assertIn("close_dispose_errors none", out, out)
        self.assertIn("close_close_errors none", out, out)
        # Reopening is what a person does next: a fresh, alive, drawing viewport.
        self.assertIn("reopen_is_new True", out, out)
        self.assertIn("reopen_kind ViewportTab", out, out)
        self.assertNotIn("reopen_canvas NoneType", out, out)
        self.assertGreaterEqual(int(_probe_value(out, "reopen_frames")), 1, out)
        # Same route as before the close, so the reopened tab is also unattached; the
        # proof it works is the frame count and the empty error field, not this flag.
        self.assertIn("reopen_attached False", out, out)
        self.assertIn("reopen_error none", out, out)
        self.assertNotIn("Traceback", out, out)

    def assert_menu_switches(self, out: str) -> None:
        """Every derived submenu entry exists as an action and really switches.

        Section 10.9: which groups answer is read from the child's live probe, never
        remembered here.  A group the controller offers has to produce menu entries and,
        for any entry that is not already current, a triggerable action.  After the
        trigger the menu either follows the controller or the refusal is reported -- what
        must never happen is a submenu that changes nothing and says nothing.
        """
        changed = []
        for key in _MENU_SOURCES:
            before = _probe_fields(out, "menu_%s" % key)
            self.assertIn("entries", before,
                          "the child reported no %s submenu: %s" % (key, out))
            count = int(before["entries"])
            if count == 0:
                self.assertIn(key, _probe_value(out, "unavailable").split(","),
                              "%s: no entries, so it must be reported unavailable (%r)"
                              % (key, before))
                continue
            checked_before = ([] if before["checked"] == "none"
                              else before["checked"].split(","))
            target = before["target"]
            if target == "none":
                self.assertEqual(len(checked_before), count,
                                 "%s: every entry checked and none to switch: %r"
                                 % (key, before))
                continue
            self.assertEqual(before["action"], "True",
                             "%s: the controller entry %r is not a menu action: %r"
                             % (key, target, before))
            after = _probe_fields(out, "after_%s" % key)
            checked_after = ([] if after.get("checked", "none") == "none"
                             else after["checked"].split(","))
            self.assertEqual(int(after["entries"]), count,
                             "%s: triggering %r changed the entry list: %r -> %r"
                             % (key, target, before, after))
            if key != "layers":
                self.assertEqual(len(checked_after), 1,
                                 "%s: a single value submenu must show one checked "
                                 "entry: %r" % (key, after))
            if checked_after == checked_before:
                self.assertNotEqual(_probe_value(out, "error_%s" % key), "none",
                                    "%s: triggering %r changed nothing and reported "
                                    "nothing: %r -> %r" % (key, target, checked_before,
                                                           checked_after))
            else:
                if key == "layers":
                    self.assertIn(target, checked_after,
                                  "%s: the menu must check what the controller turned "
                                  "on: %r" % (key, after))
                else:
                    self.assertEqual(checked_after, [target],
                                     "%s: the menu must check what the controller "
                                     "accepted: %r" % (key, after))
                changed.append(key)
        self.assertTrue(changed,
                        "no submenu entry actually switched the renderer: %s" % out)
        self.assertTrue(_probe_value(out, "switch_error").isascii(), out)
        self.assert_layers_multi(out)

    def assert_layers_multi(self, out: str) -> None:
        """The layers submenu keeps two entries checked at the same time.

        One accepted trigger cannot tell a checkable set from a radio group, so the child
        also drives a second entry the controller still reported off through the same menu
        action.  Either both show up checked and the menu still equals ``debug_state()``,
        or the controller refused and said so -- a silent second trigger is the failure
        this is written for.  Which names those are comes from the child's live probe.
        """
        first = _probe_fields(out, "layers_multi")
        self.assertTrue(first,
                        "the child reported no layers multi-select probe: %s" % out)
        if first.get("skip"):
            self.assertEqual(first["skip"], "no_second",
                             "the layers probe was skipped before it could switch: %r"
                             % first)
            self.assertGreater(int(first.get("count") or 0), 1,
                               "layers already carry more than one check, so nothing was "
                               "left to add: %r" % first)
            return
        self.assertEqual(first.get("action"), "True",
                         "the second layer %r is not a menu action: %r"
                         % (first.get("second"), first))
        after = _probe_fields(out, "layers_multi_after")
        self.assertTrue(after, "the second layer trigger was never reported: %s" % out)
        self.assertEqual(after.get("second"), first.get("second"),
                         "the layers probe reported two different entries: %r -> %r"
                         % (first, after))
        checked = ([] if after.get("checked", "none") == "none"
                   else after["checked"].split(","))
        self.assertEqual(after.get("equals_state"), "True",
                         "the layers menu drifted from the controller map: %r" % after)
        self.assertEqual(int(after.get("count") or 0), len(checked),
                         "the reported layers count must match its own checked list: %r"
                         % after)
        if first.get("second") in checked:
            self.assertGreater(len(checked), 1,
                               "a second accepted layer left only one check in the menu, "
                               "which is a radio group, not a set: %r" % after)
        else:
            self.assertNotEqual(_probe_value(out, "error_layers_multi"), "none",
                                "the second layer %r changed nothing and reported "
                                "nothing: %r" % (first.get("second"), after))
            self.assertGreaterEqual(len(checked), 1,
                                    "the refused second layer must leave the accepted one "
                                    "checked: %r" % after)

    def assert_real_frames(self, out: str) -> None:
        """Positive assertions on the frame the child actually drew."""
        # Section 5, on screen: the child loaded its asset while a canvas was mounted and
        # the window was visible, and the report below is the child's own.  This is the
        # visible half of the responsiveness evidence -- an on screen viewport whose decode
        # is somebody else's thread -- so the numbers the child prints are gated, not just
        # logged: a load that blocks the UI thread shows up here as zero ticks inside its
        # own window, and a load that quietly ran inline shows up as the wrong mode.
        self.assertEqual(_probe_value(out, "load_mode"), "async", out)
        self.assertEqual(_probe_value(out, "load_phase"), "ready", out)
        self.assertEqual(_probe_value(out, "load_worker"), "atreeviewer-load", out)
        self.assertGreater(float(_probe_value(out, "load_window_ms")), 0.0, out)
        # The same window on the clock the ticks were sampled with: without it the tick
        # count below has no denominator, and the worker's ``elapsed_ms`` is not one.
        self.assertGreater(float(_probe_value(out, "load_tick_window_ms")), 0.0, out)
        self.assertGreaterEqual(int(_probe_value(out, "load_polls")), 1, out)
        self.assertEqual(_probe_value(out, "load_rejections"), "0", out)
        self.assertLess(float(_probe_value(out, "load_start_ms")),
                        float(_probe_value(out, "load_window_ms")),
                        "open_path outlived the load it started: %s" % out)
        self.assertGreaterEqual(int(_probe_value(out, "load_ticks_inside"))
                                + int(_probe_value(out, "load_ticks_after")), 2, out)
        # At least one tick has to land *inside* the loading window: the requirement is that
        # the loop turns while the worker decodes, and a burst delivered afterwards is the
        # blocked behaviour this is written against.  The readiness poll guarantees the child
        # observes the finish at least one poll interval after the worker stamped it.
        self.assertGreaterEqual(int(_probe_value(out, "load_ticks_inside")), 1, out)
        # And they have to be separate callbacks, not one burst: this child's loop also
        # absorbs its first presented frame (``load_spin_ms`` above is that stall, not the
        # load), so what this leg carries is the control hand back -- ``load_start_ms`` --
        # while the spread keeps the timer proof honest.  The strictly timed claim, ticks
        # counted against a measured loading window, is TestAsyncLoad's to make.
        inside_ticks = int(_probe_value(out, "load_ticks_inside"))
        if inside_ticks > 1:
            self.assertGreater(float(_probe_value(out, "load_tick_spread_ms")), 0.0, out)
        # The visibility gate's positive half: a shown viewport with something to draw
        # is pumped, and the timer produces frames beyond the one forced draw.
        self.assertEqual(_probe_value(out, "pump_loaded"), "True", out)
        self.assertEqual(_probe_value(out, "idle_loaded"), "False", out)
        frames = int(_probe_value(out, "frames"))
        self.assertGreater(frames, 0, out)
        self.assertGreater(frames, 1,
                           "only the forced draw produced a frame, the pump did not: %s"
                           % out)
        self.assertEqual(_probe_value(out, "frame_error"), "none", out)
        self.assertGreater(float(_probe_value(out, "frame_ms")), 0.0, out)
        self.assertTrue(_probe_value(out, "frame_source"), out)
        # A route that feeds the widget, chosen without anything being refused.
        self.assertIn(_probe_value(out, "present_route"),
                      ("wgpu", "bitmap", "attach"), out)
        self.assertEqual(_probe_value(out, "present_note"), "none", out)
        self.assertGreaterEqual(int(_probe_value(out, "presented")), 1, out)
        shape = _probe_value(out, "presented_shape")
        self.assertNotEqual(shape, "none", out)
        dims = [int(part) for part in shape.split("x")]
        self.assertGreaterEqual(len(dims), 2, shape)
        self.assertTrue(all(part >= 2 for part in dims), shape)
        width, height = _probe_value(out, "size").split("x")
        self.assertGreaterEqual(int(width), 2, out)
        self.assertGreaterEqual(int(height), 2, out)
        self.assertNotEqual(int(_probe_value(out, "nodes")), 0, out)
        pixels = ast.literal_eval(_probe_value(out, "pixels"))
        self.assertTrue(_pixels_have_content(pixels),
                        "pixel block carries no evidence of a drawn frame: %r"
                        % sorted(pixels))
        # CONTRACT.md 10.22's other edge, on the same launch: the sentence that was correct while
        # the session was empty must not outlive the empty session.  ``loaded_asset`` is the
        # reply's own field, so the tab is being read against the state that changed -- the name
        # of the asset the frame below was drawn from -- rather than against a word the shell set
        # once and never took back.
        self.assertEqual(_probe_value(out, "loaded_note"), "none", out)
        self.assertEqual(_probe_value(out, "loaded_asset"),
                         os.path.basename(_ASSET), out)
        # The overlay reports the same frame the tab counted, and names the channel.
        channel = _probe_value(out, "channel")
        overlay = _probe_value(out, "overlay_text")
        self.assertIn(channel, overlay, overlay)
        self.assertAlmostEqual(float(_probe_value(out, "overlay_frame_ms")),
                               float(_probe_value(out, "frame_ms")), places=2)
        self.assertEqual(_probe_value(out, "overlay_idle"), "False", overlay)
        self.assertTrue(overlay.isascii(), overlay)
        self.assertTrue(_probe_value(out, "present_note").isascii(), out)


# ---------------------------------------------------------------------------
# process level exit codes
# ---------------------------------------------------------------------------

#: Sentinel --load value for the launch switch child: nothing by that name exists, and
#: the report the shell prints for it is the evidence the argument arrived.
_LOAD_SENTINEL = "forwarded_switch_probe.atree"


#: How the forwarded switch child decides it is done: it watches the ``--load`` it forwarded
#: reach a terminal phase and closes on the first event loop turn that reports one.  A fixed
#: wall clock window cannot carry this gate.  ``app.UNATTENDED_EXIT_MS`` is 350 ms, sized for a
#: launch that draws nothing, and since CONTRACT.md 10.22 a bare launch builds a device and
#: presents a frame before the asset arrives -- so the clock ended the run while the worker was
#: still decoding (measured standing alone with a 1200 ms window: ``load_phase running``,
#: ``graph_nodes 0`` -- the retired graph panel's count, which this gate printed before
#: ruling 10.36 replaced that tab with the outliner).  The product's documented auto exit
#: stays as the backstop at
#: ``app.AUTO_EXIT_MAX_MS`` (5000 ms; section 10.7 gives a GUI child 15 s), so the child still
#: closes itself with nobody nudging it, but the report is taken when the state the gate asks
#: about is true.  A load that settles -- the normal case -- closes sooner than any of those
#: windows, which is why this is not a costlier gate, only a deterministic one.
_SWITCH_CHILD_POLL_MS = 100
_SWITCH_CHILD_POLL_LIMIT = 45
_SWITCH_CHILD_EXIT_MS = str(app_module.AUTO_EXIT_MAX_MS)
#: :meth:`atreeviewer.ui.main_window.MainWindow` load phases that mean the worker is finished.
#: Anything else (``running``, or no phase yet) keeps the child waiting.
_SWITCH_CHILD_TERMINAL_PHASES = ("ready", "failed", "abandoned")


def child_launch_switches(asset: str) -> int:
    """Child body of the real launch: what ``python -m atreeviewer`` hands over.

    Runs dev4's module entry inside a fresh interpreter, with ``atreeviewer.app``'s
    window factory observed rather than replaced, so the numbers below are what the
    shell was asked for and what the widget actually became.  The report is taken on a
    real event loop turn -- never from the argument -- either when the forwarded
    ``--load`` reaches a terminal phase or when the documented unattended auto exit
    closes the window, whichever comes first; the poll count is printed so the parent can
    see the loop actually turned.
    """
    import atreeviewer.__main__ as entry_module

    real_make = app_module.make_window
    seen = {}

    def spy(controller, width=app_module.DEFAULT_WIDTH,
            height=app_module.DEFAULT_HEIGHT, title=app_module.APP_NAME,
            settings=None, restore_layout=True):
        seen["asked"] = (int(width), int(height))
        window = real_make(controller, width, height, title, settings)
        seen["made"] = (window.width(), window.height())
        closer = window.close
        state = {"polls": 0, "reported": False}

        def note_close():
            if state["reported"]:
                # The auto exit timer can still fire behind a poll close: the report is
                # the child's answer to this gate, so it is printed once.
                return closer()
            state["reported"] = True
            snap = window.snapshot()
            load = snap.get("load") or {}
            print("asked", seen.get("asked"))
            print("made", seen.get("made"))
            print("at_close", window.width(), window.height())
            print("load_mode", load.get("mode") or "none")
            print("load_phase", load.get("phase") or "none")
            print("load_error", (load.get("error") or "none")[:120])
            print("loaded_path", os.path.basename(str(snap.get("path") or "")) or "none")
            print("outline_rows", int((snap.get("outline") or {}).get("rows") or 0))
            print("settle_polls", state["polls"])
            sys.stdout.flush()
            return closer()

        def poll():
            state["polls"] += 1
            phase = str((window.snapshot().get("load") or {}).get("phase") or "none")
            if (phase in _SWITCH_CHILD_TERMINAL_PHASES
                    or state["polls"] >= _SWITCH_CHILD_POLL_LIMIT):
                note_close()
                return
            QTimer.singleShot(_SWITCH_CHILD_POLL_MS, poll)

        window.close = note_close
        QTimer.singleShot(_SWITCH_CHILD_POLL_MS, poll)
        return window

    app_module.make_window = spy
    argv = ["--width", "1024", "--height", "640",
            "--exit-after", _SWITCH_CHILD_EXIT_MS, "--load",
            asset or _LOAD_SENTINEL]
    code = entry_module.main(argv)
    print("entry_code", int(code))
    app_module.make_window = real_make
    return int(code)


_SIZE_SWITCH_CHILD = (
    "import sys\n"
    "import tests.test_ui_app as _child\n"
    "sys.exit(_child.child_launch_switches(sys.argv[1] if len(sys.argv) > 1 else ''))\n"
)

#: How often the instrumented exit child nudges its own event loop, so the report can say the
#: loop turned while the window was up rather than only that a wall clock advanced.
_EXIT_CHILD_TICK_MS = 25


def child_exit_session() -> int:
    """Child body of the environment-switch launch: the same start, timed from inside.

    The launch is still the one the contract describes: ``atreeviewer.__main__.main([])`` with
    no argument of its own and ``ATREEVIEWER_GUI_EXIT_AFTER_MS`` in the environment, so the
    precedence, the clamp and the close timer are the product's.  What the parent adds is a
    clock inside that process.  ``make_window`` is observed rather than replaced (the same seam
    :func:`child_launch_switches` uses) and ``_exit_after_ms`` is watched on its way through
    ``run_gui``, so the child reports the delay it was given, the delay the product decided on,
    and how long the window actually stayed on screen between being shown and being closed.

    It exists because the parent's stopwatch cannot answer the question the gate asks.  On a
    quiet schedule this box spends 0.50-0.54s on a literal launch that closes its window after
    1ms, and 2.80-4.45s on this child asked to keep it up for the 150ms that was requested -- the
    driver warm up blocks the event loop, so a close due at 150ms lands 2.0-3.6s later (measured
    ``open_ms`` 2043.9, 2301.9, 3613.1) -- and both of those sit above the 0.15s floor and far
    below the 8s ceiling.  A switch that was read and then thrown away therefore measures green
    on a wall clock, on any machine.  The child's own ``open_ms`` separates them, and it separates
    them without reference to machine speed: a Qt timer cannot fire before it is due, so a fast
    machine cannot satisfy the bound by being fast, and a busy one only pushes the close later.
    Measured on this same box saturated at a 55-75x witness stall, a 1ms request reported
    ``open_ms 21.6`` behind a 34.14s parent clock, and the real 150ms request reported
    ``open_ms 50376.2`` behind a 98.51s one -- the wall clock called both of them comfortably past
    the floor, including the launch that had almost no window at all, while the child's clock
    named the difference in both directions.
    """
    import atreeviewer.__main__ as entry_module
    from PySide6.QtCore import QTimer

    real_make = app_module.make_window
    real_after = app_module._exit_after_ms
    marks = {"requested": int(float(os.environ.get(app_module.EXIT_AFTER_ENV, "0") or 0))}
    ticks = [0]
    state = {"reported": False}

    def tick():
        ticks[0] += 1
        QTimer.singleShot(_EXIT_CHILD_TICK_MS, tick)

    def note_delay(args):
        value = int(real_after(args))
        marks["scheduled"] = value
        return value

    def report():
        if state["reported"]:
            return
        state["reported"] = True
        open_ms = ((time.perf_counter() - marks["shown"]) * 1000.0
                   if "shown" in marks else -1.0)
        print("requested_ms", marks.get("requested", 0))
        print("scheduled_ms", marks.get("scheduled", -1))
        print("shown", "shown" in marks)
        print("visible", bool(marks.get("visible")))
        print("open_ms", round(open_ms, 1))
        print("ticks", ticks[0])
        sys.stdout.flush()

    def spy(controller, width=app_module.DEFAULT_WIDTH,
            height=app_module.DEFAULT_HEIGHT, title=app_module.APP_NAME,
            settings=None, restore_layout=True):
        window = real_make(controller, width, height, title, settings)
        real_show = window.show
        real_close = window.close

        def timed_show(*args):
            marks.setdefault("shown", time.perf_counter())
            result = real_show(*args)
            marks["visible"] = bool(window.isVisible())
            QTimer.singleShot(_EXIT_CHILD_TICK_MS, tick)
            return result

        def timed_close(*args):
            report()
            return real_close(*args)

        window.show = timed_show
        window.close = timed_close
        return window

    app_module.make_window = spy
    app_module._exit_after_ms = note_delay
    try:
        code = int(entry_module.main([]) or 0)
    finally:
        app_module.make_window = real_make
        app_module._exit_after_ms = real_after
    print("entry_code", code)
    print(PROBE_MARKER)
    sys.stdout.flush()
    return code


_EXIT_CHILD = (
    "import sys\n"
    "import tests.test_ui_app as _child\n"
    "sys.exit(_child.child_exit_session())\n"
)


class TestChildCeilingBounds(unittest.TestCase):
    """The ceiling helper fed numbers on purpose, instead of met by coincidence.

    Every gate in :class:`TestProcessExitCodes` waits on a real child, so on a green run the
    arithmetic that decides *where* those gates sit never executes at all -- the branch only
    runs on the run that is already failing.  These cases cost microseconds and start no
    process, and they hold the property the child gates depend on: the exposure in this file is
    not a child that hangs (the reaper handles that), it is a written bound that quietly widens
    until nothing is left below the kill to notice.
    """

    def _measured_as(self, values, check):
        """Run ``check`` with :data:`CHILD_SECONDS_MEASURED` reading ``values``, then restore."""
        original = dict(CHILD_SECONDS_MEASURED)
        CHILD_SECONDS_MEASURED.update(values)
        try:
            return check()
        finally:
            CHILD_SECONDS_MEASURED.clear()
            CHILD_SECONDS_MEASURED.update(original)

    def test_a_re_cut_calibration_cannot_lift_a_ceiling_to_the_kill(self):
        """The phase 15 contended figures, put where an honest re-cut would put them.

        Raising the exit children from their stale 0.52/0.74/0.52 to the 4.17-4.26s they cost
        today takes every adaptive term past ``2.0 * written``, so the ceiling used to be the
        doubled written number -- 16s, 24s, 18s, and 24s for ``launch_switches``.  Only the
        kill is above that, and a bound with a one second margin under the kill is a bound
        nobody observes.
        """
        contended = {"exit_environment": 4.17, "app_flag": 4.17, "exit_bare": 4.26,
                     "launch_switches": 4.26, "canvas_loaded": 4.94}

        def check():
            for key, written in (("exit_environment", 8.0), ("exit_bare", 12.0),
                                 ("app_flag", 9.0), ("launch_switches", 12.0)):
                ceiling = _child_ceiling_s(key, written)
                self.assertGreaterEqual(ceiling, written,
                                        "%s lost its written bound: %.1fs < %.1fs"
                                        % (key, ceiling, written))
                self.assertLessEqual(ceiling, CHILD_HANG_ALLOWANCE_S,
                                     "%s may be lifted to %.1fs, past the 15 seconds section "
                                     "10.7 gives a GUI child" % (key, ceiling))
                self.assertLessEqual(ceiling + 5.0, CHILD_LIFETIME_S,
                                     "%s ceiling %.1fs leaves the kill at %.1fs less than 5s "
                                     "to be beaten by: a breach would be reported as a killed "
                                     "process" % (key, ceiling, CHILD_LIFETIME_S))
        self._measured_as(contended, check)

    def test_a_fast_machine_never_gets_to_tighten_a_written_bound(self):
        """The other half: the helper may only raise, and never below what is written.

        A ceiling is an upper bound, so a fast box is not a reason to squeeze one -- and the
        allowance added for the slow box must not become a cap that pulls a written 15s or 20s
        bound down.
        """
        tiny = dict((key, 0.01) for key in CHILD_SECONDS_MEASURED)

        def check():
            for key, written in (("exit_environment", 8.0), ("exit_bare", 12.0),
                                 ("app_flag", 9.0), ("launch_switches", 12.0)):
                self.assertEqual(_child_ceiling_s(key, written), written,
                                 "%s: a %.2fs measurement must not move the written %.1fs"
                                 % (key, 0.01, written))
            self.assertEqual(_child_ceiling_s("launch_switches", 20.0), 20.0,
                             "a written bound above the allowance stays in force")
        self._measured_as(tiny, check)

    def test_the_shipped_figures_leave_the_exit_gates_on_their_written_bounds(self):
        """Recorded, so nobody reads the adaptive term as protection that is not there.

        With the calibration as shipped, ``measured * CHILD_SLOWDOWN_NAMED`` is 3.12/4.44/3.12s
        for the three exit children -- under their written 8.0/12.0/9.0 -- so those gates are
        pure wall clock and the raise only fires for ``launch_switches``.
        """
        for key, written in (("exit_environment", 8.0), ("exit_bare", 12.0),
                             ("app_flag", 9.0)):
            self.assertEqual(_child_ceiling_s(key, written), written,
                             "%s: the shipped figure was expected to leave the written bound "
                             "in force" % key)
        self.assertGreater(_child_ceiling_s("launch_switches", 12.0), 12.0,
                           "launch_switches is the adaptive branch's only live subject; if "
                           "that stops being true, this class and the calibration comment "
                           "both need re-reading")


class TestProcessExitCodes(unittest.TestCase):
    """Every way an unattended launch is asked to end, proven in its own process.

    Three children, each with a guarantee nothing else carries: the environment
    switch, the command line flag, and the bare launch nobody configured.  A fourth
    loaded launch would cost three seconds of GPU warm up to repeat what the loaded
    canvas probe and these two already prove, so CONTRACT.md section 10.8's ui budget
    is spent on the assertions instead.
    """

    def test_environment_switch_closes_an_empty_window(self):
        """``ATREEVIEWER_GUI_EXIT_AFTER_MS`` alone has to end the event loop."""
        delay = "150"
        result = _child('exit_environment')
        elapsed = result.elapsed
        out = result.stdout
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", out)
        # Three claims read off the child's own clock, because none of them survives the
        # parent's stopwatch (see :func:`child_exit_session`): the delay that reached the code
        # arming the timer, the window being on screen, and the window staying there for as
        # long as was asked.  ``ticks`` is printed by the same report and deliberately not
        # gated: a close that arrives on a loop turn already proves the loop turned, and the
        # probe's own 25ms timer has no ordering promise against the close timer.
        self.assertEqual(_probe_value(out, "scheduled_ms"), delay,
                         "the environment asked for %sms and the shell scheduled %r: %s"
                         % (delay, _probe_value(out, "scheduled_ms"), out[-400:]))
        self.assertEqual(_probe_value(out, "shown"), "True",
                         "the launch ended without ever showing a window: %s" % out[-400:])
        self.assertEqual(_probe_value(out, "visible"), "True",
                         "the window was shown but never on screen: %s" % out[-400:])
        open_ms = _probe_value(out, "open_ms")
        self.assertTrue(open_ms.replace(".", "", 1).isdigit(),
                        "the child closed without reading its own clock: %r in %s"
                        % (open_ms, out[-400:]))
        self.assertGreaterEqual(float(open_ms), float(delay),
                                "the window was up %sms of the %sms the switch asked for: %s"
                                % (open_ms, delay, out[-400:]))
        # The stopwatch bounds stay, for the two things a stopwatch can carry: a switch that is
        # never applied leaves a child that has to be killed (CHILD_LIFETIME_S, and the ceiling
        # below is what names it), and a launch that dies on its way in -- a bad interpreter path,
        # an import that aborts -- comes back without the GUI work the floor asks for.  What a
        # stopwatch cannot do on this box is separate a 1ms window from a 150ms one: this same
        # child measured 0.50-0.54s asked to close after 1ms and 2.80-4.45s with the switch at
        # 150ms, both above the 0.15s floor and both inside the 8s ceiling, and a saturated run
        # moved the two up together (34.14s and 98.51s) without changing which is which.  The four
        # gates above are what the claim about the window rests on.
        self.assertLess(elapsed, _child_ceiling_s("exit_environment", 8.0),
                        _child_slow_message("exit_environment", elapsed, 8.0, out))
        self.assertGreaterEqual(elapsed, int(delay) / 1000.0,
                                "the process ended before the GUI could start: %.2fs, %s"
                                % (elapsed, out[-400:]))

    def test_bare_offscreen_launch_closes_itself(self):
        """Section 10.7: an unattended launch must terminate without being told.

        Nothing is requested here -- no ``--exit-after``, no environment value --
        which is exactly how dev4's subprocess test starts the app, and how it
        picked up a 120 second hang.  Under ``offscreen`` the unattended default has
        to apply, so the child leaves on its own with code 0 and well inside the
        15s ceiling section 10.7 gives a child process.  The empty environment value
        also neutralises anything the parent happens to export.
        """
        result = _child('exit_bare')
        elapsed = result.elapsed
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stdout)
        self.assertLess(elapsed, _child_ceiling_s("exit_bare", 12.0),
                        _child_slow_message("exit_bare", elapsed, 12.0, result.stdout))
        # What this bound carries, and what it does not.  A bare launch measures 2.9-4.2s on
        # this box and an interpreter that never reaches the GUI still takes 0.37-0.54s, so
        # 0.35s cannot show that UNATTENDED_EXIT_MS was the value used -- it shows that the
        # process ran the GUI path rather than aborting out of it.  The default itself is
        # pinned where its inputs are controllable, in
        # :meth:`TestAppSurface.test_exit_after_prefers_the_flag_then_the_environment`, and the
        # 10.7 hang this case exists for is bounded by the ceiling above.
        self.assertGreaterEqual(elapsed,
                                app_module.UNATTENDED_EXIT_MS / 1000.0,
                                "the process ended before the GUI could start: %.2fs, %s"
                                % (elapsed, result.stdout[-400:]))

    def test_the_app_module_flag_closes_the_process_itself(self):
        """``python -m atreeviewer.app --exit-after N`` is a real start and a real end.

        One child covers four rules at once, because CONTRACT.md section 10.8 pays for
        an interpreter rather than for an assertion: the app module is runnable as a
        process, ``--exit-after`` wins over an emptied environment, an unknown argument
        is reported and ignored instead of killing the launch, and the run ends well
        inside the clamp instead of waiting for the caller's timeout.
        """
        result = _child('app_flag')
        elapsed = result.elapsed
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stdout)
        self.assertNotIn("unrecognized arguments", result.stdout)
        self.assertIn("ignoring unknown arguments: --nonsense", result.stdout,
                      result.stdout[-400:])
        flag_ceiling = (app_module.AUTO_EXIT_MAX_MS / 1000.0) + 4.0
        self.assertLess(elapsed, _child_ceiling_s("app_flag", flag_ceiling),
                        _child_slow_message("app_flag", elapsed, flag_ceiling,
                                            result.stdout))
        # 0.15s is a floor on the process, not on the window: an interpreter that starts and
        # gives up takes 0.37-0.54s here, so this cannot separate --exit-after 150 from the
        # 350ms unattended default -- which is why the flag's own precedence, clamp and junk
        # handling are proved in :meth:`TestAppSurface.test_exit_after_prefers_the_flag_then_the_environment`,
        # where the inputs are controlled, and the window lifetime is proved with the child's
        # own clock in :meth:`test_environment_switch_closes_an_empty_window`.  What only this
        # child can say is that ``python -m atreeviewer.app --exit-after`` is a real start that
        # ends by itself, with the unknown argument reported and ignored.
        self.assertGreaterEqual(elapsed, 0.15,
                                "the process ended before the GUI could start")

    def test_module_entry_forwards_the_launch_switches_it_accepts(self):
        """What ``python -m atreeviewer`` hands to the shell, and what it still owes.

        dev4 owns ``atreeviewer/__main__.py``, so this runs in process rather than
        paying for a fourth child: the ``--load`` forwarding the self test asset needs
        is asserted outright, and a missing ``--exit-after`` stops with a BLOCKED line
        naming dev4 instead of passing quietly.  Either way the automated launch story
        stays honest: the module entry is the command a caller actually types.
        """
        import atreeviewer.__main__ as entry_module

        parser = entry_module.build_parser()
        args = parser.parse_args(["--load", "sample.atree"])
        self.assertEqual(args.load, "sample.atree")
        forwarded = []

        def fake_main(argv=None):
            forwarded.append(list(argv or []))
            return 0

        original_main = app_module.main
        original_run_gui = app_module.run_gui
        app_module.main = fake_main
        app_module.run_gui = fake_main
        try:
            self.assertEqual(entry_module.run_gui(args), 0)
        finally:
            app_module.main = original_main
            app_module.run_gui = original_run_gui
        self.assertEqual(len(forwarded), 1, forwarded)
        argv = forwarded[0]
        # dev4's launcher re-serialises what its own parser holds, and that parser
        # advertises --width/--height, so the shell is handed three switches rather than
        # one.  Forwarding the size is the correct half of the contract (gui_argv says so:
        # dropping it "made the entry point accept a window size it ignored"), so this
        # expectation follows the contract instead of the old behaviour.  That the names
        # arrive is only half of it: the case below proves they are honoured.
        self.assertIn("--load", argv, argv)
        self.assertEqual(argv[argv.index("--load") + 1], "sample.atree", argv)
        for switch in ("--width", "--height"):
            self.assertIn(switch, argv,
                          "%s is advertised by the module entry, so it has to reach "
                          "the shell: %r" % (switch, argv))
            value = argv[argv.index(switch) + 1]
            self.assertTrue(str(value).isdigit(),
                            "%s reached the shell as %r: the shell parses an int"
                            % (switch, value))
        self.assertEqual(len(argv), len(set(argv)),
                         "a switch is forwarded twice: %r" % argv)
        # The exit switch: accepted by the parser, and forwarded to dev3's argv.
        import contextlib
        import io as _io
        try:
            with contextlib.redirect_stderr(_io.StringIO()):
                exit_args = parser.parse_args(["--exit-after", "300"])
        except SystemExit as exc:
            _harness.skip_blocked(
                "dev4", "10.7",
                "python -m atreeviewer rejects --exit-after (argparse exit %s), so an "
                "automated launch through the module entry can only be bounded by %s"
                % (exc.code, app_module.EXIT_AFTER_ENV))
        forwarded = []
        app_module.main = fake_main
        app_module.run_gui = fake_main
        try:
            entry_module.run_gui(exit_args)
        finally:
            app_module.main = original_main
            app_module.run_gui = original_run_gui
        self.assertIn("--exit-after", forwarded[0] if forwarded else [],
                      "the parser took --exit-after but never forwarded it: %r"
                      % forwarded)

    def test_the_forwarded_switches_build_the_window_they_describe(self):
        """The in-process forwarding check above, in a real process with a real widget.

        Comparing argv lists cannot show that a size was honoured, so this reads the
        window the launch actually built: the module entry is given a non-default size
        (1024x640, neither the parser default nor 1280x800), and the assertions are on
        the shell's own report of the widget at close time.  The ``--load`` value is
        asserted through the same report: the asset it names is what the background load
        ended up adopting.  That claim cannot sit on a stopwatch, so the child waits for the
        load it forwarded to reach a terminal phase (see :data:`_SWITCH_CHILD_EXIT_MS`): a
        fixed window -- 350 ms, or the 1200 ms that replaced it in this phase -- ends on a
        still running worker on a cold or loaded box, which is a timing flake rather than a
        product finding.  The two assertions below are the consequence: the phase the report
        carries is terminal, and the poll count proves the event loop turned on its own before
        the close.
        """
        result = _child('launch_switches')
        out = result.stdout
        self.assertEqual(result.returncode, 0, out[-500:])
        self.assertNotIn("Traceback", out)
        asked = ast.literal_eval(_probe_value(out, "asked"))
        made = ast.literal_eval(_probe_value(out, "made"))
        at_close = [int(part) for part in _probe_value(out, "at_close").split()]
        self.assertEqual(list(asked), [1024, 640],
                         "--width/--height did not reach the shell: %r" % (asked,))
        self.assertEqual(list(made), [1024, 640],
                         "the window was not built at the forwarded size: %r" % (made,))
        self.assertEqual(at_close, [1024, 640],
                         "the window is not that size once shown: %r" % (at_close,))
        self.assertNotEqual(at_close, [DEFAULT_WIDTH, DEFAULT_HEIGHT],
                            "a default size cannot prove the switches were forwarded")
        self.assertEqual(_probe_value(out, "load_mode"), "async",
                         "the launch entry does not load in the background: %s" % out)
        polls = _probe_value(out, "settle_polls")
        self.assertTrue(polls.isdigit(),
                        "the child reported without a poll count, so the close was not taken "
                        "on a loop turn the probe watched: %r in %s" % (polls, out[-400:]))
        self.assertGreaterEqual(int(polls), 1,
                                "the child closed before its first poll: %s" % out[-400:])
        self.assertIn(_probe_value(out, "load_phase"),
                      _SWITCH_CHILD_TERMINAL_PHASES,
                      "the report was taken on a load that had not settled: %s" % out[-500:])
        if _has_asset():
            self.assertEqual(_probe_value(out, "load_phase"), "ready", out)
            self.assertEqual(_probe_value(out, "loaded_path"),
                             os.path.basename(_ASSET), out)
            self.assertNotEqual(_probe_value(out, "outline_rows"), "0",
                                "the forwarded --load left an empty outliner: %s" % out)
        else:  # pragma: no cover - the asset ships with the repository
            # Without an asset the value still has to reach the shell, and the shell
            # still has to report what it did with it.
            self.assertIn(_LOAD_SENTINEL, _probe_value(out, "load_error"), out)
        self.assertLess(result.elapsed, _child_ceiling_s("launch_switches", 12.0),
                        _child_slow_message("launch_switches", result.elapsed, 12.0,
                                            result.stdout))
        # Read that bound as 15.0s rather than the 24.0s the formula produced before
        # CHILD_HANG_ALLOWANCE_S: this is the one gate whose ceiling the adaptive branch
        # actually moves (the measured 4.26 x 6.0 saturates against 2 x 12.0), and 24.0s sits
        # one second under the reaper kill.  A launch of this child that took 20 seconds --
        # 4.5x the 4.59s it measures here -- passed, and only a child that never closed at all
        # reached the bound, as a killed process rather than as the named breach this helper is
        # written to print.

    def test_run_gui_reports_a_missing_controller_with_its_own_code(self):
        code = (
            "from atreeviewer import app\n"
            "sys.exit(app.run_gui(['--controller', 'no.such.Class']))\n"
        )
        result = _run_child(code)
        self.assertEqual(result.returncode, app_module.EXIT_NO_CONTROLLER,
                         result.stdout)
        self.assertIn("atreeviewer.app:", result.stdout)

    def test_main_forwards_to_run_gui(self):
        self.assertEqual(app_module.main(["--controller", "no.such.Class"]),
                         app_module.EXIT_NO_CONTROLLER)


#: Classes whose only cost is waiting for a child.  They run last, so the child
#: they read has already been working behind the rest of the suite.
LATE_CLASSES = ("TestCanvasLifetimeProbe",)


def _ordered_suite() -> unittest.TestSuite:
    """Alphabetical, except that the classes which wait on a child run last.

    The default loader puts the canvas probe third of eight, which makes the suite sit and watch a
    driver warm up that could have been running behind six other classes.  The reorder moves that
    wait off the critical path and touches no assertion: same fixture, same child, same measured
    lifetime, and the timing report still names the class that owns the wait.
    """
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    groups = []
    for index, group in enumerate(suite):
        tests = list(group)
        name = type(tests[0]).__name__ if tests else ""
        groups.append((1 if name in LATE_CLASSES else 0, index, group))
    return unittest.TestSuite([group for _late, _at, group in
                               sorted(groups, key=lambda item: (item[0], item[1]))])


def main() -> int:
    start = time.perf_counter()
    _start_shared_children()
    suite = _ordered_suite()
    runner = unittest.TextTestRunner(verbosity=VERBOSITY,
                                     resultclass=_TimedResult)
    result = runner.run(suite)
    elapsed = time.perf_counter() - start
    _flush_deletes()
    leaked = _live_tops()
    _print_timing(result, elapsed, leaked)
    return _exit_code(result, elapsed, leaked)


#: Set to 2 for a normal run, 1 when only the timing summary matters.
VERBOSITY = 2
#: The deterministic half of this suite's ceiling, in seconds: the in process tests plus the
#: children that never touch a GPU.  CONTRACT.md section 10.8 pays the two UI suites 11 s of the
#: 45 s default run (the d1c86f9 re-cut, restated in 10.26 and binding since: core 4 s,
#: render 4 s, ui 11 s, cli 20 s, static 3 s, steps 3 s; requirement 8.2's ceiling for the whole
#: default run is 60 s).  ``test_ui_docks`` held itself to 3.8 s of that -- the figure phase 12
#: re-cut from its own 40 run distribution -- which left 7.2 s here.  Ruling 10.36's outliner
#: and camera flight cases take that file to 190 tests and a 4.6 s ceiling of its own, which
#: leaves 6.4 s here, and the honest reading of the number below is that it can exceed that
#: share: ``TIME_BUDGET_S`` plus a fully spent
#: :data:`GPU_CHILD_ALLOWANCE_S` is 9.00 s.  The gap is not a licence.  It is paid for by the two
#: module wall clocks also carrying interpreter start and the PySide6 import, which the child
#: figures below do not count, and it is only reachable on a box whose canvas child ran 2.5 s
#: over a bare launch; the runs on the record page put the whole ui group at 9.41 s of its 11 s
#: slice with this suite at 6.5-7.2 s, and the 10.36 delivery re-measures it at 9.58 s (5.55 s
#: here plus 4.03 s for the docks file) with this suite at 7.15 s.  A run that needs the
#: allowance *and* the base is a run that has to say so, the way :func:`_print_timing` already
#: prints both halves.
#: The phase 7 delivery measured 11.54 s + 3.48 s = 15.01 s on merged main, which is what the
#: retired 16 s slice was cut against.
TIME_BUDGET_S = 6.5
#: The one component of this suite's cost that is not stable: the loaded child waits for the
#: driver's first presenting frame, measured at 1.9 to 3.0 s on this machine.  Instead of
#: writing a number like 3.5 s into the ceiling, the budget grows by exactly the extra time
#: that child measured over the child that never mounted a canvas, so a fast machine gets the
#: base ceiling and a slow driver is not punished for being slow.  It is still capped, because
#: a budget that adapts without limit is not a budget.
GPU_CHILD_ALLOWANCE_S = 2.5
#: Live top level widgets after the suite; every window here has an owner.
WIDGET_BUDGET = 0


def _child_gpu_tail() -> float:
    """Measured extra lifetime of the canvas child over the bare launch, in seconds.

    Both children pay for an interpreter, Qt and the same imports; the difference between
    them is the canvas and the frames, which is precisely the variance this allowance is for.
    A child that has not run yet (or a machine with no asset) contributes nothing, so the
    ceiling stays at the base rather than silently widening.
    """
    loaded = _CHILD_SLOTS.get("canvas_loaded") or _CHILD_SLOTS.get("canvas_empty")
    bare = _CHILD_SLOTS.get("exit_bare")
    if loaded is None or bare is None:
        return 0.0
    if not (loaded.get("done") and bare.get("done")):
        return 0.0
    return max(0.0, float(loaded["elapsed"]) - float(bare["elapsed"]))


def _time_budget_s() -> float:
    """This run's ceiling: the base plus the measured, capped driver allowance."""
    return TIME_BUDGET_S + min(GPU_CHILD_ALLOWANCE_S, _child_gpu_tail())


class _TimedResult(unittest.TextTestResult):
    """Per test wall clock, so the suite can prove it fits the time budget."""

    def startTest(self, test):
        self._timings = getattr(self, "_timings", [])
        self._started = time.perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        name = getattr(test, "_testMethodName", "setUpClass")
        self._timings.append(
            ((time.perf_counter() - self._started) * 1000.0,
             "{0}.{1}".format(test.__class__.__name__, name)))
        super().stopTest(test)


def _print_timing(result, elapsed: float, leaked: int) -> None:
    timings = getattr(result, "_timings", []) or []
    total = sum(ms for ms, _ in timings)
    budget = _time_budget_s()
    tail = _child_gpu_tail()
    print("\napp tests finished in {0:.2f} s (budget {1:.2f} s = base {2:.1f} s"
          " + measured canvas child tail {3:.2f} s of {4:.1f} s)".format(
              elapsed, budget, TIME_BUDGET_S,
              min(GPU_CHILD_ALLOWANCE_S, tail), GPU_CHILD_ALLOWANCE_S))
    print("tests run: {0}  failures: {1}  errors: {2}  skipped: {3}".format(
        result.testsRun, len(result.failures), len(result.errors),
        len(result.skipped)))
    print("timed body: {0:.0f} ms over {1} tests, process {2:.0f} ms, "
          "live widgets {3} (budget {4})".format(
              total, len(timings), elapsed * 1000.0, leaked, WIDGET_BUDGET))
    for ms, name in sorted(timings, reverse=True)[:8]:
        print("  slowest  {0:8.1f} ms  {1}".format(ms, name))
    by_class = {}
    for ms, name in timings:
        key = name.split(".")[0]
        by_class[key] = by_class.get(key, 0.0) + ms
    for name, ms in sorted(by_class.items(), key=lambda kv: -kv[1]):
        print("  class    {0:8.1f} ms  {1}".format(ms, name))


def _exit_code(result, elapsed: float, leaked: int) -> int:
    if elapsed >= _time_budget_s():
        print("FAIL: over the time budget")
        return 1
    if leaked > WIDGET_BUDGET:
        print("FAIL: {0} top level widgets outlived their fixture: {1}".format(
            leaked, _live_top_names() or "unnamed"))
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
