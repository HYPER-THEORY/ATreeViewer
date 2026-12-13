"""Dry-run scanner for the ``part`` / ``cluster`` retirement.

This is the preparation tool for the contract in ``docs/NAMING.md``. It reads the
repository and prints one line per hit::

    file:line:disposition

It never writes. There is no code path in this file that opens anything for
writing, no ``--apply`` flag, and no in-place edit: the rename itself is done by
hand, commit by commit, with this report as the checklist.

Why a tool and not a grep: ``grep 'cluster'`` cannot tell an identifier from a
JSON key from an English noun, and the three have different owners. A bare word
rewrite destroys ``apart``, ``partition``, "the part of the file that ..." and the
builder's own ``PackedCluster`` while silently missing ``getattr(obj, "rep_cluster")``
and the string field name ``"mesh_cluster_index"``, which are the two classes that
an AST-driven rename cannot see at all.

Classes reported (``--category`` filters, ``DISPOSITIONS`` below is the truth):

* ``rename-identifier``   a python/WGSL name -> section 2.A of NAMING.md
* ``rename-hidden-identifier`` a member reached through a string (``getattr``):
  an identifier rename that an AST or a word-boundary pass cannot see at all
* ``rename-dtype-name``   a string that *is* a numpy dtype field or array name
* ``rename-json-key``     a quoted dict key on the CLI/JSON surface -> 2.B
* ``rename-archive-key``  a quoted key that reaches a persisted document -> 2.C
* ``rename-space-value``  the string value of the first coordinate space -> Q1
* ``delete-symbol``       the name goes away with no replacement (P1/P3)
* ``delete-compat-reader`` a multi-key fallback tuple -> collapse to one key (Q5)
* ``rename-message``      an error/label/status string -> 2.D
* ``rewrite-comment`` / ``rewrite-docstring`` / ``rewrite-doc-prose``
* ``keep:*``              allowlisted: upstream name, english, byte authority,
                          forensic probe or forensic report, the naming table

Run::

    py tools/_rename.py                    # summary + per-file table + couplings
    py tools/_rename.py --all              # every file:line:disposition
    py tools/_rename.py --category rename-json-key
    py tools/_rename.py --gate             # exit 1 unless only keep:* remains
"""

from __future__ import annotations

import argparse
import io
import os
import re
import sys
import tokenize
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

try:  # script execution
    import _scan  # type: ignore
except ImportError:  # pragma: no cover - imported as tools._rename
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import _scan  # type: ignore

# ---------------------------------------------------------------------------
# the vocabulary being retired

#: lowercased identifier components that mean the retired noun by themselves
TERMS = frozenset(["part", "parts", "cluster", "clusters"])

#: names that P1/P3 says disappear instead of being renamed
DELETE_IDENTIFIERS = frozenset(
    [
        "part_index",
        "partIndex",
        "add_part",
        "parts",
        "_part_ids",
        "part_of_mesh_cluster",
        "mesh_owner_part",
        "owner_part",
        "instance_of_cluster",
        "add_mesh_cluster",
        "add_voxel_cluster",
        "rep_cluster",
        "clusters_own",
        "clusters_subtree",
    ]
)

#: the builder's own spellings. camelCase is the marker (NAMING.md W4): a
#: backticked camelCase name is never a viewer symbol, so it is quoted evidence
#: and survives every pass.
UPSTREAM_NAMES = frozenset(
    [
        "PackedCluster",
        "PackedInstance",
        "PackedNode",
        "PackedMaterialRange",
        "PackedDecodeInfo",
        "PackedBrick",
        "AssemblyTreeResources",
        "AssemblyTreeDefinitions",
        "clusterOrder",
        "clusterIndex",
        "numClusterBricks",
        "maxClusterBricks",
        "voxelClusterIndices",
        "appendCluster",
        "addCluster",
        "representationIndexToCluster",
        "kCluster",
    ]
)

#: English, not a term. The two file:line sites are the only ``cluster`` nouns in
#: the tree that are ordinary prose; NAMING.md rule 3 names them because a gate
#: that does not exclude them can never go green.
ENGLISH_NAMES = frozenset(
    [
        "apart",
        "partial",
        "partially",
        "partition",
        "partitions",
        "counterpart",
        "party",
        "rpartition",
        "separate",
        "depart",
        "impart",
        "multipart",
    ]
)

ENGLISH_PATTERNS = (
    re.compile(r"\bclusters the\b", re.I),
    re.compile(r"\bclustering\b", re.I),
    re.compile(r"\bclustered\b", re.I),
    re.compile(r"\bapart\b", re.I),
    re.compile(r"\bparts? of the\b", re.I),
    re.compile(r"\bparts? (?:that|which|are|of)\b", re.I),
    re.compile(r"\bthe parts? (?:that|which|are|of|below|above)\b", re.I),
    re.compile(r"\b(?:a|the) parts?\b(?=\s+(?:of|that|which|is|are|sits|lives))", re.I),
    re.compile(r"\bfor parts?\b", re.I),
    re.compile(r"\bparts? split\b", re.I),
)

#: Builder field names spelled the builder's way. W4 makes camelCase the upstream
#: marker, which leaves these snake_case record columns invisible to is_upstream even
#: though FORMAT.md is their authority (Q2). They count as byte authority only where
#: a line quotes them; in code the same spelling is still a P1 delete.
BUILDER_SNAKE = frozenset([
    "part_index", "max_cluster_bricks", "cluster_index", "cluster_bricks",
    "num_cluster_bricks", "mesh_cluster_index", "voxel_cluster_indices",
])

#: A line that hands the retired spelling to the builder ("the builder calls it part
#: space") quotes an upstream name; it does not use the viewer noun. W5 counts these
#: and allows exactly one inside the product.
BUILDER_ATTRIBUTION = re.compile(
    r"\bthe builder\b|\bbuilder (?:side|name|record|calls|spells)\b|\bupstream\b", re.I)

#: An author marker. The scanner cannot read intent, so intent is written down where
#: the hit sits, and section 9.7 is the index of every marker in the tree.
ANNOTATION = re.compile(r"naming:keep")

