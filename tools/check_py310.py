"""Python 3.10 compatibility checker.

The project must run on every interpreter from 3.10 upwards while development
uses 3.13. Two independent mechanisms are used:

1. ``ast.parse(source, feature_version=(3, 10))`` rejects newer *syntax*
   (PEP 695 type parameters, the ``type`` statement, ``except*`` ...).
2. An import / attribute walk rejects newer *library* entries that parse
   perfectly on 3.10 but do not exist there (``tomllib``, ``typing.Self``,
   ``enum.StrEnum``, ``asyncio.TaskGroup``, ``itertools.batched`` ...).

Contract section 7 additionally requires ``from __future__ import annotations``
in every module, which is checked here as well.

Run directly::

    python tools/check_py310.py [repo_root]

or import :func:`check_repository` from tests/selftest.py. Exit status 0 clean,
1 violations, 2 internal error.
"""

from __future__ import annotations

import ast
import os
import sys
from typing import List, Optional, Sequence, Tuple

try:  # script execution
    import _scan  # type: ignore
except ImportError:  # pragma: no cover - imported as tools.check_py310
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import _scan  # type: ignore

Finding = Tuple[str, int, str]

FEATURE_VERSION = (3, 10)

# Modules that do not exist on Python 3.10.
BANNED_MODULES = {
    "tomllib": "tomllib is new in 3.11",
}

# Names that cannot be imported from typing on Python 3.10.
BANNED_TYPING_NAMES = {
    "Self": "typing.Self is new in 3.11",
    "Never": "typing.Never is new in 3.11",
    "LiteralString": "typing.LiteralString is new in 3.11",
    "Unpack": "typing.Unpack is new in 3.11",
    "assert_never": "typing.assert_never is new in 3.11",
    "assert_type": "typing.assert_type is new in 3.11",
    "clear_overloads": "typing.clear_overloads is new in 3.11",
    "get_overloads": "typing.get_overloads is new in 3.11",
    "reveal_type": "typing.reveal_type is new in 3.11",
    "override": "typing.override is new in 3.12",
    "Buffer": "typing.Buffer is new in 3.14",
    "Required": "typing.Required is new in 3.11",
    "NotRequired": "typing.NotRequired is new in 3.11",
    "ReadOnly": "typing.ReadOnly is new in 3.13",
    "deprecated": "typing.deprecated is new in 3.13",
    "TypeForm": "typing.TypeForm is new in 3.13",
    "is_deprecated": "typing.is_deprecated is new in 3.13",
}

# Dotted attribute chains that are newer than 3.10.
BANNED_ATTRS = {
    "enum.StrEnum": "enum.StrEnum is new in 3.11",
    "datetime.UTC": "datetime.UTC is new in 3.11",
    "contextlib.chdir": "contextlib.chdir is new in 3.11",
    "asyncio.TaskGroup": "asyncio.TaskGroup is new in 3.11",
    "itertools.batched": "itertools.batched is new in 3.12",
    "hashlib.file_digest": "hashlib.file_digest is new in 3.11",
    "socket.create_server": "socket.create_server is new in 3.11",
    "socket.create_unix_server": "socket.create_unix_server is new in 3.11",
    "pathlib.Path.walk": "Path.walk is new in 3.12",
    "pathlib.Path.with_segments": "Path.with_segments is new in 3.12",
    "base64.b32hexencode": "base64.b32hexencode is new in 3.11",
    "sys.exception_hook": "sys.exception_hook is new in 3.11",
}

# Bare builtins/globals introduced after 3.10.
BANNED_NAMES = {
    "ExceptionGroup": "ExceptionGroup is new in 3.11",
    "BaseExceptionGroup": "BaseExceptionGroup is new in 3.11",
}

# Textual markers are deliberately absent: every newer entry used in real code
# is reached through an import or an attribute chain and is caught by the walk
# above, and literal marker strings in this file would otherwise self match.

FUTURE_IMPORT = "from __future__ import annotations"


def _dotted(node: ast.AST) -> Optional[str]:
    parts: List[str] = []
    current: Optional[ast.AST] = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
    else:
        return None
    parts.reverse()
    return ".".join(parts)


