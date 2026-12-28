"""Dry-run scanner for the ``part`` / ``cluster`` retirement.

This is the preparation tool for the contract in ``docs/NAMING.md``. It reads the
repository and prints one line per hit::

    file:line:disposition

It never rewrites the vocabulary of a scanned file. The only write path is
``--drop --apply``, which deletes rows from :data:`ALLOWLIST` in this file once
their sites are gone, together with each row's :data:`ROW_CLASS` entry so the
retirement leaves no class claim behind. The renames themselves are done by hand,
commit by commit, with this report as the checklist.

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

Round 4 added the two classes that answer *why* rather than *how it is spelled*, because
the round 3 gate could be walked through twice, both times by text that was spelled
correctly:

* ``rename-policy-name`` / ``keep:policy-pending`` (NAMING A42, D02) -- ``rank`` in a
  function that hands out LOD levels is the retired positional reading of the ladder, and
  it is a defect whatever it is spelled like; ``rank`` in ``model.py``'s preorder array
  arithmetic is a row index and no rule touches it. :func:`policy_verdict` decides which
  one it is looking at, on four ordered bases, and prints the basis it used.
* ``flag:false-origin-claim`` -- an identifier attributed to the C++ builder in a comment
  or in the naming table has to be *found* in the mirrored source. The round 3 rule
  exempted any camelCase run, which is how a viewer's ``meshPartId`` and a name the builder
  does not have (``clusterIndex``) both walked out as ``keep:upstream-name``. See
  :data:`UPSTREAM_SOURCES` and :func:`marked_origin`.

Round 5 adds an axis the word scan cannot see at all, because the text is spelled correctly
and the sentence is still not the one that was agreed:

* the outward-copy freeze -- every string literal a user can read in shipped code is collected
  into the tracked baseline ``tools/outward_freeze.json``, and ``--freeze`` / ``--gate`` fail
  when that copy changes without the baseline being regenerated with it. A reworded refusal,
  a swapped UI label and a softened help sentence are invisible to a vocabulary gate. See
  :func:`freeze_entries` for what counts as outward copy and what is left out on purpose.

Round 6 closes what those two rounds opened, on the tree as merged rather than as promised:

* ``A42`` is ``enforced`` and ``W-POLICY-A42`` is gone, because the six sites that row carried
  were renamed (``facade.py`` counts ``lod_index`` now, ``test_core_format.py`` has no ``rank``)
  and ``--policy`` reports ``violation 0``. ``W-NAMING-PRODUCT``, ``W-HISTORY-CORE`` and
  ``W-HISTORY-UI`` are gone too: their 28 occurrences are still in the tree, but they are
  refusal-table data now, which ``W-REFUSAL-CORE`` owns permanently on the keys themselves.
* a gate has to be shown to bite, not asserted to. ``INJECTION_CASES`` pins that in the tool,
  and ``docs/review/w6_gate_teeth.md`` holds the end-to-end transcript -- a planted retired
  name, a planted one-word rewording of shipped copy and a planted ``rank`` each turn the
  corresponding axis red, and all three go green again when the plants come out.

Run::

    py tools/_rename.py                    # summary + per-file table + couplings
    py tools/_rename.py --all              # every file:line:disposition
    py tools/_rename.py --category rename-json-key
    py tools/_rename.py --category keep:refusal-table
    py tools/_rename.py --gate             # exit 1 unless every hit is explained
    py tools/_rename.py --allowlist        # each tolerated row: owner, reason, expiry
    py tools/_rename.py --lexicon          # residue vs retained name vs deferred
    py tools/_rename.py --policy           # a name retired inside one meaning only (A42)
    py tools/_rename.py --upstream         # which builder names this tool can cite, which not
    py tools/_rename.py --refs             # role targets and file:line anchors vs the tree
    py tools/_rename.py --freeze           # outward copy vs its frozen point
    py tools/_rename.py --freeze --write   # regenerate tools/outward_freeze.json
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
import hashlib
import io
import json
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

#: ``tokenize.FSTRING_START`` / ``_MIDDLE`` / ``_END`` exist only on 3.12 and newer; on 3.10
#: an f-string arrives as a single ``STRING`` token. They are read through ``getattr`` with a
#: sentinel so this file runs on every interpreter the contract allows instead of raising
#: ``AttributeError`` on the first scan. Neither scanner needs the pieces: :func:`scan_python`
#: wants the literal's text and :func:`freeze_entries` slices the source span, and both spans
#: are the same bytes whichever tokenizer produced them.
_T_FSTRING_START = getattr(tokenize, "FSTRING_START", -1)
_T_FSTRING_MIDDLE = getattr(tokenize, "FSTRING_MIDDLE", -1)
_T_FSTRING_END = getattr(tokenize, "FSTRING_END", -1)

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

#: The builder's own spellings, each with the declaration this tree read it from.
#:
#: Round 4 replaced a *shape* rule with this *table*. The old :func:`is_upstream`
#: answered "camelCase with no underscore and a retired noun inside" for the builder's
#: case, and NAMING W4 was written as if the two were the same claim. They are not:
#: a viewer name can be camelCase by accident. reviewer1's audit demonstrated the
#: bypass with ``meshPartId``, and the same table the guess was seeded from had already
#: blessed four spellings that do not exist in the mirrored builder at all -- checked
#: on 2026-12-13 against ``ARP/Source/AssemblyTree``: ``clusterIndex`` occurs only as a
#: local in ``Source/Samples/AssemblyTreeBaker/UnitTest/UnitTests.cpp:923``, while
#: ``appendCluster``, ``representationIndexToCluster``, ``numClusterBricks`` and
#: ``maxClusterBricks`` are absent from every header and source. The builder's real
#: neighbours are ``meshClusterIndex``, ``voxelClusterIndices`` and ``targetNumBricks``.
#:
#: So an exemption is now a citation, and the citation is checked: a value here has to
#: name a builder file (:func:`allowlist_selfcheck` refuses one that does not), and a
#: name that is absent from the table is judged by what it is used for, exactly like any
#: other identifier. A new builder spelling is admitted by adding a row here or by
#: writing the source next to the site -- see :data:`UPSTREAM_MARK`.
UPSTREAM_SOURCES = {
    "PackedCluster": "Builder/AssemblyTreeResources.h:80 struct PackedCluster",
    "PackedInstance": "Builder/AssemblyTreeResources.h:32 struct PackedInstance",
    "PackedNode": "Builder/AssemblyTreeResources.h:52 struct PackedNode",
    "PackedMaterialRange": "Builder/AssemblyTreeResources.h:106 struct PackedMaterialRange",
    "PackedDecodeInfo": "Builder/AssemblyTreeResources.h:116 struct PackedDecodeInfo",
    "PackedBrick": "Builder/AssemblyTreeResources.h:132 struct PackedBrick",
    "AssemblyTreeResources": "Builder/AssemblyTreeResources.h:16 header of the packed records",
    "AssemblyTreeDefinitions": "Builder/AssemblyTreeDefinitions.h:18 header of the constants",
    "clusterOrder": "Builder/Encode/AssemblyTreeEncode.cpp:585 std::vector<uint32_t> clusterOrder",
    "addCluster": "Builder/Encode/AssemblyTreeEncode.cpp:587 auto addCluster = [&]",
    "voxelClusterIndices": "Builder/AssemblyTreeResources.h:202 std::vector<uint32_t> voxelClusterIndices",
    "meshClusterIndex": "Builder/AssemblyTreeResources.h:63 uint32_t meshClusterIndex",
    "meshCluster": "Builder/Encode/AssemblyTreeEncode.cpp:304 uint32_t meshCluster",
    "ClusterFlagVoxel": "Builder/AssemblyTreeDefinitions.h:85 constexpr uint32_t ClusterFlagVoxel",
    "partIndex": "Builder/ATreeBuilder.h:38 uint32_t partIndex of struct AssemblyNode",
    "kArrayVoxelClusterIndices": "Builder/AssemblyTreeResources.cpp:45 enum kArrayVoxelClusterIndices",
    "kArrayClusters": "Builder/AssemblyTreeResources.cpp:46 enum kArrayClusters",
}

#: A builder name this table cannot substantiate. Kept so ``--upstream`` can show that
#: the claim was tested and refused rather than merely forgotten, and so the executor's
#: ``KEEP_AS_IS`` list (``tools/_apply_naming.py:117``) has a counter-argument on record.
UPSTREAM_REFUSED = (
    "clusterIndex",
    "appendCluster",
    "representationIndexToCluster",
    "numClusterBricks",
    "maxClusterBricks",
    "kCluster",
)

#: The origin marker. ``naming:keep`` records that the author wants a hit left alone;
#: ``naming:upstream <file>:<line>`` records *why a builder name is a builder name*,
#: which is the field the round 4 brief asked for. A line number inside a builder path is
#: mandatory, so the marker cannot exempt a name by asserting "upstream": it can be walked
#: back to one declaration.
UPSTREAM_MARK = re.compile(
    r"naming:upstream\s+((?:Builder|Source)/[A-Za-z0-9_./-]*\.(?:h|hpp|cpp|inl):\d+)")

#: The same shape :data:`UPSTREAM_SOURCES` values must have. Checked without reading any
#: file, so a citation that stops naming a declaration fails ``--selfcheck``.
UPSTREAM_CITE_SHAPE = re.compile(
    r"^Builder/[A-Za-z0-9_./-]*\.(?:h|hpp|cpp|inl):\d+\b")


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

#: ---------------------------------------------------------------------------
#: policy names (round 4, task 1): a name retired inside *one* meaning
#:
#: ``rank`` is not in :data:`TERMS` and must not be: it is an ordinary word, and the
#: tree uses it correctly for the DFS preorder row index -- ``model.py:535`` builds it
#: out of ``np.arange``, ``_derive_rows`` (``model.py:1037-1073``) counts preorder rows,
#: and ``model.py:840-852`` maps them through ``node_at_row``/``row_of_node``. Nothing
#: about those is A42's business, and a rule that flagged them would be the same mistake
#: as the camelCase guess in the other direction: a shape standing in for a meaning.
#:
#: What *is* A42's business is the same word where it means "position in this node's
#: LOD ladder". ``docs/NAMING.md`` A42 says so and marks it **open** at its own row
#: (``voxel_label``'s parameter is still ``rank``), D02 explains that the number the
#: label prints "is what changed ... what the second number means", and Q9 freezes the
#: string while moving its meaning to the LOD index. reviewer2's R6 and my round 3
#: report both had to state that as prose, because the gate keys on retired *nouns* and
#: ``rank`` is not one: every identifier in ``def voxel_label(node, rank, lod_error)``
#: is spelled correctly by the tool's own lights.
#:
#: So the check is a rule with a *scope*, and the scope is decided from evidence that is
#: written into the report. Each occurrence gets one of four states and the basis that
#: produced it:
#:
#: * ``violation``  -- basis A the enclosing function or the parameter list names the
#:   ladder; basis B the line binds the name out of array arithmetic, so it indexes a
#:   vector; basis C a ladder anchor on the line itself; basis D a ladder anchor inside
#:   the three-line window that the occurrence is read in.
#: * ``exempt``     -- the same four bases read the other way (a DFS/row anchor).
#: * ``ambiguous``  -- both sides have anchors at the same basis; reported, never judged.
#: * ``none``       -- no basis at all, or the word is ordinary prose. A word used as a
#:   verb ("mesh rows rank as nothing") is not a name, so no rule retires it.
POLICY_NAMES = ("rank",)

#: Ladder names. Deliberately the *ladder*, not the noun "voxel": ``_voxel_span_pairs``
#: and ``voxelIndexOffset`` are about array offsets and must not become violations just
#: because a voxel is nearby -- that is the false positive the brief protects.
POLICY_DEF_LOD = re.compile(
    r"\b(?:def\s+|class\s+)?_?(?:representations?|voxel_label|mesh_label|_voxel_reps"
    r"|ladder|lod_rows|lod_index|coarsest_voxel|finest_voxel|_lod_rank)\b"
    r"|\blod_error\b",
    re.I,
)

#: Row-index names: the DFS preorder machinery. ``_voxel_span_pairs`` and
#: ``_check_voxel_spans`` are deliberately *absent* here -- their ``rank`` is exempt
#: because it is bound out of ``np.arange``/``counts`` (basis B and D), which is the
#: truthful reason, and putting them in a name list would have exempted any future
#: ladder code that happens to sit in the same function.
POLICY_DEF_DFS = re.compile(
    r"\b(?:_derive_rows|derive_rows|preorder|dfs_|_hierarchy|node_at_row|row_of_node"
    r"|parent_row)\b",
    re.I,
)

#: A name bound out of numpy arithmetic is an index into an array, not a level of a
#: ladder. This basis is what keeps ``model.py:535`` and ``model.py:1045`` exempt.
POLICY_VECTOR = re.compile(
    r"\b(?:np|numpy)\s*\.\s*(?:arange|full|zeros|ones|cumsum|repeat|flatnonzero"
    r"|bincount|asarray|ascontiguousarray)\s*\(")

#: Anchors that mean "this number is a position in the node's LOD ladder".
POLICY_LOD_ANCHOR = re.compile(
    r"\blod_error\b|\blod_index\b|\bLOD\b|voxel_label\(|\bladder\b"
    r"|\.representations\(|\brepresentations\(|\bcoarsest\b|\bfinest\b"
    r"|\blevels\b|enumerate\((?:ids|voxels|levels|reps|rows)\)|errors\[",
    re.I,
)

#: Anchors that mean "this number is a row or a depth in the hierarchy".
POLICY_DFS_ANCHOR = re.compile(
    r"\bpreorder\b|\bdfs\b|\bdepth\b|node_at_row|row_of_node|parent_row|parent_of_row"
    r"|max_depth|\bchild0\b|\bchild1\b|\broots\b|\bstarts\b|\bcounts\b"
    r"|_derive_rows\(|\bnodes_of\b|\bpositions\b|\brows\b",
    re.I,
)

#: Where the policy rule is allowed to speak. Only live code defines a name; documents
#: describe one, and D02 records the old wording on purpose.
POLICY_PATHS = ("atreeviewer/", "tests/", "tools/")

#: The policy rules themselves.
#:
#: ``status`` is the enforcement switch, and it is the whole answer to "how does the
#: gate say 'this is A42's todo' instead of just going red?". While a rule is
#: ``pending`` every violation it finds is filed under :data:`KIND_POLICY_PENDING`,
#: which a ``W-POLICY-*`` row tolerates by naming the owner and the merge that owes the
#: change, so it lands in the *deferred* class with a name attached. Flipping the one word
#: to ``enforced`` makes the identical site a :data:`KIND_POLICY` action (residue) and its
#: row then tolerates nothing, which :func:`allowlist_selfcheck` reports until the row is
#: dropped -- so the rule cannot be left pending by inattention, and it cannot be enforced
#: by deleting the evidence.
#:
#: A42 was flipped to ``enforced`` in wave 6, and the evidence for the flip is the tree, not
#: a decision: :func:`policy_lines` counts ``violation 0`` over 24 ``rank`` occurrences, the
#: four sites this row carried in ``atreeviewer/ui/facade.py`` are now ``for lod_index in
#: range(levels)`` (dev/3-w6) and the two in ``tests/test_core_format.py`` are gone (dev/5-w6).
#: ``expires`` therefore reads as the instruction a *new* violation gets, since there is no
#: outstanding rename left to wait for.
POLICY_RULES = (
    {
        "rule": "A42",
        "name": "rank",
        "becomes": "lod_index",
        "owner": "dev1",
        "file_owners": (
            ("atreeviewer/core/", "dev1"),
            ("atreeviewer/cli/", "dev1"),
            ("atreeviewer/ui/", "dev3"),
            ("tests/", "dev5"),
            ("tools/", "dev2"),
        ),
        "expires": "enforced: rename it to lod_index (NAMING A42/D02), or add a "
                   "keep:policy-pending row and say which merge owes the rename",
        "status": "enforced",
        "cite": "docs/NAMING.md A42 (enforced by this gate since dev/2-w7; the NAMING row "
                "still says deferred and owes an update), D02, Q9; CONTRACT 10.79 "
                "(LOD 0 is the finest)",
        "why": "the ladder position is an LOD index, not a rank: Q9 froze the label "
               "string and moved what its number means, and D02 says the produced value "
               "is the LOD index of the level. Any symbol still spelled rank where the "
               "ladder is the subject reads the retired positional meaning back in, and "
               "wave 6 renamed the last of them.",
    },
)


def policy_owner(rule, path):
    # type: (Mapping[str, object], str) -> str
    """Who has to make one site go away, by the directory the site lives in."""
    rel = normalise(path)
    for prefix, owner in rule["file_owners"]:
        if rel.startswith(prefix):
            return owner
    return str(rule["owner"])


#: Every policy name the scanner met, with the state and the basis that decided it.
#:
#: The gate counts violations, and a rule that exempted everything would look identical
#: to a rule that works. So the judgement is logged per site, including the sites the
#: scope test refused to judge, and :func:`policy_lines` prints all four states. This is
#: the evidence that ``model.py:535`` and ``_derive_rows`` are exempt *for a reason*, not
#: by accident.
POLICY_LOG = []  # type: List[Tuple[str, int, str, str, str, str]]


def _policy_note(path, lineno, run, state, basis):
    # type: (str, int, str, str, str) -> None
    rule = policy_of(run)
    POLICY_LOG.append((normalise(path), lineno, run, state, basis,
                       policy_owner(rule, path) if rule else "-"))


def _policy_site(path, lineno, run, lines):
    # type: (str, int, str, Sequence[str]) -> Tuple[Optional[str], str, str]
    """Judge one occurrence, log the state and the basis, and return the verdict."""
    head = def_head_of(lines, lineno)
    text = lines[lineno - 1] if 0 < lineno <= len(lines) else ""
    window = "\n".join(lines[max(0, lineno - 4):lineno + 4])
    verdict = policy_verdict(path, run, head, text, window)
    _policy_note(path, lineno, run, verdict[0] or "none", verdict[1])
    return verdict


def policy_of(run):
    # type: (str) -> Optional[Mapping[str, object]]
    """The policy rule that governs this exact identifier, or None."""
    if run in POLICY_NAMES:
        for rule in POLICY_RULES:
            if rule["name"] == run:
                return rule
    return None


def def_head_of(lines, lineno):
    # type: (Sequence[str], int) -> str
    """The ``def``/``class`` head an occurrence is governed by, or "".

    Basis A of :func:`policy_verdict`. The walk is the same bounded one
    :func:`block_of` uses: start at the hit, go up until a line sits at a shallower
    indentation, stop at a blank line or after 80 lines. A hit on the head line itself
    (a parameter name) reads its own head, which is the case A42 names.
    """
    index = lineno - 1
    if index < 0 or index >= len(lines):
        return ""
    hit = lines[index]
    stripped = hit.strip()
    if _DEF_HEAD.match(stripped):
        return stripped
    depth = line_indent(hit)
    for walk in range(index - 1, max(-1, index - 81), -1):
        raw = lines[walk]
        if not raw.strip():
            return ""
        if line_indent(raw) >= depth:
            continue
        head = raw.strip()
        return head if _DEF_HEAD.match(head) else ""
    return ""


_DEF_HEAD = re.compile(r"^(?:async\s+)?(?:def|class)\s+[A-Za-z_]")


def policy_verdict(path, run, head, line, window):
    # type: (str, str, str, str, str) -> Tuple[Optional[str], str, str]
    """``(state, basis, kind)`` for one policy name, or ``(None, reason, "")``.

    The four bases are tried in the order documented on :data:`POLICY_NAMES`, and the
    returned basis string is what the report prints, so every judgement can be argued
    with. Nothing here reads a file, which is what lets ``--selfcheck`` pin both the
    ladder hits and the DFS exemptions.
    """
    rule = policy_of(run)
    if rule is None:
        return None, "no rule governs this name", ""
    rel = normalise(path)
    if not rel.startswith(POLICY_PATHS):
        return None, "outside the policy scope", ""
    if rel in SELF_REPORTING or rel in EXECUTOR_FILES:
        return None, "the tool that states the rule", ""
    if any(rel.startswith(pre) for pre in PROBE_PREFIXES):
        return None, "a probe of a retired layout", ""
    bases = (
        ("A function name", head),
        ("B array arithmetic", line if POLICY_VECTOR.search(line) else ""),
        ("C line anchors", line),
        ("D window anchors", window),
    )
    for label, text in bases:
        if not text:
            continue
        if label.startswith("A"):
            lod = bool(POLICY_DEF_LOD.search(text))
            dfs = bool(POLICY_DEF_DFS.search(text))
        elif label.startswith("B"):
            # A rank built by array arithmetic is a row index: the LOD ladder of one node
            # is walked with ``enumerate`` over a stored span, never manufactured out of
            # ``arange``. If such a line also carries an LOD anchor the two readings are
            # both live, so it is reported as ambiguous instead of quietly exempted.
            lod = bool(POLICY_LOD_ANCHOR.search(text))
            dfs = True
        else:
            lod = bool(POLICY_LOD_ANCHOR.search(text))
            dfs = bool(POLICY_DFS_ANCHOR.search(text))
        if lod and dfs:
            return "ambiguous", label, ""
        if lod:
            return "violation", label, KIND_POLICY if rule["status"] == "enforced" \
                else KIND_POLICY_PENDING
        if dfs:
            return "exempt", label, ""
    return None, "no basis, so the word is prose or unjudged", ""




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
#: A line that quotes the builder's *word* rather than one of its symbols: "the builder
#: calls it part space". NAMING W5 counts these and allows exactly one inside the
#: product, which :func:`origin_problems` is now the enforcement of. Kept apart from
#: :data:`KIND_UPSTREAM` because one is a lookup against :data:`UPSTREAM_SOURCES` and the
#: other is a quotation of a word, and the two need different rows: a symbol claim can be
#: checked, a word claim is bounded by W5.
#:
#: The string is new, so docs/NAMING.md:880 and :1483, which list the dispositions and
#: their counts, need a row for it. That is dev8's file, so it is a dispatch item and not
#: an edit of mine.
KIND_BUILDER_WORD = "keep:upstream-word"
KIND_ENGLISH = "keep:english"
KIND_BYTE = "keep:byte-authority"
KIND_PROBE = "keep:forensic-probe"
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

#: Round 4 additions. ``rename-policy-name`` is a policy rule whose owner has already
#: delivered (see :data:`POLICY_RULES`); ``keep:policy-pending`` is the same site while
#: the named member still owes it, which is what keeps ``--gate`` red *with a reason*.
KIND_POLICY = "rename-policy-name"
KIND_POLICY_PENDING = "keep:policy-pending"
#: A sentence that attributes a name to the builder, where the builder has no such
#: symbol. The name is not retired and the sentence is not English: it is a claim about
#: where a name comes from, and it is false. Reviewer1's R2 class, made checkable by
#: :data:`UPSTREAM_SOURCES`.
KIND_ORIGIN = "flag:false-origin-claim"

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
    KIND_BUILDER_WORD,
    KIND_ENGLISH,
    KIND_BYTE,
    KIND_PROBE,
    KIND_SELF,
    KIND_EXECUTOR,
    KIND_ANNOTATED,
    KIND_REFUSAL,
    KIND_POLICY,
    KIND_POLICY_PENDING,
    KIND_ORIGIN,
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
        KIND_POLICY,
        KIND_ORIGIN,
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


def camel_term(run: str) -> bool:
    """The *shape* NAMING W4 claimed marks a builder symbol: camelCase, no underscore.

    This is kept only as a candidate detector, never as a verdict. It decides whether a
    run is worth reading at all; :func:`classify` then needs :data:`UPSTREAM_SOURCES` or
    an :data:`UPSTREAM_MARK` to exempt it. Round 3 used the shape as the verdict, and
    that is the hole reviewer1 put ``meshPartId`` through.
    """
    if term_of(run) is None:
        return False
    return bool(re.search(r"[a-z][A-Z]", run)) and "_" not in run


def is_candidate(run: str) -> bool:
    """Whether this run has to be classified at all.

    A retired noun anywhere in the run is enough (``meshPartId`` speaks ``part`` whatever
    its case), as is a name the table cites or refused. Adding bare camelCase here would
    make every ``lodError`` in a comment a candidate for the English bucket.
    """
    return (term_of(run) is not None or run in UPSTREAM_SOURCES
            or run in UPSTREAM_REFUSED)


def symbol_shape(run: str) -> bool:
    """True when the run is written like a symbol rather than like an English noun.

    The origin tests need this: "the builder calls it *part* space" quotes a word (W5
    allows it and Q1 retires it in the viewer), while "the builder record has
    *clusterIndex*" quotes an identifier, and an identifier can be looked up.
    """
    return run != run.lower() or "_" in run


def marked_origin(text):
    # type: (str) -> str
    """The builder source an ``naming:upstream`` marker on this line cites, or ""."""
    match = UPSTREAM_MARK.search(text or "")
    return match.group(1) if match else ""


def is_upstream(run: str) -> bool:
    """True only for a name that :data:`UPSTREAM_SOURCES` cites to a builder file.

    The round 3 body of this function answered the camelCase question, so it returned
    True for names the builder does not have. It is now a table lookup, and the second
    half of the claim -- a marker written beside the site -- is decided in
    :func:`classify`, which is the only place that can see the line.
    """
    return run in UPSTREAM_SOURCES


def camel_case(run: str) -> bool:
    """Any camelCase run, whether or not it carries a retired noun."""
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
    if path.replace("\\", "/") in EXECUTOR_FILES:
        return KIND_EXECUTOR, "the rename map spells both sides (section 7)"
    if ANNOTATION.search(context):
        return KIND_ANNOTATED, "marked by the author, listed in NAMING.md 9.7"
    marked = marked_origin(context) or marked_origin(near or "")
    if marked and (quoted_run(context, run) or run in context):
        # The author cited a builder file next to the name. This is the annotation half
        # of the round 4 rule: an exemption needs a source, and here it is, in the note,
        # where --allowlist and --all both print it.
        return KIND_UPSTREAM, "marked origin %s" % marked
    if is_upstream(run):
        return KIND_UPSTREAM, "builder symbol, %s (W2/W4)" % UPSTREAM_SOURCES[run]
    if BUILDER_ATTRIBUTION.search(context) and symbol_shape(run) and not marked:
        # The sentence says the builder owns this name, and the table says it does not.
        # This has to be decided before the quoted-name class, because the very sites that
        # misclaim an origin are the ones that write the name in backticks. reviewer1's
        # ``meshPartId`` is the shape; ``clusterIndex`` at container.py:1002 is the live
        # instance -- the builder has that name only as a local in
        # Source/Samples/AssemblyTreeBaker/UnitTest/UnitTests.cpp:923, and its record
        # fields are ``meshClusterIndex`` and ``voxelClusterIndices``.
        return KIND_ORIGIN, ("says %s is the builder's name; %s has no such symbol "
                             "(--upstream lists what it does have)"
                             % (run, "ARP/Source/AssemblyTree"))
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
    if _quoted_builder(context, run) and (in_comment or in_string or doc_block):
        # Gate G5 (NAMING.md 9.6): a backticked name in prose quotes an identifier, it
        # does not use the retired vocabulary. Rewriting the quote would invent a symbol
        # the tree does not have, so it is recorded, not renamed. The sentence around it
        # stays actionable.
        return KIND_SELF, "quoted identifier in prose, both spellings on purpose (G5)"

    if ((in_comment or in_string or doc_block or path.endswith(".md"))
            and BUILDER_ATTRIBUTION.search(context)):
        # Only the W5 mention is reachable from here: a *symbol* attributed to the builder
        # was already judged by the origin test above, which is the branch that turns a
        # wrong claim into residue. A plain word has no declaration to look up, so the
        # sentence stays and the count is capped by :func:`origin_problems` instead.
        if not symbol_shape(run):
            return KIND_BUILDER_WORD, "quoted builder wording, W5 mention"
        return KIND_BUILDER_WORD, "builder symbol the table or a marker vouches for, W5 mention"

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
        if lower in ("part", "parts") and re.search(r"\.\s*split\s*\(|\.\s*strip\s*\(|\bjoin\s*\(", context):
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
            if policy_of(tok.string) is not None:
                # A policy name is not a retired noun, so it never reaches classify. It
                # is judged by its scope instead, and the scope is decided from the
                # enclosing function, the assignment shape and the line's anchors.
                state, basis, kind = _policy_site(path, tok.start[0], tok.string, lines)
                if state == "violation":
                    hits.append(Hit(path, tok.start[0], tok.string, kind,
                                    "%s: %s" % (basis, policy_reason(tok.string, path))))
            if term_of(tok.string) is None:
                continue
            index = tok.start[0] - 1
            near = "\n".join(lines[max(0, index - 3):index + 4])
            # An identifier's meaning is in the statements around it, not on its
            # own line: which table it is declared in, what it is joined with.
            kind, note = classify(path, tok.string, near, False, False, False, False,
                                  near, block_of(lines, tok.start[0]))
            hits.append(Hit(path, tok.start[0], tok.string, kind, note))
        elif tok.type in (tokenize.STRING, _T_FSTRING_MIDDLE, _T_FSTRING_START):
            raw = tok.string
            if tok.type == _T_FSTRING_MIDDLE:
                raw = "{...}" + raw
            doc_block = _is_docstring(tok, doc_lines)
            context = _context_of(lines, tok.start[0])
            base = starts[tok.start[0] - 1] + tok.start[1] if tok.start[0] - 1 < len(starts) else 0
            for run, offset in _runs_in(raw):
                if not is_candidate(run):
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
                if not is_candidate(run):
                    continue
                where = line_at(starts, base + offset, tok.start[0])
                kind, note = classify(path, run, context, False, True, False, False,
                                      None, block_of(lines, where))
                hits.append(Hit(path, where, run, kind, note))
    hits.extend(policy_mentions(path, lines, doc_lines))
    return _drop_duplicates(_apply_keep_blocks(hits, lines)), None


def policy_reason(run, path=""):
    # type: (str, str) -> str
    """What to call it instead, and who owes the change.

    Short on purpose: this string lands in ``--all``, where one line per site has to stay
    readable. The ruling sentence, the citation and the per-file owner are printed once
    each by :func:`policy_lines`.
    """
    rule = policy_of(run)
    if rule is None:
        return ""
    return ("means the LOD index, name it %s [%s, owner %s, expires %s]"
            % (rule["becomes"], rule["rule"],
               policy_owner(rule, path) if path else rule["owner"], rule["expires"]))



#: A comment or docstring line that quotes the policy name as a spelling. It is the
#: rename's own documentation half: ``voxel_label``'s docstring explains ``rank`` as the
#: stored position, and renaming the parameter without the sentence leaves a definition of
#: a name that no longer exists. An *unquoted* occurrence is prose ("mesh rows rank as
#: nothing"), which is the word used as a verb and no rule retires that.
def policy_mentions(path, lines, doc_lines):
    # type: (str, Sequence[str], set) -> List[Hit]
    out = []  # type: List[Hit]
    for number, raw in enumerate(lines, 1):
        if not (raw.strip().startswith("#") or number in doc_lines):
            continue
        for name in POLICY_NAMES:
            if not re.search(r"(?:``|`|\"|')%s(?:``|`|\"|')" % re.escape(name), raw):
                continue
            state, basis, kind = _policy_site(path, number, name, lines)
            if state == "violation":
                out.append(Hit(path, number, name, kind,
                               "quoted name in prose the same basis governs: %s"
                               % policy_reason(name, path)))
    return out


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
        if is_candidate(run):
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
            if not is_candidate(run):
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
        if path.endswith(".wgsl"):
            # A shader has no tokenizer here, so a policy name is found the same way the
            # retired nouns are: whole word, on the line, judged by that line's anchors.
            for name in POLICY_NAMES:
                if not re.search(r"\b%s\b" % re.escape(name), line):
                    continue
                state, basis, kind = _policy_site(path, number, name, source)
                if state == "violation":
                    hits.append(Hit(path, number, name, kind,
                                    "%s: %s" % (basis, policy_reason(name, path))))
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
    # The policy log is per scan, so a second call in one process cannot report a site
    # the first call saw.
    del POLICY_LOG[:]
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
        "the builder's own spellings, each one cited to a declaration in "
        "ARP/Source/AssemblyTree by :data:`UPSTREAM_SOURCES` or by an inline "
        "``naming:upstream <file>:<line>`` marker: PackedCluster, voxelClusterIndices, "
        "meshClusterIndex, ClusterFlagVoxel, partIndex, clusterOrder are the byte "
        "authority, and NAMING W2 says they are not ours to rename. Round 4 removed "
        "clusterIndex, numClusterBricks, maxClusterBricks, appendCluster, "
        "representationIndexToCluster and kCluster from that claim: the mirrored builder "
        "has no such symbol, so a sentence that says it does is now residue "
        "(flag:false-origin-claim), not an exemption",
        None,
    ),
    # <<< allow W-BUILDER
    # >>> allow W-BUILDER-WORD
    (
        "W-BUILDER-WORD",
        (),
        KIND_BUILDER_WORD,
        "dev3/dev8 by file",
        "NAMING W5: a sentence that quotes the builder's *word* rather than one of its "
        "symbols ('the builder calls it part space') records where a name came from, and "
        "W5 bounds it to exactly one site inside the product, which --upstream counts. "
        "Rewriting the quote would delete the attribution, which is the whole reason the "
        "viewer name is what it is",
        None,
    ),
    # <<< allow W-BUILDER-WORD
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
    # >>> allow W-PROBE
    (
        "W-PROBE",
        ("tools/", "docs/"),
        KIND_PROBE,
        "dev2",
        "scope 7: the one-off probes (_mip_scan, _order_scan, _scan) read the array table of the "
        "bake they were run on; the v4 survey probes this row used to name are retired with the format",
        None,
    ),
    # <<< allow W-PROBE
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
        "the two trailing ``# naming:keep`` markers round 3 left standing "
        "(test_render_channels.py, test_render_voxel.py): a test "
        "name or token that must keep the retired spelling to prove the refusal. "
        "Deleted together with the pin, never on its own; the third pin retired "
        "with the process suite in round 9 and the row stayed for the two here",
        "next merge: dev5's test-side old-name pins",
    ),
    # <<< allow W-ANNOT-TESTS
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
    KIND_BUILDER_WORD: (LEX_EXEMPT, "upstream-word"),
    KIND_ENGLISH: (LEX_EXEMPT, "english-idiom"),
    KIND_BYTE: (LEX_EXEMPT, "byte-authority"),
    KIND_PROBE: (LEX_EXEMPT, "forensic-probe"),
    KIND_SELF: (LEX_EXEMPT, "recorded-mention"),
    KIND_EXECUTOR: (LEX_EXEMPT, "naming-table"),
    KIND_ANNOTATED: (LEX_EXEMPT, "author-marked"),
    KIND_REFUSAL: (LEX_EXEMPT, "refusal-table"),
    KIND_POLICY: (LEX_RESIDUE, "policy-name"),
    KIND_POLICY_PENDING: (LEX_DEFERRED, "policy-name-pending"),
    KIND_ORIGIN: (LEX_RESIDUE, "origin-claim"),
}

#: allowlist rule -> (class, reviewer1 citation).  The class is what the row claims the
#: site is; the citation is the audit finding that the row stands on, or ``none`` when
#: the row is about a spelling class the audit never had to reach.  Every row needs an
#: entry, and an expiring row may not claim ``exempt``: a third-party name does not come
#: with a deadline, and a deadline means somebody owes work, which is ``deferred``.
ROW_CLASS = {
    "W-BUILDER": (LEX_EXEMPT, "none: builder spelling, cited by UPSTREAM_SOURCES"),
    "W-BUILDER-WORD": (LEX_EXEMPT, "W5: quoted builder word, capped at one in the product"),
    # Wave 6 retired four rows, and where their sites went is the reason they can stay gone:
    # W-POLICY-A42 flipped with the rule (violation 0 over 24 ``rank`` occurrences, dev/3-w6
    # renamed the facade counter and dev/5-w6 the test pins), and W-NAMING-PRODUCT,
    # W-HISTORY-CORE and W-HISTORY-UI lost their 28 sites to the refusal tables, which
    # W-REFUSAL-CORE covers permanently on data rather than on prose.
    # W-HISTORY-DOCS retired the same way in wave 5: translating FORMAT.md's history sentence
    # Chinese left the row no site (it needed the English copula of HISTORY_MENTION), and the
    # one sentence it was written for is owned by W-BYTE-DOCS, which keeps a quoted name in the
    # byte authority on Q2 grounds. The history kind retired with it, so a past-tense record of
    # a deleted spelling now reads as the quoted identifier it is (G5).
    "W-ENGLISH-CORE": (LEX_EXEMPT, "none: not a domain term (P4)"),
    "W-ENGLISH-TESTS": (LEX_EXEMPT, "none: not a domain term (P4)"),
    "W-ENGLISH-DOCS": (LEX_EXEMPT, "none: not a domain term (P4)"),
    "W-ENGLISH-TOOLS": (LEX_EXEMPT, "none: not a domain term (P4)"),
    "W-BYTE-DOCS": (LEX_EXEMPT, "none: on-disk name (Q2)"),
    "W-BYTE-CORE": (LEX_EXEMPT, "none: on-disk name (Q2)"),
    "W-BYTE-TESTS": (LEX_EXEMPT, "none: on-disk name (Q2)"),
    "W-REFUSAL-CORE": (LEX_EXEMPT, "gate defect, not audit A-G: 21+14+15 refusal keys"),
    "W-REFUSAL-TESTS": (LEX_EXEMPT, "gate defect, not audit A-G: fixture refusal list"),
    "W-PROBE": (LEX_EXEMPT, "R3/R7: the probes are retired-layout readers"),
    "W-NAMING-DOC": (LEX_EXEMPT, "none: the rename contract itself (W7)"),
    "W-NAMING-EXEC": (LEX_EXEMPT, "none: this scanner names what it hunts"),
    "W-NAMING-CONTRACT": (LEX_EXEMPT, "C: contract wording that quotes both names"),
    "W-NAMING-TESTS": (LEX_DEFERRED, "B/E: stale test seams, dev5 deletes them"),
    "W-EXECUTOR": (LEX_EXEMPT, "none: the rewriter's own map"),
    "W-ANNOT-SELF": (LEX_EXEMPT, "none: marker grammar in NAMING.md"),
    "W-ANNOT-DOCS": (LEX_EXEMPT, "C: author-witnessed regions in the contract"),
    "W-ANNOT-TESTS": (LEX_DEFERRED, "B/E: pinned with the test seam, dev5"),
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
# the policy-name report (round 4, task 1)
#
# :func:`classify` decides a *spelling*: is this run a retired noun, and if so is it
# excused. That question has no answer for ``rank``, which is an ordinary English word
# the tree uses correctly in one place (the DFS preorder row index) and for the retired
# LOD meaning in another (NAMING A42, open). A gate that cannot tell those apart has to
# stay silent, which is how both reviewer2's R6 and my own round 3 report ended up
# describing the defect in prose while the tool reported a clean tree.
#
# The report below is the part that prose cannot fake: every occurrence, its state, and
# the basis that produced the state. Without the exempt and unjudged sites printed, the
# rule would be unfalsifiable -- a scope test narrow enough to avoid every false positive
# looks exactly like a scope test that never fires.
def _pattern_tokens(pattern):
    # type: (str) -> List[str]
    """The literal names a scope regex matches on, in order, deduplicated.

    The report shows the rule's evidence rather than a copy of it: these lists come out of
    :data:`POLICY_LOD_ANCHOR` and :data:`POLICY_DFS_ANCHOR` themselves, so a scope anchor
    added to a pattern appears in ``--policy`` in the same edit, and one removed from it
    cannot keep being advertised by the print.
    """
    cleaned = re.sub(r"\\[bBdDwWsS]", " ", pattern)
    seen = set()  # type: set
    out = []  # type: List[str]
    for name in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", cleaned):
        if name.lower() in _SCOPE_NOISE or name.isdigit():
            continue
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


#: Words the scope patterns borrow from python syntax, not from the domain.
_SCOPE_NOISE = frozenset(["def", "class", "async", "numpy", "const", "true", "false",
                          "none", "int", "str", "float", "return"])


def policy_lines(hits):
    # type: (Sequence[Hit]) -> List[str]
    states = ("violation", "exempt", "ambiguous", "none")
    tally = dict((state, 0) for state in states)
    for _path, _line, _run, state, _basis, _owner in POLICY_LOG:
        tally[state] = tally.get(state, 0) + 1
    out = [
        "=" * 74,
        "policy names: a word retired inside one meaning, not across the tree",
        "=" * 74,
    ]
    for rule in POLICY_RULES:
        sites = [row for row in POLICY_LOG if row[2] == rule["name"]]
        # Every violation is listed and dispatched whichever way the switch sits; what the
        # status changes is whether the reader is being told "someone owes this" or "this is
        # residue now". Keeping the block status-dependent instead of status-gated means
        # enforcing a rule cannot blind the report that has to say what to do about it.
        violations = [row for row in sites if row[3] == "violation"]
        if rule["status"] != "enforced":
            verdict = "deferred by row W-POLICY-%s until the named merge" % rule["rule"]
        elif violations:
            verdict = "residue: rename them, one commit per file"
        else:
            verdict = ("closed: no occurrence of %r is in the violation class, so a new one is "
                       "residue the moment it appears" % rule["name"])
        out.append("")
        out.append("%s  %s -> %s   status %s (%s)   default owner %s   expires %s"
                   % (rule["rule"], rule["name"], rule["becomes"], rule["status"],
                      KIND_POLICY if rule["status"] == "enforced" else KIND_POLICY_PENDING,
                      rule["owner"], rule["expires"]))
        out.append("  why   %s" % rule["why"])
        out.append("  cite  %s" % rule["cite"])
        out.append("  scope bases, in order: A function name, B array arithmetic, "
                   "C line anchors, D window anchors")
        out.append("  exempt anchors: %s" % ", ".join(_pattern_tokens(POLICY_DFS_ANCHOR.pattern)))
        out.append("  violation anchors: %s" % ", ".join(_pattern_tokens(POLICY_LOD_ANCHOR.pattern)))
        out.append("  sites (%d judged as the rule's own violation class -- %s)"
                   % (len(violations), verdict))
        for path, line, _run, _state, basis, owner in sorted(
                violations, key=lambda row: (row[0], row[1])):
            out.append("    %-46s %4d  owner %-6s  %s" % (path, line, owner, basis))
        by_file = {}  # type: Dict[str, int]
        for path, _line, _run, _state, _basis, owner in violations:
            by_file[path] = by_file.get(path, 0) + 1
        if by_file:
            out.append("  dispatch, one commit per file")
            for path in sorted(by_file):
                owner = [row[5] for row in violations if row[0] == path][0]
                out.append("    %-46s %3d  %s" % (path, by_file[path], owner))
    out.append("")
    out.append("every occurrence the scanner met, with the basis that decided it")
    for path, line, run, state, basis, owner in sorted(POLICY_LOG):
        out.append("  %-10s %-46s %5d  %-6s  %s" % (state, path, line, owner, basis))
    out.append("")
    out.append("counts: violation %d, exempt %d, ambiguous %d, unjudged prose %d, total %d"
               % (tally["violation"], tally["exempt"], tally["ambiguous"],
                  tally["none"], len(POLICY_LOG)))
    if not tally["exempt"]:
        out.append("  WARNING no occurrence was exempted, which means the scope test has "
                   "not been shown to distinguish anything: the DFS sites must be listed")
    return out


# ---------------------------------------------------------------------------
# the upstream-origin report (round 4, task 2)
#
# NAMING W4 said camelCase marks a builder symbol, and the scanner made that a verdict.
# reviewer1's audit showed a viewer name could wear the same case, so the claim is now a
# table entry that cites a declaration, or a ``naming:upstream`` marker on the line, and
# this report is what makes the difference visible: it lists what the *shape* rule would
# have exempted, what the *table* exempts, and what is left over as residue.
def origin_lines(hits):
    # type: (Sequence[Hit]) -> List[str]
    live = {}  # type: Dict[str, List[Hit]]
    for hit in hits:
        live.setdefault(hit.run, []).append(hit)
    out = [
        "=" * 74,
        "upstream claims: every exemption that says the builder owns this name",
        "=" * 74,
        "",
        "cited declarations (keep:upstream-name is only reachable through this table "
        "or a naming:upstream marker)",
    ]
    for name in sorted(UPSTREAM_SOURCES):
        sites = live.get(name, [])
        out.append("  %-28s %3d  %s" % (name, len(sites), UPSTREAM_SOURCES[name]))
        if not sites:
            out.append("      note: no occurrence in the tree; kept because the builder "
                       "declares it, so a future reader meets it already sourced")
    out.append("")
    out.append("refused claims (no such symbol in the mirrored builder)")
    for name in sorted(UPSTREAM_REFUSED):
        sites = live.get(name, [])
        out.append("  %-28s %3d  was exempt by shape until round 4" % (name, len(sites)))
        for hit in sorted(sites, key=lambda item: (normalise(item.path), item.line))[:4]:
            out.append("      %-52s %s" % ("%s:%d" % (normalise(hit.path), hit.line),
                                           hit.kind))
    out.append("")
    out.append("what the old shape rule exempted, and what it exempts now")
    shape = [run for run in sorted(live) if camel_term(run)]
    for run in shape:
        kinds = sorted(set(hit.kind for hit in live[run]))
        verdict = ("still exempt: %s" % UPSTREAM_SOURCES[run]) if run in UPSTREAM_SOURCES \
            else ("refused: now %s" % ", ".join(kinds))
        out.append("  %-28s %3d  shape yes  %s" % (run, len(live[run]), verdict))
    out.append("")
    marked = [hit for hit in hits if "marked origin" in (hit.note or "")]
    out.append("naming:upstream markers in the tree: %d" % len(marked))
    for hit in sorted(marked, key=lambda item: (normalise(item.path), item.line))[:8]:
        out.append("  %-52s %s" % ("%s:%d" % (normalise(hit.path), hit.line), hit.note))
    words = [hit for hit in hits if hit.kind == KIND_BUILDER_WORD]
    product = [hit for hit in words if normalise(hit.path).startswith("atreeviewer/")]
    out.append("")
    out.append("W5 builder-word mentions: %d total, %d inside the product (W5 cap %d)"
               % (len(words), len(product), W5_PRODUCT_CAP))
    for hit in sorted(words, key=lambda item: (normalise(item.path), item.line))[:8]:
        out.append("  %-52s %s" % ("%s:%d" % (normalise(hit.path), hit.line), hit.run))
    origin = [hit for hit in hits if hit.kind == KIND_ORIGIN]
    out.append("")
    out.append("false origin claims, which are residue: %d" % len(origin))
    for hit in sorted(origin, key=lambda item: (normalise(item.path), item.line)):
        hint = nearest_cited(hit.run)
        out.append("  %-52s %s" % ("%s:%d" % (normalise(hit.path), hit.line), hit.run))
        if hint:
            out.append("      the declaration it was reaching for: %s" % hint)
    return out


def nearest_cited(run):
    # type: (str) -> str
    """The cited declaration a misclaimed name was most likely reaching for, or "".

    A false origin claim is residue, and the owner's fix is usually one word: ``clusterIndex``
    is not in the builder, ``meshClusterIndex`` is. Suggesting the shortest cited name that
    contains the claim (or is contained by it) turns the gate line into the correction instead
    of only the complaint. It is a suggestion, never an exemption: the disposition stands and
    the sentence still has to be read by the person who wrote it.
    """
    key = run.lower()
    matches = [name for name in sorted(UPSTREAM_SOURCES)
               if key in name.lower() or name.lower() in key]
    if not matches:
        return ""
    best = min(matches, key=lambda name: (len(name), name.lower()))
    return "%s (%s)" % (best, UPSTREAM_SOURCES[best])


def origin_problems(hits):
    # type: (Sequence[Hit]) -> List[str]
    """What the gate refuses to accept about an origin claim."""
    problems = []  # type: List[str]
    for name in sorted(UPSTREAM_SOURCES):
        cite = str(UPSTREAM_SOURCES[name])
        if not UPSTREAM_CITE_SHAPE.search(cite):
            problems.append("UPSTREAM_SOURCES[%s] cites no builder declaration: %r"
                            % (name, cite))
        if name in UPSTREAM_REFUSED:
            problems.append("%s is both cited and refused" % name)
    words = [hit for hit in hits if hit.kind == KIND_BUILDER_WORD]
    product = [hit for hit in words if normalise(hit.path).startswith("atreeviewer/")]
    if len(product) > W5_PRODUCT_CAP:
        problems.append("W5 allows %d builder-word mentions inside the product, found %d: %s"
                        % (W5_PRODUCT_CAP, len(product),
                           ", ".join(sorted(set("%s:%d" % (normalise(h.path), h.line)
                                                for h in product)))))
    return problems


#: NAMING W5: a sentence may quote the builder's word for a viewer concept exactly once
#: inside the product, because a second one teaches a reader that the old noun is still a
#: live field. :func:`origin_problems` is that bound, and the count is printed.
W5_PRODUCT_CAP = 1


# ---------------------------------------------------------------------------
# the outward-copy freeze (round 5, task 2: a frozen point that is data)
#
# Until now "the wording is frozen" was a promise in a document. Nothing in the tree could
# tell a reviewer that a refusal sentence had been softened or a UI label swapped unless they
# happened to read that hunk. This turns the frozen point into a set plus a digest, so
# "someone changed the outward text" is a red gate and not an observation.
#
# What is in the corpus, and what is deliberately not:
#
# * in -- every string literal in shipped code (:data:`FREEZE_PRODUCT`) whose text a reader
#   can see: it contains whitespace and is at least :data:`FREEZE_MIN` characters. That is
#   the CLI replies and refusals, the help and usage sentences, the status overlay, the
#   widget labels and tooltips, the material names and their descriptions.
# * out -- docstrings and comments. They document, and this rename's documentation is still
#   moving on several branches at once; a copy gate that red-lights on a reworded comment
#   trains members to ignore the gate. Documentation is judged for *vocabulary* by the word
#   scan above, which is the question that has an owner.
# * out -- a literal with no whitespace in it: wire keys, dtype codes, enum names, paths,
#   flags. That is the contract surface, and it is already pinned by other machinery:
#   ``--refs`` refuses a sentence that points at a name the tree does not define, the
#   refusal tables in ``atreeviewer/cli/protocol.py`` carry the retired spellings as data,
#   and the CLI tests assert the flags. Freezing them here would report one change twice.
#
# The frozen value is the literal's source text between the quotes, prefix and quotes removed
# and escapes left exactly as written -- not the decoded value. That is what makes the corpus
# interpreter independent: python 3.10 hands one ``STRING`` token for an f-string where 3.12
# hands ``FSTRING_START`` / ``FSTRING_MIDDLE`` / ``FSTRING_END``, but the literal's *span* in
# the file is the same bytes either way, so :func:`freeze_entries` recovers an f-string by
# slicing the source instead of trusting the token stream.
#
# An entry is addressed by (path, position in that file's ordered list) and never by line
# number, so moving a sentence to another line of the same file is not a copy change.
# Rewording one, adding one, deleting one, splitting one across two literals, or moving one
# between files is.
#
# The report settles that judgement by *text*, not by position, because the two are not the
# same record here. A tokenizer hands one literal per fragment of an implicit concatenation, so
# a sentence written across several adjacent quotes is frozen as several entries, and editing one
# of them re-wraps every line below it. A positional walk calls each of those shifts a pair that
# changed, and it stops at the end of the shorter list, so in a corpus where every drifted file
# grew it never reached a deletion: hundreds of invented changes and no loss reported at all.
# :func:`freeze_diff` compares the two lists as multisets, which is the only comparison that can
# name the sentences that left and the sentences that arrived. Order is still not free: the
# fingerprint digests each file's list in order, and a file that keeps its sentences and trades
# their places is reported as reordered rather than as a match.
#
# The baseline is the tracked file :data:`FREEZE_BASELINE` and it has exactly one generator::
#
#     py tools/_rename.py --freeze --write    # regenerate the baseline
#     py tools/_rename.py --freeze            # check it, exit 1 on drift
#
# Outward copy can therefore only change together with a regenerated baseline, which is what
# makes the act visible in review instead of invisible in a diff. The baseline is scanned for
# vocabulary like any other tracked file: it quotes the shipped sentences verbatim, so if a
# future change puts a retired word back into user-visible text, the word gate sees it there
# too. That is the two gates agreeing, not one of them malfunctioning.

FREEZE_FORMAT = "atreeviewer-outward-freeze/1"

#: Where the frozen point lives, relative to the repository root. Tracked on purpose: a
#: baseline nobody can read is a secret and one nobody can diff is not a freeze.
FREEZE_BASELINE = "tools/outward_freeze.json"

#: Only shipped code speaks to a user. tests/ and docs/ quote the same sentences to check
#: them, which is a different kind of promise with a different owner.
FREEZE_PRODUCT = "atreeviewer/"

#: Under this, a literal that happens to hold a space is a format fragment, not a sentence.
FREEZE_MIN = 6

#: How much of a drifted sentence is printed in a report before it is cut.
FREEZE_HEAD = 96

_FREEZE_LITERAL_HEAD = re.compile(r"\A([bBuUfFrR]{0,2})('''|\"\"\"|'|\")")


def freeze_body(raw):
    # type: (str) -> str
    """The text of one literal as it was written, without its prefix and quotes."""
    text = raw.strip()
    match = _FREEZE_LITERAL_HEAD.match(text)
    if match is None:
        return text
    quote = match.group(2)
    body = text[match.end():]
    if body.endswith(quote) and len(body) >= len(quote):
        body = body[:-len(quote)]
    return body


def _slice_span(lines, span):
    # type: (Sequence[str], Tuple[int, int, int, int]) -> str
    """The source text of one token span, which is what a frozen string records."""
    first, start, last, end = span
    if first == last:
        return lines[first - 1][start:end] if first - 1 < len(lines) else ""
    parts = [lines[first - 1][start:] if first - 1 < len(lines) else ""]
    parts.extend(lines[number - 1] for number in range(first + 1, last)
                 if number - 1 < len(lines))
    parts.append(lines[last - 1][:end] if last - 1 < len(lines) else "")
    return "\n".join(parts)


def freeze_entries(text):
    # type: (str) -> Tuple[List[Tuple[int, str]], Optional[str]]
    """``((line, body), problem)`` for the outward strings of one python file.

    The line is carried for the report and is never part of the key. A file that will not
    tokenize is reported as a problem rather than as an empty corpus: dropping it silently
    would let a syntax error delete a frozen sentence from the record.
    """
    lines = text.splitlines()
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError) as exc:
        return [], "tokenize failed: %s" % exc.__class__.__name__
    doc_lines = _docstring_lines(text)
    out = []  # type: List[Tuple[int, str]]
    opened = None  # type: Optional[Tuple[int, int]]
    for tok in tokens:
        if tok.type == tokenize.STRING:
            span = (tok.start[0], tok.start[1], tok.end[0], tok.end[1])
        elif tok.type == _T_FSTRING_START:
            opened = (tok.start[0], tok.start[1])
            continue
        elif tok.type == _T_FSTRING_END and opened is not None:
            span = (opened[0], opened[1], tok.end[0], tok.end[1])
            opened = None
        elif tok.type == _T_FSTRING_MIDDLE:
            continue
        else:
            continue
        if span[0] in doc_lines:
            continue
        body = freeze_body(_slice_span(lines, span))
        if len(body) >= FREEZE_MIN and (" " in body or "\n" in body):
            out.append((span[0], body))
    return out, None


def collect_freeze(root):
    # type: (str) -> Tuple[Dict[str, List[str]], List[str]]
    """``({path: [body, ...]}, degraded)`` for a tree, in file order."""
    files = {}  # type: Dict[str, List[str]]
    degraded = []  # type: List[str]
    for rel in _scan.iter_source_files(root, (".py",)):
        rel = normalise(rel)
        if not rel.startswith(FREEZE_PRODUCT):
            continue
        full = os.path.join(root, rel.replace("/", os.sep))
        try:
            with open(full, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            degraded.append("%s: %s" % (rel, exc.__class__.__name__))
            continue
        found, problem = freeze_entries(data.decode("utf-8", "replace"))
        if problem:
            degraded.append("%s: %s" % (rel, problem))
        elif found:
            files[rel] = [body for _line, body in found]
    return files, degraded


def freeze_head(body, limit=FREEZE_HEAD):
    # type: (str, int) -> str
    """One line of report text for a frozen sentence, newlines shown rather than emitted."""
    flat = body.replace("\r", "\\r").replace("\n", "\\n")
    return flat if len(flat) <= limit else flat[:limit - 1] + ">"


def freeze_file_digest(bodies):
    # type: (Sequence[str]) -> str
    digest = hashlib.sha256()
    for body in bodies:
        digest.update(body.encode("utf-8", "replace"))
        digest.update(b"\x00")
    return digest.hexdigest()[:16]


def freeze_fingerprint(files):
    # type: (Mapping[str, Sequence[str]]) -> str
    digest = hashlib.sha256()
    for rel in sorted(files):
        digest.update(("%s\t%s\n" % (rel, freeze_file_digest(files[rel]))).encode("utf-8"))
    return digest.hexdigest()[:16]


def freeze_document(root):
    # type: (str) -> Tuple[Dict[str, object], List[str]]
    """The baseline document for a tree, plus the files it could not read."""
    files, degraded = collect_freeze(root)
    doc = {
        "format": FREEZE_FORMAT,
        "generated_by": "py tools/_rename.py --freeze --write",
        "rule": ("non-docstring string literal under %s whose text contains whitespace "
                 "and at least %d characters" % (FREEZE_PRODUCT, FREEZE_MIN)),
        "files": len(files),
        "strings": sum(len(bodies) for bodies in files.values()),
        "characters": sum(len(body) for bodies in files.values() for body in bodies),
        "fingerprint": freeze_fingerprint(files),
        "copy": dict((rel, list(files[rel])) for rel in sorted(files)),
    }  # type: Dict[str, object]
    return doc, degraded


#: The three things one file's frozen copy can report. Named because :func:`freeze_status`
#: counts them and :func:`freeze_selfcheck` pins them, and a fourth kind would be silently
#: dropped by both.
FREEZE_MISSING = "missing"
FREEZE_ADDED = "added"
FREEZE_REORDERED = "reordered"

#: How many arriving sentences one file lists before the report says how many it left out.
#: Losses are never capped: what left the product is the judgement a reviewer has to make, and
#: a freeze that truncates it has stopped being a freeze.
FREEZE_PRINT_ADDED = 6


def freeze_diff(base, current):
    # type: (Sequence[str], Sequence[str]) -> List[Tuple[int, str, str, str]]
    """Copy drift of one file's frozen strings, matched by text instead of by position.

    ``(ordinal, kind, frozen text, live text)``, where ``kind`` is one of

    * :data:`FREEZE_MISSING` -- a frozen sentence the shipped code no longer says, with
      ``ordinal`` its place in the frozen record;
    * :data:`FREEZE_ADDED` -- a sentence the shipped code says with no copy in the frozen
      record, with ``ordinal`` its place in the live one;
    * :data:`FREEZE_REORDERED` -- one row only, when both records hold exactly the same
      sentences in a different order, at the place the two orders first part, carrying the two
      sentences that sit there.

    Rows keep one deterministic order: the losses in frozen order, then the reorder row, then
    the arrivals in live order. Rows are matched by content, so a re-wrapped literal shifts the
    entries below it without inventing a change, and a deletion cannot hide behind a growth the
    way a positional walk lets it. A sentence is accounted for only by another sentence with the
    same bytes.
    """
    spare = Counter(current)
    gone = []  # type: List[Tuple[int, str, str, str]]
    for ordinal, body in enumerate(base):
        left = spare.get(body, 0)
        if left:
            spare[body] = left - 1
        else:
            gone.append((ordinal, FREEZE_MISSING, body, ""))
    kept = Counter(base)
    new = []  # type: List[Tuple[int, str, str, str]]
    for ordinal, body in enumerate(current):
        left = kept.get(body, 0)
        if left:
            kept[body] = left - 1
        else:
            new.append((ordinal, FREEZE_ADDED, "", body))
    rows = gone + new
    if not rows and list(base) != list(current):
        index = 0
        while base[index] == current[index]:
            index += 1
        rows.append((index, FREEZE_REORDERED, base[index], current[index]))
    return rows


def _freeze_rows(rel, rows):
    # type: (str, Sequence[Tuple[int, str, str, str]]) -> List[str]
    """Report lines for the drift rows of one file, in the order they were handed over."""
    out = []  # type: List[str]
    for ordinal, kind, was, now in rows:
        if kind == FREEZE_REORDERED:
            out.append("  %s entry %d reordered: the same sentences, a different order"
                       % (rel, ordinal))
        else:
            out.append("  %s entry %d %s" % (rel, ordinal, kind))
        if was:
            out.append("      frozen: %s" % freeze_head(was))
        if now:
            out.append("      now:    %s" % freeze_head(now))
    return out


def freeze_status(root, baseline=None, write=False):
    # type: (str, Optional[str], bool) -> Tuple[List[str], int]
    """``(report, exit code)``: compare the tree's outward copy with its frozen point."""
    path = baseline or os.path.join(root, FREEZE_BASELINE.replace("/", os.sep))
    doc, degraded = freeze_document(root)
    out = [
        "outward copy: %d strings in %d files, %d characters, fingerprint %s"
        % (doc["strings"], doc["files"], doc["characters"], doc["fingerprint"]),
        "  what is frozen: %s" % doc["rule"],
        "  baseline: %s" % path,
    ]  # type: List[str]
    if degraded:
        out.append("  %d shipped file(s) could not be read or tokenized, so their copy is "
                   "unknown, not unchanged:" % len(degraded))
        for entry in degraded[:6]:
            out.append("      " + entry)
        return out, 1
    if write:
        text = json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=True) + "\n"
        try:
            parent = os.path.dirname(path)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
            with open(path, "wb") as handle:
                handle.write(text.encode("utf-8"))
        except (OSError, TypeError) as exc:
            out.append("  refused to write the baseline: %s" % exc)
            return out, 1
        out.append("  froze %d strings in %d files, %d bytes written"
                   % (doc["strings"], doc["files"], len(text)))
        out.append("  commit the baseline together with the change that moved the copy")
        return out, 0
    try:
        with open(path, "rb") as handle:
            stored = json.loads(handle.read().decode("utf-8"))
    except OSError:
        out.append("  there is no frozen point yet: %s does not exist" % path)
        out.append("      create it: py tools/_rename.py --freeze --write")
        return out, 1
    except ValueError as exc:
        out.append("  the baseline is not readable json (%s); regenerate it with --write"
                   % exc.__class__.__name__)
        return out, 1
    if not isinstance(stored, dict) or stored.get("format") != FREEZE_FORMAT:
        out.append("  the baseline says format %r, this tool writes %r; regenerate it"
                   % (stored.get("format") if isinstance(stored, dict) else stored,
                      FREEZE_FORMAT))
        return out, 1
    frozen = stored.get("copy")
    if not isinstance(frozen, dict):
        out.append("  the baseline carries no copy list; regenerate it with --write")
        return out, 1
    malformed = [rel for rel, bodies in frozen.items()
                 if not isinstance(bodies, list)
                 or any(not isinstance(body, str) for body in bodies)]
    if malformed:
        out.append("  the baseline is malformed for %s; regenerate it with --freeze --write"
                   % ", ".join(sorted(malformed)[:3]))
        return out, 1
    live = doc["copy"]  # type: Mapping[str, Sequence[str]]
    drifted = 0
    lost = 0
    lost_files = 0
    gained = 0
    gained_files = 0
    reordered = []  # type: List[str]
    for rel in sorted(set(frozen) | set(live)):
        base = frozen.get(rel) or []
        current = list(live.get(rel) or [])
        if freeze_file_digest(base) == freeze_file_digest(current):
            continue
        drifted += 1
        if not base:
            out.append("  %s: %d outward string(s) no file had before" % (rel, len(current)))
        elif not current:
            out.append("  %s: all %d frozen strings left the shipped code" % (rel, len(base)))
        changes = freeze_diff(base, current)
        gone = [row for row in changes if row[1] == FREEZE_MISSING]
        moved = [row for row in changes if row[1] == FREEZE_REORDERED]
        new = [row for row in changes if row[1] == FREEZE_ADDED]
        if gone:
            lost += len(gone)
            lost_files += 1
        if new:
            gained += len(new)
            gained_files += 1
        if moved:
            reordered.append(rel)
        out.extend(_freeze_rows(rel, gone))
        out.extend(_freeze_rows(rel, moved))
        out.extend(_freeze_rows(rel, new[:FREEZE_PRINT_ADDED]))
        if len(new) > FREEZE_PRINT_ADDED:
            out.append("      ... %d more sentence(s) arrived in this file"
                       % (len(new) - FREEZE_PRINT_ADDED))
    if drifted:
        out.append("  verdict: outward copy drifted from the frozen point in %d file(s)"
                   % drifted)
        out.append("  verdict: %d outward sentences left the product in %d file(s); "
                   "%d arrived in %d file(s)" % (lost, lost_files, gained, gained_files))
        if reordered:
            out.append("  verdict: %d file(s) kept every sentence and changed their order: %s%s"
                       % (len(reordered), ", ".join(reordered[:4]),
                          ", ..." if len(reordered) > 4 else ""))
        out.append("      rows are matched by text, so a re-wrapped literal is not a loss and "
                   "no loss is hidden by a growth")
        out.append("      restore the wording, or regenerate after an approved change:")
        out.append("      py tools/_rename.py --freeze --write")
        return out, 1
    out.append("  verdict: outward copy matches the frozen point (%s), %d strings"
               % (stored.get("fingerprint"), doc["strings"]))
    return out, 0


