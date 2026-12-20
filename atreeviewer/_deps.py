"""Runtime dependency and asset location helpers.

Two problems live here so that nothing else in the package has to know where
the checkout sits on disk:

``ensure_lz4``
    lz4 is a binary wheel that is not always installed into the interpreter
    that runs the viewer. A local package cache under ``<repo>/cache/pydeps``
    is added to ``sys.path`` on demand instead of installing anything.

``assets_dir``
    ``assets/`` is gitignored, so the git worktrees under ``worktrees/`` have no
    copy of the test assets. The real copy lives at the repository root, and the
    worktrees are nested below it, so walking up from this file finds it. The
    asset directory also parents archived builds of the trees under date-named
    subdirectories; those are never assets (see :func:`asset_files`).

Neither function imports Qt or wgpu.
"""

from __future__ import annotations

import importlib
import os
import re
import sys
from pathlib import Path
from typing import List, Optional

from .core.errors import AtreeIoError

PACKAGE_DIR = Path(__file__).resolve().parent

_ASSET_SUBPATH = Path("assets") / "yoshino_cherry_01"

#: Date-named subdirectories of the asset directory hold archived builds of the
#: trees, written by a superseded format and carrying the very file names the
#: shipped assets use.  Nothing may mistake one of them for the asset directory,
#: so the pattern lives in one place instead of being re-guessed per caller.
_ARCHIVE_DIR_PATTERN = re.compile(r"^\d{4}\.\d{1,2}\.\d{1,2}$")


def _ancestors(start):
    # type: (Path) -> List[Path]
    """Return ``start`` and every parent directory, nearest first."""
    out = []  # type: List[Path]
    cur = start
    while True:
        out.append(cur)
        parent = cur.parent
        if parent == cur:
            return out
        cur = parent


def _split_path_list(value):
    # type: (Optional[str]) -> List[Path]
    if not value:
        return []
    return [Path(part) for part in value.split(os.pathsep) if part.strip()]


def _candidate_paths(name):
    # type: (str) -> List[Path]
    """Ancestor directories holding ``name``, nearest ancestor first."""
    return [anc / name for anc in _ancestors(PACKAGE_DIR) if (anc / name).is_dir()]


def _first_dir(predicate):
    # type: (object) -> Optional[Path]
    for anc in _ancestors(PACKAGE_DIR):
        if predicate(anc):
            return anc
    return None


def repo_root():
    # type: () -> Path
    """Best guess at the repository root as seen from this package.

    A directory that carries an ``assets`` folder wins, because that is the
    checkout that holds the test data. Worktree checkouts have no ``assets``
    directory (it is gitignored), so the search continues to the real root. When
    nothing matches, the first directory holding ``.git`` is used, and failing
    that the parent of the package directory.
    """
    found = _first_dir(lambda d: (d / "assets").is_dir())
    if found is None:
        found = _first_dir(lambda d: (d / ".git").exists())
    if found is None:
        found = PACKAGE_DIR.parent
    return found


def _drop_archive_dir(path):
    # type: (Path) -> Path
    """Resolve ``path`` away from an archived-build directory, if it names one.

    The archives sit one level inside the asset directory and duplicate the file
    names of the shipped assets in a retired format, so a directory whose own
    name is a date under ``yoshino_cherry_01`` is corrected to its parent.  This
    only catches the archive shape; an unrelated directory is passed through
    untouched because guessing about it would break a legitimate override.
    """
    resolved = Path(path)
    try:
        name = resolved.resolve().name
    except OSError:  # pragma: no cover - unreadable link target
        name = resolved.name
    if _ARCHIVE_DIR_PATTERN.match(name) and resolved.parent.name == _ASSET_SUBPATH.name:
        return resolved.parent
    return resolved


def assets_dir():
    # type: () -> Path
    """Directory holding the shipped ``.atree`` test assets.

    Order, per the shared contract: ``ATREEVIEWER_ASSETS`` when set, otherwise
    the first existing ``assets/yoshino_cherry_01`` found while walking up from
    the package directory, otherwise that path under the repository root even
    when it does not exist (callers report the missing file).

    An override that lands in an archived-build subdirectory (``2026.6.5`` and
    friends) is corrected to the asset directory itself: the archives hold a
    retired format under the same file names, and the version check belongs to
    the loader, not to a directory pick that was meant to point at assets.
    """
    override = os.environ.get("ATREEVIEWER_ASSETS")
    if override:
        return _drop_archive_dir(Path(override))
    for anc in _ancestors(PACKAGE_DIR):
        cand = anc / _ASSET_SUBPATH
        if cand.is_dir():
            return cand
    return repo_root() / _ASSET_SUBPATH


def asset_files(directory=None):
    # type: (Optional[Path]) -> List[Path]
    """The shipped ``.atree`` files sitting directly in ``directory``.

    Deliberately one level deep, never recursive: the archive subdirectories of
    the asset directory carry same-named files of a retired format, and an
    ascending walk would serve those to a caller that asked for the assets.
    """
    base = Path(directory) if directory is not None else assets_dir()
    base = _drop_archive_dir(base)
    try:
        return sorted(p for p in base.glob("*.atree") if p.is_file())
    except OSError:  # pragma: no cover - unreadable directory
        return []


def pydeps_dirs():
    # type: () -> List[Path]
    """Directories that may hold an unpacked lz4, most preferred first."""
    out = _split_path_list(os.environ.get("ATREEVIEWER_PYDEPS"))
    out.extend(_candidate_paths(Path("cache") / "pydeps"))
    return out


def ensure_lz4():
    # type: () -> object
    """Import and return ``lz4.frame``, bootstrapping ``sys.path`` if needed.

    Raises :class:`AtreeIoError` when the module cannot be found, telling the
    user to install it rather than silently doing it.
    """
    try:
        return importlib.import_module("lz4.frame")
    except ImportError:
        pass

    inserted = []  # type: List[str]
    for cand in pydeps_dirs():
        text = str(cand)
        if text in sys.path:
            continue
        sys.path.insert(0, text)
        inserted.append(text)
    if inserted:
        importlib.invalidate_caches()

    try:
        return importlib.import_module("lz4.frame")
    except ImportError as exc:
        search = ", ".join(str(p) for p in pydeps_dirs()) or "no cache/pydeps found"
        raise AtreeIoError(
            "lz4 is required to read compressed .atree files but is not "
            "importable (%s). Run: pip install lz4. Searched: %s" % (exc, search)
        )


def lz4_available():
    # type: () -> bool
    """True when ``lz4.frame`` can be imported, bootstrapping the path first."""
    try:
        ensure_lz4()
    except AtreeIoError:
        return False
    return True