#: A local named ``parts`` almost always holds fragments of one text line. The
#: retired P3 grouping token is the one that is built from domain rows, so the
#: domain words have to appear near it. Without this guard the scanner reports
#: every status message builder as a retired grouping symbol and the deletion
#: count is wrong by roughly a factor of two.
TEXT_BUILD_PATTERN = re.compile(
    r"\.split\(|\.join\(|\.append\(|\.extend\(|List\[str\]|\.format\(|\.strip\("
    r"|\blist\(|\[\s*(?:float|int|str)\(|\bfor\s+\w+\s+in\s+|\bone_line\("
)
DOMAIN_AROUND_PARTS = re.compile(
    r"\b(asset|mesh|voxel|node|instance|summary|group|resource|rep|representation|rows?|records?)\b",
    re.I,
)

#: Locations where an on-disk name is the authority and the viewer name is the
#: alias (NAMING.md Q2: bytes stay positional, FORMAT.md names the builder).
BYTE_AUTHORITY_FILES = frozenset(["docs/FORMAT.md"])
BYTE_AUTHORITY_SECTIONS = ("array table", "byte", "offset", "builder")

#: Files whose string literals name record fields and payload arrays rather than
#: JSON keys. Everywhere else a quoted name is a key on the outward surface.
DTYPE_FILES = frozenset(
    [
        "atreeviewer/core/container.py",
        "atreeviewer/core/resource.py",
        "atreeviewer/core/model.py",
        "atreeviewer/cli/_fallback.py",
        "tests/fixtures/synth_atree.py",
        "tests/fixtures/synth_assets.py",
    ]
)

#: Wave 1 forensic reports. They describe the retired layout on purpose, so
#: rewriting their wording would falsify the evidence. Scope line, not a fact:
#: NAMING.md section 7 puts them out of scope and the leader can move that.
FORENSIC_REPORTS = ("docs/v4_gaplist.md", "docs/order_impact.md")

#: Round 3 scope line, from the leader: docs/review/** is reviewer1's tree this
#: round, so a hit there is recorded and skipped, never rewritten. The files are
#: evidence about the rename, not part of it, exactly like the two forensic reports,
#: and gen_v4_truth.py in particular *generates* the truth table it is checking.
REVIEW_PREFIXES = ("docs/review/",)

#: Throwaway forensic probes. They read a retired layout on purpose.
PROBE_PREFIXES = ("tools/_nv", "tools/_scan", "tools/_order_scan", "tools/_v4survey",
                  "tools/_mip_scan")

#: The executor this round wrote: its mapping table is the rename, so a hit inside
#: it is the tool's own data, not vocabulary that survived (NAMING.md section 7).
EXECUTOR_FILES = ("tools/_apply_naming.py",)

#: The contract itself and this scanner necessarily spell both sides.
SELF_REPORTING = ("docs/NAMING.md", "tools/_rename.py")

# ---------------------------------------------------------------------------
# dispositions

KIND_IDENTIFIER = "rename-identifier"
KIND_HIDDEN = "rename-hidden-identifier"
KIND_DTYPE = "rename-dtype-name"
KIND_JSON_KEY = "rename-json-key"
KIND_ARCHIVE_KEY = "rename-archive-key"
KIND_SPACE_VALUE = "rename-space-value"
KIND_DELETE = "delete-symbol"
KIND_COMPAT = "delete-compat-reader"
KIND_MESSAGE = "rename-message"
KIND_COMMENT = "rewrite-comment"
KIND_DOCSTRING = "rewrite-docstring"
KIND_DOC_PROSE = "rewrite-doc-prose"
KIND_UPSTREAM = "keep:upstream-name"
KIND_ENGLISH = "keep:english"
KIND_BYTE = "keep:byte-authority"
KIND_PROBE = "keep:forensic-probe"
KIND_FORENSIC = "keep:forensic-report"
KIND_REVIEW = "keep:review-record"
KIND_SELF = "keep:naming-table"
#: Round 3 additions. ``keep:executor-map`` is the rename tool's own old/new table,
#: which has to spell both sides to do its job; ``keep:annotated`` is a line the
#: author marked ``naming:keep`` because the hit is the point of the line (a test
#: that exercises the refused token), and NAMING.md 9.7 lists what each marker is.
KIND_EXECUTOR = "keep:executor-map"
KIND_ANNOTATED = "keep:annotated"

DISPOSITIONS = (
    KIND_IDENTIFIER,
    KIND_HIDDEN,
    KIND_DTYPE,
    KIND_JSON_KEY,
    KIND_ARCHIVE_KEY,
    KIND_SPACE_VALUE,
    KIND_DELETE,
    KIND_COMPAT,
    KIND_MESSAGE,
    KIND_COMMENT,
    KIND_DOCSTRING,
    KIND_DOC_PROSE,
    KIND_UPSTREAM,
    KIND_ENGLISH,
    KIND_BYTE,
    KIND_PROBE,
    KIND_FORENSIC,
    KIND_REVIEW,
    KIND_SELF,
    KIND_EXECUTOR,
    KIND_ANNOTATED,
)

#: which classes an action pass must touch at all
ACTION_KINDS = frozenset(
    [
        KIND_IDENTIFIER,
        KIND_HIDDEN,
        KIND_DTYPE,
        KIND_JSON_KEY,
        KIND_ARCHIVE_KEY,
        KIND_SPACE_VALUE,
        KIND_DELETE,
        KIND_COMPAT,
        KIND_MESSAGE,
        KIND_COMMENT,
        KIND_DOCSTRING,
        KIND_DOC_PROSE,
    ]
)

# ---------------------------------------------------------------------------
# token level helpers

_RUN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|[0-9]+")

#: quoted key shapes are decided by helper calls in _key_context and friends

_ARCHIVE_SITES = re.compile(r"tools/visual_acceptance\.py$")


def split_run(run: str) -> List[str]:
    """Component words of one identifier, snake_case and camelCase both."""
    if "_" in run:
        return [piece for piece in run.split("_") if piece]
    return _CAMEL.findall(run)


def term_of(run: str) -> Optional[str]:
    """The retired noun this identifier speaks, or None."""
    if run.lower() in ENGLISH_NAMES:
        return None
    for piece in split_run(run):
        if piece.lower() in TERMS:
            return piece.lower()
    return None


def is_upstream(run: str) -> bool:
    if run in UPSTREAM_NAMES:
        return True
    # W4: a camelCase run carrying the retired noun is a builder symbol.
    if term_of(run) is None:
        return False
    return bool(re.search(r"[a-z][A-Z]", run)) and "_" not in run


def line_starts(text: str) -> List[int]:
    starts = [0]
    for index, ch in enumerate(text):
        if ch == "\n":
            starts.append(index + 1)
    return starts


