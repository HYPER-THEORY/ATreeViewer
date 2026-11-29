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


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location("atreeviewer_tool_" + name, os.path.join(TOOLS, name + ".py"))
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot import tools/%s.py" % name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def iter_files(suffixes=SOURCE_SUFFIXES):
    scan = _load_tool("_scan")
    return list(scan.iter_source_files(ROOT, suffixes))


def read(path: str) -> str:
    with io.open(path, "rb") as handle:
        return handle.read().decode("utf-8", "replace")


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
            try:
                tree = ast.parse(read(path), filename=path)
            except SyntaxError:
                continue
            if not _has_future_annotations(tree):
                missing.append(path)
        self.assertFalse(missing, "modules without 'from __future__ import annotations':" + os.linesep + os.linesep.join(missing))

    def test_qt_only_in_ui_layer(self):
        offenders = []
        for path in iter_files((".py",)):
            relative = path.replace("\\", "/")
            if "/ui/" in relative or relative.endswith("atreeviewer/app.py"):
                continue
            tree = _parse(read(path))
            if tree is None:
                continue
            for name in _imported_roots(tree):
                if name in QT_IMPORTS:
                    offenders.append("%s imports %s" % (relative, name))
        self.assertFalse(offenders, "Qt must stay inside atreeviewer/ui and app.py:" + os.linesep + os.linesep.join(offenders))

    def test_no_pytest(self):
        offenders = []
        for path in iter_files((".py",)):
            tree = _parse(read(path))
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
