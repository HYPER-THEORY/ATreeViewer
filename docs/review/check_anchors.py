r"""Anchor liveness checker for the manuals (dev8, S5-E1 round 5, docs/CONTRACT.md 10.91).

Every manual here cites product code so a reader can find the fact behind a claim. Three rounds of
this wave proved that a bare ``file.py:1234`` cite dies on the first merge into that file, while a
cite that names the symbol owning the fact survives it. This script measures which cites are still
alive, so ``docs/`` and ``README.md`` can be kept honest without re-reading four thousand lines.

Forms it understands, in the order 10.91 ranks them:

    `path/file.py:symbol`             a near-symbol anchor; the symbol must exist in that file
    `path/file.py::symbol`            the same, spelled the way a docstring cross-reference reads
    `path/file.py:symbol` (`:123`)    the same with a locator; the number must land inside the
                                      block that symbol opens. Only the first locator after an
                                      anchor is held to that, because a later number on the line
                                      is often a call site deliberately outside the block.
    `path/file.py:123` / `:123-456`   a bare numeric cite; checked, but counted as churn-prone
    a later `:123`              inherits the last file (and last symbol) named in the same
                                paragraph; a blank line ends the paragraph and the inheritance.
                                A lone `symbol` token updates the symbol too, so a cite that lists
                                two functions attributes each locator to the one before it.

Resolution: a cited path is matched against an index of every ``.py`` in the tree (``cache``,
``build``, ``dist``, ``.git``, ``worktrees``, ``__pycache__`` excluded), first by relative path, then
by any path ending with it, then by a unique basename. An ambiguous basename is reported instead of
guessed. Non-Python cites (the builder's ``.cpp`` files) are deliberately ignored: they are outside
this tree, so liveness cannot be measured here and 10.91 requires them to be labelled as such.

Checks, each of which is a defect:
    file      the cited file does not exist anywhere in the tree
    range     the number is past the end of the file, or a range runs backwards
    blank     the cited line is empty -- the signature of a cite that survived a move
    symbol    the named symbol is not a def, class or module constant in that file
    locator   the number contradicts the block opened by the symbol on the same line

Usage (from the repository root):

    py -X utf8 docs/review/check_anchors.py                    # README.md + docs tree
    py -X utf8 docs/review/check_anchors.py docs/FORMAT.md     # one file
    py -X utf8 docs/review/check_anchors.py --summary          # one line per file, no defect detail
    py -X utf8 docs/review/check_anchors.py --verbose          # every check kind, every file
    py -X utf8 docs/review/check_anchors.py --strict           # count the dated logs as live too

Exit status: 0 with no live defects, 1 with any, 2 on a usage error. Bare-number counts are reported
and never fatal: 10.91 allows them for module constants, for labelled history, and for sources that
are not in this tree. A dated log under ``docs/review/`` is reported and, without ``--strict``, left
out of the exit status, because its numbers are the record of the round that wrote them.

Four exemptions, all from 10.91, are counted but never fatal: numbers in a paragraph that labels
itself a snapshot ("at the snapshot", "the older tree", "predates", ...) are history rather than a
dead anchor, and the same label covers a file the sentence says was deleted or is not in this tree;
a cite under ``cache/`` is a throwaway probe the ruling says was deleted; and a bare name that
states a file kind (``__init__.py``, ``__main__.py``) or the convention's own placeholder
(``file.py``) names no one file. A named symbol is never exempt, because the name is what the
convention promises to keep true.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

SKIP_DIRS = {"cache", "build", "dist", ".git", "worktrees", "__pycache__", ".venv", "node_modules"}
DEFAULT_TARGETS = ("README.md", "docs")
CURRENT_REVIEW = {"bake_manifest.md", "v4_truth.md"}
STATS_KEYS = ("symbol", "bare", "locator", "historical", "scratch", "generic")

FILE_RE = re.compile(
    r"`([A-Za-z0-9_.\\/-]+\.py)(?:::([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?))?(?::([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?))?(?::(\d+)(?:\s*-\s*(\d+))?)?`"
)
LOC_RE = re.compile(r"`:(\d+)(?:\s*-\s*(\d+))?`")
SYM_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)`")
DEF_RE = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
CONST_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=]+)?=")
TAIL_RE = re.compile(r"^[)\]}#,\\]|^\s*(?:if|else|elif|except|finally|for|while|return|yield|#)")

# Names that describe a kind of file, or the placeholder the convention is written against, rather
# than one file: a ruling that says "each owner creates the `__init__.py` files it owns", or that
# speaks of `file.py:NNN` cites in the abstract, cites nothing, so an unresolvable name is not a defect.
GENERIC_NAMES = {"__init__.py", "__main__.py", "setup.py", "conftest.py", "file.py"}

# A paragraph that says out loud that its numbers are a snapshot is exempt from the numeric checks:
# 10.91 keeps `` `file.py:NNN` `` for live anchors, and a ruling that records "this is what the cite
# said on commit a1221c6" is evidence, not an anchor. The marker words are deliberately few and each
# is a sentence a reader would recognise as a labelling, not a hedge.
HIST_MARKERS = (
    "at the snapshot",
    "the snapshot",
    "older tree",
    "that tree",
    "had moved",
    "at the time",
    "predate",
    "quoted here as",
    "does not exist",
    "no longer exist",
    "are deleted",
    "is deleted",
    "was deleted",
    "were deleted",
)


def iter_python_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if name.endswith(".py"):
                yield os.path.join(dirpath, name)


def build_index(root):
    by_rel = {}
    by_name = {}
    for path in iter_python_files(root):
        rel = os.path.relpath(path, root).replace("\\", "/")
        by_rel[rel] = path
        by_name.setdefault(os.path.basename(rel), []).append(rel)
    return by_rel, by_name


def read_lines(path):
    with open(path, "rb") as handle:
        raw = handle.read()
    return raw.decode("utf-8", "replace").replace("\r\n", "\n").split("\n")


def symbol_blocks(lines):
    """symbol -> every (open line, close line) its def/class opens, 1-based.

    A name can open more than one block -- the same method on two classes in one module -- so all
    of them are kept and a locator is live when it falls inside any one.
    """
    blocks = {}
    for idx, line in enumerate(lines):
        match = DEF_RE.match(line)
        if not match or line.lstrip().startswith(("#", "@")):
            continue
        indent = len(line) - len(line.lstrip())
        end = len(lines)
        for nxt in range(idx + 1, len(lines)):
            row = lines[nxt]
            if not row.strip():
                continue
            if (len(row) - len(row.lstrip())) <= indent and not TAIL_RE.match(row):
                end = nxt
                break
        blocks.setdefault(match.group(1), []).append((idx + 1, end))
    return blocks


def known_symbols(lines):
    names = set(symbol_blocks(lines))
    for line in lines:
        match = CONST_RE.match(line)
        if match:
            names.add(match.group(1))
    return names


class Resolver(object):
    def __init__(self, root):
        self.by_rel, self.by_name = build_index(root)
        self.cache = {}
        self.lines = {}

    def resolve(self, cited):
        if cited in self.cache:
            return self.cache[cited]
        key = cited.replace("\\", "/").lstrip("./")
        found = None
        if key in self.by_rel:
            found = self.by_rel[key]
        else:
            suffix = "/" + key
            hits = sorted(rel for rel in self.by_rel if rel.endswith(suffix))
            if len(hits) == 1:
                found = self.by_rel[hits[0]]
            elif len(hits) > 1:
                found = ("ambiguous", hits)
            else:
                named = self.by_name.get(os.path.basename(key), [])
                if len(named) == 1:
                    found = self.by_rel[named[0]]
                elif named:
                    found = ("ambiguous", named)
        if found is None:
            answer = (None, "no such file in the tree")
        elif isinstance(found, tuple):
            answer = (None, "ambiguous basename: %s" % ", ".join(sorted(found[1])))
        else:
            answer = (found, None)
        self.cache[cited] = answer
        return answer

    def file_lines(self, path):
        if path not in self.lines:
            self.lines[path] = read_lines(path)
        return self.lines[path]


def check_number(resolver, path, number, end):
    """Return a list of (kind, why) defects for one numeric cite."""
    lines = resolver.file_lines(path)
    count = len(lines)
    problems = []
    if number > count:
        problems.append(("range", "past end of file (%d lines)" % count))
        return problems
    if end:
        if end > count:
            problems.append(("range", "range end past end of file (%d lines)" % count))
        elif end < number:
            problems.append(("range", "range runs backwards"))
    if not lines[number - 1].strip():
        problems.append(("blank", "cited line is empty"))
    return problems


def add_defect(defects, stats, historical, lineno, cited, symbol, number, kind, detail):
    """Record one defect, with the exemptions 10.91 grants.

    A numeric defect inside a labelled snapshot paragraph is history, not a dead anchor; the same
    label covers a *file* that the sentence itself says was deleted or is not in this tree. A cite
    under ``cache/`` is a throwaway probe the ruling says was deleted, and a bare name that states a
    file kind (``__init__.py``) or the placeholder (``file.py``) cites no one file. All four are
    counted, none is fatal. A missing *symbol* is always fatal: the name is what the convention
    promises to keep true.
    """
    marked = lineno <= len(historical) and historical[lineno - 1]
    if kind in ("blank", "range", "locator") and marked:
        stats["historical"] += 1
        return
    if kind == "file" and cited.replace("\\", "/").lstrip("./").startswith("cache/"):
        stats["scratch"] += 1
        return
    name = os.path.basename(cited.replace("\\", "/"))
    if kind == "file" and name in GENERIC_NAMES and not number and not symbol:
        stats["generic"] += 1
        return
    if kind == "file" and marked:
        stats["historical"] += 1
        return
    defects.append((lineno, cited, symbol, number, kind, detail))


def mark_history(body):
    """Per-line flags: True where the surrounding paragraph labels itself a snapshot.

    The marker usually lands on the sentence *after* the numbers ("... predates the rename, so it is
    quoted here as the snapshot"), so the whole paragraph is marked, not just the line that says it.
    A blank line ends the paragraph, as it does for cite inheritance.
    """
    flags = [False] * len(body)

    def fill(lo, hi):
        marked = any(any(marker in body[i].lower() for marker in HIST_MARKERS) for i in range(lo, hi))
        if marked:
            for i in range(lo, hi):
                flags[i] = True

    start = None
    for idx, line in enumerate(body):
        if line.strip():
            if start is None:
                start = idx
            continue
        if start is not None:
            fill(start, idx)
            start = None
    if start is not None:
        fill(start, len(body))
    return flags


def scan_document(resolver, path):
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-8", "replace").replace("\r\n", "\n")
    body = text.split("\n")
    historical = mark_history(body)
    defects = []
    stats = {key: 0 for key in STATS_KEYS}
    current = None
    current_symbol = None
    pending = False
    for lineno, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            current = None
            current_symbol = None
            pending = False
            continue
        events = [(m.start(), "file", m) for m in FILE_RE.finditer(line)]
        events += [(m.start(), "loc", m) for m in LOC_RE.finditer(line)]
        events += [(m.start(), "sym", m) for m in SYM_RE.finditer(line)]
        for _, kind, match in sorted(events, key=lambda item: item[0]):
            if kind == "sym":
                if current is None:
                    continue
                token = match.group(1)
                if token.split(".")[-1] in known_symbols(resolver.file_lines(current)):
                    current_symbol = token
                    pending = True
                continue
            if kind == "file":
                cited, dotted, symbol, number, end = match.groups()
                symbol = dotted or symbol
                resolved, why = resolver.resolve(cited)
                if resolved is None:
                    add_defect(defects, stats, historical, lineno, cited, symbol, number, "file", why)
                    current, current_symbol = None, None
                    continue
                current = resolved
                current_symbol = None
                pending = False
                if symbol:
                    stats["symbol"] += 1
                    current_symbol = symbol
                    pending = True
                    leaf = symbol.split(".")[-1]
                    if leaf not in known_symbols(resolver.file_lines(resolved)):
                        add_defect(defects, stats, historical, lineno, cited, symbol, number,
                                   "symbol", "no such symbol in file")
                        current_symbol = None
                if number:
                    stats["bare"] += 1
                    for problem, detail in check_number(resolver, resolved, int(number),
                                                        int(end) if end else None):
                        add_defect(defects, stats, historical, lineno, cited, symbol, number,
                                   problem, detail)
                continue
            number, end = int(match.group(1)), int(match.group(2) or 0) or None
            stats["locator"] += 1
            if current is None:
                continue
            for problem, detail in check_number(resolver, current, number, end):
                add_defect(defects, stats, historical, lineno, os.path.basename(current),
                           current_symbol, str(number), problem, detail)
            if current_symbol and pending:
                pending = False
                blocks = symbol_blocks(resolver.file_lines(current))
                spans = blocks.get(current_symbol.split(".")[-1]) or []
                if spans and not any(lo <= number <= hi for lo, hi in spans):
                    add_defect(defects, stats, historical, lineno, os.path.basename(current),
                               current_symbol, str(number), "locator",
                               "outside %s (%s)" % (current_symbol, ", ".join(
                                   "%d-%d" % pair for pair in spans)))
    return defects, stats


def collect_targets(root, targets):
    files = []
    for target in targets:
        path = os.path.join(root, target.replace("/", os.sep))
        if os.path.isdir(path):
            for dirpath, dirnames, filenames in os.walk(path):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
                for name in sorted(filenames):
                    if name.endswith(".md"):
                        files.append(os.path.join(dirpath, name))
        elif os.path.isfile(path):
            files.append(path)
        else:
            raise SystemExit("usage error: no such target: %s" % target)
    return files


def is_dated_log(rel):
    """True for a per-round log under ``docs/review/``, false for the two live evidence docs.

    A gate log records what its own round measured, so its numbers belong to the tree that round
    saw; rewriting them to follow a later merge would destroy the record the log exists to keep.
    10.91 therefore counts a log's dead cites and reports them without making them fatal, and
    ``--strict`` is there for the round that wants to clean a log up. ``bake_manifest.md`` and
    ``v4_truth.md`` are the shipped measurements, so they are held to the live rule.
    """
    return rel.startswith("docs/review/") and os.path.basename(rel) not in CURRENT_REVIEW


def main(argv=None):
    parser = argparse.ArgumentParser(description="check that manual anchors still resolve")
    parser.add_argument("targets", nargs="*", default=list(DEFAULT_TARGETS))
    parser.add_argument("--root", default=".", help="repository root to index (default: cwd)")
    parser.add_argument("--summary", action="store_true", help="one line per file, defects collapsed")
    parser.add_argument("--verbose", action="store_true", help="print every file line, defects listed")
    parser.add_argument("--strict", action="store_true",
                        help="make a dated log under docs/review/ fatal too")
    args = parser.parse_args(argv)

    root = os.path.abspath(args.root)
    resolver = Resolver(root)
    files = collect_targets(root, args.targets)
    kinds = {key: 0 for key in STATS_KEYS}
    total_defects = 0
    log_defects = 0
    for path in files:
        defects, stats = scan_document(resolver, path)
        rel = os.path.relpath(path, root).replace("\\", "/")
        for key in kinds:
            kinds[key] += stats[key]
        dated = is_dated_log(rel) and not args.strict
        if dated:
            log_defects += len(defects)
        else:
            total_defects += len(defects)
        print("%-34s anchors: symbol %4d, bare %4d, locators %4d, history %4d, scratch %3d, "
              "generic %3d, defects %4d%s"
              % (rel, stats["symbol"], stats["bare"], stats["locator"], stats["historical"],
                 stats["scratch"], stats["generic"], len(defects), " (dated log)" if dated else ""))
        if (args.summary and not args.verbose) or (dated and not args.verbose):
            continue
        for lineno, cited, symbol, number, kind, why in defects:
            print("    line %5d  %s%s%s  %s: %s"
                  % (lineno, cited, ":" + symbol if symbol else "", ":" + number if number else "", kind, why))
    print("TOTAL  files %d, symbol anchors %d, bare numeric cites %d, in-line locators %d, "
          "historical cites %d, scratch cites %d, generic cites %d, live defects %d, log cites %d"
          % (len(files), kinds["symbol"], kinds["bare"], kinds["locator"], kinds["historical"],
             kinds["scratch"], kinds["generic"], total_defects, log_defects))
    return 1 if total_defects else 0


if __name__ == "__main__":
    sys.exit(main())