def line_at(starts: List[int], offset: int, fallback: int) -> int:
    lo, hi = 0, len(starts) - 1
    if not starts:
        return fallback
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if starts[mid] <= offset:
            lo = mid
        else:
            hi = mid - 1
    return lo + 1


class Hit(object):
    __slots__ = ("path", "line", "run", "kind", "note")

    def __init__(self, path, line, run, kind, note=""):
        # type: (str, int, str, str, str) -> None
        self.path = path
        self.line = line
        self.run = run
        self.kind = kind
        self.note = note

    def text(self):
        # type: () -> str
        suffix = (" -- " + self.note) if self.note else ""
        return "%s:%d:%s%s" % (self.path, self.line, self.kind, suffix)


# ---------------------------------------------------------------------------
# classification of one found run, given its context

def classify(
    path,          # type: str
    run,           # type: str
    context,       # type: str
    in_string,     # type: bool
    in_comment,    # type: bool
    doc_block,     # type: bool
    code_span,     # type: bool
    near=None,     # type: Optional[str]
):
    # type: (...) -> Tuple[str, str]
    """Return (kind, note) for one retired-noun run.

    ``context`` is the one line the run sits on, which is what the dtype and key
    patterns need to stay anchored. ``near`` is optionally the same line plus its
    two neighbours, for the checks that are about the variable rather than the
    statement: a ``parts`` list built three lines up, or a ``SPACE_PART`` whose
    alias sits on the following line.
    """
    lower = run.lower()

    if path in SELF_REPORTING:
        return KIND_SELF, "contract table lists both spellings"
    if any(path.replace("\\", "/").startswith(pre) for pre in PROBE_PREFIXES):
        return KIND_PROBE, "ad-hoc probe of a retired layout"
    if path.replace("\\", "/") in FORENSIC_REPORTS:
        return KIND_FORENSIC, "wave 1 evidence of the retired layout"
    if any(path.replace("\\", "/").startswith(pre) for pre in REVIEW_PREFIXES):
        return KIND_REVIEW, "reviewer1's tree this round, skipped by the scope line"
    if path.replace("\\", "/") in EXECUTOR_FILES:
        return KIND_EXECUTOR, "the rename map spells both sides (section 7)"
    if ANNOTATION.search(context):
        return KIND_ANNOTATED, "marked by the author, listed in NAMING.md 9.7"
    if is_upstream(run):
        return KIND_UPSTREAM, "builder symbol, W2/W4 quotation"
    if term_of(run) is None:
        return KIND_ENGLISH, "not a domain term"
    if run.lower() in BUILDER_SNAKE and _quoted_builder(context, run):
        return KIND_BYTE, "backticked builder field, FORMAT.md is the authority (Q2)"
    if _quoted_builder(context, run) and (in_comment or in_string or doc_block):
        # Gate G5 (NAMING.md 9.6): a backticked name in prose quotes an identifier, it
        # does not use the retired vocabulary. Rewriting the quote would invent a symbol
        # the tree does not have, so it is recorded, not renamed. The sentence around it
        # stays actionable.
        return KIND_SELF, "quoted identifier in prose, both spellings on purpose (G5)"

    if ((in_comment or in_string or doc_block or path.endswith(".md"))
            and BUILDER_ATTRIBUTION.search(context)):
        return KIND_UPSTREAM, "quoted builder wording, W5 mention"

    # ---- english prose that merely contains the word
    if not in_string and not in_comment and not path.endswith((".py",)) and not code_span:
        if any(pattern.search(context) for pattern in ENGLISH_PATTERNS):
            return KIND_ENGLISH, "ordinary English"
    if in_comment or in_string or doc_block or path.endswith(".md"):
        if any(pattern.search(context) for pattern in ENGLISH_PATTERNS):
            return KIND_ENGLISH, "ordinary English"

    # ---- python names
    if not in_string and not in_comment and path.endswith(".py"):
        if lower in ("part_index", "partindex", "add_part", "_part_ids"):
            return KIND_DELETE, "P1 source-mesh identity has no v4 source"
        if lower in ("part", "parts") and re.search(r"\.\s*split\s*\(|\.\s*strip\s*\(|join\s*\(", context):
            # The binding itself is a text operation, so the neighbours cannot make
            # it a grouping of domain rows (P4).
            return KIND_ENGLISH, "bound out of a text split on its own line (P4)"
        if lower in ("part", "parts") and "builder" not in context:
            if TEXT_BUILD_PATTERN.search(near or context)                     and not DOMAIN_AROUND_PARTS.search(near or context):
                # P4: a name bound out of a split or a join is a text fragment. The
                # guard against a domain word keeps the real P3 grouping token, which
                # is built from resource rows, in the actionable column.
                return KIND_ENGLISH, "text fragments, not P3 grouping"
            return KIND_DELETE, "P1/P3 grouping, derived instead"
        if run in DELETE_IDENTIFIERS and run in ("rep_cluster", "clusters_own", "clusters_subtree"):
            return KIND_IDENTIFIER, "short register, NAMING.md 1.4"
        if run in ("add_mesh_cluster", "add_voxel_cluster", "instance_of_cluster",
                   "part_of_mesh_cluster", "mesh_owner_part", "owner_part"):
            return KIND_DELETE, "replaced by section 3.3 ownership"
        if run == "SPACE_PART":
            # The constant name is an identifier rename; the value on the same
            # line is what the rename-space-value class counts. Reporting both
            # here would double the Q1 total.
            return KIND_IDENTIFIER, "becomes SPACE_LOCAL (Q1)"
        return KIND_IDENTIFIER, ""

    # ---- string literals in python
    if in_string and path.endswith(".py"):
        if run == "part" and _space_context(context):
            # Only the retired spelling is a hit. Once Q1 lands, "local" is not a
            # domain term at all and this class drains to zero, which is what the
            # gate should see.
            return KIND_SPACE_VALUE, "space value -> 'local' (Q1)"
        if _ARCHIVE_SITES.search(path):
            if lower == "parts_lost_below":
                return KIND_ARCHIVE_KEY, "Q8: rows_lost_below, no archive version field"
            if re.search(r"""["']%s["']\s*[:\]]|\[\s*["']%s["']"""
                         % (re.escape(run), re.escape(run)), context):
                return KIND_ARCHIVE_KEY, "manifest schema (C06)"
            return KIND_ENGLISH, "acceptance prose, not a manifest key (P4)"
        if lower in ("part", "parts") and not _domain_prose(context) \
                and not _quoted_key_shape(context, run):
            return KIND_ENGLISH, "prose idiom, no domain noun attached (P4)"
        if doc_block:
            # Round 3 correction. The hidden, compat and dtype patterns are about
            # *statements*, and a docstring is prose: "indexed by node or cluster id"
            # matched the ``in <name>`` shape of _hidden_context and was filed as a
            # member read by name, which sent an identifier rename to a sentence that
            # should read "representation". Docstrings are wording, so they now win
            # over the code-shape patterns. The one exception is a fixture or a
            # manifest writer, where a docstring can name a real record field.
            if path in DTYPE_FILES and _dtype_context(context, run):
                return KIND_DTYPE, "dtype field / array name; bytes stay positional (Q2)"
            return KIND_DOCSTRING, "docstring wording"
        if _hidden_context(context):
            return KIND_HIDDEN, "member read by name; an AST rename misses it"
        if _compat_context(context, run):
            return KIND_COMPAT, "multi-key reader, collapse to one key (Q5)"
        if path in DTYPE_FILES and _dtype_context(context, run):
            return KIND_DTYPE, "dtype field / array name; bytes stay positional (Q2)"
        if _key_context(context):
            return KIND_JSON_KEY, "outward key (2.B)"
        if _looks_like_message(run, context):
            return KIND_MESSAGE, "user visible text (2.D)"
        return KIND_JSON_KEY, "assumed key; check the reader"

    # ---- comments
    if in_comment:
        if lower in ("part", "parts") and not _domain_prose(context):
            return KIND_ENGLISH, "prose idiom, no domain noun attached (P4)"
        return KIND_COMMENT, ""

    # ---- markdown and other text
    if path.endswith(".md"):
        if _path_like(context, run):
            return KIND_PROBE, "a recorded path or file name, not vocabulary"
        if path in BYTE_AUTHORITY_FILES and _byte_authority_line(context):
            return KIND_BYTE, "on-disk name, FORMAT.md is the authority (Q2)"
        if code_span:
            # Round 3 rule (NAMING.md 9.6, gate G5): backticks mark a *name*, and a
            # document that quotes a name is recording the old spelling, not using the
            # retired vocabulary. Rewriting it would invent a symbol that does not exist.
            # The prose around it stays actionable, which is what the brief asks for.
            if path in BYTE_AUTHORITY_FILES:
                return KIND_BYTE, "quoted name in the byte authority doc (Q2)"
            return KIND_SELF, "quoted name in a doc, both spellings on purpose"
        if not _domain_prose(context):
            if DECISION_CITE.search(context):
                return KIND_SELF, "decision log quoting both spellings"
            return KIND_ENGLISH, "prose idiom, no domain noun attached (P4)"
        return KIND_DOC_PROSE, ""
    if path.endswith(".wgsl"):
        if in_comment:
            return KIND_COMMENT, ""
        return KIND_IDENTIFIER, "GPU struct field, lane position frozen"
    return KIND_DOC_PROSE, ""


