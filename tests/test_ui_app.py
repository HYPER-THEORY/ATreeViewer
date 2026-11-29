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
* ``python -m atreeviewer`` returns 0 for an empty window and for the real
  ``.atree`` asset.

Child processes are what make the exit-code assertions honest, so they are kept
few (each costs well under a second) and bounded by the timing report at the end.
"""

from __future__ import annotations

import ast
import inspect
import os
import subprocess
import sys
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from PySide6.QtCore import QEvent, QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from atreeviewer import app as app_module  # noqa: E402
from atreeviewer.ui.facade import (  # noqa: E402
    ControllerBridge, FakeController, assets_dir,
)
from atreeviewer.ui.main_window import DEFAULT_HEIGHT, DEFAULT_WIDTH  # noqa: E402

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
                timeout: float = 45.0) -> subprocess.CompletedProcess:
    """Run ``python -m atreeviewer`` the way dev4's launcher is meant to work."""
    return _spawn([sys.executable, "-m", "atreeviewer"] + list(args), env,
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


def _app() -> QApplication:
    return app_module.create_application([])


def _live_tops() -> int:
    instance = QApplication.instance()
    if instance is None:
        return 0
    return len(instance.topLevelWidgets())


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
        parser = app_module.build_parser()
        previous = os.environ.get(app_module.EXIT_AFTER_ENV)
        try:
            os.environ[app_module.EXIT_AFTER_ENV] = "400"
            self.assertEqual(
                app_module._exit_after_ms(parser.parse_args([])), 400)
            self.assertEqual(
                app_module._exit_after_ms(parser.parse_args(
                    ["--exit-after", "60"])), 60)
            for junk in ("", "abc", "0", "-5"):
                os.environ[app_module.EXIT_AFTER_ENV] = junk
                self.assertEqual(
                    app_module._exit_after_ms(parser.parse_args([])), 0,
                    "environment value %r must not schedule a close" % junk)
        finally:
            os.environ.pop(app_module.EXIT_AFTER_ENV, None)
            if previous is not None:
                os.environ[app_module.EXIT_AFTER_ENV] = previous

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
        facade, error = app_module.build_controller()
        self.addCleanup(self._dispose, facade)
        self.assertEqual(error, "")
        self.assertIsNotNone(facade)
        self.assertNotIsInstance(facade, FakeController)
        self.assertEqual(type(facade.target).__name__, "HeadlessController")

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
            self.assertIsInstance(window.controller.target, _StubController)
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
        code = (
            "from atreeviewer import app\n"
            "info = app.launch_once(['--width', '700', '--cli'])\n"
            "print('size', info['window'].size().width())\n"
            "app.shutdown(info['window'], info['controller'])\n"
        )
        result = _run_child(code)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("size 700", result.stdout)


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
        """CONTRACT.md section 5: one RenderItem per node, each with its own rep."""
        info = self.launch(["--load", _ASSET])
        nodes = info["window"].controller.node_ids()
        self.assertGreaterEqual(len(nodes), 3, nodes)
        # Two nodes whose defaults differ, so the accumulation is observable.
        chosen = []
        for node in nodes[:12]:
            rep = info["window"].controller.default_representation(node)
            if rep is not None:
                chosen.append((int(node), rep.get("cluster")))
        self.assertGreaterEqual(len(chosen), 2, chosen)
        picked = [node for node, _ in chosen[:2]]
        info["window"].set_selected_nodes(picked)
        _pump(4)
        items = info["window"].viewport_tab().render_items()
        self.assertEqual([int(item[0]) for item in items], picked, items)
        self.assertTrue(all(len(item) == 3 for item in items), items)

    def test_render_menu_reflects_controller_capabilities(self):
        info = self.launch(["--load", _ASSET])
        state = info["window"].render_menu_state()
        tab = self.window.viewport_tab()
        self.assertIsInstance(state["channel"], dict)
        self.assertTrue(state["channel"], state)
        self.assertEqual(
            [name for name, on in state["channel"].items() if on],
            [tab.channel()])
        for key in ("backend", "color", "layers", "idle_stop"):
            self.assertIn(key, state)
        # The controller offers no voxel backend, color mode or debug layer
        # accessor yet, so those submenus must be reported empty rather than
        # filled with names the UI invented.
        self.assertEqual(state["backend"], {}, state)
        self.assertEqual(state["color"], {}, state)
        self.assertEqual(state["layers"], {}, state)
        self.assertTrue(state["idle_stop"])

    def test_canvas_survives_a_real_frame_attempt(self):
        """The known dev4 camera gap must surface as a message, never a crash."""
        info = self.launch(["--load", _ASSET])
        tab = info["window"].viewport_tab()
        canvas = tab.ensure_render_canvas()
        _pump(4)
        self.assertIsNotNone(canvas, tab.canvas_error())
        tab.step(1)
        error = tab.canvas_error()
        if error:
            self.assertIn("render failed", error)
            self.assertTrue(error.isascii())


# ---------------------------------------------------------------------------
# canvas lifetime (CONTRACT.md section 9.2), probe turned into a real test
# ---------------------------------------------------------------------------

_CANVAS_PROBE = """
import os, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from atreeviewer import app

qt = app.create_application([])
facade, error = app.build_controller()
if facade is None:
    print("no controller", error)
    sys.exit(3)
window = app.make_window(facade, 640, 480, restore_layout=False)
asset = sys.argv[1] if len(sys.argv) > 1 else ""
if asset:
    window.open_path(asset)
tab = window.viewport_tab()
print("viewport_tab", tab is not None)
canvas = tab.ensure_render_canvas() if tab is not None else None
for _ in range(4):
    qt.processEvents()
print("canvas_widget", canvas is not None)
print("canvas_type", type(canvas).__name__)
print("parented", canvas is not None and canvas.parentWidget() is not None)
print("tops_before", len(qt.topLevelWidgets()))
print("disposed_before", window.is_disposed())
app.shutdown(window, facade)
print("tops_after", len(qt.topLevelWidgets()))
print("canvas_released", tab is None or tab.canvas() is None)
print("probe_ok")
"""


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

    def test_offscreen_launch_with_canvas_exits_clean(self):
        # The viewport exists from startup, so an empty window still owns a real
        # canvas widget that has to be released before the process leaves.
        self.assert_clean(_run_child(_CANVAS_PROBE),
                          expect_canvas=_has_asset())

    @unittest.skipUnless(_has_asset(), "self test asset is not checked out")
    def test_canvas_with_real_asset_exits_clean(self):
        code = "sys.argv = ['probe', %r]\n" % _ASSET + _CANVAS_PROBE
        self.assert_clean(_run_child(code))


# ---------------------------------------------------------------------------
# process level exit codes
# ---------------------------------------------------------------------------

class TestProcessExitCodes(unittest.TestCase):

    def test_module_entry_opens_an_empty_window_and_exits_zero(self):
        result = _run_module([], env={app_module.EXIT_AFTER_ENV: "250"})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stdout)

    @unittest.skipUnless(_has_asset(), "self test asset is not checked out")
    def test_module_entry_with_load_exits_zero(self):
        result = _run_module(["--load", _ASSET],
                             env={app_module.EXIT_AFTER_ENV: "250"})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stdout)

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


def main() -> int:
    start = time.perf_counter()
    suite = unittest.defaultTestLoader.loadTestsFromModule(
        sys.modules[__name__])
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
TIME_BUDGET_S = 15.0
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
    print("\napp tests finished in {0:.2f} s (budget {1:.0f} s)".format(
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
        print("FAIL: {0} top level widgets outlived their fixture".format(leaked))
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
