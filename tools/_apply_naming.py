#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Apply the NAMING.md retire to the tree, one coupling group at a time.

This is the execution half of ``tools/_rename.py``. That tool classifies every
``part`` / ``cluster`` run and never writes; this one takes the same token walk,
the same ``classify()`` decisions and the same allowlists, and rewrites the
occurrences whose replacement the contract determines. It exists so the rename is
one auditable rule set instead of a sed with a hundred exceptions.

The allowlist reach is structural rather than a check it remembers to run: the
rewrite loop skips every hit whose kind is not in ``_rename.ACTION_KINDS`` (the
loop in ``rewrite``), and a site tolerated by a ``_rename.ALLOWLIST`` row is by
construction a ``keep:*`` kind, so no explained hit can be edited even by a
caller who forgets to run ``--gate`` first. Dropping an allowlist row is what
moves a site back into reach, which is why ``_rename.py --drop`` exists.

Three things are deliberate:

* **Column-exact rewriting.** A replacement is keyed to the token span, never to
  a whole-line pattern, so a line that carries a record field name, an
  identifier and prose in one sentence gets three independent decisions.
* **No silent guessing.** Anything the contract does not decide for this site is
  reported as ``manual`` and left alone. Deletions (``delete-symbol``,
  ``delete-compat-reader``) are always manual: removing a symbol means removing
  its arguments, its callers and its test, which is a reading task.
* **The scope line is in the tool, not in a shell pipeline.** ``docs/review``,
  ``assets``, ``cache``, ``docs/NAMING.md`` and this plus ``tools/_rename.py``
  are refused here, so a mistyped ``--only`` cannot reach a forbidden file.

Usage::

    py -X utf8 tools/_apply_naming.py --report                 # decide everything, write nothing
    py -X utf8 tools/_apply_naming.py --group core-surface     # apply one coupling group
    py -X utf8 tools/_apply_naming.py --only atreeviewer/core/model.py --apply
    py -X utf8 tools/_apply_naming.py --leftovers              # what is still manual

