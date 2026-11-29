"""Repository file enumeration shared by the static check tools.

Owner: dev4. Used by tools/check_ascii.py, tools/check_py310.py and
tests/selftest.py so that every static check walks exactly the same file set.

The file list comes from git (tracked files plus untracked files that are not
ignored). That automatically excludes the gitignored ``assets/``, ``cache/`` and
``worktrees/`` directories, which hold multi megabyte binary inputs that are not
part of the deliverable.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Iterable, List, Optional, Sequence

# Directories that never contain deliverable sources.
PRUNED_DIRS = frozenset(
    [
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "build",
        "dist",
        "node_modules",
        ".venv",
        "venv",
    ]
)

# Extensions that are binary by nature and must not be read as text.
BINARY_SUFFIXES = frozenset(
    [
        ".atree",
        ".usd",
        ".usda",
        ".usdc",
        ".usdz",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".tga",
        ".tif",
        ".tiff",
        ".exr",
        ".hdr",
        ".ico",
        ".glb",
        ".gltf",
        ".obj",
        ".fbx",
        ".zip",
        ".gz",
        ".7z",
        ".rar",
        ".pyc",
        ".pyo",
        ".so",
        ".dll",
        ".exe",
        ".lib",
        ".a",
        ".pdb",
        ".mp4",
        ".avi",
        ".wav",
        ".mp3",
    ]
)

# Names that are never scanned even when git reports them.
PRUNED_NAMES = frozenset(["Thumbs.db"])


def repo_root(explicit: Optional[str] = None) -> str:
    """Return the directory the scan is rooted at."""
    if explicit:
        return os.path.abspath(explicit)
    here = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.dirname(here)
    if os.path.isdir(os.path.join(candidate, ".git")) or os.path.isfile(
        os.path.join(candidate, ".git")
    ):
        return candidate
    return os.getcwd()


def _git_files(root: str) -> Optional[List[str]]:
    """Ask git for the deliverable file list, or None when git is unusable."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout
    if not raw:
        return []
    paths = [item.decode("utf-8", "surrogateescape") for item in raw.split(b"\0") if item]
    out: List[str] = []
    for rel in paths:
        full = os.path.join(root, rel.replace("/", os.sep))
        if os.path.isfile(full):
            out.append(rel.replace("\\", "/"))
    return out


def _walk_files(root: str) -> List[str]:
    """Fallback enumeration used when git is not available."""
    out: List[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in PRUNED_DIRS]
        for name in filenames:
            if name in PRUNED_NAMES:
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace("\\", "/")
            if any(part in PRUNED_DIRS for part in rel.split("/")):
                continue
            out.append(rel)
    out.sort()
    return out


def iter_source_files(root: Optional[str] = None, suffixes: Optional[Sequence[str]] = None) -> Iterable[str]:
    """Yield repository-relative paths of scannable text files.

    ``suffixes`` optionally restricts the result, e.g. (".py",).
    """
    base = repo_root(root)
    listing = _git_files(base)
    if listing is None:
        listing = _walk_files(base)
    wanted = tuple(s.lower() for s in suffixes) if suffixes else None
    for rel in sorted(set(listing)):
        lower = rel.lower()
        if wanted is not None and not lower.endswith(wanted):
            continue
        if lower.endswith(".pyc"):
            continue
        if os.path.splitext(lower)[1] in BINARY_SUFFIXES:
            continue
        yield rel


def abspath(rel: str, root: Optional[str] = None) -> str:
    return os.path.join(repo_root(root), rel)


def _main(argv: Sequence[str]) -> int:
    base = repo_root(argv[1] if len(argv) > 1 else None)
    for rel in iter_source_files(base):
        print(rel)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
