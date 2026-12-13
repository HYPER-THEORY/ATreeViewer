"""Dry-run scanner for the ``part`` / ``cluster`` retirement.

This is the preparation tool for the contract in ``docs/NAMING.md``. It reads the
repository and prints one line per hit::

    file:line:disposition

It never rewrites the vocabulary of a scanned file. The only write path is
``--drop --apply``, which deletes rows from :data:`ALLOWLIST` in this file once
their sites are gone. The renames themselves are done by hand, commit by commit,
with this report as the checklist.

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
                          forensic probe or forensic report, the naming table, the
                          executor's own map, or an author ``naming:keep`` marker

Two keep classes were added when the round 3 audit refused to accept a green gate as
a finished rename, because the scanner had been counting both of them as work left to
do (see :data:`LEX_ROLE` for the classes they produce):

* ``keep:refusal-table``  an *entry* of a table whose purpose is to recognise a retired
  spelling and reject it (``RETIRED_WIRE_KEYS`` and friends). Renaming the key does not
  retire a word, it deletes the refusal. Prose about such a table is not exempt: a
  comment can describe a code state that no longer exists, which is reviewer1's R2.
* ``keep:history-mention``  a past-tense sentence that quotes the old spelling to record
  what it used to report.

Run::

    py tools/_rename.py                    # summary + per-file table + couplings
    py tools/_rename.py --all              # every file:line:disposition
    py tools/_rename.py --category rename-json-key
    py tools/_rename.py --category keep:refusal-table
    py tools/_rename.py --gate             # exit 1 unless every hit is explained
    py tools/_rename.py --allowlist        # each tolerated row: owner, reason, expiry
    py tools/_rename.py --lexicon          # residue vs retained name vs deferred
    py tools/_rename.py --refs             # role targets and file:line anchors vs the tree
    py tools/_rename.py --project          # what the gate expects at the next merge
    py tools/_rename.py --drop W-ANNOT-TESTS          # dry run of one row's deletion
    py tools/_rename.py --drop W-ANNOT-TESTS --apply  # remove it from this file
    py tools/_rename.py --selfcheck        # classifier cases + allowlist integrity

A ``keep:*`` answer is not self-justifying: it has to be covered by a row of
:data:`ALLOWLIST`, which states the owner and the reason.  The gate fails on an
unexplained keep exactly as it fails on an action, and it fails on a row that
tolerates nothing, so a deleted site retires its row instead of quietly widening
what the tool will accept.

The gate states the three classes separately, because "the word is still there" is not
one number: *residue* is retired vocabulary the tree still uses and must go, *exempt* is
a name that has to spell it (a builder symbol, an on-disk field, a refusal key), and
*deferred* is a site some member owes a decision about, tolerated only until the merge
named in its row.  The floor of the exempt class is structural, not editorial: a row with
an expiry cannot claim ``exempt`` and a permanent row cannot claim ``deferred``, a row has
to name the reviewer1 argument that justifies it, and every keep disposition has to appear
in :data:`LEX_ROLE`, so :func:`allowlist_selfcheck` fails the run rather than letting the
allowlist collect unfinished work.

``--refs`` covers the one audit finding that a spelling gate cannot see by construction.
The round 3 review showed a rename can leave ``:meth:`` targets and attribute reads
pointing at symbols that no longer exist, and no count of old words notices that, because
the words are new and correct while the pointer is dead. This mode indexes every
identifier the live python defines, then reports a cross-reference whose target is absent
and a ``file.py:NNNN`` anchor past the end of its file. Third party roots are excused (the
tree cannot index ``rendercanvas``) and record files are excused because
:data:`REFERENCE_RECORDS` quotes retired history on purpose, and the gate runs the check
so an orphaned pointer fails the merge. The *value* half of that blind spot is not a text
question at all: two readers can order the same ladder differently while every name in
them is correct. ``py tools/_ladder_scan.py --gate`` answers that one by loading an asset
twice and comparing the rows to the bytes.
"""

from __future__ import annotations

import argparse
import io
import os
import re
import sys
import tokenize
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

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

#: ---------------------------------------------------------------------------
#: The two lexical classes (round 3, task 3 of the gate regrading).
#:
#: "part/cluster residue" and "a technical name that legitimately still spells it"
#: were the same number in the report, which is why a green actionable count could be
#: published while reviewer1 still found an unretired word. These patterns split them.
#:
#: A *refusal table* is data whose job is to recognise a retired spelling and reject
#: it: the assignment name says so (``RETIRED_WIRE_KEYS``), and the retired word is a
#: key. Renaming such a key deletes the refusal -- the CLI would stop answering
#: "cluster is retired" and start answering "unknown key". It is exempt, but it is
#: exempt for a stated reason, so it gets its own disposition and its own row instead
#: of being folded into "keep" silently.
REFUSAL_TARGET = re.compile(
    r"\b(?:RETIRED|REFUSED|REJECTED|DENIED|QUARANTINED|LEGACY)[A-Z0-9_]*\b")

#: A sentence that refuses the spelling it quotes. Narrow on purpose: it needs both a
#: refusal verb and the run inside quotes or backticks on the same line, so ordinary
#: residue prose ("the cluster groups the bricks") stays actionable.
REFUSAL_VERB = re.compile(
    r"\b(?:refus\w*|reject\w*|deprecat\w+|decommission\w+|no longer\s+"
    r"(?:accepted|valid|read|supported|written))\b"
    # The CJK verb "to refuse" for Chinese refusal sentences, written as an escape so
    # this file keeps passing tools/check_ascii.py -- the same gate that has to prove no
    # retired spelling was smuggled into the tree as an untranslatable comment.
    r"|\u62D2",
    re.I,
)

#: A line that reports the word as something the tree *used* to spell. Recording the
#: history of a name once is evidence, not live vocabulary. Also narrow: a past-tense
#: copula or an explicit renaming adverb has to sit next to the run.
HISTORY_MENTION = re.compile(
    r"\b(?:was|were|formerly|previously|originally|once)\b"
    # CJK "former name", "old name", "once named", "previously spelled as", escaped for
    # the ASCII gate reason given above.
    r"|\u539F\u540D|\u65E7\u540D|\u66FE\u540D|\u6B64\u524D\u62FC\u4F5C",
    re.I,
)

#: ---------------------------------------------------------------------------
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
                  "tools/_mip_scan", "tools/_ladder_scan")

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
#: A refusal table. The retired word is the *subject* of the sentence that refuses
#: it, so renaming the key rewrites the refusal into a rename request. Round 3
#: added this disposition because the gate was counting these keys as work left to
#: do, which made the actionable count a measure of the table's completeness
#: rather than of the vocabulary's retirement.
KIND_REFUSAL = "keep:refusal-table"
#: A sentence in prose that reports the old spelling as a thing the tree used to write
#: ("``part`` was the builder noun"), which records history instead of using the
#: vocabulary. Same shape test as the refusal claim: the run has to be quoted and the
#: line has to be past-tense, so residue prose stays actionable.
KIND_HISTORY = "keep:history-mention"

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
    KIND_REFUSAL,
    KIND_HISTORY,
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
# the enclosing statement, which is what makes a table readable as a table


def line_indent(raw):
    # type: (str) -> int
    return len(raw) - len(raw.lstrip())


#: The first line of a statement: a name, optionally annotated, being assigned.
_ASSIGN_HEAD = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\s*:[^=]+)?\s*=")


def block_of(lines, lineno, path=""):
    # type: (Sequence[str], int, str) -> str
    """The assignment a line sits inside, or the empty string.

    This is what lets a table be read as a table. The disposition of a quoted
    ``"cluster"`` depends entirely on whether it is a key of the refusal table or a key
    the CLI still emits, and a refusal table is identifiable by the name on its
    assignment line, which is the first line at a shallower indentation above the hit.

    A comment block written directly above an assignment is that assignment's own
    documentation (all three refusal tables are introduced that way), so a comment hit
    also reads the statement its block introduces. Both walks stop at a blank line, at a
    statement that is not an assignment, and after 80 lines, so a hit never inherits a
    table it merely happens to sit near.
    """
    index = lineno - 1
    if index < 0 or index >= len(lines):
        return ""
    hit = lines[index]
    stripped = hit.strip()
    if _ASSIGN_HEAD.match(stripped):
        return stripped
    depth = line_indent(hit)
    if stripped.startswith("#"):
        # ``#:`` attribute docs sit above the name they document, with no blank line
        # between, so the statement is found by walking down out of the comment run.
        walk = index + 1
        while walk < min(len(lines), index + 81):
            head = lines[walk].strip()
            if not head.startswith("#") or line_indent(lines[walk]) != depth:
                break
            walk += 1
        if walk < len(lines) and _ASSIGN_HEAD.match(lines[walk].strip()):
            return lines[walk].strip()
        return ""
    for walk in range(index - 1, max(-1, index - 81), -1):
        raw = lines[walk]
        if not raw.strip():
            return ""
        indent = line_indent(raw)
        if indent >= depth:
            continue
        head = raw.strip()
        return head if _ASSIGN_HEAD.match(head) else ""
    return ""