#: What :func:`freeze_body` must strip, pinned the way the reference grammar is pinned: a
#: change here silently rewrites every frozen string without touching a sentence.
FREEZE_CASES = (
    ('"the ladder has no coarse end"', "the ladder has no coarse end"),
    ("'quoted words here'", "quoted words here"),
    ('f"node {row} has no end"', "node {row} has no end"),
    ('F"node {row} has no end"', "node {row} has no end"),
    ('fr"node {row} stays raw \\t"', "node {row} stays raw \\t"),
    ('r"raw \\t words stay"', "raw \\t words stay"),
    ('"""triple quoted words"""', "triple quoted words"),
    ("'''triple quoted words'''", "triple quoted words"),
    ('"escapes stay \\n written"', "escapes stay \\n written"),
    ('""', ""),
)


def freeze_selfcheck():
    # type: () -> List[str]
    """Proof that the copy gate can go red, decided without reading the tree.

    A green freeze line means nothing if the extraction cannot fail. These cases pin the
    four properties the gate depends on: a docstring is not copy, an f-string is copy and is
    read as its source span, a moved line is not a change, and one character is. They then pin
    the report, which is the only place a reviewer meets the row shape: a rewording reads as
    one sentence lost and one arrived, a loss and an arrival each read on their own, and two
    sentences that trade places are caught as a reordered row and as a moved fingerprint.
    """
    problems = []  # type: List[str]
    for raw, want in FREEZE_CASES:
        got = freeze_body(raw)
        if got != want:
            problems.append("literal %r froze as %r, want %r" % (raw, got, want))

    one = (
        '"""Module docstring: these words are documentation, %s."""\n' % ("x" * 20)
        + "LABEL = \"node %d has no representation %s\\n\"\n"
        + "KEY = \"representation_index\"\n"
        + "SHORT = \"a b\"\n"
        + "def reply(node, index):\n"
        + "    \"\"\"A docstring inside a function, long enough to be a sentence.\"\"\"\n"
        + "    return f\"node {node} LOD {index} is the coarse end of the ladder\"\n"
    )
    entries, problem = freeze_entries(one)
    if problem:
        problems.append("in-memory corpus did not tokenize: %s" % problem)
    bodies = [body for _line, body in entries]
    want = ["node %d has no representation %s\\n",
            "node {node} LOD {index} is the coarse end of the ladder"]
    if bodies != want:
        problems.append("corpus is %r, want %r" % (bodies, want))

    moved = "\n\n\n" + one
    moved_entries, _ = freeze_entries(moved)
    if [body for _line, body in moved_entries] != bodies:
        problems.append("adding blank lines changed the corpus, so a line shift is a "
                        "freeze break")
    if freeze_fingerprint({"a.py": bodies}) != freeze_fingerprint({"a.py": [
        body for _line, body in moved_entries]}):
        problems.append("the fingerprint moved because a sentence moved down the file")

    changed = list(bodies)
    changed[0] = changed[0].replace("has no", "has one")
    if freeze_fingerprint({"a.py": changed}) == freeze_fingerprint({"a.py": bodies}):
        problems.append("rewording a frozen sentence left the fingerprint alone")
    drift = freeze_diff(bodies, changed)
    if [(kind, was, now) for _ordinal, kind, was, now in drift] != [
            (FREEZE_MISSING, bodies[0], ""), (FREEZE_ADDED, "", changed[0])]:
        problems.append("a one character rewording reported %r, want one sentence lost and one "
                        "arrived" % (drift,))
    if freeze_diff(bodies, bodies):
        problems.append("an identical corpus reported drift")
    tail = freeze_diff(bodies, bodies + ["one more sentence here"])
    if [(ordinal, kind, now) for ordinal, kind, _was, now in tail] != [
            (2, FREEZE_ADDED, "one more sentence here")]:
        problems.append("an added sentence reported %r, want one arrival at 2" % (tail,))
    gone = freeze_diff(bodies, bodies[:1])
    if [(ordinal, kind, was) for ordinal, kind, was, _now in gone] != [
            (1, FREEZE_MISSING, bodies[1])]:
        problems.append("dropping the last sentence reported %r, want one loss at 1" % (gone,))
    wide = ["first sentence here", "second sentence here",
            "third sentence here", "fourth sentence here"]
    cut = freeze_diff(wide, wide[:2])
    if [(ordinal, kind) for ordinal, kind, _was, _now in cut] != [
            (2, FREEZE_MISSING), (3, FREEZE_MISSING)]:
        problems.append("two dropped sentences reported %r, want two losses at 2 and 3" % (cut,))
    # A file that keeps every sentence and swaps two of them has nothing lost and nothing
    # arrived, so a comparison that only counts content would read it as clean. The reordered
    # row is what keeps the order of the record visible, and the fingerprint is what keeps it
    # expensive.
    swapped = [wide[1], wide[0], wide[2], wide[3]]
    moved = freeze_diff(wide, swapped)
    if [(ordinal, kind, was, now) for ordinal, kind, was, now in moved] != [
            (0, FREEZE_REORDERED, wide[0], wide[1])]:
        problems.append("swapping two sentences reported %r, want one reorder at 0" % (moved,))
    if freeze_fingerprint({"a.py": wide}) == freeze_fingerprint({"a.py": swapped}):
        problems.append("swapping two frozen sentences left the fingerprint alone")
    return problems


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
REFERENCE_RECORDS = ("docs/NAMING.md",)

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
            # A module's own name is not spelled inside itself, so ``:mod:`tools._ladder_scan```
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


