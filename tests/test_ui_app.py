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

from PySide6.QtCore import QEvent, QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from atreeviewer import app as app_module  # noqa: E402
from atreeviewer.ui.facade import (  # noqa: E402
    REPRESENTATION_KEYS, ControllerBridge, FakeController, assets_dir,
    boundary_shape_note, controller_target, default_representation, facade_value,
    missing_representation_keys, representation_items, representation_space,
    reset_boundary_shape_note, satisfies_facade,
)
from atreeviewer.ui.main_window import DEFAULT_HEIGHT, DEFAULT_WIDTH  # noqa: E402
from atreeviewer.ui.viewport_tab import ViewportTab  # noqa: E402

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
        text = (text or "") + chr(10) + "CHILD TIMEOUT: the child did not close itself"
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


def _register_children() -> None:
    """Declare the launches this suite needs, once, against the real entry points."""
    if _CHILD_LAUNCHES:
        return
    _register_child("exit_environment", [sys.executable, "-m", "atreeviewer"],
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


def _probe_fields(stdout: str, key: str) -> dict:
    """Parse a ``key name=value name=value`` probe line into a dict."""
    fields = {}
    for token in _probe_value(stdout, key).split():
        name, sep, value = token.partition("=")
        if sep:
            fields[name] = value
    return fields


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
    "color": (("color_modes", "vertex_color_modes"),
              ("color_mode", "vertex_color_mode")),
    "layers": (("debug_layers_offered", "debug_layers"), ()),
}
_MENU_ATTRS = {"channel": "channel_menu", "backend": "backend_menu",
               "color": "color_menu", "layers": "layers_menu"}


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
        window = app_module.make_window(facade, restore_layout=False)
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

    def test_shutdown_is_idempotent_and_tolerates_missing_parts(self):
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
        snap = info["window"].snapshot()
        self.assertEqual(snap["path"].replace("\\", "/"), _ASSET.replace("\\", "/"))
        self.assertGreater(len(snap["render_items"]), 0, snap["status"])
        self.assertTrue(snap["selected_nodes"], snap["status"])
        graph = self.window.hierarchy_tab()
        self.assertIsNotNone(graph)
        self.assertGreater(graph.graph.node_count(), 1)
        self.assertEqual(self.window.last_error(), "")
        self.assertEqual(info["error"], "")
        self.assertEqual(snap["viewport"]["items"], len(snap["render_items"]))
        self.assertGreaterEqual(snap["viewport"]["items"], 1)

    def test_bad_path_is_reported_and_the_window_still_works(self):
        info = self.launch(["--load", "Z:/missing.atree"])
        error = info["window"].last_error().replace("\\", "/")
        self.assertIn("missing.atree", error)
        self.assertEqual(info["window"].snapshot()["path"], "")
        self.assertFalse(self.window.is_disposed())
        # A failed load must not poison the session: a good path still works.
        self.window.open_path(_ASSET)
        self.assertEqual(self.window.snapshot()["path"].replace("\\", "/"),
                         _ASSET.replace("\\", "/"))

    def test_multi_selection_accumulates_independent_representations(self):
        """CONTRACT 5 plus 10.1: one RenderItem per node, dicts inside the UI.

        Section 10.1 freezes the boundary shape dev4 owns: a dict carrying
        :data:`REPRESENTATION_KEYS`.  The phase 2 run broke with
        ``'tuple' object has no attribute 'get'`` far from where the shape changed, so
        this case proves three things at once: the picker only ever handles dicts, the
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
            # picker must never see the sequence form, whatever the boundary does.
            rep = default_representation(window.controller, node)
            self.assertIsInstance(
                rep, dict,
                "the facade handed %r to the picker, which calls .get on it"
                % type(rep).__name__)
            chosen.append((node, int(rep.get("cluster", -1)),
                           str(rep.get("kind", ""))))
        self.assertGreaterEqual(len(chosen), 2, chosen)
        pairs = [(node, cluster) for node, cluster, _ in chosen]
        distinct = [index for index in range(1, len(pairs))
                    if pairs[index] != pairs[index - 1]]
        picked = [chosen[0][0]]
        for index in distinct[:1]:
            picked.append(chosen[index][0])
        if len(picked) < 2:
            picked = [node for node, _cluster, _kind in chosen[:2]]
        window.set_selected_nodes(picked)
        _pump(4)
        items = window.viewport_tab().render_items()
        self.assertEqual([int(item[0]) for item in items], picked, items)
        self.assertTrue(all(len(item) == 3 for item in items), items)
        # Independent representations, not one pair repeated: the (node, cluster)
        # triples are exactly what the boundary dicts said for those nodes.
        expected = [(node, cluster) for node, cluster in pairs if node in picked]
        self.assertEqual([(int(item[0]), int(item[1])) for item in items],
                         expected, items)
        self.assertEqual([str(item[2]) for item in items],
                         [kind for node, _cluster, kind in chosen if node in picked],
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
            for node, _cluster, _kind in chosen:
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
        window = app_module.make_window(broken, restore_layout=False)
        try:
            window.set_selected_nodes(nodes[:2])
            _pump(3)
            note = boundary_shape_note()
            self.assertIn("CONTRACT 10.1", note, window.snapshot().get("boundary"))
            self.assertIn("tuple", note, note)
            # Reported, and still usable: no exception escaped the selection path, and
            # the reason reaches the user rather than staying inside the widget.
            self.assertFalse(window.is_disposed())
            reported = [line for line in window.status_messages()
                        if "CONTRACT 10.1" in line]
            self.assertTrue(reported, window.status_messages())
            self.assertTrue(reported[0].isascii(), reported[0])
            # No fabricated representation: an unusable boundary leaves the viewport
            # empty, it does not hand the renderer a guess.
            self.assertEqual(window.viewport_tab().render_items(), [],
                             window.viewport_tab().snapshot())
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
            if current:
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
        target = next((name for name in names if name != current), names[0])
        action = next((item for item in menu.actions()
                       if str(item.text()) == target), None)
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
            if current:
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
        else:
            self.assertTrue(refreshed.get(target),
                            "%s: menu must check %r after the controller accepted it"
                            % (key, target))

    @staticmethod
    def _controller_value(session, key):
        """Current value of one submenu, read live and either way round (10.2)."""
        _names, probes = _MENU_SOURCES[key]
        if key == "layers":
            for probe in ("debug_state", "debug_layers_state", "debug_layers"):
                value = getattr(session, probe, None)
                if callable(value):
                    try:
                        value = value()
                    except Exception:
                        continue
                if isinstance(value, dict):
                    return dict(value)
            return {}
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
        self.refuse = ""

    def set_bitmap(self, array):
        if self.refuse:
            raise RuntimeError(self.refuse)
        shape = tuple(getattr(array, "shape", ()))
        if len(shape) < 2 or str(getattr(array, "dtype", "")) != "uint8":
            raise RuntimeError("set_bitmap wants a uint8 image")
        self.bitmaps.append(shape)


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
    parent uses, and because CONTRACT.md section 10.8 gives the UI suites 10 s: what
    costs is the first frame that really reaches the widget (measured here: interpreter,
    imports and window 0.23 s, that frame 1.9 to 3.0 s, about 25 ms for every frame after,
    and a further session in the same process only 32 ms), so the suite pays it exactly
    once, in this process, for the lifetime proof, the frame proof, the empty session
    proof and the renderer switch proof together.

    The window is shown before anything is loaded, which is also the order a launch
    happens in: the lines printed at that point are the empty session gate (a window with
    nothing to draw has to stand its pump down instead of asking the GPU for work), and
    the frames below come from ``ViewportTab.step``, the forced door that ignores the
    visibility gate, plus the timer ticks that follow it.
    """
    qt = app_module.create_application([])
    facade, error = app_module.build_controller()
    if facade is None:
        print("no controller", error)
        return app_module.EXIT_NO_CONTROLLER
    window = app_module.make_window(facade, 640, 480, restore_layout=False)
    tab = window.viewport_tab()
    print("viewport_tab", tab is not None)
    window.show()
    _settle_pump(qt, 90.0)
    print("visible", window.isVisible())
    print("tab_visible", bool(tab and tab.isVisible()))
    print("pump_visible", bool(tab and tab.pump_active()))
    print("pump_idle", bool(tab and tab.is_idle()))
    print("empty_frames", -1 if tab is None else int(tab.frame_count()))
    canvas = tab.ensure_render_canvas() if tab is not None else None
    print("canvas_widget", canvas is not None)
    print("canvas_type", type(canvas).__name__)
    print("parented", canvas is not None and canvas.parentWidget() is not None)
    if asset and tab is not None:
        window.open_path(asset)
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
        print("pixels", _clean_pixels(snap["pixels"]))
        print("camera_path", tab.camera_path() or "none")
        print("channel", tab.channel())
        print("overlay_text", snap["overlay"]["text"].replace("\n", " | "))
        print("overlay_frame_ms", snap["overlay"]["frame_ms"])
        print("overlay_idle", snap["overlay"]["idle"])
        _child_menu_evidence(window, tab, qt)
    print("tops_before", len(qt.topLevelWidgets()))
    print("disposed_before", window.is_disposed())
    app_module.shutdown(window, facade)
    print("tops_after", len(qt.topLevelWidgets()))
    print("canvas_released", tab is None or tab.canvas() is None)
    print("probe_ok")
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
    for key in _MENU_SOURCES:
        entries = dict(before.get(key) or {})
        menu = getattr(window, _MENU_ATTRS[key], None)
        checked_before = sorted(name for name, on in entries.items() if on)
        target = next((name for name in sorted(entries) if not entries[name]), "")
        action = None
        if menu is not None and target:
            action = next((item for item in menu.actions()
                           if str(item.text()) == target), None)
        print("menu_%s entries=%i target=%s action=%s checked=%s"
              % (key, len(entries), target or "none", action is not None,
                 ",".join(checked_before) or "none"))
        if action is not None:
            action.trigger()
    for _ in range(3):
        qt.processEvents()
    window.refresh_render_menu()
    after = window.render_menu_state()
    for key in _MENU_SOURCES:
        entries = dict(after.get(key) or {})
        checked = sorted(name for name, on in entries.items() if on)
        print("after_%s entries=%i checked=%s"
              % (key, len(entries), ",".join(checked) or "none"))
    print("switch_error", (tab.switch_error() or "none").replace("\n", " ")[:200])
    print("unavailable",
          ",".join(sorted((before.get("unavailable") or {}))) or "none")