#: A line that cites a ruling number or says the word "retire" is the decision log
#: recording both spellings, which is the same evidence class as the NAMING table.
DECISION_CITE = re.compile("1[0-9][.][0-9]+|ruling|retir|rename|delet|spell|word", re.I)

#: A recorded path names a file that exists (or existed), it is not vocabulary.
PATH_SUFFIXES = (".py", ".md", ".json", ".txt", ".wgsl", ".atree", ".png", ".c", ".h")
BACKTICK = chr(96)
SPAN_PATTERN = re.compile(BACKTICK + "{1,3}(" + chr(91) + chr(94) + BACKTICK + chr(93) + "+)" + BACKTICK + "{1,3}")
NON_NAME = chr(91) + chr(94) + "0-9A-Za-z_" + chr(93) + "+"


def _in_span(span, run):
    # type: (str, str) -> bool
    """Whole word test inside one code span, no regex escapes needed."""
    """Whole word test inside one code span, split on every non name character."""
    tokens = re.split(NON_NAME, span)

    return run.lower() in [token.lower() for token in tokens if token]
def _quoted_builder(context, run):
    # type: (str, str) -> bool
    """True when the line shows the run inside a quoted code span."""
    return any(_in_span(span, run) for span in SPAN_PATTERN.findall(context))
#: P4 needs one more guard: a retired noun in prose is a hit only when the line
#: attaches it to something the domain knows. "the expensive part (shader compile)"
#: talks about cost and "Only the three direction lanes take part" is an idiom, while
#: "one cluster per node" is the register. Without this the scanner reports every
#: idiom and the prose column stops meaning anything.
DOMAIN_IN_PROSE = DOMAIN_AROUND_PARTS


def _domain_prose(context):
    # type: (str) -> bool
    return bool(DOMAIN_IN_PROSE.search(context))


def _quoted_key_shape(context, run):
    # type: (str, str) -> bool
    """A quoted name in a key position is a wire name, prose or not."""
    return bool(re.search(r'''["']%s["']\s*:''' % re.escape(run), context))


def _path_like(context, run):
    # type: (str, str) -> bool
    """True when the run sits in a quoted path rather than a sentence."""
    for span in SPAN_PATTERN.findall(context):
        low = span.lower()
        if "/" in low or chr(92) in low or low.endswith(PATH_SUFFIXES):
            if run.lower() in low:
                return True
    return False
def _space_context(context):
    # type: (str) -> bool
    """The line speaks a coordinate space, so a "part"/"local" literal is its value."""
    return bool(re.search(r"""space|SPACE_""", context))


def _dtype_context(context, run):
    # type: (str, str) -> bool
    if re.search(r"ARRAY_NAMES|_DTYPE|dtype|names\s*=|\.names\b", context, re.I):
        return True
    if re.match(r"""^\s*["']%s["']\s*[,\]]""" % re.escape(run), context):
        return True
    if re.search(r"""\(\s*["']%s["']\s*,\s*["'][<uifSI]""" % re.escape(run), context):
        return True
    return bool(re.search(r"""\[\s*["']%s["']\s*\]""" % re.escape(run), context))


def _key_context(context):
    # type: (str) -> bool
    return bool(
        re.search(
            r"""["'][A-Za-z0-9_]+["']\s*:|\.get\(\s*["']|\[\s*["'][A-Za-z0-9_]+["']\s*\]"""
            r"""|append\(|data\(|dict\(|\bkey\b""",
            context,
        )
    )