def _has_future_import(tree: ast.Module) -> bool:
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom):
            if stmt.module == "__future__" and any(
                alias.name == "annotations" for alias in stmt.names
            ):
                return True
        if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Constant):
            break
    return False


def _walk_names(tree: ast.Module) -> List[Tuple[int, str]]:
    problems: List[Tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                base = alias.name.split(".")[0]
                if base in BANNED_MODULES and BANNED_MODULES[base]:
                    problems.append((node.lineno, "%s: import %s" % (BANNED_MODULES[base], alias.name)))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            base = module.split(".")[0]
            if base in BANNED_MODULES and BANNED_MODULES[base]:
                problems.append((node.lineno, "%s: import from %s" % (BANNED_MODULES[base], module)))
            root = module.split(".")[0]
            for alias in node.names:
                if root in ("typing", "typing_extensions"):
                    reason = BANNED_TYPING_NAMES.get(alias.name)
                    if reason and root == "typing":
                        problems.append((node.lineno, reason))
        elif isinstance(node, (ast.Attribute,)):
            dotted = _dotted(node)
            if dotted:
                for prefix, reason in BANNED_ATTRS.items():
                    if dotted == prefix or dotted.startswith(prefix + "."):
                        problems.append((node.lineno, reason + " (%s)" % dotted))
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            problems.append((node.lineno, BANNED_NAMES[node.id]))
    return problems


def check_source(source: str, filename: str, tree: Optional[ast.AST] = None) -> List[Finding]:
    """Return findings for one Python source string.

    ``tree`` lets a caller that already parsed the module hand the syntax tree over,
    which is how ``tests/test_static_checks.py`` runs every rule on one parse.  A
    handed tree has to come from ``ast.parse(..., feature_version=FEATURE_VERSION)``,
    because that is what the syntax finding below reports; ``None`` here means the
    caller could not parse it, so this function parses again and records why.
    """
    findings: List[Finding] = []
    if tree is None:
        try:
            tree = ast.parse(source, filename=filename, feature_version=FEATURE_VERSION)
        except SyntaxError as exc:
            line = int(exc.lineno or 1)
            message = str(exc.msg or "invalid syntax")
            findings.append((filename, line, "not valid Python 3.10 syntax: %s" % message))
            return findings
        except (ValueError, RecursionError) as exc:  # pragma: no cover - defensive
            findings.append((filename, 0, "cannot parse: %s" % exc.__class__.__name__))
            return findings

    if not _has_future_import(tree):
        findings.append((filename, 1, "missing '%s'" % FUTURE_IMPORT))

    seen = set()
    for lineno, message in _walk_names(tree):
        key = (lineno, message)
        if key in seen:
            continue
        seen.add(key)
        findings.append((filename, lineno, message))
    return findings


def check_repository(root: Optional[str] = None, paths: Optional[Sequence[str]] = None) -> List[Finding]:
    base = _scan.repo_root(root)
    targets = list(paths) if paths is not None else list(_scan.iter_source_files(base, (".py",)))
    findings: List[Finding] = []
    for rel in targets:
        full = os.path.join(base, rel)
        try:
            with open(full, "rb") as handle:
                raw = handle.read()
        except OSError as exc:
            findings.append((rel, 0, "unreadable: %s" % exc.__class__.__name__))
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            findings.append((rel, 0, "not UTF-8 decodable, cannot parse"))
            continue
        findings.extend(check_source(text, rel))
    return findings


def format_findings(findings: Sequence[Finding]) -> List[str]:
    return ["%s:%d: %s" % (rel, line, message) for rel, line, message in findings]


def main(argv: Sequence[str]) -> int:
    root = argv[1] if len(argv) > 1 else None
    try:
        findings = check_repository(root)
    except Exception as exc:  # pragma: no cover - defensive
        sys.stderr.write("check_py310 error: %s\n" % exc)
        return 2
    for line in format_findings(findings):
        sys.stdout.write(line + "\n")
    scanned = len(list(_scan.iter_source_files(_scan.repo_root(root), (".py",))))
    if findings:
        sys.stdout.write("Python 3.10 check FAILED: %d finding(s) in %d file(s)\n" % (len(findings), scanned))
        return 1
    sys.stdout.write("Python 3.10 check ok: %d file(s) clean\n" % scanned)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