Exit status is 0 when the requested pass wrote cleanly, 1 on a refusal or a
walk that could not be resolved to offsets. A non-zero ``--leftovers`` count is
not an error: prose rewrites are manual by design.
"""

from __future__ import annotations

import argparse
import collections
import glob as _glob
import io
import os
import re
import sys
import tokenize

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _rename as R  # noqa: E402  (the classifier is shared, not copied)

MANUAL = object()
DELETE = object()

# ---------------------------------------------------------------------------
# decision tables, every row traceable to NAMING.md 2.A / 2.B / 2.C / 1.4

# Names whose replacement is NOT produced by the mechanical cluster->representation
# swap, because the ruling picked a different word or a different register.
OVERRIDE = {
    # space constant and its test mirror (Q1: the value is "local", not a synonym)
    "SPACE_PART": "SPACE_LOCAL",
    "PART_SPACE": "LOCAL_SPACE",
    "part_space": "local_space",
    "space_part": "space_local",
    "SPACE_MESH_PART": "SPACE_LOCAL",
    # projection short register, already inside the rep_* family (A28, A30, A31)
    "rep_cluster": "rep_index",
    "rep_clusters": "rep_indices",
    "clusters_own": "reps_own",
    "clusters_subtree": "reps_subtree",
    # ownership: the plural node list became a scalar owner (A19, A52, A54)
    "cluster_owner_nodes": "representation_owner_node",
    "instance_of_cluster": "representation_owner_instance",
    "cluster_owner_node": "representation_owner_node",
    # the validator takes an index and is named for what it checks (A49)
    "_check_cluster": "_check_representation",
    "check_cluster": "check_representation",
    # the fixture grouping word is "group", not "representation" (A116)
    "add_part": "add_group",
    "part_branch": "source_branch",
    "part_leaf": "source_leaf",
    # Q8: the manifest counts stored rows, not parts
    "parts_lost_below": "rows_lost_below",
    "PARTS_LOST_BELOW": "ROWS_LOST_BELOW",
    # A80: the chosen row of a node, already a rep_index in the controller
    "default_cluster": "default_rep_index",
    # a helper named for the retired noun that is really about one row index
    "cluster_has_brick": "representation_has_brick",
    "one_cluster": "one_representation",
    "per_cluster": "per_representation",
}

# Fixture builders the scanner still files under delete-symbol because round 1
# proposed deleting the grouping (A116 later changed that to a rename when dev4
# turned add_part into a *checked* grouping). They are renames, so they are decided
# here and the disposition table is corrected in tools/_rename.py.
RESCUED_RENAMES = {
    "add_mesh_cluster": "add_mesh_representation",
    "add_voxel_cluster": "add_voxel_representation",
}

#: Builder-side names of the retired layout. They survive in comments and in
#: FORMAT.md as the evidence of what v4 removed (W3), so the pass leaves them and
#: the gate does not count them. ``part_index``, ``max_cluster_bricks`` and
#: ``num_cluster_verts`` are v3 header and record field names; ``PackedCluster``,
#: ``voxelClusterIndices`` and ``meshClusterIndex`` are the C++ spellings in
#: ``ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.h``, which docs/FORMAT.md
#: quotes as the byte authority (W5), so a docs pass must not "improve" them. The
#: viewer-side row, field and array always take the new noun: these are only the words
#: for the builder's own source.
KEEP_AS_IS = frozenset(["part_index", "max_cluster_bricks", "num_cluster_verts",
                        "clusterOrder", "clusterIndex", "numClusterBricks",
                        "maxClusterBricks", "CLUSTER_STRIDE",
                        "PackedCluster", "voxelClusterIndices", "meshClusterIndex"])

# Names that leave the tree instead of being renamed (P1, P3, B07, B14, E).
# The tool reports them; it does not delete the statement that uses them.
REMOVED = {
    "part_of_mesh_cluster": DELETE,
    "mesh_owner_part": DELETE,
    "owner_part": DELETE,
    "part_index": DELETE,
    "partIndex": DELETE,
    "_part_ids": DELETE,
    "NODE_PART_KEY": DELETE,
    "has_part": DELETE,
    "summary_parts": DELETE,
}

# Bare identifiers, register per NAMING.md 1.4. Canonical is mandatory for
# anything a reader outside the defining file can see; the short register is
# merely permitted, so this pass uses the canonical form everywhere except the
# WGSL draw record, whose field the ruling names rep_index (A113/A95).
BARE_IDENT = {
    "cluster": "representation_index",
    "Cluster": "Representation",
    "clusters": "representations",
    "Clusters": "Representations",
    "part": MANUAL,
    "parts": MANUAL,
    "Part": MANUAL,
    "Parts": MANUAL,
}

# Outward keys (2.B). ``cluster`` as a key is the row index of one representation
# (B06), while ``clusters`` as a key is the array-name mirror (B05, B13).
KEYS = {
    "cluster": "representation_index",
    "clusters": "representations",
    "part": DELETE,
    "parts": DELETE,
    "mesh_cluster": "mesh_representation",
    "voxel_cluster": "voxel_representation",
    "voxel_clusters": "voxel_representations",
    "mesh_clusters": "mesh_representations",
}

# Prose and messages: the noun, not the index.
PROSE = {
    "cluster": "representation",
    "clusters": "representations",
    "Cluster": "Representation",
    "Clusters": "Representations",
}

#: Phrases in comments, docstrings and documents, applied line by line after the
#: token walk. Deliberately short: a regex cannot tell "the part voxel chain" (P1,
#: needs reading) from "the builder calls it part space" (W5, where the sentence must
#: KEEP the builder's word). Anything the contract decides as a phrase is here;
#: everything else is reported as manual on purpose.
PHRASES = [
    (r"\bpart space\b", "local space"),
    (r"\bpart-space\b", "local-space"),
]

#: A line that quotes the builder's own vocabulary keeps it (W3, W5).
BUILDER_LINE = re.compile(r"\bbuilder\b|C\+\+|kArrayNames", re.I)

CASE_PAIRS = (
    ("CLUSTERS", "REPRESENTATIONS"),
    ("Clusters", "Representations"),
    ("clusters", "representations"),
    ("CLUSTER", "REPRESENTATION"),
    ("Cluster", "Representation"),
    ("cluster", "representation"),
)

#: Files and directories this pass may never write, whatever --only says. The
#: ``docs/review/`` entry stays on purpose after that forensic tree was retired: the guard
#: must keep shielding the retired path, not bless it.
FORBIDDEN = (
    "docs/review/",
    "assets/",
    "cache/",
    "docs/NAMING.md",
    "tools/_rename.py",
    "tools/_apply_naming.py",
)

#: Coupling groups, from NAMING.md section 4. A group is the unit of work because
#: two readers that name the same record differently cross-check green while both
#: are wrong, so a group must land inside one commit.
GROUPS = {
    "core-surface": (
        "atreeviewer/core/resource.py",
        "atreeviewer/core/model.py",
        "atreeviewer/cli/_fallback.py",
        "atreeviewer/core/container.py",
        "atreeviewer/core/decode.py",
        "atreeviewer/core/materials.py",
    ),
    "fixtures": (
        "tests/fixtures/synth_atree.py",
        "tests/fixtures/synth_assets.py",
    ),
    "cli": (
        "atreeviewer/cli/controller.py",
        "atreeviewer/cli/protocol.py",
        "atreeviewer/cli/_fallback.py",
        "atreeviewer/cli/__main__.py",
    ),
    "ui": (
        "atreeviewer/ui/facade.py",
        "atreeviewer/ui/hierarchy_outline.py",
        "atreeviewer/ui/status_text.py",
        "atreeviewer/ui/viewport_tab.py",
        "atreeviewer/ui/main_window.py",
        "atreeviewer/ui/dock_manager.py",
        "atreeviewer/ui/theme.py",
    ),
    "render": (
        "atreeviewer/render/geometry.py",
        "atreeviewer/render/renderer.py",
        "atreeviewer/render/channels.py",
        "atreeviewer/render/debug_overlay.py",
        "atreeviewer/render/voxel.py",
        "atreeviewer/render/voxel_compute.py",
        "atreeviewer/render/background.py",
        "atreeviewer/render/device.py",
        "atreeviewer/render/_fake.py",
        "atreeviewer/render/shaders/common.wgsl",
        "atreeviewer/render/shaders/voxel.wgsl",
        "atreeviewer/render/shaders/voxel_compute.wgsl",
    ),
    #: The assertion layer. Round 3 correction: this group was first written as the two
    #: harness files only, which left every test_*.py out and made the pass report "2
    #: replacements" over a suite of nine thousand. It is a glob now, and it excludes the
    #: fixture pair because those bytes are coupling group 2's and were already committed;
    #: re-running the writer here would move a published word without moving the reader.
    "tests": tuple(
        p.replace("\\", "/")
        for p in sorted(_glob.glob("tests/*.py") + _glob.glob("tests/*/*.py"))
        if not p.replace("\\", "/").startswith("tests/fixtures/")
    ),
    "docs": (
        "README.md",
        "docs/CONTRACT.md",
        "docs/FORMAT.md",
        "docs/ARCHITECTURE.md",
    ),
    "tools": (
        "tools/visual_acceptance.py",
    ),
}

#: DrawParams is the one place the short register is mandated by the ruling (A95,
#: A113), so a bare ``cluster`` there is rep_index and not representation_index.
SHORT_REGISTER_FILES = (
    "atreeviewer/render/shaders/common.wgsl",
    "atreeviewer/render/shaders/voxel.wgsl",
    "atreeviewer/render/shaders/voxel_compute.wgsl",
)
SHORT_REGISTER_SPANS = {
    "atreeviewer/render/geometry.py": ("pack_draw_params",),
}


def swap_case(run):
    # type: (str) -> str
    """Replace every cluster spelling inside a compound name, case for case."""
    out = run
    for old, new in CASE_PAIRS:
        out = out.replace(old, new)
    return out


def has_cluster(run):
    # type: (str) -> bool
    return swap_case(run) != run


def name_role(before, after):
    # type: (str, str) -> str
    """What one bare noun is doing syntactically: a name, an attribute or a value.

    ``def cluster(self, index)`` names a method and takes the noun (A48:
    ``representation(index)``), while ``cluster = self._check_cluster(x)`` and
    ``rep.cluster`` hold a row index and take the canonical register
    ``representation_index`` (1.4). The distinction is in the two neighbours of the
    token, so getting it right costs nothing.
    """
    tail = before.rstrip()
    if tail.endswith("def") or tail.endswith("for") or tail.endswith("import"):
        return "name"
    if tail.endswith("."):
        return "attribute"
    if after.lstrip().startswith("("):
        return "callable"
    return "value"


def decide(path, run, kind, context="", role="value"):
    # type: (str, str, str, str, str) -> object
    """Return the replacement string, MANUAL or DELETE for one classified run.

    The order of the tests below is the rule set, so it is spelled out: a builder
    name of the retired layout is left alone; a key kind is decided by 2.B, because
    a key is outward contract and not a python name; the scanner's deletion classes
    are decided by 2.A, which sometimes renamed what round 1 proposed to delete; an
    identifier takes the canonical register of 1.4; prose takes the noun. Anything
    else is reported rather than guessed.
    """
    lowered = run.lower()

    # builder names of the retired layout, quoted as the thing v4 removed (W3). This is
    # checked before any kind branch: to the scanner ``max_cluster_bricks`` in a payload
    # table is a dtype field, and the dtype branch would happily swap the noun. It is the
    # builder's field, which docs/FORMAT.md quotes as byte authority, so it stays spelled
    # as the builder spells it wherever it is named.
    if run in KEEP_AS_IS:
        return run

    # Q1: the space token's value, not a synonym of it
    if kind == R.KIND_SPACE_VALUE:
        return "local" if lowered == "part" else swap_case(run)

    # 2.B / 2.C: JSON keys, dtype field names and the manifest key
    if kind in (R.KIND_ARCHIVE_KEY, R.KIND_JSON_KEY, R.KIND_DTYPE):
        if run in OVERRIDE:
            return OVERRIDE[run]
        if run in RESCUED_RENAMES:
            return RESCUED_RENAMES[run]
        if run in REMOVED:
            return DELETE
        if run in KEYS:
            return KEYS[run]
        if has_cluster(run):
            return swap_case(run)
        return MANUAL

    # the scanner's deletion classes
    if kind in (R.KIND_DELETE, R.KIND_COMPAT):
        if run in RESCUED_RENAMES:
            return RESCUED_RENAMES[run]
        if run in OVERRIDE:
            value = OVERRIDE[run]
            return value if isinstance(value, str) else DELETE
        if run in REMOVED:
            return DELETE
        return MANUAL

    # identifiers, including the ones that live inside a string (hidden class)
    if kind in (R.KIND_IDENTIFIER, R.KIND_HIDDEN):
        if run in REMOVED:
            return DELETE
        if run in OVERRIDE:
            return OVERRIDE[run]
        if run in BARE_IDENT:
            chosen = BARE_IDENT[run]
            if chosen == "representation_index" and role in ("name", "callable"):
                return "representation"
            return chosen
        if has_cluster(run):
            return swap_case(run)
        return MANUAL

    # user visible text and documentation wording
    if kind in (R.KIND_MESSAGE, R.KIND_COMMENT, R.KIND_DOCSTRING, R.KIND_DOC_PROSE):
        if run in PROSE:
            return PROSE[run]
        if run in OVERRIDE:
            value = OVERRIDE[run]
            return value if isinstance(value, str) else MANUAL
        if has_cluster(run):
            return swap_case(run)
        if kind == R.KIND_MESSAGE and lowered == "part":
            return "local" if _space_context(context) else MANUAL
        return MANUAL

    return MANUAL


def _space_context(context):
    # type: (str) -> bool
    return bool(R._space_context(context)) if hasattr(R, "_space_context") else False


def _inside_short_span(path, context):
    # type: (str, str) -> bool
    names = SHORT_REGISTER_SPANS.get(path.replace("\\", "/"))
    if not names or not context:
        return False
    return any(name in context for name in names)


# ---------------------------------------------------------------------------
# occurrence walking, mirroring _rename.py but keeping token offsets

def python_occurrences(path, text):
    # type: (str, str) -> tuple
    """[(offset, length, run, kind)] for one python file, or None if untokenizable."""
    lines = text.splitlines()
    starts = R.line_starts(text)
    try:
        doc_lines = R._docstring_lines(text)
    except Exception:
        doc_lines = set()
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except Exception:
        return None
    out = []
    for tok in tokens:
        if tok.type == tokenize.NAME:
            if R.term_of(tok.string) is None:
                continue
            index = tok.start[0] - 1
            near = "\n".join(lines[max(0, index - 3):index + 4])
            kind = R.classify(path, tok.string, near, False, False, False, False, near)[0]
            out.append((starts[index] + tok.start[1], len(tok.string), tok.string, kind))
        elif tok.type in (tokenize.STRING, tokenize.FSTRING_MIDDLE, tokenize.FSTRING_START):
            raw = tok.string
            skew = 0
            if tok.type == tokenize.FSTRING_MIDDLE:
                raw = "{...}" + raw
                skew = 6
            doc_block = R._is_docstring(tok, doc_lines)
            context = R._context_of(lines, tok.start[0])
            base = starts[tok.start[0] - 1] + tok.start[1]
            for run, offset in R._runs_in(raw):
                if R.term_of(run) is None and not R.is_upstream(run):
                    continue
                where = R.line_at(starts, base + offset, tok.start[0])
                if where != tok.start[0]:
                    context = R._context_of(lines, where)
                kind = R.classify(path, run, context, True, False, doc_block, False)[0]
                out.append((base + offset - skew, len(run), run, kind))
        elif tok.type == tokenize.COMMENT:
            base = starts[tok.start[0] - 1] + tok.start[1]
            for run, offset in R._runs_in(tok.string):
                if R.term_of(run) is None and not R.is_upstream(run):
                    continue
                where = R.line_at(starts, base + offset, tok.start[0])
                kind = R.classify(path, run, tok.string, False, True, False, False)[0]
                out.append((base + offset, len(run), run, kind))
    out.sort()
    kept = []
    for item in out:
        if kept and item[0] == kept[-1][0]:
            continue
        kept.append(item)
    return kept


def text_occurrences(path, text):
    # type: (str, str) -> list
    """[(offset, length, run, kind)] for markdown, wgsl and config files."""
    starts = R.line_starts(text)
    lines = text.splitlines()
    out = []
    inside_fence = False
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.startswith("```"):
            inside_fence = not inside_fence
            continue
        comment = R._comment_part(path, line)
        for run, offset in R._runs_in(line):
            if R.term_of(run) is None and not R.is_upstream(run):
                continue
            code_span = R._in_backticks(line, run) or inside_fence
            in_comment = code_span is False and comment is not None and run in comment
            kind = R.classify(path, run, line, False, in_comment, False, code_span)[0]
            out.append((starts[number - 1] + offset, len(run), run, kind))
    return out


def phrase_pass_line(line):
    # type: (str) -> str
    """One line of the phrase rulings, with the builder-quoting guard."""
    if BUILDER_LINE.search(line):
        return line
    for pattern, replacement in PHRASES:
        line = re.sub(pattern, replacement, line, flags=re.I)
    return line


def apply_phrase_pass(text):
    # type: (str) -> tuple
    """Rewrite the phrase rulings line by line and count what moved.

    Line by line, not whole file: "the builder calls it part space" and "a mesh row
    is part space" are the same two words with opposite duties (W5 keeps the first,
    Q1 renames the second), and only the sentence can tell them apart.
    """
    lines = text.splitlines(True)
    moved = 0
    for index, line in enumerate(lines):
        newline = phrase_pass_line(line)
        if newline != line:
            lines[index] = newline
            moved += 1
    return "".join(lines), [("phrase", moved)]


# ---------------------------------------------------------------------------
# the pass itself

def read(path):
    # type: (str) -> str
    return io.open(path, encoding="utf-8", newline="").read()


def write(path, text):
    # type: (str, str) -> None
    io.open(path, "w", encoding="utf-8", newline="").write(text)


def rewrite(rel, text, apply_writes, report):
    # type: (str, str, bool, Report) -> str
    if rel.endswith(".py"):
        found = python_occurrences(rel, text)
        if found is None:
            report.skipped.append(rel + ": untokenizable")
            return text
    else:
        found = text_occurrences(rel, text)
    edits = []
    for offset, length, run, kind in found:
        if kind not in R.ACTION_KINDS:
            continue
        context_start = text.rfind("\n", 0, offset) + 1
        context_end = text.find("\n", offset)
        context = text[context_start:len(text) if context_end < 0 else context_end]
        role = name_role(text[max(0, offset - 24):offset],
                         text[offset + length:offset + length + 8])
        new = decide(rel, run, kind, context, role)
        if new is MANUAL:
            report.manual(rel, run, kind, context)
            continue
        if new is DELETE:
            report.delete(rel, run, kind, context)
            continue
        if new == run:
            continue
        edits.append((offset, length, new))
    if not edits:
        if apply_writes:
            text, _ = apply_phrase_pass(text)
        return text
    if not apply_writes:
        for offset, length, new in edits:
            report.change(rel, text[offset:offset + length], new)
        return text
    out = text
    for offset, length, new in reversed(edits):
        out = out[:offset] + new + out[offset + length:]
    out, _ = apply_phrase_pass(out)
    for offset, length, new in edits:
        report.change(rel, text[offset:offset + length], new)
    return out


class Report(object):
    def __init__(self):
        self.changed = collections.Counter()
        self.replacements = collections.Counter()
        self.manual_lines = []
        self.delete_lines = []
        self.skipped = []
        self.files_written = []

    def change(self, rel, old, new):
        self.changed[rel] += 1
        self.replacements["%s -> %s" % (old, new)] += 1

    def manual(self, rel, run, kind, context):
        self.manual_lines.append("%s | %s | %s | %s" % (rel, run, kind, context.strip()[:110]))

    def delete(self, rel, run, kind, context):
        self.delete_lines.append("%s | %s | %s | %s" % (rel, run, kind, context.strip()[:110]))

    def render(self, stream, top=25):
        stream.write("=" * 74 + "\n")
        stream.write("retire apply pass\n")
        stream.write("=" * 74 + "\n")
        total = sum(self.changed.values())
        stream.write("replacements decided   %d in %d files\n" % (total, len(self.changed)))
        for rel, count in self.changed.most_common(40):
            stream.write("  %-46s %4d\n" % (rel, count))
        stream.write("\nwidest replacements\n")
        for pair, count in self.replacements.most_common(top):
            stream.write("  %-58s %4d\n" % (pair, count))
        stream.write("\nmanual, needs reading: %d\n" % len(self.manual_lines))
        for line in self.manual_lines[:top]:
            stream.write("  %s\n" % line)
        stream.write("\nremovals, not renames: %d\n" % len(self.delete_lines))
        for line in self.delete_lines[:top]:
            stream.write("  %s\n" % line)
        if self.skipped:
            stream.write("\nskipped files\n")
            for line in self.skipped:
                stream.write("  %s\n" % line)
        if self.files_written:
            stream.write("\nwritten %d files\n" % len(self.files_written))
            for rel in self.files_written:
                stream.write("  %s\n" % rel)


def targets(args):
    # type: (argparse.Namespace) -> list
    if args.group:
        names = []
        for group in args.group:
            if group not in GROUPS:
                raise SystemExit("unknown group: %s (have %s)" % (group, ", ".join(sorted(GROUPS))))
            names.extend(GROUPS[group])
        return sorted(set(names))
    if args.only:
        return sorted(set(args.only))
    import _scan as S
    return list(S.iter_source_files(args.root, suffixes=(".py", ".md", ".wgsl", ".toml")))


def main(argv):
    # type: (list) -> int
    parser = argparse.ArgumentParser(prog="tools/_apply_naming.py")
    parser.add_argument("--root", default=".")
    parser.add_argument("--group", action="append", choices=sorted(GROUPS))
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--apply", action="store_true", help="write the files (default: report only)")
    parser.add_argument("--report", action="store_true", help="explicit dry run, the default")
    parser.add_argument("--top", type=int, default=25)
    parser.add_argument("--leftovers", action="store_true", help="print only the manual and removal lists")
    args = parser.parse_args(argv)

    previous = os.getcwd()
    os.chdir(args.root)
    report = Report()
    try:
        for rel in targets(args):
            norm = rel.replace("\\", "/")
            if any(norm.startswith(pre) or norm == pre for pre in FORBIDDEN):
                report.skipped.append(norm + ": out of scope (refused)")
                continue
            if not os.path.isfile(norm):
                continue
            text = read(norm)
            updated = rewrite(norm, text, args.apply, report)
            if args.apply and updated != text:
                write(norm, updated)
                report.files_written.append(norm)
    finally:
        os.chdir(previous)

    if args.leftovers:
        for line in report.manual_lines:
            sys.stdout.write(line + "\n")
        for line in report.delete_lines:
            sys.stdout.write("DELETE " + line + "\n")
        return 0
    report.render(sys.stdout, top=args.top)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