def _hidden_context(context):
    # type: (str) -> bool
    """A member reached through a string, invisible to an AST rename.

    Two shapes matter: the ``getattr`` / ``hasattr`` / ``setattr`` family, whose
    second argument is a name and not an expression, and a membership test against
    a container of names (``if "mesh_cluster_index" in settable``), which is a
    lookup of a name the parser never sees as an identifier.
    """
    return bool(
        re.search(
            r"""getattr\(\s*\w+\s*,\s*["']|hasattr\(\s*\w+\s*,\s*["']|setattr\(\s*\w+\s*,\s*["']"""
            r"""|\bin\s+[A-Za-z_][A-Za-z0-9_]*\s*[:)\]]|\bin\s+[A-Za-z_][A-Za-z0-9_]*\s*$""",
            context,
        )
    )


def _compat_context(context, run):
    # type: (str, str) -> bool
    """A fallback reader: one helper call, two or more accepted key spellings."""
    if not re.search(r"""\b(first_of|facade_value|_plain_get)\s*\(""", context):
        return False
    quoted = re.findall(r"""["']([A-Za-z0-9_]+)["']""", context)
    return len([name for name in quoted if name != run]) >= 1


def _looks_like_message(run, context):
    # type: (str, str) -> bool
    if "%" in context or "{" in context or "raise" in context:
        return True
    return bool(re.search(r"[A-Za-z] [A-Za-z]", context)) and ":" not in context.split(run)[0][-8:]


def _byte_authority_line(context):
    # type: (str) -> bool
    line = context.split("\n")[0]
    if line.lstrip().startswith("|"):
        return True
    return bool(re.search(r"byte|offset|on[- ]disk|stored|builder", line, re.I))


#: An author marker for a *region* rather than a line: a paragraph that exists to
#: quote the retired spelling (a retirement inventory, a migration note) is evidence,
#: and rewriting it would falsify it. The marker pair is what NAMING.md 9.7 indexes.
KEEP_BEGIN = "naming:keep-begin"
KEEP_END = "naming:keep-end"


def _keep_lines(lines):
    # type: (List[str]) -> set
    marked = set()
    open_from = None
    for index, line in enumerate(lines):
        if KEEP_BEGIN in line:
            open_from = index
            marked.add(index + 1)
        elif KEEP_END in line:
            if open_from is not None:
                marked.update(range(open_from + 1, index + 2))
            open_from = None
        elif open_from is not None:
            marked.add(index + 1)
    return marked


def _apply_keep_blocks(hits, lines):
    # type: (List[Hit], List[str]) -> List[Hit]
    marked = _keep_lines(lines)
    if not marked:
        return hits
    out = []
    for hit in hits:
        if hit.line in marked and not hit.kind.startswith("keep:"):
            out.append(Hit(hit.path, hit.line, hit.run, KIND_ANNOTATED,
                           "inside a naming:keep block (NAMING.md 9.7)"))
        else:
            out.append(hit)
    return out


# ---------------------------------------------------------------------------
# per file scanners

def scan_python(path, text):
    # type: (str, str) -> Tuple[List[Hit], Optional[str]]
    """Token driven scan of one python file.

    NAME tokens are identifiers, STRING tokens are quoted text, COMMENT tokens are
    prose. That distinction is the whole reason this scanner exists, so a file that
    will not tokenize is reported as degraded and scanned line-wise instead.
    """
    lines = text.splitlines()
    starts = line_starts(text)
    doc_lines = _docstring_lines(text)
    hits = []  # type: List[Hit]
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError) as exc:
        return scan_text(path, text), "tokenize failed: %s" % exc.__class__.__name__

    for tok in tokens:
        if tok.type == tokenize.NAME:
            if term_of(tok.string) is None:
                continue
            index = tok.start[0] - 1
            near = "\n".join(lines[max(0, index - 3):index + 4])
            # An identifier's meaning is in the statements around it, not on its
            # own line: which table it is declared in, what it is joined with.
            kind, note = classify(path, tok.string, near, False, False, False, False, near)
            hits.append(Hit(path, tok.start[0], tok.string, kind, note))
        elif tok.type in (tokenize.STRING, tokenize.FSTRING_MIDDLE, tokenize.FSTRING_START):
            raw = tok.string
            if tok.type == tokenize.FSTRING_MIDDLE:
                raw = "{...}" + raw
            doc_block = _is_docstring(tok, doc_lines)
            context = _context_of(lines, tok.start[0])
            base = starts[tok.start[0] - 1] + tok.start[1] if tok.start[0] - 1 < len(starts) else 0
            for run, offset in _runs_in(raw):
                if term_of(run) is None and not is_upstream(run):
                    continue
                where = line_at(starts, base + offset, tok.start[0])
                if where != tok.start[0]:
                    context = _context_of(lines, where)
                kind, note = classify(path, run, context, True, False, doc_block, False)
                hits.append(Hit(path, where, run, kind, note))
        elif tok.type == tokenize.COMMENT:
            context = tok.string
            base = starts[tok.start[0] - 1] if tok.start[0] - 1 < len(starts) else 0
            for run, offset in _runs_in(tok.string):
                if term_of(run) is None and not is_upstream(run):
                    continue
                where = line_at(starts, base + offset, tok.start[0])
                kind, note = classify(path, run, context, False, True, False, False)
                hits.append(Hit(path, where, run, kind, note))
    return _drop_duplicates(_apply_keep_blocks(hits, lines)), None


def _docstring_lines(text):
    # type: (str) -> set
    """Every line that belongs to a real docstring, found with the parser.

    A line-start heuristic cannot tell a docstring from a dict literal whose keys
    begin a line, and those two need different dispositions.
    """
    import ast

    lines = set()  # type: set
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return lines
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if not isinstance(first, ast.Expr) or not isinstance(first.value, ast.Constant):
            continue
        if not isinstance(first.value.value, str):
            continue
        for number in range(first.lineno, (first.end_lineno or first.lineno) + 1):
            lines.add(number)
    return lines


def _is_docstring(tok, doc_lines):
    # type: (object, set) -> bool
    return tok.start[0] in doc_lines


def _context_of(lines, lineno):
    # type: (Sequence[str], int) -> str
    index = lineno - 1
    if index < 0 or index >= len(lines):
        return ""
    return lines[index]


def _runs_in(text):
    # type: (str) -> List[Tuple[str, int]]
    """Every identifier shaped run plus every bare retired noun, with offsets."""
    found = []  # type: List[Tuple[str, int]]
    for match in _RUN.finditer(text):
        run = match.group(0)
        if term_of(run) is not None or is_upstream(run):
            found.append((run, match.start()))
    return found


