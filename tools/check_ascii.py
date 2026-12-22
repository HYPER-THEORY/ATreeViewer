"""Pure ASCII checker for every text file in the repository.

Hard project rule: no source, shader or configuration file may hold a byte above
0x7F. This tool reports each violation as ``path:line:col`` so it can be pasted
into an editor.

The translated documentation set is the one exempted scope: ``README.md`` and
everything under ``docs/`` are Chinese prose, so they are excluded below and every
other path keeps the ASCII rule unchanged.

Run directly::

    python tools/check_ascii.py [repo_root]

or import :func:`check_repository` from tests/selftest.py. Exit status is 0 when
clean, 1 when violations were found, 2 on an internal error.
"""

from __future__ import annotations

import os
import sys
from typing import List, Optional, Sequence, Tuple

try:  # script execution
    import _scan  # type: ignore
except ImportError:  # pragma: no cover - imported as tools.check_ascii
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import _scan  # type: ignore

Finding = Tuple[str, int, int, str]

MAX_REPORTED_PER_FILE = 8

#: Repository-relative paths allowed to hold non ASCII bytes: the Chinese
#: documentation. A trailing "/" makes the entry a directory prefix.
TRANSLATED_PATHS = ("README.md", "docs/")


def is_translated(rel: str) -> bool:
    """Return True when ``rel`` is exempt from the ASCII rule."""
    normalised = rel.replace("\\", "/")
    for prefix in TRANSLATED_PATHS:
        if prefix.endswith("/") and normalised.startswith(prefix):
            return True
        if normalised == prefix:
            return True
    return False


def scan_bytes(data: bytes) -> List[Tuple[int, int, int]]:
    """Return (line, column, byte_value) for every non ASCII byte."""
    hits: List[Tuple[int, int, int]] = []
    line = 1
    col = 1
    for value in data:
        if value >= 0x80:
            hits.append((line, col, value))
        if value == 0x0A:
            line += 1
            col = 1
        else:
            col += 1
    return hits


def check_repository(root: Optional[str] = None, paths: Optional[Sequence[str]] = None) -> List[Finding]:
    """Scan the repository and return one finding per offending byte."""
    base = _scan.repo_root(root)
    targets = list(paths) if paths is not None else list(_scan.iter_source_files(base))
    targets = [rel for rel in targets if not is_translated(rel)]
    findings: List[Finding] = []
    for rel in targets:
        full = os.path.join(base, rel)
        try:
            with open(full, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            findings.append((rel, 0, 0, "unreadable: %s" % exc.__class__.__name__))
            continue
        hits = scan_bytes(data)
        for index, (line, col, value) in enumerate(hits[:MAX_REPORTED_PER_FILE]):
            message = "byte 0x%02X is not ASCII" % value
            findings.append((rel, line, col, message))
        if len(hits) > MAX_REPORTED_PER_FILE:
            findings.append(
                (rel, 0, 0, "%d more non ASCII bytes in this file" % (len(hits) - MAX_REPORTED_PER_FILE))
            )
    for rel in targets:
        if any(ord(ch) > 127 for ch in rel):
            findings.append((rel, 0, 0, "file name is not ASCII"))
    return findings


def format_findings(findings: Sequence[Finding]) -> List[str]:
    lines: List[str] = []
    for rel, line, col, message in findings:
        if line:
            lines.append("%s:%d:%d: %s" % (rel, line, col, message))
        else:
            lines.append("%s: %s" % (rel, message))
    return lines


def main(argv: Sequence[str]) -> int:
    root = argv[1] if len(argv) > 1 else None
    try:
        findings = check_repository(root)
    except Exception as exc:  # pragma: no cover - defensive
        sys.stderr.write("check_ascii error: %s\n" % exc)
        return 2
    for line in format_findings(findings):
        sys.stdout.write(line + "\n")
    scanned = len([rel for rel in _scan.iter_source_files(_scan.repo_root(root)) if not is_translated(rel)])
    if findings:
        sys.stdout.write("ASCII check FAILED: %d finding(s) in %d file(s)\n" % (len(findings), scanned))
        return 1
    sys.stdout.write("ASCII check ok: %d file(s) clean\n" % scanned)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