def row_class_span(lines, rule):
    # type: (Sequence[str], str) -> Optional[Tuple[int, int]]
    """The inclusive line span of ``rule``'s entry in :data:`ROW_CLASS`, if it has one.

    ``ROW_CLASS`` is keyed by row name, and an entry whose row is gone is a reported
    problem, so a drop that removed only the bracketed row would trade a stale row for a
    dangling class claim. Entries are usually one line; a wrapped tuple is followed until
    its parentheses close.
    """
    needle = '"%s": (' % rule
    for index, line in enumerate(lines):
        if needle not in line:
            continue
        end = index
        while end + 1 < len(lines) and line.count("(") > line.count(")"):
            end += 1
            line = lines[end]
        return index, end
    return None


def drop_rows(rules, apply_changes=False, target=None):
    # type: (Sequence[str], bool, Optional[str]) -> Tuple[int, List[str]]
    """Remove bracketed rows from this file, with their ``ROW_CLASS`` entries.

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
        klass = row_class_span(lines, rule)
        if klass is None:
            out.append("drop: '%s' has no ROW_CLASS entry to follow it out" % rule)
        else:
            drops.append((klass[0], klass[1], rule + " in ROW_CLASS"))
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
    rows = sum(1 for _, _, name in drops if not name.endswith(" in ROW_CLASS"))
    if not apply_changes:
        out.append("drop: dry run, %d row(s); repeat with --apply to write" % rows)
        return 0, out
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(rebuilt)
    out.append("drop: wrote %s" % normalise(path))
    return rows, out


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
        "kept by allowlist": [KIND_UPSTREAM, KIND_ENGLISH, KIND_BYTE, KIND_PROBE,
                              KIND_EXECUTOR, KIND_ANNOTATED, KIND_REFUSAL,
                              KIND_SELF],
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
        KIND_UPSTREAM: "W2/W4 sourced",
        KIND_BUILDER_WORD: "W5 word",
        KIND_POLICY: "A42/D02",
        KIND_POLICY_PENDING: "A42 open",
        KIND_ORIGIN: "R2 origin",
        KIND_ENGLISH: "P4",
        KIND_BYTE: "Q2",
        KIND_PROBE: "scratch",
        KIND_SELF: "W7",
        KIND_EXECUTOR: "section 7",
        KIND_ANNOTATED: "9.7",
        KIND_REFUSAL: "gate regrade: refusal data",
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
    ("tests/test_ui_docks.py", "clustering", "# instead of clustering at one edge",
     False, True, False, False, KIND_ENGLISH),
    # ---- round 3 additions: the four rules the execution pass needed
    ("atreeviewer/core/container.py", "part_index",
     "# Format 3 stored ``part_index`` first; the v4 instance record starts at the matrix.",
     False, True, False, False, KIND_BYTE),
    ("atreeviewer/core/model.py", "part",
     'SPACE_LOCAL = "local"  # format 4 name; the builder calls it part space',
     False, True, False, False, KIND_BUILDER_WORD),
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
    # Past tense plus a quoted name is a record of a deleted spelling, which is what the
    # quoted-identifier class G5 already records; the separate history kind retired with
    # the row that tolerated it.
    ("docs/FORMAT.md", "part_of_mesh_cluster",
     "the grouping, which is what the retired `part_of_mesh_cluster` was reporting",
     False, False, False, False, KIND_SELF),
    # Present tense residue is still residue even next to the word "retired".
    ("docs/FORMAT.md", "cluster", "each cluster holds the voxel bricks under it",
     False, False, False, False, KIND_DOC_PROSE),
    # ---- round 4: an origin claim needs a source, the shape is not one
    # reviewer1's exact bypass: a viewer identifier in camelCase and no underscore. The
    # round 3 rule read the shape as the builder's signature and exempted it.
    ("atreeviewer/core/model.py", "meshPartId", "meshPartId = row[3]",
     False, False, False, False, KIND_IDENTIFIER),
    # Prose that *says* the builder owns the name can now be looked up, and the table has
    # no such field, so the sentence is the thing to fix.
    ("docs/FORMAT.md", "meshPartId", "the builder field `meshPartId` names the mesh row",
     False, False, False, False, KIND_ORIGIN),
    # A name the table cites to a declaration still reads as the builder's, with no marker.
    ("atreeviewer/core/container.py", "meshClusterIndex", "record.meshClusterIndex = 0",
     False, False, False, False, KIND_UPSTREAM),
    # And a marker that cites a declaration exempts a name the table does not carry,
    # which is the only way a genuinely upstream name outside the table survives.
    ("atreeviewer/core/container.py", "targetNumBricks",
     "# naming:upstream Builder/ATreeBuilder.cpp:64 targetNumBricks",
     False, True, False, False, KIND_UPSTREAM),
    # W5 mention: a plain word attributed to the builder has no declaration to check.
    ("atreeviewer/core/model.py", "cluster",
     "# the builder calls this the cluster array; the viewer says representation",
     False, True, False, False, KIND_BUILDER_WORD),
)


#: The A42 judgement, pinned both ways, in the same spirit as :data:`SELFCHECK_CASES`.
#: Rows are ``(path, run, head, line, window, want_state, want_basis, want_kind)``.
#:
#: Each string was transcribed from the live tree when the case was written, and it is pinned
#: as text rather than re-read from the file: that is what lets a case survive the rename it
#: demanded. Wave 6 is the proof -- ``def voxel_label(node, rank, lod_error)``,
#: ``"lod_index": rank,``, ``for rank, level in enumerate(levels)`` and ``offset = rank + 1``
#: have all been renamed out of the tree by dev/1-w6, dev/3-w6 and dev/5-w6, and the case still
#: passes because it is a statement about *that shape*, not about a line number. One case is
#: still live text, ``node_at_row[rank]``, deliberately: both meanings meet on that line and the
#: rule has to report the collision instead of guessing.
#:
#: The first block is the ladder meaning (the rule must
#: fire), the second is the DFS preorder rank at ``model.py`` 535 / 840-852 / 1043-1073
#: (it must not), and the third is what the rule deliberately refuses to judge.
#: The positive block asks for :data:`KIND_POLICY`, the action class, because A42 is
#: ``enforced``: the same source line that was a named deferral in wave 5 is residue now, and
#: :func:`policy_selfcheck` refuses either direction of the switch being half-applied.
POLICY_CASES = (
    # ---- positive: ``rank`` standing for a position in a node's LOD span
    ("atreeviewer/core/model.py", "rank",
     "def voxel_label(node, rank, lod_error):",
     '    return "node %d voxel LOD %d (%.4f)" % (node, rank, lod_error)',
     "", "violation", "A function name", KIND_POLICY),
    ("atreeviewer/core/model.py", "rank", "",
     "                        label=voxel_label(node, int(rank), float(errors[rank])),",
     "", "violation", "C line anchors", KIND_POLICY),
    ("atreeviewer/ui/facade.py", "rank", "",
     '                    "lod_index": rank,',
     "", "violation", "C line anchors", KIND_POLICY),
    ("atreeviewer/cli/_fallback.py", "rank", "",
     "            for rank, level in enumerate(levels):",
     "", "violation", "C line anchors", KIND_POLICY),
    # basis D: the line alone says nothing, the enclosing ladder does.
    ("atreeviewer/core/model.py", "rank", "",
     "                offset = rank + 1",
     "def _voxel_ladder(node):\n    errors = levels['lod_error']\n    offset = rank + 1",
     "violation", "D window anchors", KIND_POLICY),
    # both meanings on one line is reported, not guessed.
    ("atreeviewer/core/model.py", "rank", "",
     "        node_at_row[rank] = np.arange(count, dtype=np.int64) + errors[rank]",
     "", "ambiguous", "B array arithmetic", ""),
    # ---- negative: the DFS preorder rank, which A42 does not touch
    ("atreeviewer/core/model.py", "rank",
     "def _derive_rows(self, depth, parent, child0, child1, has1, roots, size, count):",
     "        rank = self._derive_rows(depth, parent, child0, child1, has1, roots, size)",
     "", "exempt", "A function name", ""),
    ("atreeviewer/core/model.py", "rank", "",
     "        rank = np.arange(int(counts.sum()), dtype=np.int64) - np.repeat(starts, counts)",
     "", "exempt", "B array arithmetic", ""),
    ("atreeviewer/core/model.py", "rank", "",
     "        parent_row[has_parent] = rank[parent_of_row[has_parent].astype(np.int64)]",
     "", "exempt", "C line anchors", ""),
    ("atreeviewer/core/model.py", "rank", "",
     "        base = rank + size",
     "        # walk the preorder once, then row_of_node is monotone\n        base = rank + size",
     "exempt", "D window anchors", ""),
    # ---- and the places the rule keeps its hands off
    # Outside the policy scope: a table column header in the readme is not a symbol.
    ("README.md", "rank", "", "| rank | the LOD index of the level |", "", None,
     "outside the policy scope", ""),
    # This file states the rule, so its own prose is not a violation of it.
    ("tools/_rename.py", "rank", "def voxel_label(node, rank, lod_error):", "", "",
     None, "the tool that states the rule", ""),
    # A probe of the retired layout reads the old order on purpose.
    ("tools/_ladder_scan.py", "rank", "def voxel_label(node, rank, lod_error):", "", "",
     None, "a probe of a retired layout", ""),
    # A word no rule governs is not this rule's business either.
    ("atreeviewer/core/model.py", "row", "def voxel_label(node, rank, lod_error):",
     "", "", None, "no rule governs this name", ""),
)


def policy_selfcheck():
    # type: () -> List[str]
    """Ask the scope test the four bases, and refuse a change of mind.

    The states are the point: a rule that only ever says ``violation`` is a rename of the
    whole tree, and one that only ever says ``exempt`` is not a rule. So both directions
    are pinned here, and the counts of each are printed by ``--policy`` alongside every
    site the real scan judged.
    """
    problems = []  # type: List[str]
    states = set()  # type: set
    for case_path, run, head, line, window, want_state, want_basis, want_kind in POLICY_CASES:
        state, basis, kind = policy_verdict(case_path, run, head, line, window)
        if state != want_state or basis != want_basis or kind != want_kind:
            problems.append("  policy %s %r -> %s/%s/%s, want %s/%s/%s"
                            % (case_path, run, state or "-", basis, kind or "-",
                               want_state or "-", want_basis, want_kind or "-"))
        states.add(state)
    if "violation" not in states:
        problems.append("  policy: no case was judged a violation, so the rule is inert")
    if "exempt" not in states:
        problems.append("  policy: no case was judged exempt, so the rule cannot spare "
                        "the DFS preorder rank")
    for rule in POLICY_RULES:
        hit_kinds = set(case[7] for case in POLICY_CASES if case[5] == "violation")
        rows = [row for row in ALLOWLIST if row[0] == "W-POLICY-%s" % rule["rule"]]
        if rule["status"] == "pending":
            if hit_kinds != {KIND_POLICY_PENDING}:
                problems.append("  policy: %s is pending but its cases ask for %s"
                                % (rule["rule"], sorted(hit_kinds)))
            if not rows:
                problems.append("  policy: %s is pending and has no W-POLICY row, so its "
                                "sites would be unexplained red in --gate" % rule["rule"])
            elif rows[0][2] != KIND_POLICY_PENDING:
                problems.append("  policy: W-POLICY-%s tolerates %r, not the class the "
                                "pending rule produces (%r)"
                                % (rule["rule"], rows[0][2], KIND_POLICY_PENDING))
        else:
            if hit_kinds != {KIND_POLICY}:
                problems.append("  policy: %s is enforced but its cases still ask for a "
                                "keep class, so the row was not removed with the status"
                                % rule["rule"])
            if rows:
                problems.append("  policy: %s is enforced but W-POLICY-%s still tolerates "
                                "the name" % (rule["rule"], rule["rule"]))
        for row in rows:
            if not row[5]:
                problems.append("  policy: W-POLICY-%s has no expiry, so a pending rename "
                                "would never become an action" % rule["rule"])
    return problems


# ---------------------------------------------------------------------------
# the injected counterexamples, as cases instead of as a claim (round 5, task 3)
#
# Round 4 closed a bypass reviewer1 had *demonstrated* by planting a viewer name into a
# temporary repository: ``is_upstream`` accepted any camelCase run without an underscore, so
# ``meshPartId`` left the gate as ``keep:upstream-name``. The fix shipped, and the proof of it
# lived in a scratch file that nothing runs. These cases are that proof moved into
# ``--selfcheck``: the same source text is planted in memory, run through the real
# :func:`scan_python`, and every disposition it produces is demanded by name.
#
# Each case carries the opposite direction too. A scanner that reported every camelCase name
# as residue would pass a test that only plants bypasses, so the last case cites the mirrored
# builder and requires the exemption to still work, through the evidence and not through the
# shape. Nothing here reads a file: the planted text is the whole input, which is what makes
# the case survive a merge.

INJECTION_CASES = (
    {
        "title": "the bypass reviewer1 walked through: a viewer name in builder case",
        "path": "atreeviewer/core/ladder_probe.py",
        "source": (
            "def pick_ladder(meshPartId, rows):\n"
            "    \"\"\"Reader for a ladder keyed by meshPartId.\"\"\"\n"
            "    out = []\n"
            "    for row in rows:\n"
            "        if row.get(\"meshPartId\") == meshPartId:\n"
            "            out.append(row)\n"
            "    return out\n"
        ),
        # the same word, four readings, all of them work somebody owes
        "must": (("meshPartId", KIND_IDENTIFIER),
                 ("meshPartId", KIND_DOCSTRING),
                 ("meshPartId", KIND_JSON_KEY)),
        "spared": (),
    },
    {
        "title": "a retired noun worn by an ordinary viewer name, no citation anywhere",
        "path": "atreeviewer/core/bounds_probe.py",
        "source": (
            "def _bounds(voxelClusterName, partLadder):\n"
            "    return voxelClusterName + len(partLadder)\n"
        ),
        "must": (("voxelClusterName", KIND_IDENTIFIER),
                 ("partLadder", KIND_IDENTIFIER)),
        "spared": (),
    },
    {
        "title": "the snake_case twin, which no case rule was ever going to see",
        "path": "atreeviewer/core/row_probe.py",
        "source": (
            "def _row_of(mesh_part_id, cluster_count):\n"
            "    return mesh_part_id + cluster_count\n"
        ),
        "must": (("mesh_part_id", KIND_IDENTIFIER),
                 ("cluster_count", KIND_IDENTIFIER)),
        "spared": (),
    },
    {
        "title": "what the rule must still let through, because the builder declares it",
        "path": "atreeviewer/core/sourced_probe.py",
        "source": (
            "# naming:upstream Builder/AssemblyTreeResources.h:63\n"
            "LEAF_MESH = meshClusterIndex\n"
            "ARRAYS = voxelClusterIndices\n"
        ),
        "must": (),
        "spared": (("meshClusterIndex", KIND_UPSTREAM),
                   ("voxelClusterIndices", KIND_UPSTREAM)),
    },
)


def injection_selfcheck():
    # type: () -> List[str]
    """Plant each counterexample in memory and demand the disposition, not a paraphrase."""
    problems = []  # type: List[str]
    for case in INJECTION_CASES:
        title = str(case["title"])
        hits, problem = scan_python(str(case["path"]), str(case["source"]))
        if problem:
            problems.append("  injection: %s: the planted file does not tokenize (%s), so "
                            "the scan fell back to lines and proves nothing"
                            % (title, problem))
            continue
        got = set((hit.run, hit.kind) for hit in hits)
        for run, kind in case["must"]:
            if (run, kind) not in got:
                found = sorted(k for r, k in got if r == run) or ["nothing"]
                problems.append("  injection: %s: planted %r came out %s, want %s"
                                % (title, run, ", ".join(found), kind))
                continue
            if LEX_ROLE[kind][0] != LEX_RESIDUE:
                problems.append("  injection: %s: %r is classed %s, which is not residue"
                                % (title, kind, LEX_ROLE[kind][0]))
            if run in UPSTREAM_SOURCES or is_upstream(run):
                problems.append("  injection: %s: %r was let through as an upstream name; "
                                "the mirrored builder has no such symbol" % (title, run))
        for run, kind in case["spared"]:
            if (run, kind) not in got:
                found = sorted(k for r, k in got if r == run) or ["nothing"]
                problems.append("  injection: %s: sourced %r came out %s, want %s -- the "
                                "bypass fix must not take real builder names with it"
                                % (title, run, ", ".join(found), kind))
            elif not is_upstream(run):
                problems.append("  injection: %s: %r was exempted without the table or a "
                                "marker behind it" % (title, run))
        if not case["must"] and not case["spared"]:
            problems.append("  injection: %s asks for nothing" % title)
    return problems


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
    # The upstream table is the only thing standing between a viewer name and a free
    # "the builder owns it" exemption (round 4, task 2), so it is checked here rather than
    # only in the scan: a cited row that names no builder file is the shape of claim this
    # tool just refused to accept from a comment.
    for name in sorted(UPSTREAM_SOURCES):
        cite = str(UPSTREAM_SOURCES[name])
        if not UPSTREAM_CITE_SHAPE.search(cite):
            problems.append("UPSTREAM_SOURCES[%s] cites no builder declaration: %r"
                            % (name, cite))
        if not cite.startswith("Builder/"):
            problems.append("UPSTREAM_SOURCES[%s] cites %r, which is not under "
                            "ARP/Source/AssemblyTree/Builder" % (name, cite))
    for name in sorted(UPSTREAM_REFUSED):
        if name in UPSTREAM_SOURCES:
            problems.append("%s is both cited and refused" % name)
        if not is_candidate(name):
            problems.append("UPSTREAM_REFUSED[%s] is a name the scanner would never read"
                            % name)
    # :func:`nearest_cited` is what turns a false origin claim into a one word fix on the gate
    # line, so the table has to keep being able to offer it. These two checks fail if the cited
    # declarations drift away from the names the tree actually misclaims.
    if not [name for name in sorted(UPSTREAM_REFUSED) if nearest_cited(name)]:
        problems.append("no refused name has a cited neighbour to suggest, so a false origin "
                        "claim is reported without the fix the sentence needs")
    if nearest_cited("clusterIndex").split(" ")[0] != "meshClusterIndex":
        problems.append("the refused claim clusterIndex no longer suggests the declaration it "
                        "was reaching for: %r" % nearest_cited("clusterIndex"))
    # Every kind the scanner can produce as a keep has to be owned by a row, or a site wearing
    # it leaves the gate with no explanation. :data:`KIND_POLICY_PENDING` is exempt from that
    # demand only while no rule is ``pending``, because then nothing produces it: the kind
    # stays registered so a future policy rule can still be introduced as a named deferral.
    owed = set(KEEP_KINDS) - {row[2] for row in ALLOWLIST}
    if not [rule for rule in POLICY_RULES if rule["status"] == "pending"]:
        owed.discard(KIND_POLICY_PENDING)
    for kind in sorted(owed):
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
    for problem in policy_selfcheck():
        failures.append(problem)
    for problem in reference_selfcheck():
        failures.append("  references: " + problem)
    for problem in freeze_selfcheck():
        failures.append("  copy freeze: " + problem)
    for problem in injection_selfcheck():
        failures.append(problem)
    if failures:
        sys.stdout.write("selfcheck FAILED (%d of %d)\n"
                         % (len(failures), len(SELFCHECK_CASES) + len(POLICY_CASES) + 1))
        sys.stdout.write("\n".join(failures) + "\n")
        return 1
    sys.stdout.write("selfcheck ok: %d classification cases, %d policy-name cases, "
                     "%d allowlist rows, %d reference forms, %d freeze forms, "
                     "%d injected files\n"
                     % (len(SELFCHECK_CASES), len(POLICY_CASES), len(ALLOWLIST),
                        len(REFERENCE_CASES), len(FREEZE_CASES), len(INJECTION_CASES)))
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
    parser.add_argument("--policy", action="store_true",
                        help="print the policy-name rule: every site, its scope basis and state")
    parser.add_argument("--upstream", action="store_true",
                        help="print which upstream names this tool can cite, and which claims it refuses")
    parser.add_argument("--refs", action="store_true",
                        help="check role targets and file:line anchors against the live tree")
    parser.add_argument("--freeze", action="store_true",
                        help="compare shipped outward copy with its frozen point, exit 1 on drift")
    parser.add_argument("--write", action="store_true",
                        help="with --freeze only: regenerate the baseline instead of reading it")
    parser.add_argument("--freeze-file", default=None, metavar="PATH",
                        help="freeze baseline to read or write (default: %s under the root)"
                             % FREEZE_BASELINE)
    parser.add_argument("--project", nargs="?", const="next merge", default=None,
                        metavar="LABEL",
                        help="project the actionable count once rows expiring at LABEL go")
    parser.add_argument("--drop", action="append", default=None, metavar="RULE[,RULE]",
                        help="delete allowlist rows and their ROW_CLASS entries; dry run "
                             "unless --apply is given")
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

    if args.policy:
        sys.stdout.write("\n".join(policy_lines(hits)) + "\n")
        return 0

    if args.upstream:
        sys.stdout.write("\n".join(origin_lines(hits)) + "\n")
        return 0

    if args.write and not args.freeze:
        # The write path is the one that can erase a finding, so it is never reachable by a
        # flag nobody asked for: --write on its own does not also run a scan and pretend the
        # baseline was untouched.
        sys.stdout.write("refused: --write only regenerates the copy baseline, and it has to "
                         "be asked for by name\n"
                         "      py tools/_rename.py --freeze --write\n")
        return 2
    if args.freeze and not args.gate:
        report, code = freeze_status(root, args.freeze_file, write=args.write)
        sys.stdout.write("\n".join(report) + "\n")
        return code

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
        # A policy name is judged by meaning, so the gate has to say which occurrences it
        # read and which it refused to read: a rule that silently matched nothing would
        # look identical to a rule that matched everything already fixed.
        states = Counter(row[3] for row in POLICY_LOG)
        if POLICY_LOG:
            sys.stdout.write("gate: policy names judged by scope -- %s of %d occurrences; "
                             "every basis is in --policy\n"
                             % (" / ".join("%s %d" % (state, states.get(state, 0))
                                           for state in
                                           ("violation", "exempt", "ambiguous", "none")),
                                len(POLICY_LOG)))
            if states.get("ambiguous"):
                sys.stdout.write("      %d occurrences carry both meanings, listed by "
                                 "--policy; neither renamed nor exempted\n"
                                 % states["ambiguous"])
            if not states.get("exempt"):
                sys.stdout.write("      no occurrence was exempted, so the scope test "
                                 "is not being shown to distinguish the DFS rank\n")
        origins = origin_problems(hits)
        claimed = [hit for hit in hits if hit.kind == KIND_ORIGIN]
        if claimed:
            sys.stdout.write("gate: %d origin claim(s) name a builder symbol that does not "
                             "exist -- cite a declaration or fix the sentence\n"
                             % len(claimed))
            for hit in claimed[:6]:
                hint = nearest_cited(hit.run)
                sys.stdout.write("  %s:%d %s%s\n"
                                 % (normalise(hit.path), hit.line, hit.run,
                                    " -> cite " + hint if hint else ""))
        if origins:
            for problem in origins:
                sys.stdout.write("gate: upstream claim is not substantiated: %s\n" % problem)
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
        # The outward copy is judged on its own axis: not whether a retired word survives,
        # but whether the shipped sentences are the ones that were frozen. A file that
        # changed wording without a regenerated baseline is a red gate even when every word
        # in it is spelled correctly.
        frozen, frozen_code = freeze_status(root, args.freeze_file)
        sys.stdout.write("gate: %s\n" % frozen[0])
        if frozen_code:
            sys.stdout.write("gate: outward copy is not at its frozen point\n")
            for entry in frozen[3:]:
                sys.stdout.write("%s\n" % entry)
        else:
            sys.stdout.write("gate: %s\n" % frozen[-1].strip().replace("verdict: ", ""))
        if remaining or unexplained or stale or broken or orphaned or origins or frozen_code:
            return 1
        sys.stdout.write("gate: %d hits tolerated by %d explained rows, %d double claims\n"
                         % (len(hits) - len(remaining), len(counts), len(overlaps)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
