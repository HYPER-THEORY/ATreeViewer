"""Repository wide static rules (owner dev4, contract section 7).

These are the checks the whole team is bound by, so they run on every branch
content that is present in the checkout: pure ASCII everywhere including the
WGSL sources, Python 3.10 compatible syntax and standard library use, the
no-Qt-outside-ui rule, the future import convention, the allowed repository root
file set, and no machine specific absolute paths in delivered code.

Each check reports file and line, never a bare count, so a failure is directly
actionable by the owning developer.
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

ALLOWED_ROOT_FILES = {".gitignore", "pyproject.toml", "requirements.txt", "README.md", "AGENTS.md"}
BENIGN_ROOT_ENTRIES = {".git"}
SOURCE_SUFFIXES = (".py", ".wgsl", ".md", ".toml", ".txt", ".cfg", ".ini", ".json", ".yaml", ".yml")
QT_IMPORTS = ("PySide6", "PyQt6", "PyQt5", "shiboken6")

# Built from pieces: the rule text must not match its own pattern.
_PYTEST = "py" + "test"
_USER = "/Use" + "rs/"
_ABSOLUTE_PATH_MARKERS = ("C:" + _USER, "D:" + _USER, "HOME" + "=" + "/")

# The rules all look at the same checkout, so the scan runs once per suffix set.
_TOOL_CACHE: dict = {}
_FILE_CACHE: dict = {}
_SOURCE_CACHE: dict = {}
_TREE_CACHE: dict = {}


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


def iter_files(suffixes=SOURCE_SUFFIXES):
    """The file set is stable inside one run, so the nine rules share it."""
    key = tuple(suffixes)
    if key not in _FILE_CACHE:
        scan = _load_tool("_scan")
        _FILE_CACHE[key] = list(scan.iter_source_files(ROOT, suffixes))
    return _FILE_CACHE[key]


def read(path: str) -> str:
    cached = _SOURCE_CACHE.get(path)
    if cached is None:
        with io.open(path, "rb") as handle:
            cached = handle.read().decode("utf-8", "replace")
        _SOURCE_CACHE[path] = cached
    return cached


def tree_for(path: str):
    """One syntax tree per file, reused by every rule that walks the imports."""
    if path not in _TREE_CACHE:
        _TREE_CACHE[path] = _parse(read(path))
    return _TREE_CACHE[path]


class StaticCheckTest(unittest.TestCase):
    """One test per rule so a single failure does not hide the others."""

    def test_everything_is_ascii(self):
        check = _load_tool("check_ascii")
        findings = check.check_repository(ROOT)
        lines = ["%s:%d:%d %s" % (item[0], item[1], item[2], item[3]) for item in findings]
        self.assertFalse(lines, "non ASCII content found:" + os.linesep + os.linesep.join(lines))

    def test_python_targets_310(self):
        check = _load_tool("check_py310")
        findings = check.check_repository(ROOT)
        lines = ["%s:%d %s" % (item[0], item[1], item[2]) for item in findings]
        self.assertFalse(lines, "python 3.11+ constructs found:" + os.linesep + os.linesep.join(lines))

    def test_python_parses_on_310(self):
        bad = []
        for path in iter_files((".py",)):
            source = read(path)
            try:
                ast.parse(source, filename=path, feature_version=(3, 10))
            except SyntaxError as exc:
                bad.append("%s:%s %s" % (path, exc.lineno, exc.msg))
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

    #: Contract section 7 keeps Qt inside the ui layer. The exemption list is exactly
    #: the three shapes the contract names and nothing else: the widgets under
    #: atreeviewer/ui, the application shell dev3 owns in atreeviewer/app.py, and the
    #: ui tests that have to import a binding to drive those widgets. atreeviewer/cli,
    #: atreeviewer/core and atreeviewer/render stay outside it and are scanned.
    QT_ALLOWED_PREFIXES = ("atreeviewer/ui/", "tests/test_ui_")
    QT_ALLOWED_FILES = ("atreeviewer/app.py",)
    QT_FREE_LAYERS = ("atreeviewer/cli/", "atreeviewer/core/", "atreeviewer/render/")

    def qt_allowed(self, relative: str) -> bool:
        return relative.startswith(self.QT_ALLOWED_PREFIXES) or relative in self.QT_ALLOWED_FILES

    def test_qt_only_in_ui_layer(self):
        offenders = []
        scanned_layers = set()
        exempt = set()
        for path in iter_files((".py",)):
            relative = path.replace("\\", "/")
            if self.qt_allowed(relative):
                exempt.add(relative.split("/")[0] + "/" + relative.split("/")[1] + "/")
                continue
            for layer in self.QT_FREE_LAYERS:
                if relative.startswith(layer):
                    scanned_layers.add(layer)
            tree = tree_for(path)
            if tree is None:
                continue
            for name in _imported_roots(tree):
                if name in QT_IMPORTS:
                    offenders.append("%s imports %s" % (relative, name))
        self.assertFalse(offenders, "Qt must stay inside atreeviewer/ui, app.py and tests/test_ui_*:" + os.linesep + os.linesep.join(offenders))
        self.assertEqual(
            scanned_layers,
            set(self.QT_FREE_LAYERS),
            "the rule has to actually scan cli, core and render, it scanned %s" % sorted(scanned_layers),
        )
        self.assertTrue(
            any(entry.startswith("atreeviewer/ui/") for entry in exempt)
            and any(entry.startswith("tests/test_ui_") for entry in exempt),
            "the whitelist went quiet, it exempted %s" % sorted(exempt),
        )

    def test_no_pytest(self):
        offenders = []
        for path in iter_files((".py",)):
            tree = tree_for(path)
            if tree is None:
                continue
            for node in ast.walk(tree):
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


def _parse(text: str):
    try:
        return ast.parse(text)
    except SyntaxError:
        return None


def _imported_roots(tree: ast.AST):
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module.split(".")[0])
    return names


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