def _drop_duplicates(hits):
    # type: (List[Hit]) -> List[Hit]
    seen = set()
    out = []
    for hit in hits:
        key = (hit.path, hit.line, hit.run.lower(), hit.kind)
        if key in seen:
            continue
        seen.add(key)
        out.append(hit)
    return out


def scan_text(path, text):
    # type: (str, str) -> List[Hit]
    """Line scan for markdown, WGSL and configuration files."""
    hits = []  # type: List[Hit]
    inside_fence = False
    marked = _keep_lines(text.splitlines())
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("```"):
            inside_fence = not inside_fence
            continue
        comment = _comment_part(path, line)
        for run, _offset in _runs_in(line):
            if term_of(run) is None and not is_upstream(run):
                continue
            code_span = _in_backticks(line, run) or inside_fence
            in_comment = code_span is False and comment is not None and run in comment
            if number in marked:
                hits.append(Hit(path, number, run, KIND_ANNOTATED,
                                "inside a naming:keep block (NAMING.md 9.7)"))
                continue
            kind, note = classify(path, run, line, False, in_comment, False, code_span)
            hits.append(Hit(path, number, run, kind, note))
    return _drop_duplicates(hits)


def _comment_part(path, line):
    # type: (str, Optional[str]) -> str
    if path.endswith(".wgsl"):
        index = line.find("//")
        return line[index:] if index >= 0 else None
    if path.endswith((".md", ".toml", ".json", ".txt")):
        return None
    index = line.find("#")
    return line[index:] if index >= 0 else None


def _in_backticks(line, run):
    # type: (str, str) -> bool
    for match in re.finditer(r"`([^`]+)`", line):
        if re.search(r"\b%s\b" % re.escape(run), match.group(1)):
            return True
    return False


# ---------------------------------------------------------------------------
# cross file coupling

#: Same name in two readers means the rename must be atomic, or the cross check
#: renames both sides of the comparison and stays green for the wrong reason.
COUPLING_GROUPS = (
    (
        "reader-oracle",
        (
            "atreeviewer/core/container.py",
            "atreeviewer/cli/_fallback.py",
        ),
    ),
    (
        "reader-oracle-fixture",
        (
            "atreeviewer/core/container.py",
            "atreeviewer/cli/_fallback.py",
            "tests/fixtures/synth_atree.py",
        ),
    ),
    (
        "core-surface",
        (
            "atreeviewer/core/resource.py",
            "atreeviewer/core/model.py",
            "atreeviewer/cli/_fallback.py",
        ),
    ),
    (
        "cli-ui-keys",
        (
            "atreeviewer/cli/controller.py",
            "atreeviewer/ui/facade.py",
            "tools/visual_acceptance.py",
        ),
    ),
    (
        "doc-mirror",
        (
            "README.md",
            "atreeviewer/cli/protocol.py",
            "tests/test_static_rules.py",
        ),
    ),
)


def normalise(path):
    # type: (str) -> str
    return path.replace("\\", "/")


#: Only the classes an action pass renames or deletes. Prose is excluded, or every
#: comment that quotes a retired field would read as a cross-file coupling, and the
#: atomic commit rule below is not about comments.
COUPLING_KINDS = frozenset(
    [
        KIND_IDENTIFIER,
        KIND_HIDDEN,
        KIND_DTYPE,
        KIND_JSON_KEY,
        KIND_ARCHIVE_KEY,
        KIND_SPACE_VALUE,
        KIND_DELETE,
        KIND_COMPAT,
    ]
)


def coupling_report(hits):
    # type: (Iterable[Hit]) -> List[str]
    by_run = defaultdict(set)  # type: Dict[str, set]
    for hit in hits:
        if hit.kind not in COUPLING_KINDS:
            continue
        by_run[hit.run.lower()].add(normalise(hit.path))

    out = []  # type: List[str]
    for label, members in COUPLING_GROUPS:
        shared = []  # type: List[Tuple[str, List[str]]]
        for run, paths in sorted(by_run.items()):
            touched = [member for member in members if member in paths]
            if len(touched) >= 2:
                shared.append((run, touched))
        if not shared:
            continue
        out.append("")
        out.append("coupling [%s]: %d names must move in the same commit" % (label, len(shared)))
        for run, touched in shared[:40]:
            out.append("  %-34s %s" % (run, " + ".join(sorted(touched))))
        if len(shared) > 40:
            out.append("  ... %d more" % (len(shared) - 40))
    widest = sorted(
        ((len(paths), run) for run, paths in by_run.items()), reverse=True
    )[:15]
    if widest:
        out.append("")
        out.append("widest single names (files touched, one commit each):")
        for count, run in widest:
            out.append("  %-34s %d" % (run, count))
    return out


# ---------------------------------------------------------------------------
# driving the scan

