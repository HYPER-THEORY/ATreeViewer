"""Repository wide static rules (owner dev4, contract section 7).

These are the checks the whole team is bound by, so they run on every branch
content that is present in the checkout: pure ASCII everywhere including the
WGSL sources, Python 3.10 compatible syntax and standard library use, the
no-Qt-outside-ui rule, the future import convention, the allowed repository root
file set, and no machine specific absolute paths in delivered code.

Each check reports file and line, never a bare count, so a failure is directly
actionable by the owning developer.

``MemberProbeTest`` adds the contract 10.5/10.9 rules on top of the source scans:
member presence is decided by identity rather than truthiness, the debt table has to
be the probe's answer of this moment, and no BLOCKED reason may quote a sentence a
test remembered about a sibling module.
"""

from __future__ import annotations

import ast
import importlib.util
import io
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")

if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import harness  # noqa: E402

ALLOWED_ROOT_FILES = {".gitignore", "pyproject.toml", "requirements.txt", "README.md", "AGENTS.md"}
BENIGN_ROOT_ENTRIES = {".git"}
SOURCE_SUFFIXES = (".py", ".wgsl", ".md", ".toml", ".txt", ".cfg", ".ini", ".json", ".yaml", ".yml")
QT_IMPORTS = ("PySide6", "PyQt6", "PyQt5", "shiboken6")

#: The whole CLI reply envelope, spelled out here so the level rule below has one list
#: to compare against instead of repeating the five names in prose.
REPLY_ENVELOPE_KEYS = ("ok", "cmd", "data", "ms", "err")

# Built from pieces: the rule text must not match its own pattern.
_PYTEST = "py" + "test"
_USER = "/Use" + "rs/"
_ABSOLUTE_PATH_MARKERS = ("C:" + _USER, "D:" + _USER, "HOME" + "=" + "/")

# The rules all look at the same checkout, so the scan runs once per suffix set.
_TOOL_CACHE: dict = {}
_FILE_CACHE: dict = {}
_SOURCE_CACHE: dict = {}
_TREE_CACHE: dict = {}

#: Key under which ``iter_files`` parks the one directory listing every suffix set filters.
_ALL_FILES = "*"

#: Contract 7 pins the syntax level, and every AST rule in this module reads it from
#: one shared parse per file at that level. ``parsed`` caches the tree and the syntax
#: error together, so the suite costs one read and one parse per module instead of
#: three of each (the contract 10.8 re-cut pays the static group 3 s of the 50 s
#: guard, and this suite is 2.57 s of the tier once the whole-tree walks are shared).
_FEATURE_VERSION = (3, 10)


def _load_tool(name: str):
    cached = _TOOL_CACHE.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location("atreeviewer_tool_" + name, os.path.join(TOOLS, name + ".py"))
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot import tools/%s.py" % name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    _TOOL_CACHE[name] = module
    return module


_TREE_WALKS: dict = {}


def walk_nodes(tree: ast.AST) -> list:
    """Every node of a parsed file, in ``ast.walk`` order, built once per parse.

    Four rules below each want the whole tree of the same files -- the two tools-boundary
    routes, the pytest import ban, the Qt binding scan and the reply-level rule -- and an
    ``ast.walk`` of a module tree is the same list every time.  Cost, measured on this box:
    the suite went 3.91 s to 2.57 s with this cache and the prefilter in the reply rule
    below, against the 3 s CONTRACT.md 10.8 pays this group.  Only the walk was shared, never
    a promise: each rule still reads every node it read before.
    """
    if tree is None:
        return []
    found = _TREE_WALKS.get(tree)
    if found is None:
        # The cache holds the tree itself, so no other object can reuse its identity.
        found = list(ast.walk(tree))
        _TREE_WALKS[tree] = found
    return found


_IMPORT_SCANS: dict = {}