_CANVAS_PROBE = (
    "import sys\n"
    "import tests.test_ui_app as _child\n"
    "sys.exit(_child.child_loaded_session(sys.argv[1] if len(sys.argv) > 1 else ''))\n"
)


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
        self.assertIn("probe_ok", out)
        self.assertIn("disposed_before False", out)
        self.assertIn("canvas_released True", out)
        # A shown window is what the pump gate reads, and the viewport really is on
        # screen for it: an empty session owns no frame source, so its pump has to be
        # stopped again (asserted below), while a loaded one has to be running.
        self.assertIn("visible True", out, out)
        self.assertIn("tab_visible True", out, out)
        self.assertIn("pump_", out)
        self.assertNotIn("Traceback", out)
        self.assertNotIn("Segmentation", out)
        if expect_canvas:
            self.assertIn("canvas_widget True", out, out)
            self.assertIn("parented True", out, out)
            self.assertNotIn("canvas_type NoneType", out)
        before = _probe_value(out, "tops_before")
        after = _probe_value(out, "tops_after")
        self.assertTrue(before and after, out)
        self.assertLess(int(after), int(before))

    @classmethod
    def _loaded_probe(cls):
        """One loaded child per run: it is the only thing that pays for a real frame.

        ``_child`` memoises by key, so both tests below read the same process and the
        driver warm up is billed once whoever gets there first.
        """
        return _child('canvas_loaded')

    def test_offscreen_launch_with_canvas_exits_clean(self):
        """An empty session owns a canvas and burns no frame budget on it.

        The viewport exists from startup, so a window with nothing loaded still has a
        real canvas widget that has to be released before the process leaves (section
        9.2), and once the pump finds no frame to produce it has to stand down: an idle
        empty window must not keep asking the GPU for work.  With the asset present the
        loaded child below goes through exactly that state on its way to a real frame
        (it shows the window before it loads anything), so CONTRACT.md section 10.8's ui
        budget is not spent on a second interpreter for the same evidence; without it
        that child is skipped and this one runs the probe on its own.
        """
        result = (self._loaded_probe() if _has_asset() else _child('canvas_empty'))
        out = result.stdout
        self.assert_clean(result, expect_canvas=_has_asset())
        self.assertIn("pump_visible False", out, out)
        self.assertIn("pump_idle True", out, out)
        self.assertEqual(_probe_value(out, "empty_frames"), "0", out)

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
                self.assertNotEqual(_probe_value(out, "switch_error"), "none",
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

    def assert_real_frames(self, out: str) -> None:
        """Positive assertions on the frame the child actually drew."""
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
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stdout)
        # The window really was up for roughly the requested delay: an ignored
        # switch shows up as a 15s timeout, a switch read as microseconds as a child
        # that leaves before the window is built.
        self.assertLess(elapsed, 8.0,
                        "environment switch took %.1fs: %s" % (elapsed,
                                                               result.stdout[-400:]))
        self.assertGreaterEqual(elapsed, int(delay) / 1000.0,
                                "the child left before its %sms window could exist"
                                % int(delay))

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
        self.assertLess(elapsed, 12.0,
                        "bare offscreen launch took %.1fs, it must self-close"
                        % elapsed)
        # The default is the documented one, not an accident of timing.
        self.assertGreaterEqual(elapsed,
                                app_module.UNATTENDED_EXIT_MS / 1000.0,
                                "the unattended default did not apply: %.2fs, %s"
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
        self.assertLess(elapsed, (app_module.AUTO_EXIT_MAX_MS / 1000.0) + 4.0,
                        "launch with --exit-after took %.1fs, the flag did not close "
                        "it: %s" % (elapsed, result.stdout[-400:]))
        self.assertGreaterEqual(elapsed, 0.15,
                                "the child ended before its 150ms window existed")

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
        self.assertEqual(forwarded, [["--load", "sample.atree"]],
                         "the module entry reached the shell with: %r" % forwarded)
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
#: Hard ceiling for this process, in seconds.  Child interpreters are included.
#: CONTRACT.md section 10.8 gives the two UI suites 10 s of the 45 s default run.
#: ``test_ui_docks`` holds itself to 3.5 s of that and this suite to 6.5 s: the
#: measured 4.2 s plus the whole spread of the driver warm up the loaded child waits
#: on, which is 1.9 to 3.0 s for the first presenting frame on this machine.
TIME_BUDGET_S = 6.5
#: Live top level widgets after the suite; every window here has an owner.
WIDGET_BUDGET = 0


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
    print("\napp tests finished in {0:.2f} s (budget {1:.1f} s)".format(
        elapsed, TIME_BUDGET_S))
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
    if elapsed >= TIME_BUDGET_S:
        print("FAIL: over the time budget")
        return 1
    if leaked > WIDGET_BUDGET:
        print("FAIL: {0} top level widgets outlived their fixture: {1}".format(
            leaked, _live_top_names() or "unnamed"))
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