def iter_files(root, only=None):
    # type: (str, Optional[Sequence[str]]) -> Iterable[Tuple[str, str]]
    for rel in _scan.iter_source_files(root):
        rel = normalise(rel)
        if only and not any(rel.endswith(suffix) or fnmatch_rel(rel, suffix) for suffix in only):
            continue
        full = os.path.join(root, rel)
        try:
            with open(full, "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        if b"\x00" in data[:4096]:
            continue
        yield rel, data.decode("utf-8", "replace")


def fnmatch_rel(rel, pattern):
    # type: (str, str) -> bool
    if "*" not in pattern:
        return False
    import fnmatch

    return fnmatch.fnmatch(rel, pattern)


def scan_repository(root, only=None):
    # type: (str, Optional[Sequence[str]]) -> Tuple[List[Hit], List[str]]
    hits = []  # type: List[Hit]
    degraded = []  # type: List[str]
    for rel, text in iter_files(root, only):
        if rel.endswith(".py") and not rel.endswith(("__pycache__",)):
            found, problem = scan_python(rel, text)
            if problem:
                degraded.append("%s: %s" % (rel, problem))
        else:
            found, problem = scan_text(rel, text), None
        for hit in found:
            hit.path = rel
        hits.extend(found)
    return hits, degraded


# ---------------------------------------------------------------------------
# reporting

def summarise(hits):
    # type: (List[Hit]) -> List[str]
    kinds = Counter(hit.kind for hit in hits)
    files = Counter(normalise(hit.path) for hit in hits)
    action_files = defaultdict(int)
    for hit in hits:
        if hit.kind in ACTION_KINDS:
            action_files[normalise(hit.path)] += 1

    total = len(hits)
    actionable = sum(count for kind, count in kinds.items() if kind in ACTION_KINDS)
    kept = total - actionable

    out = [
        "=" * 74,
        "part / cluster retirement, dry run",
        "=" * 74,
        "hits total            %5d   in %d files" % (total, len(files)),
        "needing an action     %5d   (%.1f %%)" % (actionable, 100.0 * actionable / max(total, 1)),
        "allowlisted (keep)    %5d   (%.1f %%)" % (kept, 100.0 * kept / max(total, 1)),
        "lines that change     %5d" % len({(normalise(h.path), h.line) for h in hits if h.kind in ACTION_KINDS}),
        "",
        "by disposition",
    ]
    width = max(len(kind) for kind in DISPOSITIONS)
    for kind in DISPOSITIONS:
        count = kinds.get(kind, 0)
        if not count:
            continue
        out.append(
            "  %-*s %5d  %5.1f %%  %s"
            % (width, kind, count, 100.0 * count / max(total, 1), _describe(kind))
        )
    for kind in sorted(kinds):
        if kind not in DISPOSITIONS:
            out.append("  %-*s %5d" % (width, kind, kinds[kind]))

    out.append("")
    out.append("by category, the split the gate has to be able to state")
    groups = {
        "identifier rename": [KIND_IDENTIFIER, KIND_DTYPE],
        "hidden identifier (in a string)": [KIND_HIDDEN],
        "json key rename": [KIND_JSON_KEY, KIND_SPACE_VALUE],
        "archive key rename": [KIND_ARCHIVE_KEY],
        "deletions (no rename)": [KIND_DELETE, KIND_COMPAT],
        "user visible text": [KIND_MESSAGE],
        "comments / docstrings / prose": [KIND_COMMENT, KIND_DOCSTRING, KIND_DOC_PROSE],
        "kept by allowlist": [KIND_UPSTREAM, KIND_ENGLISH, KIND_BYTE, KIND_PROBE, KIND_FORENSIC,
                              KIND_EXECUTOR, KIND_ANNOTATED,
                          KIND_REVIEW, KIND_SELF],
    }
    for label, members in groups.items():
        count = sum(kinds.get(member, 0) for member in members)
        out.append("  %-28s %5d  %5.1f %%" % (label, count, 100.0 * count / max(total, 1)))

    out.append("")
    out.append("top files (action hits / all hits)")
    for path, count in files.most_common(30):
        out.append("  %-52s %4d / %4d" % (path, action_files.get(path, 0), count))
    return out


def _describe(kind):
    # type: (str) -> str
    return {
        KIND_IDENTIFIER: "2.A",
        KIND_HIDDEN: "2.A hidden",
        KIND_DTYPE: "2.A Q2",
        KIND_JSON_KEY: "2.B",
        KIND_ARCHIVE_KEY: "2.C Q8",
        KIND_SPACE_VALUE: "Q1",
        KIND_DELETE: "P1/P3",
        KIND_COMPAT: "Q5",
        KIND_MESSAGE: "2.D",
        KIND_COMMENT: "2.D",
        KIND_DOCSTRING: "2.D",
        KIND_DOC_PROSE: "W1..W7",
        KIND_UPSTREAM: "W2/W4",
        KIND_ENGLISH: "P4",
        KIND_BYTE: "Q2",
        KIND_PROBE: "scratch",
        KIND_FORENSIC: "scope 7",
        KIND_REVIEW: "scope 2",
        KIND_SELF: "W7",
    }.get(kind, "")


#: Each case is (path, run, context, in_string, in_comment, doc_block, code_span,
#: expected). They pin the distinctions the contract depends on: a record field
#: name is not a JSON key, a space value is not a word, a builder symbol is not
#: our name to change, and an identifier inside a string is its own class.
SELFCHECK_CASES = (
    ("atreeviewer/core/container.py", "clusters", 'NAMES = ("nodes", "clusters")',
     True, False, False, False, KIND_DTYPE),
    ("atreeviewer/core/resource.py", "mesh_cluster_index", 'row["mesh_cluster_index"] = 3',
     True, False, False, False, KIND_DTYPE),
    ("atreeviewer/cli/controller.py", "cluster", 'out["cluster"] = idx',
     True, False, False, False, KIND_JSON_KEY),
    ("tools/visual_acceptance.py", "parts_lost_below", 'manifest["parts_lost_below"] = n',
     True, False, False, False, KIND_ARCHIVE_KEY),
    ("atreeviewer/cli/protocol.py", "part", 'SPACE_PART = "part"',
     True, False, False, False, KIND_SPACE_VALUE),
    ("atreeviewer/core/resource.py", "cluster_count", "def cluster_count(self):",
     False, False, False, False, KIND_IDENTIFIER),
    ("atreeviewer/core/resource.py", "SPACE_PART", "SPACE_PART = protocol.SPACE_PART",
     False, False, False, False, KIND_IDENTIFIER),
    ("atreeviewer/core/resource.py", "part_index", "part_index = 4",
     False, False, False, False, KIND_DELETE),
    ("atreeviewer/core/resource.py", "owner_part", "self.mesh_owner_part = owner_part",
     False, False, False, False, KIND_DELETE),
    ("atreeviewer/render/geometry.py", "parts", "parts = text.split(', ')",
     False, False, False, False, KIND_ENGLISH),
    ("atreeviewer/ui/facade.py", "mesh_cluster", 'first_of(row, ("mesh_cluster", "part"))',
     True, False, False, False, KIND_COMPAT),
    ("atreeviewer/ui/facade.py", "cluster_space", 'first_of(item, ("space", "cluster_space"))',
     True, False, False, False, KIND_COMPAT),
    ("atreeviewer/render/_fake.py", "mesh_cluster_index",
     'if "mesh_cluster_index" in settable:', True, False, False, False, KIND_HIDDEN),
    ("atreeviewer/core/model.py", "rep_cluster", 'getattr(projection, "rep_cluster")',
     True, False, False, False, KIND_HIDDEN),
    ("atreeviewer/core/model.py", "cluster", 'raise ValueError("no such cluster %d" % i)',
     True, False, False, False, KIND_MESSAGE),
    ("atreeviewer/core/model.py", "cluster", "# one cluster per node",
     False, True, False, False, KIND_COMMENT),
    ("atreeviewer/core/model.py", "cluster", '"""one cluster per node"""',
     True, False, True, False, KIND_DOCSTRING),
    ("docs/ARCHITECTURE.md", "cluster", "the cluster row is chosen by the node",
     False, False, False, False, KIND_DOC_PROSE),
    ("docs/FORMAT.md", "clusters", "| clusters | 4 | array table | byte offset |",
     False, False, False, True, KIND_BYTE),
    ("docs/FORMAT.md", "PackedCluster", "`PackedCluster` is the builder name",
     False, False, False, True, KIND_UPSTREAM),
    ("docs/FORMAT.md", "clusters", "the `clusters` array",
     False, False, False, True, KIND_BYTE),
    ("docs/v4_gaplist.md", "cluster", "cluster count drift",
     False, False, False, True, KIND_FORENSIC),
    ("docs/review/naming_risk.md", "cluster", "cluster count drift",
     False, False, False, True, KIND_REVIEW),
    ("docs/review/gen_v4_truth.py", "CLUSTER_STRIDE", "CLUSTER_STRIDE = 64",
     False, False, False, False, KIND_REVIEW),
    ("tools/_v4survey.py", "clusters", "clusters = hdr['clusters']",
     True, False, False, False, KIND_PROBE),
    ("docs/NAMING.md", "cluster", "| A01 | clusters |",
     False, False, False, True, KIND_SELF),
    ("atreeviewer/render/shaders/common.wgsl", "cluster", "// one cluster per brick",
     False, True, False, False, KIND_COMMENT),
    ("atreeviewer/render/shaders/voxel_compute.wgsl", "cluster", "    cluster : u32,",
     False, False, False, True, KIND_IDENTIFIER),
    ("docs/CONTRACT.md", "cluster", "see " + chr(96) + "cache/probe_cluster.py" + chr(96),
     False, False, False, True, KIND_PROBE),
    ("docs/CONTRACT.md", "part", "the part 10.55 withdraws",
     False, False, False, False, KIND_SELF),
    ("docs/ARCHITECTURE.md", "part", "only the three direction lanes take part",
     False, False, False, False, KIND_ENGLISH),
    ("tests/test_ui_app.py", "clustering", "# instead of clustering at one edge",
     False, True, False, False, KIND_ENGLISH),
    # ---- round 3 additions: the four rules the execution pass needed
    ("atreeviewer/core/container.py", "part_index",
     "# Format 3 stored ``part_index`` first; the v4 instance record starts at the matrix.",
     False, True, False, False, KIND_BYTE),
    ("atreeviewer/core/model.py", "part",
     'SPACE_LOCAL = "local"  # format 4 name; the builder calls it part space',
     False, True, False, False, KIND_UPSTREAM),
    ("tools/_apply_naming.py", "cluster", '("cluster", "representation"),',
     False, False, False, False, KIND_EXECUTOR),
    ("tools/_mip_scan.py", "clusters", "clusters = hdr['clusters']",
     True, False, False, False, KIND_PROBE),
    ("tests/test_render_voxel.py", "part", 'for bad in ("part", "Part"):  # naming:keep',
     True, False, False, False, KIND_ANNOTATED),
    ("atreeviewer/_deps.py", "part",
     "return [Path(part) for part in value.split(os.pathsep) if part.strip()]",
     False, False, False, False, KIND_ENGLISH),
    ("tools/visual_acceptance.py", "clusters", 'manifest["clusters"] = n',
     True, False, False, False, KIND_ARCHIVE_KEY),
    ("tools/visual_acceptance.py", "part", '"which part vanishes first",',
     True, False, False, False, KIND_ENGLISH),
    ("atreeviewer/core/resource.py", "parts",
     "parts = [row for row in resource.representations(node)]",
     False, False, False, False, KIND_DELETE),
    ("atreeviewer/render/shaders/common.wgsl", "clusters", "// t > 1 clusters the normals",
     False, True, False, False, KIND_ENGLISH),
)


def selfcheck():
    # type: () -> int
    """Re-run the classifier on the cases above. Exits 1 on any change of mind."""
    failures = []  # type: List[str]
    for (case_path, run, context, in_string, in_comment,
     doc_block, code_span, want) in SELFCHECK_CASES:
        got, _note = classify(case_path, run, context, in_string, in_comment,
                              doc_block, code_span, context)
        if got != want:
            failures.append("  %s %r -> %s, want %s" % (case_path, run, got, want))
    if failures:
        sys.stdout.write("selfcheck FAILED (%d of %d)\n"
                         % (len(failures), len(SELFCHECK_CASES)))
        sys.stdout.write("\n".join(failures) + "\n")
        return 1
    sys.stdout.write("selfcheck ok: %d classification cases\n" % len(SELFCHECK_CASES))
    return 0


def main(argv=None):
    # type: (Optional[List[str]]) -> int
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=None, help="repository root (default: tools/.. )")
    parser.add_argument("--only", action="append", default=None, help="restrict to path suffix or glob")
    parser.add_argument("--category", action="append", default=None, help="show only these dispositions")
    parser.add_argument("--all", action="store_true", help="print every file:line:disposition")
    parser.add_argument("--gate", action="store_true", help="exit 1 unless only keep:* hits remain")
    parser.add_argument("--pairs", action="store_true", help="print only the coupling report")
    parser.add_argument("--selfcheck", action="store_true",
                        help="run the classifier cases and exit; reads no files")
    args = parser.parse_args(argv)

    if args.selfcheck:
        return selfcheck()

    root = _scan.repo_root(args.root)
    hits, degraded = scan_repository(root, args.only)
    lines = []  # type: List[str]

    if degraded:
        lines.append("degraded scans (line-wise fallback, review by hand):")
        lines.extend("  " + entry for entry in degraded)

    lines.extend(summarise(hits))
    lines.extend(coupling_report(hits))

    selected = hits
    if args.category:
        wanted = set(args.category)
        selected = [hit for hit in hits if hit.kind in wanted or hit.kind.split(":")[0] in wanted]
    if args.all or args.category:
        lines.append("")
        lines.append("file:line:disposition")
        for hit in sorted(selected, key=lambda item: (normalise(item.path), item.line)):
            lines.append(hit.text())
    if args.pairs:
        lines = coupling_report(hits)

    sys.stdout.write("\n".join(lines) + "\n")

    if args.gate:
        remaining = [hit for hit in hits if hit.kind in ACTION_KINDS]
        if remaining:
            sys.stdout.write(
                "gate: %d actionable hits remain\n" % len(remaining)
            )
            return 1
        sys.stdout.write("gate: no actionable hits remain\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