def import_nodes(tree: ast.AST) -> list:
    """Every ``import`` and ``from`` statement of a parsed file, in ``ast.walk`` order.

    Three rules want exactly this list from the same trees -- the pytest import ban, the Qt
    binding scan and the tools boundary -- and each walked the whole module to find it.  The
    biggest test module here is about nine thousand lines, seventy thousand nodes and three
    dozen imports, so the filter runs once per parse and the rules read its result.  Only
    the walk is shared; every rule still reads every import node it read before.
    """
    if tree is None:
        return []
    found = _IMPORT_SCANS.get(tree)
    if found is None:
        found = [
            node for node in walk_nodes(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        _IMPORT_SCANS[tree] = found
    return found


def iter_files(suffixes=SOURCE_SUFFIXES):
    """The file set is stable inside one run, so the nine rules share it.

    One directory listing answers every suffix set: the tool's own scan asks git for the
    tracked tree and then filters, so asking it five times (``.py``, the source suffixes,
    the four prose suffixes, ``.wgsl``) costed five ``git ls-files`` children at about
    100 ms each. Filtering the cached listing returns the same paths in the same order --
    the tool sorts the listing before it filters -- and the unfiltered key is the listing
    itself, so no rule sees a wider or narrower file set than it read before.
    """
    key = tuple(suffixes)
    if key not in _FILE_CACHE:
        scan = _load_tool("_scan")
        every = _FILE_CACHE.get(_ALL_FILES)
        if every is None:
            every = list(scan.iter_source_files(ROOT, None))
            _FILE_CACHE[_ALL_FILES] = every
        wanted = tuple(s.lower() for s in suffixes)
        _FILE_CACHE[key] = [path for path in every if path.lower().endswith(wanted)]
    return _FILE_CACHE[key]


def read(path: str) -> str:
    cached = _SOURCE_CACHE.get(path)
    if cached is None:
        # The scan yields repository relative names, so the open needs the root back;
        # the reported path stays relative to keep findings comparable with the tools.
        with io.open(os.path.join(ROOT, path), "rb") as handle:
            cached = handle.read().decode("utf-8", "replace")
        _SOURCE_CACHE[path] = cached
    return cached


def parsed(path: str):
    """``(tree, syntax_error)`` for one module, where the error is ``(line, message)``."""
    if path not in _TREE_CACHE:
        tree = None
        error = None
        try:
            tree = ast.parse(read(path), filename=path, feature_version=_FEATURE_VERSION)
        except SyntaxError as exc:
            error = (int(exc.lineno or 1), str(exc.msg or "invalid syntax"))
        except (ValueError, RecursionError) as exc:  # pragma: no cover - defensive
            error = (0, "cannot parse: %s" % exc.__class__.__name__)
        _TREE_CACHE[path] = (tree, error)
    return _TREE_CACHE[path]


def tree_for(path: str):
    """One syntax tree per file, reused by every rule that walks the imports."""
    return parsed(path)[0]


class StaticCheckTest(unittest.TestCase):
    """One test per rule so a single failure does not hide the others."""

    def test_everything_is_ascii(self):
        check = _load_tool("check_ascii")
        findings = check.check_repository(ROOT)
        lines = ["%s:%d:%d %s" % (item[0], item[1], item[2], item[3]) for item in findings]
        self.assertFalse(lines, "non ASCII content found:" + os.linesep + os.linesep.join(lines))

    def test_python_targets_310(self):
        check = _load_tool("check_py310")
        self.assertEqual(
            tuple(check.FEATURE_VERSION),
            _FEATURE_VERSION,
            "the shared parse has to stay at the version the tool reports on",
        )
        findings = []
        for path in iter_files((".py",)):
            tree, _error = parsed(path)
            findings.extend(check.check_source(read(path), path, tree=tree))
        lines = ["%s:%d %s" % (item[0], item[1], item[2]) for item in findings]
        self.assertFalse(lines, "python 3.11+ constructs found:" + os.linesep + os.linesep.join(lines))

    def test_python_parses_on_310(self):
        bad = []
        for path in iter_files((".py",)):
            _tree, error = parsed(path)
            if error is not None:
                bad.append("%s:%s %s" % (path, error[0], error[1]))
        self.assertFalse(bad, "files that do not parse as Python 3.10:" + os.linesep + os.linesep.join(bad))

    def test_future_annotation_import(self):
        missing = []
        for path in iter_files((".py",)):
            if os.path.basename(path) in ("__init__.py",) and not read(path).strip():
                continue
            tree = tree_for(path)
            if tree is None:
                continue
            if not _has_future_annotations(tree):
                missing.append(path)
        self.assertFalse(missing, "modules without 'from __future__ import annotations':" + os.linesep + os.linesep.join(missing))

    #: Contract section 7 keeps Qt inside the ui layer.  The exemption list is enumerated
    #: file by file, each entry carrying the purpose that earns it: a directory prefix is
    #: how a Qt import ends up in a folder nobody was reading, and it is also how the rule
    #: goes quiet (an exempt prefix that matches nothing looks identical to a clean tree).
    #: Adding a file here is a contract decision with an owner, not a way to make a red
    #: test green, so the entries name the owner and what that file does with the binding.
    #: The tool entry is the deliberate exception PM ruled for the real desktop capture:
    #: importing Qt is the job of that file, and the assertions below keep it out of the
    #: product and out of the self test instead of pretending it does not exist.
    QT_ALLOWED_FILES = {
        # dev3's application shell: the only production entry point allowed to build a window.
        "atreeviewer/app.py": "dev3: the GUI shell, it owns QApplication lifetime and MainWindow",
        # dev3's widget layer: Qt is what these files are, not an escape from the boundary.
        "atreeviewer/ui/dock_manager.py": "dev3: dock and pane layout widgets, plus the shiboken liveness probe",
        # dev7's Advanced Render panel.  The rows are generated from render/advrender/params.py at
        # call time (contract 7 keeps that table Qt free), so this file is the ui half of the ARP
        # parameter model and nothing under render may take its place.
        "atreeviewer/ui/advanced_render.py": "dev7: the advanced render parameter panel and its rows",
        # dev5's headings for that panel.  The widget owns a paintEvent because the accent bar, the
        # chevron and the row count are painted marks a sheet has no property to ask for, and it is
        # the ui half of the ARP panel's row list rather than a general container.
        "atreeviewer/ui/arp_sections.py": "dev5: the ARP section headers, their bars, chevrons and counts",
        # dev11's three-component row for that panel.  The width argument only closes if one
        # stepper serves all three fields, and a stepper has to be painted -- QStyleSheetStyle
        # delegates the arrow to metrics this theme does not reach -- so the file owns a paintEvent
        # and a grab is the only evidence that the mark landed (CONTRACT.md 10.32).
        "atreeviewer/ui/arp_vector.py": "dev11: the ARP triple field and its shared painted stepper",
        "atreeviewer/ui/hierarchy_outline.py": "dev3: the outliner model, delegate, tree and tab",
        # CONTRACT.md 10.32: the icons QSS cannot produce.  Painting a QPixmap and re-putting it on
        # the widgets that lose it (a dock title button, a combo arrow, a spin box arrow) is the
        # file's whole job, so
        # the binding is not an escape from the boundary; it carries no style proxy, because an
        # application-wide one costs every style query in the ui (ruled in CONTRACT.md 10.32,
        # measured in the same pass -- the scratch log that recorded it is long gone).
        "atreeviewer/ui/icons.py": "dev3/dev5: the drawn icon factory, the dock title arming, the themed combo box and the themed spin arrows",
        "atreeviewer/ui/main_window.py": "dev3: the window, its tabs, its status bar and the readiness QTimer",
        "atreeviewer/ui/material_editor.py": "dev3: the material editing widgets",
        "atreeviewer/ui/status_overlay.py": "dev3: the in-viewport overlay widget",
        "atreeviewer/ui/theme.py": "dev3: the Qt palette and stylesheet layer",
        "atreeviewer/ui/viewport_tab.py": "dev3: the rendercanvas Qt widget host and its paint route",
        # The ui tests have to import a binding to drive those widgets offscreen.
        "tests/test_ui_docks.py": "dev3: drives the dock layout widgets, so it needs the binding",
        # dev7's Advanced Render tier: same reason as the dock suite -- the rows are Qt widgets and
        # the only way to say "the panel read the session back" is to click the real thing.
        "tests/test_advrender_panel.py": "dev7: drives the advanced render panel's widgets offscreen",
        # dev5's suite for the same panel's headings.  A bar, a chevron and a spin arrow are painted
        # marks, so the only evidence that one landed is a grab of the widget that draws it
        # (CONTRACT.md 10.44), and a grab needs the binding.
        "tests/test_arp_sections.py": "dev5: grabs the ARP section headers and spin arrows offscreen",
        # dev11's suite for that row.  Same reason as the heading suite: the claims are a painted
        # mark and a laid-out width, so the evidence is a grab and a live widget rather than a
        # string comparison.
        "tests/test_arp_vector.py": "dev11: grabs the ARP triple field and its stepper offscreen",
        # dev6's launch warm-up.  The gate being tested lives in the pump of a widget, so the
        # case has to host a real tab offscreen: the binding is how it reaches that tab's
        # show/step doors, and nothing in the suite imports Qt for convenience.
        "tests/test_ui_warmup.py": "dev6: drives the viewport tab's warm-up gate, so it needs the binding",
        # dev3's real desktop acceptance capture.  A tool, not a test: see the two
        # assertions that follow, which are what make this entry safe to keep.
        "tools/visual_acceptance.py": "dev3: one-shot visible-window capture, ruled into section 7 by PM",
        # dev3's window-cost instrument and the suite that keeps it honest.  Both need the binding
        # for the same reason and neither is a convenience import: the quantity under test is the
        # interval between frames the widget actually presented, which only exists once a real
        # MainWindow is on screen taking real QMouseEvents.  The tool is standalone and nothing in
        # the product or the self test reaches it, which is what the two assertions below check.
        "tools/window_frame_time.py": "dev3: prices one presented frame on a live window, so it drives the widget itself",
        "tests/test_advrender_viewport_pump.py": "dev3: hosts a real viewport tab to drive its convergence pump and paint route",
        # dev6's 10.113 hygiene gate.  Two of that ruling's clauses are properties of built
        # widgets rather than of source text -- the tooltip a row ends up carrying is written by
        # whichever of the panel's three mark lanes fired last, and a label's sentence count is
        # what the layout finally holds -- so the assertion has to walk a live AdvancedRenderTab.
        # The import is inside those two cases and behind a readiness probe, so a tree that has
        # not landed the ARP restyle never loads the binding at all.
        "tests/test_static_rules.py": "dev6: walks the ARP panel's live tooltips and labels for CONTRACT.md 10.113",
        # dev6c's per-frame CPU probe.  Same shape as dev3's window instrument above: the
        # quantity under test is the CPU the ARP frame spends per presented frame on a live
        # orbit, which only exists once a real MainWindow is on screen receiving real
        # QMouseEvents -- this tool synthesizes those events itself instead of borrowing
        # them.  Standalone like the window instrument, and nothing in the product or the
        # self test reaches it.
        "tools/arp_cpu_probe.py": "dev6c: prices the ARP per-frame CPU encode on a live window it drives itself",
        # The ARP panel is a widget tree, so the only way to say a row is clipped is to lay it
        # out and grab it.  Standalone like the other two instruments: nothing in the product or
        # the self test reaches it, it only ever reads the panel.
        "tools/arp_ui_shot.py": "dev7: grabs the advanced render panel at fixed widths to measure row overflow",
    }
    QT_FREE_LAYERS = ("atreeviewer/cli/", "atreeviewer/core/", "atreeviewer/render/")
    #: A Qt binding may not be reached through the tools directory from anywhere the
    #: product or the self test runs, which is what the two extra assertions check.
    TOOLS_DIR = "tools/"

    def qt_bound_files(self):
        """``{relative path: bindings}`` for every module that really imports Qt."""
        found = {}
        for path in iter_files((".py",)):
            tree = tree_for(path)
            if tree is None:
                continue
            names = sorted(name for name in _imported_roots(tree) if name in QT_IMPORTS)
            if names:
                found[path.replace("\\", "/")] = names
        return found

    def test_qt_only_in_ui_layer(self):
        offenders = []
        qt_files = self.qt_bound_files()
        for relative, names in sorted(qt_files.items()):
            if relative not in self.QT_ALLOWED_FILES:
                offenders.append("%s imports %s and is not on the enumerated whitelist" % (relative, ",".join(names)))
        stale = []
        for relative, purpose in sorted(self.QT_ALLOWED_FILES.items()):
            if relative not in qt_files:
                stale.append("%s (whitelisted for: %s)" % (relative, purpose))
        scanned_layers = set()
        for path in iter_files((".py",)):
            relative = path.replace("\\", "/")
            for layer in self.QT_FREE_LAYERS:
                if relative.startswith(layer):
                    scanned_layers.add(layer)
        self.assertFalse(
            offenders,
            "Qt is contract 7 property of atreeviewer/ui, atreeviewer/app.py, the ui tests and "
            "tools/visual_acceptance.py; a new file needs its own entry naming an owner and a "
            "purpose, which is a ruling rather than an edit:" + os.linesep + os.linesep.join(offenders),
        )
        self.assertFalse(
            stale,
            "the whitelist may not keep exempting files that no longer import Qt, it would be "
            "exempting a directory nobody reads:" + os.linesep + os.linesep.join(stale),
        )
        self.assertEqual(
            scanned_layers,
            set(self.QT_FREE_LAYERS),
            "the rule has to actually scan cli, core and render, it scanned %s" % sorted(scanned_layers),
        )
        self.assertTrue(
            any(entry.startswith("atreeviewer/ui/") for entry in self.QT_ALLOWED_FILES)
            and any(entry.startswith("tests/test_ui_") for entry in self.QT_ALLOWED_FILES)
            and all(entry.strip() for entry in self.QT_ALLOWED_FILES.values()),
            "every whitelist entry has to state the purpose that earns it",
        )

    #: Call names that can pull another module or process in from the outside.
    REACH_CALLS = ("import_module", "run_module", "run", "Popen", "call", "check_call", "check_output")

    def _tool_reaches(self, tree):
        """How a module could reach ``tools/**``: import it, or spawn it.

        Contract 7's boundary is about who loads Qt.  A production module that imported a
        Qt tool would break it through the back door, and one that launched the tool as a
        child would break it in the only way that matters at runtime, so both shapes are
        read here.  Docstring references to the tool's measurements stay legal, which is
        why this walks the syntax tree instead of the text.
        """
        routes = []
        for node in walk_nodes(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == "tools":
                        routes.append("%d imports %s" % (node.lineno, alias.name))
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] == "tools":
                    routes.append("%d imports %s" % (node.lineno, node.module))
            elif isinstance(node, ast.Call):
                func = node.func
                tail = ""
                if isinstance(func, ast.Attribute):
                    tail = func.attr
                elif isinstance(func, ast.Name):
                    tail = func.id
                if tail not in self.REACH_CALLS:
                    continue
                for arg in node.args:
                    for literal in ast.walk(arg):
                        if not isinstance(literal, ast.Constant) or not isinstance(literal.value, str):
                            continue
                        text = literal.value.replace("\\", "/")
                        if "visual_acceptance" in text or text.startswith("tools/") or "/tools/" in text:
                            routes.append("%d %s(...) references %r" % (node.lineno, tail, text[-60:]))
        return routes

    def test_the_product_does_not_reach_the_tools_directory(self):
        """Acceptance tooling may not become a production dependency (contract 7).

        ``tools/visual_acceptance.py`` is on the Qt whitelist above because it is a real
        desktop tool.  That exemption is only safe while nothing inside the package depends
        on it: if ``atreeviewer/**`` ever imported or launched it, the shipped viewer would
        need a Qt tool and a visible desktop in order to work.
        """
        offenders = []
        scanned = 0
        for path in iter_files((".py",)):
            relative = path.replace("\\", "/")
            if not relative.startswith("atreeviewer/"):
                continue
            tree = tree_for(path)
            if tree is None:
                continue
            scanned += 1
            for route in self._tool_reaches(tree):
                offenders.append("%s %s" % (relative, route))
        self.assertGreater(scanned, 20, "this rule has to actually read the package, it read %d files" % scanned)
        self.assertFalse(
            offenders,
            "atreeviewer/** may not import or launch tools/**, the product cannot depend on the "
            "desktop acceptance tool:" + os.linesep + os.linesep.join(offenders),
        )

    def test_the_selftest_does_not_launch_the_visual_acceptance_tool(self):
        """The default self test runs offscreen and must not drive the desktop tool.

        The tool needs a visible screen, its own budget, and it writes real PNGs; the self
        test runs inside contract 10.8's 50 second envelope under ``QT_QPA_PLATFORM=offscreen``
        on purpose, where that tool answers ``EXIT_NO_ENVIRONMENT``.  Mixing the two would
        report evidence nobody could look at, so the boundary is asserted rather than
        assumed: no module under ``tests/`` may import from ``tools`` or spawn it.
        """
        offenders = []
        scanned = 0
        for path in iter_files((".py",)):
            relative = path.replace("\\", "/")
            if not relative.startswith("tests/"):
                continue
            tree = tree_for(path)
            if tree is None:
                continue
            scanned += 1
            for route in self._tool_reaches(tree):
                offenders.append("%s %s" % (relative, route))
        self.assertGreater(scanned, 6, "this rule has to actually read the test modules, it read %d" % scanned)
        self.assertFalse(
            offenders,
            "tools/visual_acceptance.py is a real desktop tool and stays out of the self test "
            "path, which runs offscreen under the 10.8 budget:" + os.linesep + os.linesep.join(offenders),
        )

    def test_no_pytest(self):
        offenders = []
        for path in iter_files((".py",)):
            tree = tree_for(path)
            if tree is None:
                continue
            for node in import_nodes(tree):
                root = None
                if isinstance(node, ast.Import):
                    root = next((alias.name.split(".")[0] for alias in node.names if alias.name.split(".")[0] == _PYTEST), None)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    root = node.module.split(".")[0] if node.module.split(".")[0] == _PYTEST else None
                if root:
                    offenders.append("%s:%d imports %s" % (path.replace("\\", "/"), getattr(node, "lineno", 0), root))
        self.assertFalse(offenders, "the harness is unittest based, test code may not import pytest:" + os.linesep + os.linesep.join(offenders))

    def test_repository_root_is_clean(self):
        extras = []
        for entry in sorted(os.listdir(ROOT)):
            if entry in BENIGN_ROOT_ENTRIES:
                continue
            full = os.path.join(ROOT, entry)
            if os.path.isdir(full):
                continue
            if entry not in ALLOWED_ROOT_FILES:
                extras.append(entry)
        self.assertFalse(extras, "unexpected files at the repository root:" + os.linesep + os.linesep.join(extras))

    def test_no_machine_absolute_paths(self):
        offenders = []
        for path in iter_files((".py", ".wgsl", ".toml", ".txt")):
            for number, line in enumerate(read(path).splitlines(), start=1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                normalised = line.replace("\\", "/")
                for marker in _ABSOLUTE_PATH_MARKERS:
                    if marker in normalised:
                        offenders.append("%s:%d %s" % (path.replace("\\", "/"), number, marker))
        self.assertFalse(offenders, "delivered code must not hardcode a machine path:" + os.linesep + os.linesep.join(offenders))

    def test_shaders_live_in_render(self):
        strays = [path.replace("\\", "/") for path in iter_files((".wgsl",)) if "/render/shaders/" not in path.replace("\\", "/")]
        self.assertFalse(strays, "wgsl sources belong to atreeviewer/render/shaders:" + os.linesep + os.linesep.join(strays))

    def test_cli_replies_are_read_at_their_own_level(self):
        """Only the five envelope keys may be indexed off a ``send`` reply (owner dev4).

        ``CliProcess.send`` answers with ``{ok, cmd, data, ms, err}`` and the command
        payload lives inside ``data``.  A test that indexes any other key straight off the
        envelope it was handed reads the wrong level: it raises ``KeyError`` exactly when
        the command succeeded, which is the one case that carries the evidence, and it
        hides the reply's own error text when the command refused.  Reading through
        ``harness.assert_ok`` (or an explicit ``["data"]``) is what every other reply read
        in the suite already does, so this is a level rule and not a standard rule: it
        never asks a test to assert less.

        Cost, measured: 930 ms of walks over every test module before the two cuts below,
        74 ms after.  A reply envelope is only ever bound by a call that spells ``send(``, so
        a module without that text has nothing here to flag, and the surviving modules are
        walked once, collecting both halves, instead of twice.
        """
        offenders = []
        seen = set()
        for path in iter_files((".py",)):
            relative = path.replace("\\", "/")
            if not relative.startswith("tests/"):
                continue
            if "send(" not in read(path):
                continue
            tree = tree_for(path)
            if tree is None:
                continue
            for function in [node for node in walk_nodes(tree) if isinstance(node, ast.FunctionDef)]:
                envelopes = {}
                reads = []
                for node in ast.walk(function):
                    if isinstance(node, ast.Assign) and _sends_reply(node.value):
                        for target in node.targets:
                            if isinstance(target, ast.Name):
                                envelopes.setdefault(target.id, node.lineno)
                    elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
                        reads.append(node)
                for node in reads:
                    bound = envelopes.get(node.value.id)
                    if bound is None:
                        continue
                    key = node.slice
                    if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                        continue
                    if key.value in REPLY_ENVELOPE_KEYS:
                        continue
                    marker = (relative, node.lineno, node.value.id, key.value)
                    if marker in seen:
                        continue
                    seen.add(marker)
                    offenders.append(
                        "%s:%d %s[%r] reads a payload key off the reply envelope bound at line %d"
                        % (relative, node.lineno, node.value.id, key.value, bound)
                    )
        self.assertFalse(
            offenders,
            "a send reply is the ok/cmd/data/ms/err envelope, unwrap data with harness.assert_ok before "
            "reading a payload key:" + os.linesep + os.linesep.join(offenders),
        )

    def test_the_envelope_list_is_what_the_protocol_actually_writes(self):
        """The rule above is only as good as its list, so the list is read, not remembered.

        ``REPLY_ENVELOPE_KEYS`` decides what this module refuses to flag.  A key the protocol
        adds and this tuple does not know turns every honest read of it into a violation, and a
        key this tuple keeps after the protocol dropped it makes the rule blind at that name --
        the failure nobody sees, because a wider whitelist never complains.  One call and one
        parse, no child process.
        """
        import json

        from atreeviewer.cli import protocol

        written = tuple(json.loads(protocol.envelope(True, "probe")))
        self.assertEqual(
            written, REPLY_ENVELOPE_KEYS,
            "cli/protocol.py writes a reply envelope this module's rule does not describe",
        )


class MemberProbeTest(unittest.TestCase):
    """Contract 10.5 and 10.9: presence is identity, and a blocked line is a probe result.

    A frozen dataclass field defaulting to ``0.0`` exists.  ``0.0 == False`` holds in
    Python, so the truthiness form the debt table used first reported
    ``RepresentationId.lod_error`` as missing forever and no test ever reached the
    assertion that member unlocks.  These checks pin the probe, the table and the reason
    text to one live answer.
    """

    #: The four files dev4 owns; a rule here must not fail on a sibling's style.
    OWNED = ("test_cli_end_to_end.py", "test_static_checks.py", "selftest.py", "harness.py")

    def setUp(self):
        import dataclasses
        import types

        module = types.ModuleType("dev4_probe_fixture")
        sys.modules["dev4_probe_fixture"] = module

        @dataclasses.dataclass(frozen=True)
        class ZeroDefault(object):
            node: int = 0
            lod_error: float = 0.0
            is_voxel: bool = False
            label: str = ""

        module.ZeroDefault = ZeroDefault
        self.fixture = ZeroDefault
        self.addCleanup(sys.modules.pop, "dev4_probe_fixture", None)

    def test_a_falsy_field_default_probes_present(self):
        instance = self.fixture()
        self.assertTrue(instance.lod_error == 0.0 and not instance.lod_error)
        self.assertTrue(
            instance.lod_error == False,  # noqa: E712 - the trap itself: equality is not presence
            "the fixture has to reproduce the equality that the truthiness probe misread",
        )
        value, stopped = harness.resolve_member("dev4_probe_fixture", "ZeroDefault.lod_error")
        self.assertIsNone(stopped, "a field defaulting to 0.0 is present, presence is decided by identity")
        self.assertEqual(float(value), 0.0)
        self.assertEqual(
            harness.member_gap(
                "dev4_probe_fixture",
                ["ZeroDefault.node", "ZeroDefault.lod_error", "ZeroDefault.is_voxel", "ZeroDefault.label"],
            ),
            [],
            "0, 0.0, False and the empty string are all present members",
        )

    def test_the_real_case_probes_resolved(self):
        value, stopped = harness.resolve_member("atreeviewer.core.model", "RepresentationId.lod_error")
        self.assertIsNone(stopped, "dev1's RepresentationId.lod_error exists, so the row may not read BLOCKED")
        self.assertEqual(
            harness.member_gap("atreeviewer.core.model", ["RepresentationId.lod_error"]), [],
            "the frozen 0.0 default is the case contract 10.5 is about",
        )

    def test_a_missing_member_names_its_path(self):
        value, stopped = harness.resolve_member("atreeviewer.core.model", "RepresentationId.not_a_field")
        self.assertIsNone(value)
        self.assertEqual(stopped, "RepresentationId.not_a_field")
        self.assertEqual(
            harness.member_gap("atreeviewer.core.model", ["RepresentationId.not_a_field"]),
            ["RepresentationId.not_a_field"],
        )
        self.assertEqual(harness.resolve_member("dev4.no.such.module", "Anything")[1], "module")

    def test_the_length_form_probes_a_sequence(self):
        self.assertEqual(harness.member_gap("atreeviewer.render.channels", ["len(DEBUG_LAYER_NAMES)==6"]), [])
        self.assertEqual(
            harness.member_gap("atreeviewer.render.channels", ["len(DEBUG_LAYER_NAMES)==7"]),
            ["len(DEBUG_LAYER_NAMES)==7"],
            "the six overlay names are a contract rule, a wrong count is a gap",
        )
        self.assertEqual(
            harness.member_gap("atreeviewer.render.channels", ["len(NO_SUCH_NAMES)==6"]),
            ["len(NO_SUCH_NAMES)==6"],
        )

    def test_the_pending_table_matches_the_probe(self):
        import selftest as runner

        rows = runner.pending_rows()
        self.assertEqual(len(rows), len(runner.PENDING_CAPABILITIES))
        stale = []
        for row in rows:
            label, target, state, note = row
            dotted, _, member_text = target.partition(":")
            gap = harness.member_gap(dotted, [name for name in member_text.split(",") if name])
            agreed = "BLOCKED" if gap else "RESOLVED"
            if agreed != state:
                stale.append("%s: the table says %s, the live probe says %s" % (target, state, agreed))
            elif gap and gap[0] not in note:
                stale.append("%s: the BLOCKED note does not name %s (%s)" % (target, gap[0], note))
        self.assertEqual(
            stale,
            [],
            "every debt row has to be this moment's probe answer:" + os.linesep + os.linesep.join(stale),
        )

    def test_blocked_skips_quote_a_live_probe(self):
        """Contract 10.9: no BLOCKED reason may rest on a remembered sentence.

        The rule is mechanical: a detail string has to interpolate at least one value
        the same function computed (a probe result, a measured pixel block, a reply
        field).  A literal-only reason is exactly what went stale after the merge.
        """
        offenders = []
        for path in iter_files((".py",)):
            name = os.path.basename(path)
            if name not in self.OWNED:
                continue
            tree = tree_for(path)
            if tree is None:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                calls = [
                    call
                    for call in ast.walk(node)
                    if isinstance(call, ast.Call) and _called_name(call) == "skip_blocked"
                ]
                if not calls:
                    continue
                locals_ = {arg.arg for arg in node.args.args}
                for statement in ast.walk(node):
                    if isinstance(statement, ast.Name) and isinstance(statement.ctx, ast.Store):
                        locals_.add(statement.id)
                for call in calls:
                    detail = call.args[2] if len(call.args) > 2 else None
                    if isinstance(detail, ast.Name) and detail.id in locals_:
                        continue
                    used = {
                        sub.id
                        for sub in ast.walk(detail or ast.Pass())
                        if isinstance(sub, ast.Name)
                    }
                    if not used & locals_:
                        offenders.append("%s:%d %s" % (name, call.lineno, node.name))
        self.assertFalse(
            offenders,
            "a BLOCKED reason has to interpolate something this function probed:" + os.linesep + os.linesep.join(offenders),
        )


def _sends_reply(value: ast.AST) -> bool:
    """True for a ``<anything>.send(...)`` call, which hands back the reply envelope."""
    return (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Attribute)
        and value.func.attr == "send"
    )


def _called_name(call: ast.Call) -> str:
    """``skip_blocked`` whether it is called bare or as ``harness.skip_blocked``."""
    target = call.func
    if isinstance(target, ast.Attribute):
        return target.attr
    if isinstance(target, ast.Name):
        return target.id
    return ""


def _has_future_annotations(tree: ast.AST) -> bool:
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            func = node.value.func
            name = getattr(func, "id", None)
            if name == "__future__":
                return True
            if isinstance(func, ast.Name) and func.id == "__import__":
                args = node.value.args
                if args and isinstance(args[0], ast.Constant) and args[0].value == "__future__":
                    return True
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            if any(alias.name == "annotations" for alias in node.names):
                return True
    return False


def _imported_roots(tree: ast.AST):
    names = set()
    for node in import_nodes(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module.split(".")[0])
    return names


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