def block_name(block):
    # type: (str) -> str
    """The assigned name of a block, without its annotation or its value.

    ``RETIRED_WIRE_KEYS: Dict[str, Optional[str]] = {`` reports ``RETIRED_WIRE_KEYS``,
    so a note cites the table a reader would grep for instead of its type spelling.
    """
    head = block.split("=", 1)[0]
    return head.split(":", 1)[0].strip()


def quoted_run(text, run):
    # type: (str, str) -> bool
    """True when the line names the run as a spelling rather than using it.

    Quotes, backticks or angle brackets around the exact run. Both the refusal and the
    history classes need this: a sentence that refuses ``cluster`` and a sentence that
    mentions the old ``cluster`` column are records about the word, while "the cluster
    groups the bricks" is the retired vocabulary still in service.
    """
    for left, right in (('"', '"'), ("'", "'"), ("<", ">"),
                        (BACKTICK, BACKTICK), (BACKTICK * 2, BACKTICK * 2),
                        (BACKTICK * 3, BACKTICK * 3)):
        if left + run + right in text:
            return True
    return False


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
    block=None,    # type: Optional[str]
):
    # type: (...) -> Tuple[str, str]
    """Return (kind, note) for one retired-noun run.

    ``context`` is the one line the run sits on, which is what the dtype and key
    patterns need to stay anchored. ``near`` is optionally the same line plus its
    two neighbours, for the checks that are about the variable rather than the
    statement: a ``parts`` list built three lines up, or a ``SPACE_PART`` whose
    alias sits on the following line. ``block`` is the enclosing assignment, which
    is the only way to tell a refusal table from a live table: both spell the word
    as a key, and only one of them is allowed to.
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
    if block and REFUSAL_TARGET.search(block) and in_string and not doc_block:
        # The run is an entry of a table whose own name says it holds retired spellings.
        # Renaming it does not retire a word, it removes the refusal, so the CLI stops
        # answering "cluster is retired" and starts answering "unknown key". Only the
        # entries are exempt: the comment above the table is a claim about the code, and
        # a claim can be stale -- reviewer1's R2 is exactly that. Prose falls through to
        # the quoted-name class, whose row expires.
        return KIND_REFUSAL, "entry of the refusal table %s" % block_name(block)
    if (in_comment or in_string or doc_block or path.endswith(".md")) \
            and quoted_run(context, run) and REFUSAL_VERB.search(context):
        return KIND_REFUSAL, "sentence that refuses the spelling it quotes"
    if (in_comment or doc_block or path.endswith(".md")) \
            and quoted_run(context, run) and HISTORY_MENTION.search(context):
        return KIND_HISTORY, "past tense mention of the old spelling, quoted"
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
            kind, note = classify(path, tok.string, near, False, False, False, False,
                                  near, block_of(lines, tok.start[0]))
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
                kind, note = classify(path, run, context, True, False, doc_block, False,
                                      None, block_of(lines, where))
                hits.append(Hit(path, where, run, kind, note))
        elif tok.type == tokenize.COMMENT:
            context = tok.string
            base = starts[tok.start[0] - 1] if tok.start[0] - 1 < len(starts) else 0
            for run, offset in _runs_in(tok.string):
                if term_of(run) is None and not is_upstream(run):
                    continue
                where = line_at(starts, base + offset, tok.start[0])
                kind, note = classify(path, run, context, False, True, False, False,
                                      None, block_of(lines, where))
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
    source = text.splitlines()
    marked = _keep_lines(source)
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
            kind, note = classify(path, run, line, False, in_comment, False, code_span,
                                  None, block_of(source, number))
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

# ---------------------------------------------------------------------------
# the whitelist, one explained row per tolerated spelling
#
# A ``keep:*`` disposition is a claim: *this* retired spelling may stay *here*,
# for *this* reason, and *this* member owns the reason.  A claim nobody can point
# at is not a gate but a blind spot, so every class the scanner can answer with
# is declared below with its scopes, its owner and a sentence.  ``--gate`` then
# refuses three things instead of one: an action hit (the original meaning), a
# keep hit that no row explains, and a row that explains nothing any more.  The
# last one is what makes the table deletable -- when a member deletes the site,
# the row has to go with it, and the gate says so.
#
# Each row is bracketed by ``# >>> allow <rule>`` / ``# <<< allow <rule>`` so
# ``--drop <rule>`` finds exactly the lines to remove and nothing else.

#: Row fields, in order: (rule, scopes, kind, owner, reason, expires).  ``scopes``
#: is a tuple of normalised path prefixes, and an empty tuple means every path.
#: ``expires`` is either ``None`` -- the spelling stays forever -- or the label of
#: the merge whose work removes the sites, which is what ``--project`` counts.
#: The bracket comments are load-bearing: ``--drop`` finds a row by them and by
#: nothing else, so a row without its bracket pair cannot be deleted by the tool.
ALLOW_BEGIN = "# >>> allow "
ALLOW_END = "# <<< allow "

ALLOWLIST = (
    # >>> allow W-BUILDER
    (
        "W-BUILDER",
        (),
        KIND_UPSTREAM,
        "dev2",
        "the builder's own spellings (PackedCluster, voxelClusterIndices, "
        "clusterOrder, maxClusterBricks, part space as UE names it) quoted as the "
        "byte authority; NAMING W2/W4 rules they are not ours to rename",
        None,
    ),
    # <<< allow W-BUILDER
    # >>> allow W-ENGLISH-CORE
    (
        "W-ENGLISH-CORE",
        ("atreeviewer/",),
        KIND_ENGLISH,
        "dev1/dev3/dev7 by file",
        "P4: a bare English part/parts (a text split's pieces, 'takes part in', "
        "'a part of the ramp') is prose, not the retired register, and is never "
        "renamed mechanically",
        None,
    ),
    # <<< allow W-ENGLISH-CORE
    # >>> allow W-ENGLISH-TESTS
    (
        "W-ENGLISH-TESTS",
        ("tests/",),
        KIND_ENGLISH,
        "dev5",
        "P4 in the suites: fixture and assertion prose that says 'part of the "
        "file'. Rewording one of them is a test edit, not a rename",
        None,
    ),
    # <<< allow W-ENGLISH-TESTS
    # >>> allow W-ENGLISH-DOCS
    (
        "W-ENGLISH-DOCS",
        ("docs/", "README.md"),
        KIND_ENGLISH,
        "dev8",
        "P4 in the documents: English idiom, and the one product sentence NAMING "
        "W5 allows about the retired space word",
        None,
    ),
    # <<< allow W-ENGLISH-DOCS
    # >>> allow W-ENGLISH-TOOLS
    (
        "W-ENGLISH-TOOLS",
        ("tools/",),
        KIND_ENGLISH,
        "dev2",
        "P4 in the development tools: acceptance and survey scripts split strings "
        "into parts and say 'which part vanishes first'",
        None,
    ),
    # <<< allow W-ENGLISH-TOOLS
    # >>> allow W-BYTE-DOCS
    (
        "W-BYTE-DOCS",
        ("docs/",),
        KIND_BYTE,
        "dev8",
        "Q2: FORMAT.md and CONTRACT.md byte tables and layout sentences name the "
        "fields the file itself carries; the retired spelling there is the record",
        None,
    ),
    # <<< allow W-BYTE-DOCS
    # >>> allow W-BYTE-CORE
    (
        "W-BYTE-CORE",
        ("atreeviewer/",),
        KIND_BYTE,
        "dev6",
        "Q2: reader and model comments that contrast the v4 field with the retired "
        "v3 one (``part_index`` first, ``clusterIndex`` in the builder record). "
        "Deleting the sentence would delete the reason the v4 field is where it is",
        None,
    ),
    # <<< allow W-BYTE-CORE
    # >>> allow W-BYTE-TESTS
    (
        "W-BYTE-TESTS",
        ("tests/",),
        KIND_BYTE,
        "dev5",
        "Q2 in the fixtures: backticked v3 record names that a synthetic writer "
        "refuses to emit; the refusal is what the test asserts",
        None,
    ),
    # <<< allow W-BYTE-TESTS
    # >>> allow W-REFUSAL-CORE
    (
        "W-REFUSAL-CORE",
        ("atreeviewer/",),
        KIND_REFUSAL,
        "dev3",
        "the refusal tables (protocol.RETIRED_WIRE_KEYS, RETIRED_COMMAND_WORDS, "
        "ui.facade.RETIRED_ROW_KEYS/RETIRED_ROW_VALUES, ui.dock_manager."
        "RETIRED_STORE_TOKENS) are data whose job is to recognise a retired spelling "
        "and reject it. Renaming a key does not retire a word, it deletes the refusal: "
        "the CLI would answer 'unknown key' instead of 'that name is retired'. "
        "The gate counted all 35 of these as unfinished renames until round 3",
        None,
    ),
    # <<< allow W-REFUSAL-CORE
    # >>> allow W-REFUSAL-TESTS
    (
        "W-REFUSAL-TESTS",
        ("tests/",),
        KIND_REFUSAL,
        "dev5",
        "fixtures/synth_atree.py RETIRED_SPACE_TOKENS: the spellings the synthetic "
        "builder asserts it refuses to write. Deleting the entry deletes the assertion",
        None,
    ),
    # <<< allow W-REFUSAL-TESTS
    # >>> allow W-HISTORY-DOCS
    (
        "W-HISTORY-DOCS",
        ("docs/",),
        KIND_HISTORY,
        "dev8",
        "a document that records what a retired name used to report (FORMAT.md on "
        "part_of_mesh_cluster). Rewriting it would rewrite the measurement it cites",
        None,
    ),
    # <<< allow W-HISTORY-DOCS
    # >>> allow W-PROBE
    (
        "W-PROBE",
        ("tools/", "docs/"),
        KIND_PROBE,
        "dev2",
        "scope 7: the one-off probes (_v4survey, _mip_scan, _order_scan, _nvdata, "
        "_scan) read the retired array keys on purpose to measure old bakes",
        None,
    ),
    # <<< allow W-PROBE
    # >>> allow W-FORENSIC
    (
        "W-FORENSIC",
        ("docs/",),
        KIND_FORENSIC,
        "dev8/reviewers",
        "scope 7: docs/order_impact.md and docs/v4_gaplist.md are measurement "
        "records of the pre-rename state and stay verbatim",
        None,
    ),
    # <<< allow W-FORENSIC
    # >>> allow W-REVIEW
    (
        "W-REVIEW",
        ("docs/review/",),
        KIND_REVIEW,
        "reviewers",
        "scope 2: review records quote what the code said before the rename so the "
        "diff they describe stays checkable",
        None,
    ),
    # <<< allow W-REVIEW
    # >>> allow W-NAMING-DOC
    (
        "W-NAMING-DOC",
        ("docs/NAMING.md", "README.md"),
        KIND_SELF,
        "dev2",
        "W7: the rename contract, its mapping tables and the README rows that cite "
        "them -- the retired spelling is the subject of those sentences",
        None,
    ),
    # <<< allow W-NAMING-DOC
    # >>> allow W-NAMING-EXEC
    (
        "W-NAMING-EXEC",
        ("tools/_rename.py",),
        KIND_SELF,
        "dev2",
        "W7: this scanner names the words it hunts, including in its own "
        "selfcheck cases and in the rows below",
        None,
    ),
    # <<< allow W-NAMING-EXEC
    # >>> allow W-NAMING-CONTRACT
    (
        "W-NAMING-CONTRACT",
        ("docs/CONTRACT.md",),
        KIND_SELF,
        "dev8",
        "W7 in the contract: the rulings that withdraw a retired spelling quote it to "
        "say so (10.55's part), and the transcripts of a code line copy it verbatim. "
        "Paraphrase either one and the ruling stops being checkable",
        None,
    ),
    # <<< allow W-NAMING-CONTRACT
    # >>> allow W-NAMING-TESTS
    (
        "W-NAMING-TESTS",
        ("tests/",),
        KIND_SELF,
        "dev5",
        "test comments that cite a NAMING row (B07/B14/B20, A66) to explain why a "
        "retired name must NOT appear. The citation is dead weight once the pin it "
        "explains is deleted, so the row is deleted with it",
        "next merge: dev5's test-side old-name pins",
    ),
    # <<< allow W-NAMING-TESTS
    # >>> allow W-EXECUTOR
    (
        "W-EXECUTOR",
        ("tools/_apply_naming.py",),
        KIND_EXECUTOR,
        "dev2",
        "the rewriter's mapping tables must spell the retired name to replace it",
        None,
    ),
    # <<< allow W-EXECUTOR
    # >>> allow W-ANNOT-SELF
    (
        "W-ANNOT-SELF",
        ("docs/NAMING.md",),
        KIND_ANNOTATED,
        "dev2",
        "the marker grammar itself: NAMING.md spells naming:keep-begin/-end to "
        "document it, inside a region it also annotates",
        None,
    ),
    # <<< allow W-ANNOT-SELF
    # >>> allow W-ANNOT-DOCS
    (
        "W-ANNOT-DOCS",
        ("docs/CONTRACT.md", "docs/FORMAT.md"),
        KIND_ANNOTATED,
        "dev8",
        "author-witnessed naming:keep-begin/-end regions in CONTRACT.md and "
        "FORMAT.md, listed in NAMING 9.7: quoted v3 transcripts and byte tables the "
        "surrounding prose cannot cover",
        None,
    ),
    # <<< allow W-ANNOT-DOCS
    # >>> allow W-ANNOT-TESTS
    (
        "W-ANNOT-TESTS",
        ("tests/",),
        KIND_ANNOTATED,
        "dev5",
        "the three trailing ``# naming:keep`` markers added in round 3 "
        "(test_render_channels.py, test_render_voxel.py, test_ui_app.py): a test "
        "name or token that must keep the retired spelling to prove the refusal. "
        "Deleted together with the pin, never on its own",
        "next merge: dev5's test-side old-name pins",
    ),
    # <<< allow W-ANNOT-TESTS
    # >>> allow W-NAMING-PRODUCT
    (
        "W-NAMING-PRODUCT",
        ("atreeviewer/cli/protocol.py", "atreeviewer/ui/facade.py"),
        KIND_SELF,
        "dev3",
        "the comment blocks above the two refusal tables: they quote the retired "
        "identifiers to say which ones the table holds and which ones it deliberately "
        "does not (protocol.py 165-173, facade.py 638-653). Only the entries of a "
        "refusal table are permanently unrenamable; the prose about them is a claim "
        "about the code and reviewer1's R2 says one of the two blocks is stale, so "
        "this row expires and dev3 re-reads both before the next merge",
        "next merge: dev3 verifies the two refusal-table comments",
    ),
    # <<< allow W-NAMING-PRODUCT
    # >>> allow W-HISTORY-CORE
    (
        "W-HISTORY-CORE",
        ("atreeviewer/cli/protocol.py",),
        KIND_HISTORY,
        "dev3",
        "one past-tense sentence in the same refusal-table comment: ``part_index`` and "
        "``mesh_cluster_index`` were dtype reads so they were never wire keys, and "
        "``node_mesh_cluster`` was an accessor. Historical claims about deleted names; "
        "renaming them would invent symbols the tree does not have. Same expiry as the "
        "row above, because it is the same paragraph",
        "next merge: dev3 verifies the two refusal-table comments",
    ),
    # <<< allow W-HISTORY-CORE
    # >>> allow W-ANNOT-REVIEW
    (
        "W-ANNOT-REVIEW",
        ("docs/review/",),
        KIND_ANNOTATED,
        "dev8",
        "naming:keep blocks in the review tree: w2_checklist.md quotes the old spelling "
        "because it is measuring how much of it was left, w3_gate.md cites the "
        "pre-rename gate line. Recorded, not renamed -- but recorded only until the "
        "audit passes, which is why this row expires instead of being permanent",
        "next merge: dev8 rewrites w2_checklist.md and w3_gate.md",
    ),
    # <<< allow W-ANNOT-REVIEW
)

#: Every disposition the scanner may answer with that is not an action.
KEEP_KINDS = frozenset(kind for kind in DISPOSITIONS if kind not in ACTION_KINDS)

# ---------------------------------------------------------------------------
# the two lexical classes, and the third one the first two hide
#
# Round 3's audit could call the rename unfinished while every number I published
# said otherwise, because "the word is still there" and "the word is still there on
# purpose" were the same column. This maps each disposition onto the distinction, so
# the gate states a domain-vocabulary residue count instead of a hit count.
LEX_RESIDUE = "residue"
LEX_EXEMPT = "exempt"
#: Neither retired vocabulary nor a permanently legitimate name: a site some member
#: owes a decision about, tolerated only until the merge named in its row. Splitting
#: this out is what stops the allowlist from working as an unbounded bin.
LEX_DEFERRED = "deferred"

#: disposition -> (class, subkind).  Complete by construction: ``allowlist_selfcheck``
#: refuses a disposition that is missing here, so a new keep class cannot report zero.
LEX_ROLE = {
    KIND_IDENTIFIER: (LEX_RESIDUE, "identifier"),
    KIND_HIDDEN: (LEX_RESIDUE, "identifier-read-by-name"),
    KIND_DTYPE: (LEX_RESIDUE, "dtype-field"),
    KIND_JSON_KEY: (LEX_RESIDUE, "outward-key"),
    KIND_ARCHIVE_KEY: (LEX_RESIDUE, "archive-key"),
    KIND_SPACE_VALUE: (LEX_RESIDUE, "space-value"),
    KIND_DELETE: (LEX_RESIDUE, "retired-symbol"),
    KIND_COMPAT: (LEX_RESIDUE, "compat-reader"),
    KIND_MESSAGE: (LEX_RESIDUE, "user-visible-text"),
    KIND_COMMENT: (LEX_RESIDUE, "prose-comment"),
    KIND_DOCSTRING: (LEX_RESIDUE, "prose-docstring"),
    KIND_DOC_PROSE: (LEX_RESIDUE, "prose-document"),
    KIND_UPSTREAM: (LEX_EXEMPT, "upstream-symbol"),
    KIND_ENGLISH: (LEX_EXEMPT, "english-idiom"),
    KIND_BYTE: (LEX_EXEMPT, "byte-authority"),
    KIND_PROBE: (LEX_EXEMPT, "forensic-probe"),
    KIND_FORENSIC: (LEX_EXEMPT, "recorded-mention"),
    KIND_REVIEW: (LEX_EXEMPT, "recorded-mention"),
    KIND_SELF: (LEX_EXEMPT, "recorded-mention"),
    KIND_EXECUTOR: (LEX_EXEMPT, "naming-table"),
    KIND_ANNOTATED: (LEX_EXEMPT, "author-marked"),
    KIND_REFUSAL: (LEX_EXEMPT, "refusal-table"),
    KIND_HISTORY: (LEX_EXEMPT, "history-mention"),
}

#: allowlist rule -> (class, reviewer1 citation).  The class is what the row claims the
#: site is; the citation is the audit finding that the row stands on, or ``none`` when
#: the row is about a spelling class the audit never had to reach.  Every row needs an
#: entry, and an expiring row may not claim ``exempt``: a third-party name does not come
#: with a deadline, and a deadline means somebody owes work, which is ``deferred``.
ROW_CLASS = {
    "W-BUILDER": (LEX_EXEMPT, "none: builder spelling, NAMING W2/W4"),
    "W-ENGLISH-CORE": (LEX_EXEMPT, "none: not a domain term (P4)"),
    "W-ENGLISH-TESTS": (LEX_EXEMPT, "none: not a domain term (P4)"),
    "W-ENGLISH-DOCS": (LEX_EXEMPT, "none: not a domain term (P4)"),
    "W-ENGLISH-TOOLS": (LEX_EXEMPT, "none: not a domain term (P4)"),
    "W-BYTE-DOCS": (LEX_EXEMPT, "none: on-disk name (Q2)"),
    "W-BYTE-CORE": (LEX_EXEMPT, "none: on-disk name (Q2)"),
    "W-BYTE-TESTS": (LEX_EXEMPT, "none: on-disk name (Q2)"),
    "W-REFUSAL-CORE": (LEX_EXEMPT, "gate defect, not audit A-G: 21+14+15 refusal keys"),
    "W-REFUSAL-TESTS": (LEX_EXEMPT, "gate defect, not audit A-G: fixture refusal list"),
    "W-HISTORY-DOCS": (LEX_EXEMPT, "none: past tense record of a deleted name"),
    "W-PROBE": (LEX_EXEMPT, "R3/R7: the probes are retired-layout readers"),
    "W-FORENSIC": (LEX_EXEMPT, "none: wave 1 measurement records"),
    "W-REVIEW": (LEX_EXEMPT, "R7: w3_gate.md cites the pre-rename line"),
    "W-NAMING-DOC": (LEX_EXEMPT, "none: the rename contract itself (W7)"),
    "W-NAMING-EXEC": (LEX_EXEMPT, "none: this scanner names what it hunts"),
    "W-NAMING-CONTRACT": (LEX_EXEMPT, "C: contract wording that quotes both names"),
    "W-NAMING-TESTS": (LEX_DEFERRED, "B/E: stale test seams, dev5 deletes them"),
    "W-NAMING-PRODUCT": (LEX_DEFERRED, "R2: one of the two blocks is stale, dev3"),
    "W-HISTORY-CORE": (LEX_DEFERRED, "R2: same paragraph as W-NAMING-PRODUCT, dev3"),
    "W-EXECUTOR": (LEX_EXEMPT, "none: the rewriter's own map"),
    "W-ANNOT-SELF": (LEX_EXEMPT, "none: marker grammar in NAMING.md"),
    "W-ANNOT-DOCS": (LEX_EXEMPT, "C: author-witnessed regions in the contract"),
    "W-ANNOT-TESTS": (LEX_DEFERRED, "B/E: pinned with the test seam, dev5"),
    "W-ANNOT-REVIEW": (LEX_DEFERRED, "R7: review prose that still quotes the old name"),
}


def lexical_counts(hits):
    # type: (Sequence[Hit]) -> Tuple[Dict[str, int], Dict[str, int], Dict[str, int]]
    """``(by_class, by_subkind, by_file)`` for the residue / exempt / deferred split.

    A kept hit is classified by the row that owns it, not by its disposition: the same
    ``keep:annotated`` marker is a permanent third-party quote in one file and an
    unfinished deletion note in another. That is only visible once ownership is settled,
    which is what ``explain`` does.
    """
    counts, unexplained, _overlaps = explain(hits)
    owner = {}  # type: Dict[str, str]
    for row in ALLOWLIST:
        owner[row[0]] = row
    by_class = {LEX_RESIDUE: 0, LEX_EXEMPT: 0, LEX_DEFERRED: 0}
    by_subkind = {}  # type: Dict[str, int]
    by_file = {}  # type: Dict[str, int]
    for hit in hits:
        path = normalise(hit.path)
        if hit.kind in ACTION_KINDS:
            name, sub = LEX_RESIDUE, LEX_ROLE[hit.kind][1]
            by_file[path] = by_file.get(path, 0) + 1
        else:
            rule = None
            for row in ALLOWLIST:
                if row[2] == hit.kind and _allow_scoped(row[1], path):
                    rule = row[0]
                    break
            name, _reason = ROW_CLASS.get(rule, (LEX_DEFERRED, "no row")) if rule \
                else (LEX_DEFERRED, "no row")
            if rule is None:
                sub = "unexplained"
            else:
                sub = LEX_ROLE[hit.kind][1]
        by_class[name] = by_class.get(name, 0) + 1
        key = "%s:%s" % (name, sub)
        by_subkind[key] = by_subkind.get(key, 0) + 1
    return by_class, by_subkind, by_file


def lexicon_lines(hits):
    # type: (Sequence[Hit]) -> List[str]
    """The residue report: what is left to retire, and what was never vocabulary."""
    by_class, by_subkind, by_file = lexical_counts(hits)
    counts, unexplained, _overlaps = explain(hits)
    out = [
        "=" * 74,
        "lexical classes: domain residue versus a retained technical name",
        "=" * 74,
        "  %-10s %5d  retired vocabulary the tree still uses" % (LEX_RESIDUE, by_class[LEX_RESIDUE]),
        "  %-10s %5d  a name that has to spell it (builder, bytes, refusal tables, records)"
        % (LEX_EXEMPT, by_class[LEX_EXEMPT]),
        "  %-10s %5d  tolerated only until a named merge decides" % (LEX_DEFERRED, by_class[LEX_DEFERRED]),
        "",
        "subkinds",
    ]
    for key in sorted(by_subkind, key=lambda item: (-by_subkind[item], item)):
        out.append("  %-34s %5d" % (key, by_subkind[key]))
    out.append("")
    out.append("residue by file, the dispatch list")
    for path in sorted(by_file, key=lambda item: (-by_file[item], item)):
        out.append("  %-52s %4d" % (path, by_file[path]))
    if not by_file:
        out.append("  none: no domain residue anywhere in the tree")
    out.append("")
    out.append("deferred sites, each with the row and expiry that holds it")
    for (rule, scopes, kind, owner, reason, expires) in ALLOWLIST:
        if ROW_CLASS.get(rule, (None,))[0] != LEX_DEFERRED:
            continue
        out.append("  %-16s %4d  owner %-10s expires %s"
                   % (rule, counts.get(rule, 0), owner, expires))
    if unexplained:
        out.append("")
        out.append("unexplained keeps, which are neither class until a row claims them")
        files = {}  # type: Dict[str, int]
        for hit in unexplained:
            key = "%s %s" % (normalise(hit.path), hit.kind)
            files[key] = files.get(key, 0) + 1
        for key in sorted(files, key=lambda item: (-files[item], item)):
            out.append("  %-66s %4d" % (key, files[key]))
    return out


# ---------------------------------------------------------------------------
# dead cross-references (reviewer1 blind spot two: the gate reads text, not types)
#
#: A spelling gate cannot see R1 or R3, because ``row["representation_index"]`` and
#: ``row["cluster"]`` are equally prose to it: what broke was the *type* of the value, not
#: the word. The cheap part of that gap is closable without a type checker. A rename that
#: deletes a symbol leaves its documentation behind, and documentation is read as
#: authority, so every cross-reference in the tree is checked against the identifiers the
#: live python actually defines, and every ``file.py:NNNN`` anchor against the length of
#: the file it cites. Records that quote retired history stay out of this judgement: see
#: :data:`REFERENCE_RECORDS`.
REF_ROLE = re.compile(r":(?:meth|attr|func|class|exc|obj|data|mod):`~?([^`]+)`")

#: Used only to learn which dotted roots are third party, so their symbols are not judged
#: against an index that was never going to contain them. The shapes are those of real
#: statements, because docstrings wrap mid-sentence and a line beginning "import with no
#: Qt present" is prose, not an import: a name counted as a package would silently excuse
#: the very targets this check exists to find.
REF_IMPORT = re.compile(
    r"^\s*import\s+([A-Za-z_][A-Za-z0-9_.]*)\s*(?:as\s+[A-Za-z_]\w*)?\s*(?:,|$)"
    r"|^\s*from\s+([A-Za-z_][A-Za-z0-9_.]*)\s+import\s+(?:\(|[A-Za-z_*])",
    re.M,
)

#: ``container.py:1078`` and ``facade.py`:640`` both occur in this tree: an optional
#: backtick sits between the path and the separator, and both spellings have to be caught.
REF_ANCHOR = re.compile(
    r"\b([A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:py|md|json|wgsl|txt))`?\s*(?:line\s+|l\.?\s*)?[:#]\s*(\d+)")

#: Files that quote retired names and old line numbers on purpose. A dead reference here
#: would be a historical record being corrected, which is not what this check is for.
REFERENCE_RECORDS = tuple(REVIEW_PREFIXES) + tuple(FORENSIC_REPORTS) + ("docs/NAMING.md",)

#: Only these directories define the names a live cross-reference may point at.
DEFINING_PREFIXES = ("atreeviewer/", "tests/", "tools/")


def name_tokens(text):
    # type: (str) -> set
    """Every bare identifier a python file spells outside of strings."""
    names = set()
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.NAME:
                names.add(token.string)
    except Exception:
        # A file that does not tokenise is still part of the tree. Falling back to a word
        # scan keeps the definition index from being quietly smaller than the code, which
        # would turn every reference into a dead one.
        names.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
    return names


def role_target(text):
    # type: (str) -> str
    """The identifier a ``:meth:`` style target ends in, or an empty string."""
    target = text.split("<")[-1].strip()          # ``display text <real.target>``
    if target.split():
        target = target.split()[-1]
    target = target.strip("`~").rstrip("()")
    if "(" in target:                             # ``foo(bar)`` -> ``foo``
        target = target.split("(")[0]
    last = target.rsplit(".", 1)[-1].strip("[]<>")
    return last if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", last) else ""


def reference_report(root):
    # type: (str) -> Tuple[List[str], List[str]]
    """Dead role targets and anchors past the end of the file they cite.

    Returns ``(lines, failures)``. ``failures`` holds only sites in files the check could
    actually judge, so the report can state what it skipped without letting a record's
    quoted history fail a merge. Target granularity is the final identifier: the check
    proves the name exists somewhere in the live tree, which is what a deleted symbol
    breaks, and it does not claim class scoped precision.
    """
    defined = set()
    line_counts = {}  # type: Dict[str, int]
    by_name = {}  # type: Dict[str, List[str]]
    imported = set()  # type: set
    for rel, text in iter_files(root):
        if not rel.endswith(".py"):
            continue
        line_counts[rel] = len(text.splitlines())
        by_name.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)
        if rel.startswith(DEFINING_PREFIXES):
            defined.update(name_tokens(text))
            # A module's own name is not spelled inside itself, so ``:mod:`tools.v4_layout```
            # would read as dead without these: the file stem and every component of the
            # dotted path are part of what the tree defines.
            defined.update(part for part in rel[:-3].split("/") if part)
            for match in REF_IMPORT.finditer(text):
                imported.add((match.group(1) or match.group(2)).split(".")[0])
    # A root is local if the tree has a directory, a top level module or any module of
    # that name, because this project imports sibling files through a sys.path insert.
    local_roots = {rel.split("/", 1)[0] for rel in line_counts} | {
        rel[:-3].rsplit("/", 1)[-1] for rel in line_counts}
    external_roots = {name for name in imported if name not in local_roots}

    dead = []  # type: List[str]
    anchors = []  # type: List[str]
    skipped = 0
    external = 0
    seen_roles = 0
    judged = 0
    for rel, text in iter_files(root):
        if not rel.endswith((".py", ".md")):
            continue
        if rel.startswith(REFERENCE_RECORDS):
            skipped += 1
            continue
        judged += 1
        for number, line in enumerate(text.splitlines(), 1):
            for match in REF_ROLE.finditer(line):
                seen_roles += 1
                target = role_target(match.group(1))
                root_name = match.group(1).lstrip("~").split(".")[0]
                if root_name in external_roots:
                    # Third party API names are not in this tree, so the index cannot say
                    # whether they exist; judging them would report a finding that no
                    # member can act on.
                    external += 1
                    continue
                if target and len(target) > 3 and target not in defined:
                    dead.append("%s:%d target %r ends in %s, which no live file defines"
                                % (rel, number, match.group(1), target))
            for match in REF_ANCHOR.finditer(line):
                path = match.group(1).lstrip("./")
                wanted = int(match.group(2))
                candidates = [path] if path in line_counts else by_name.get(
                    path.rsplit("/", 1)[-1], [])
                if not candidates:
                    continue
                total = max(line_counts[c] for c in candidates)
                if wanted > total:
                    anchors.append("%s:%d cites %s:%d but that file has %d lines"
                                   % (rel, number, candidates[0], wanted, total))
    out = [
        "=" * 74,
        "cross-reference check: names and anchors the rename could have orphaned",
        "=" * 74,
        "  defined identifiers      %5d  bare NAME tokens under %s"
        % (len(defined), ", ".join(DEFINING_PREFIXES)),
        "  role targets seen        %5d  in %d judged files (%d record files skipped)"
        % (seen_roles, judged, skipped),
        "  third party targets       %5d  roots imported but absent: %s"
        % (external, ", ".join(sorted(external_roots)) or "none"),
        "  dead role targets        %5d" % len(dead),
        "  anchors past end of file %5d" % len(anchors),
    ]
    for group, label in ((dead, "dead targets"), (anchors, "stale anchors")):
        if group:
            out.append("")
            out.append(label)
            out.extend("  " + entry for entry in group[:40])
            if len(group) > 40:
                out.append("  ... %d more" % (len(group) - 40))
    if not dead and not anchors:
        out.append("")
        out.append("  nothing orphaned: every role target names a live identifier and")
        out.append("  every file:line anchor sits inside its file")
    return out, dead + anchors



def _allow_scoped(scopes, path):
    # type: (Sequence[str], str) -> bool
    if not scopes:
        return True
    return any(path.startswith(prefix) for prefix in scopes)


def explain(hits):
    # type: (Sequence[Hit]) -> Tuple[Dict[str, int], List[Hit], List[str]]
    """Assign every keep hit to the row that tolerates it.

    Returns ``(counts, unexplained, overlaps)``. Rows are read in table order and
    the first match owns the hit, which is why the narrow scopes are listed before
    the wide ones; a hit that two rows claim is reported as an overlap so the
    ambiguity gets settled instead of surviving as a silent first-match win.
    """
    counts = {}  # type: Dict[str, int]
    unexplained = []  # type: List[Hit]
    overlaps = []  # type: List[str]
    for hit in hits:
        if hit.kind in ACTION_KINDS:
            continue
        path = normalise(hit.path)
        matched = [row[0] for row in ALLOWLIST if row[2] == hit.kind
                   and _allow_scoped(row[1], path)]
        if not matched:
            unexplained.append(hit)
            continue
        counts[matched[0]] = counts.get(matched[0], 0) + 1
        if len(matched) > 1:
            overlaps.append("%s (%s) also claimed by %s"
                            % (matched[0], "%s:%d" % (path, hit.line),
                               ", ".join(matched[1:])))
    return counts, unexplained, overlaps


def allowlist_lines(hits):
    # type: (Sequence[Hit]) -> List[str]
    """The report the acceptance rule asks for: tolerated words, reasons, owners."""
    counts, unexplained, overlaps = explain(hits)
    todo = [hit for hit in hits if hit.kind in ACTION_KINDS]
    kept = len(hits) - len(todo)
    out = [
        "=" * 74,
        "allowlist: %d tolerated hits in %d rows, %d todo" % (kept, len(ALLOWLIST), len(todo)),
        "=" * 74,
    ]
    for (rule, scopes, kind, owner, reason, expires) in ALLOWLIST:
        used = counts.get(rule, 0)
        state = "%5d hits" % used if used else "STALE: nothing left to tolerate"
        out.append("%-16s %s" % (rule, state))
        out.append("        kind   %s" % kind)
        out.append("        scope  %s" % (", ".join(scopes) if scopes else "every path"))
        out.append("        owner  %s" % owner)
        out.append("        why    %s" % " ".join(reason.split()))
        out.append("        expiry %s" % (expires or "permanent"))
    out.append("")
    out.append("integrity")
    out.append("  rows                            %d" % len(ALLOWLIST))
    out.append("  rows used                       %d" % len(counts))
    out.append("  rows stale (delete them)        %d" % (len(ALLOWLIST) - len(counts)))
    out.append("  hits explained                  %d" % (kept - len(unexplained)))
    out.append("  hits unexplained (add a row)    %d" % len(unexplained))
    out.append("  double claims (narrow the rows) %d" % len(overlaps))
    for line in overlaps[:20]:
        out.append("    " + line)
    for hit in unexplained[:20]:
        out.append("    unexplained: %s:%d %s %r"
                   % (normalise(hit.path), hit.line, hit.kind, hit.run))
    return out


def project_lines(hits, label):
    # type: (Sequence[Hit], str) -> List[str]
    """What the gate expects to see once the rows expiring at ``label`` go away.

    Two futures, because a row can disappear two ways.  If the owner deletes the
    site as well as the row, those hits simply stop existing and the actionable
    count is unchanged.  If a row is deleted and its text stays, the very same
    hits become work, so the report names them: that is the list a merge has to
    settle before the row may go.
    """
    counts, _unexplained, _overlaps = explain(hits)
    todo = [hit for hit in hits if hit.kind in ACTION_KINDS]
    expiring = [row for row in ALLOWLIST if row[5] and label.lower() in row[5].lower()]
    out = ["=" * 74, "projection for '%s'" % label, "=" * 74]
    out.append("  actionable today                       %5d" % len(todo))
    if not expiring:
        out.append("  no row expires at this label")
        return out
    gone = 0
    files = set()
    for (rule, scopes, kind, owner, reason, expires) in expiring:
        used = counts.get(rule, 0)
        gone += used
        sites = [hit for hit in hits
                 if hit.kind == kind and _allow_scoped(scopes, normalise(hit.path))]
        files.update(normalise(hit.path) for hit in sites)
        out.append("  %-16s %5d hits, owner %s" % (rule, used, owner))
        out.append("        expiry %s" % expires)
    out.append("  sites that must be deleted with the rows %5d in %d files"
               % (gone, len(files)))
    out.append("  projected actionable if the sites go     %5d" % len(todo))
    out.append("  projected actionable if only rows go     %5d" % (len(todo) + gone))
    out.append("")
    out.append("  files holding those sites")
    for path in sorted(files):
        out.append("    " + path)
    return out


def allow_span(text, rule):
    # type: (str, str) -> Optional[Tuple[int, int]]
    """The inclusive 0-based line span of one bracketed row in this file."""
    lines = _split_lines(text)[0]
    begin = None
    end = None
    for index, line in enumerate(lines):
        if line.strip() == ALLOW_BEGIN + rule:
            begin = index
        elif line.strip() == ALLOW_END + rule:
            end = index
    if begin is None or end is None or end < begin:
        return None
    return begin, end


def _split_lines(text):
    # type: (str) -> Tuple[List[str], str]
    newline = "\r\n" if "\r\n" in text else "\n"
    return text.split(newline), newline


def drop_rows(rules, apply_changes=False, target=None):
    # type: (Sequence[str], bool, Optional[str]) -> Tuple[int, List[str]]
    """Remove bracketed rows from this file.  Returns ``(changed, lines)``.

    Refuses a rule it cannot bracket exactly once, and refuses to write anything
    the interpreter will not compile, so a half deleted table is not survivable.
    """
    path = target or os.path.abspath(__file__)
    with open(path, "r", encoding="utf-8", newline="") as handle:
        text = handle.read()
    lines, newline = _split_lines(text)
    out = []  # type: List[str]
    drops = []  # type: List[Tuple[int, int, str]]
    for rule in rules:
        span = allow_span(text, rule)
        if span is None:
            out.append("drop: no bracketed row '%s' in %s" % (rule, normalise(path)))
            continue
        if sum(1 for line in lines if line.strip() == ALLOW_BEGIN + rule) != 1:
            out.append("drop: '%s' is bracketed more than once" % rule)
            continue
        drops.append((span[0], span[1], rule))
    if not drops:
        return 0, out
    keep = [True] * len(lines)
    for begin, end, rule in drops:
        for index in range(begin, end + 1):
            keep[index] = False
        out.append("drop: removed %s (lines %d-%d)" % (rule, begin + 1, end + 1))
    rebuilt = newline.join(line for flag, line in zip(keep, lines) if flag)
    try:
        compile(rebuilt, path, "exec")
    except SyntaxError as exc:
        return 0, ["drop: refused, the result does not compile: %s" % exc]
    if not apply_changes:
        out.append("drop: dry run, %d row(s); repeat with --apply to write"
                   % len(drops))
        return 0, out
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(rebuilt)
    out.append("drop: wrote %s" % normalise(path))
    return len(drops), out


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
                              KIND_EXECUTOR, KIND_ANNOTATED, KIND_REFUSAL, KIND_HISTORY,
                          KIND_REVIEW, KIND_SELF],
    }
    for label, members in groups.items():
        count = sum(kinds.get(member, 0) for member in members)
        out.append("  %-28s %5d  %5.1f %%" % (label, count, 100.0 * count / max(total, 1)))

    out.append("")
    out.append("top files (action hits / all hits)")
    for path, count in files.most_common(30):
        out.append("  %-52s %4d / %4d" % (path, action_files.get(path, 0), count))

    counts, unexplained, overlaps = explain(hits)
    out.append("")
    out.append("the split the acceptance rule asks for")
    out.append("  allowlisted old words, each row with a reason and an owner %5d"
               % (kept - len(unexplained)))
    out.append("  kept but unexplained -- add a row to ALLOWLIST            %5d"
               % len(unexplained))
    out.append("  todo -- actionable                                        %5d" % actionable)
    out.append("  rows used / rows in the table                             %d / %d"
               % (len(counts), len(ALLOWLIST)))

    by_class, by_subkind, by_file = lexical_counts(hits)
    out.append("")
    out.append("the split the audit asked for: residue is not the same number as retained")
    out.append("  %-10s %5d  retired vocabulary the tree still uses (%s)"
               % (LEX_RESIDUE, by_class[LEX_RESIDUE], _top_subkinds(by_subkind, LEX_RESIDUE)))
    out.append("  %-10s %5d  a name that has to spell it (%s)"
               % (LEX_EXEMPT, by_class[LEX_EXEMPT], _top_subkinds(by_subkind, LEX_EXEMPT)))
    out.append("  %-10s %5d  kept until a named merge decides (%s)"
               % (LEX_DEFERRED, by_class[LEX_DEFERRED], _top_subkinds(by_subkind, LEX_DEFERRED)))
    out.append("  residue files %d, longest tail %s"
               % (len(by_file), max(by_file, key=by_file.get) if by_file else "none"))
    return out


def _top_subkinds(by_subkind, cls, limit=4):
    # type: (Mapping[str, int], str, int) -> str
    """Largest subkinds of one lexical class, for the one line summary.

    A slice of the joined string would cut a count in half, which is exactly the kind of
    number a report should not contain, so this caps the *entries* and says how many were
    folded away. The full table is ``--lexicon``.
    """
    named = sorted((sub, n) for sub, n in by_subkind.items() if sub.startswith(cls))
    named.sort(key=lambda item: (-item[1], item[0]))
    shown = ["%s %d" % (sub.split(":")[-1], n) for sub, n in named[:limit]]
    if len(named) > limit:
        rest = sum(n for _sub, n in named[limit:])
        shown.append("%d more in %d subkinds, see --lexicon" % (rest, len(named) - limit))
    return ", ".join(shown) if shown else "none"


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
        KIND_EXECUTOR: "section 7",
        KIND_ANNOTATED: "9.7",
        KIND_REFUSAL: "gate regrade: refusal data",
        KIND_HISTORY: "gate regrade: past tense",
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
    # ---- round 3 regrade: a refusal table is data, and the gate has to know it
    # An entry of a table named for retirement is not a rename candidate: renaming the
    # key deletes the refusal. The shape is otherwise a plain outward key.
    ("atreeviewer/cli/protocol.py", "cluster", '    "cluster": "representation_index",',
     True, False, False, False, KIND_REFUSAL,
     "RETIRED_WIRE_KEYS: Dict[str, Optional[str]] = {"),
    ("tests/fixtures/synth_atree.py", "part",
     'RETIRED_SPACE_TOKENS = ("world", "part", "model")',
     True, False, False, False, KIND_REFUSAL,
     "RETIRED_SPACE_TOKENS = (\"world\", \"part\", \"model\")"),
    # The same key shape under a table that is NOT a refusal list stays a rename: the
    # exemption comes from the table's declared purpose, not from being a dict key.
    ("atreeviewer/cli/protocol.py", "cluster", '    "cluster": representation,',
     True, False, False, False, KIND_JSON_KEY, "REPLY_KEYS: Dict[str, int] = {"),
    # A comment above the table documents it; the comment can be stale even when the
    # keys cannot, so prose is not exempted by proximity. Unquoted, it stays an action.
    ("atreeviewer/ui/facade.py", "cluster", "#: the cluster keys were read off the old tree",
     False, True, False, False, KIND_COMMENT,
     "RETIRED_ROW_KEYS: Dict[str, Optional[str]] = {"),
    # A sentence that refuses the spelling it quotes is the refusal, word for word.
    ("atreeviewer/cli/protocol.py", "cluster",
     "#: names the keys this build refuses to answer, ``cluster`` among them",
     False, True, False, False, KIND_REFUSAL),
    # Past tense plus a quoted name is a record of a deleted spelling.
    ("docs/FORMAT.md", "part_of_mesh_cluster",
     "the grouping, which is what the retired `part_of_mesh_cluster` was reporting",
     False, False, False, False, KIND_HISTORY),
    # Present tense residue is still residue even next to the word "retired".
    ("docs/FORMAT.md", "cluster", "each cluster holds the voxel bricks under it",
     False, False, False, False, KIND_DOC_PROSE),
)


def _selfcheck_cases():
    # type: () -> List[Tuple[str, str, str, bool, bool, bool, bool, str, Optional[str]]]
    """The cases normalised to nine fields, so older eight-field rows keep working."""
    out = []
    for case in SELFCHECK_CASES:
        row = list(case) + [None]
        path, run, context, in_string, in_comment, doc_block, code_span, want, block = row[:9]
        out.append((path, run, context, in_string, in_comment, doc_block, code_span,
                    want, block))
    return out



def allowlist_selfcheck():
    # type: () -> List[str]
    """Table integrity, decided without reading anything outside this file.

    Checks that every row is well formed and bracketed, that no two rows share an
    id, that every keep class the classifier can answer with is tolerated by some
    row, and that no bracket in this file belongs to a row that was deleted.
    """
    problems = []  # type: List[str]
    seen = set()
    for row in ALLOWLIST:
        rule, scopes, kind, owner, reason, expires = row
        if rule in seen:
            problems.append("duplicate rule id %s" % rule)
        seen.add(rule)
        if kind not in KEEP_KINDS:
            problems.append("%s tolerates %r, which is an action class" % (rule, kind))
        if not str(owner).strip():
            problems.append("%s has no owner" % rule)
        if len(" ".join(str(reason).split())) < 40:
            problems.append("%s has no sentence of a reason" % rule)
        for prefix in scopes:
            if prefix != prefix.strip() or "\\" in prefix:
                problems.append("%s scope %r is not a clean path prefix" % (rule, prefix))
        claimed = ROW_CLASS.get(rule)
        if claimed is None:
            problems.append("%s declares no lexical class (add it to ROW_CLASS)" % rule)
        else:
            name, citation = claimed
            if name not in (LEX_RESIDUE, LEX_EXEMPT, LEX_DEFERRED):
                problems.append("%s class %r is not one of the three" % (rule, name))
            if not str(citation).strip():
                problems.append("%s cites no finding for its class" % rule)
            # The floor. A row may only claim "this name is not ours to change" if it
            # never goes away: putting an expiry on it admits someone owes a decision,
            # which is the deferred class, and the deferred class is what --project
            # counts down. An unexpiring row cannot claim deferred either, because then
            # nothing in the tree would ever close it.
            if expires is None and name == LEX_DEFERRED:
                problems.append("%s claims deferred work with no expiry" % rule)
            if expires is not None and name == LEX_EXEMPT:
                problems.append("%s claims a permanent name but expires at %r"
                                % (rule, expires))
    for kind in sorted(KEEP_KINDS - {row[2] for row in ALLOWLIST}):
        problems.append("no row tolerates %s" % kind)
    for kind in sorted(set(DISPOSITIONS) - set(LEX_ROLE)):
        problems.append("disposition %s has no lexical class" % kind)
    for extra in sorted(set(ROW_CLASS) - seen):
        problems.append("ROW_CLASS names %s, which is not a row" % extra)
    try:
        with open(os.path.abspath(__file__), "r", encoding="utf-8", newline="") as handle:
            text = handle.read()
    except OSError as exc:
        return ["cannot re-read this file to check the brackets: %s" % exc]
    begins = set()
    ends = set()
    for line in _split_lines(text)[0]:
        stripped = line.strip()
        if stripped.startswith(ALLOW_BEGIN):
            begins.add(stripped[len(ALLOW_BEGIN):])
        elif stripped.startswith(ALLOW_END):
            ends.add(stripped[len(ALLOW_END):])
    for rule in sorted(begins - seen):
        problems.append("bracket '%s' has no row" % rule)
    for rule in sorted(ends - seen):
        problems.append("end bracket '%s' has no row" % rule)
    for rule in sorted(seen - begins):
        problems.append("%s has no begin bracket" % rule)
    for rule in sorted(seen - ends):
        problems.append("%s has no end bracket" % rule)
    for rule in sorted(seen):
        if allow_span(text, rule) is None:
            problems.append("%s bracket pair is unusable" % rule)
    return problems


def selfcheck():
    # type: () -> int
    """Re-run the classifier on the cases above. Exits 1 on any change of mind."""
    failures = []  # type: List[str]
    for (case_path, run, context, in_string, in_comment,
     doc_block, code_span, want, block) in _selfcheck_cases():
        got, _note = classify(case_path, run, context, in_string, in_comment,
                              doc_block, code_span, context, block)
        if got != want:
            failures.append("  %s %r -> %s, want %s" % (case_path, run, got, want))
    for problem in allowlist_selfcheck():
        failures.append("  allowlist: " + problem)
    for problem in reference_selfcheck():
        failures.append("  references: " + problem)
    if failures:
        sys.stdout.write("selfcheck FAILED (%d of %d)\n"
                         % (len(failures), len(SELFCHECK_CASES) + 1))
        sys.stdout.write("\n".join(failures) + "\n")
        return 1
    sys.stdout.write("selfcheck ok: %d classification cases, %d allowlist rows, "
                     "%d reference forms\n"
                     % (len(SELFCHECK_CASES), len(ALLOWLIST), len(REFERENCE_CASES)))
    return 0


#: The target grammar of :func:`role_target`, pinned the same way the classifier is
#: pinned: a change here silently turns live pointers into reported dead ones.
REFERENCE_CASES = (
    ("RepresentationPicker.render_list", "render_list"),
    ("~container.AtreeContainer.load", "load"),
    ("facade.representations()", "representations"),
    ("pick list <ui.hierarchy_outline.derived_mips>", "derived_mips"),
    ("model:``cluster``", ""),
    ("resource", "resource"),
    ("42", ""),
)


def reference_selfcheck():
    # type: () -> List[str]
    problems = []
    for target, want in REFERENCE_CASES:
        got = role_target(target)
        if got != want:
            problems.append("target %r parses to %r, want %r" % (target, got, want))
    for pattern, want in (("container.py:1078", ("container.py", 1078)),
                          ("facade.py`:640", ("facade.py", 640)),
                          ("docs/FORMAT.md:214", ("docs/FORMAT.md", 214))):
        match = REF_ANCHOR.search(pattern)
        if match is None:
            problems.append("anchor %r is not recognised" % pattern)
            continue
        got = (match.group(1), int(match.group(2)))
        if got != want:
            problems.append("anchor %r parses to %r, want %r" % (pattern, got, want))
    for prose in ("import with no Qt present at all.", "from the tree, and a leaf"):
        if REF_IMPORT.search(prose):
            problems.append("prose line %r is read as an import" % prose)
    return problems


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
    parser.add_argument("--allowlist", action="store_true",
                        help="print every tolerated row with its owner, reason and expiry")
    parser.add_argument("--lexicon", action="store_true",
                        help="print the residue / exempt / deferred classes with counts")
    parser.add_argument("--refs", action="store_true",
                        help="check role targets and file:line anchors against the live tree")
    parser.add_argument("--project", nargs="?", const="next merge", default=None,
                        metavar="LABEL",
                        help="project the actionable count once rows expiring at LABEL go")
    parser.add_argument("--drop", action="append", default=None, metavar="RULE[,RULE]",
                        help="delete allowlist rows; dry run unless --apply is given")
    parser.add_argument("--apply", action="store_true",
                        help="let --drop write this file")
    args = parser.parse_args(argv)

    if args.selfcheck:
        return selfcheck()

    if args.drop:
        rules = [rule.strip() for group in args.drop for rule in group.split(",") if rule.strip()]
        _changed, messages = drop_rows(rules, apply_changes=args.apply)
        sys.stdout.write("\n".join(messages) + "\n")
        refused = [line for line in messages
                   if "refused" in line or "no bracketed row" in line
                   or "more than once" in line]
        return 1 if refused or not rules else 0

    root = _scan.repo_root(args.root)
    hits, degraded = scan_repository(root, args.only)
    lines = []  # type: List[str]

    if args.allowlist:
        sys.stdout.write("\n".join(allowlist_lines(hits)) + "\n")
        return 0

    if args.lexicon:
        sys.stdout.write("\n".join(lexicon_lines(hits)) + "\n")
        return 0

    if args.refs:
        report, failures = reference_report(root)
        report.append("")
        report.append("refs: %d orphaned cross-reference(s)" % len(failures))
        sys.stdout.write("\n".join(report) + "\n")
        return 1 if failures else 0

    if args.project:
        sys.stdout.write("\n".join(project_lines(hits, args.project)) + "\n")
        return 0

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
        counts, unexplained, overlaps = explain(hits)
        stale = [row[0] for row in ALLOWLIST if row[0] not in counts]
        broken = allowlist_selfcheck()
        by_class, by_subkind, by_file = lexical_counts(hits)
        if remaining:
            sys.stdout.write("gate: %d actionable hits remain\n" % len(remaining))
        else:
            sys.stdout.write("gate: no actionable hits remain\n")
        sys.stdout.write("gate: the audit's split -- domain residue %d in %d files, "
                         "retained technical names %d, deferred %d, unexplained %d\n"
                         % (by_class[LEX_RESIDUE], len(by_file),
                            by_class[LEX_EXEMPT], by_class[LEX_DEFERRED],
                            len(unexplained)))
        if by_file:
            for path in sorted(by_file, key=lambda item: (-by_file[item], item)):
                sys.stdout.write("  residue %-52s %4d\n" % (path, by_file[path]))
        deferred = [(row[0], row[3], row[5], counts.get(row[0], 0))
                    for row in ALLOWLIST
                    if ROW_CLASS.get(row[0], (None,))[0] == LEX_DEFERRED]
        if deferred:
            sys.stdout.write("gate: %d deferred sites in %d rows, each owed to a named "
                             "merge\n" % (sum(item[3] for item in deferred), len(deferred)))
            for rule, owner, expires, used in deferred:
                sys.stdout.write("  %-16s %4d  %-10s %s\n" % (rule, used, owner, expires))
        if unexplained:
            sys.stdout.write("gate: %d kept hits have no allowlist row\n" % len(unexplained))
            for hit in unexplained[:10]:
                sys.stdout.write("  %s:%d %s %r\n"
                                 % (normalise(hit.path), hit.line, hit.kind, hit.run))
        if stale:
            sys.stdout.write("gate: %d allowlist rows tolerate nothing: %s\n"
                             % (len(stale), ", ".join(stale)))
            sys.stdout.write("      delete them: py tools/_rename.py --drop %s --apply\n"
                             % ",".join(stale))
        if overlaps:
            sys.stdout.write("gate note: %d hits are claimed by two rows; the first "
                             "one owns them, narrow a scope to settle it\n" % len(overlaps))
        if broken:
            for problem in broken:
                sys.stdout.write("gate: allowlist is malformed: %s\n" % problem)
        # A retired symbol left in a :meth: target is not a spelling problem, so no
        # category above can see it; the gate fails on it anyway, because the reader of
        # that line trusts it as a live pointer.
        ref_lines, orphaned = reference_report(root)
        if orphaned:
            sys.stdout.write("gate: %d orphaned cross-reference(s), full list: "
                             "py tools/_rename.py --refs\n" % len(orphaned))
            for entry in orphaned[:6]:
                sys.stdout.write("  %s\n" % entry)
        else:
            sys.stdout.write("gate: cross-references resolve -- every role target names "
                             "a live identifier and every file:line anchor sits inside "
                             "its file\n")
        if remaining or unexplained or stale or broken or orphaned:
            return 1
        sys.stdout.write("gate: %d hits tolerated by %d explained rows, %d double claims\n"
                         % (len(hits) - len(remaining), len(counts), len(overlaps)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
