"""Outward label authority, as machine assertions (owner: dev1, round 7 / dev/1-w8).

Run it directly, no pytest needed::

    py -X utf8 -m unittest tests.test_model_strings

Round 6 produced an *audit* of the sentences ``atreeviewer/core/model.py`` prints outward, and
round 7 turned the parts of that audit that are still true into the constraints this module
enforces. The audit itself and the findings note holding the part that needs the leader's
decision lived in a forensic record that has since been retired from the tree; what survives is
pinned here.

What this module owns, and why it is not a copy of ``tests/test_refusal_surfaces.py``
    dev6's module pins three *call sites*: it resolves a named function and reads the literal
    that function's body uses. That is the right shape for "these three agree". It cannot see the
    drift class this round cares about, because a fourth producer, or the same sentence spelled in
    a module nobody named, does not touch any of the three sites it looks at. This module
    therefore takes the whole product tree as its subject:

    LabelLiteralCensusTest
        Every string literal under ``atreeviewer/`` that spells a label sentence, counted and
        compared against one recorded inventory. Drift by addition and drift by rewording both
        fail it, and neither needs an import of the product.
    CanonicalRenderTest
        The recorded literals, rendered from the extracted text (not re-typed here) with the same
        operands, must be byte identical; each one must still be a string dev2 froze, and the
        outward copy must still sum to the frozen fingerprint.
    LabelPatternAuthorityTest
        ``LABEL_PATTERNS`` as the shape authority, with adversarial operands that must match and
        near miss texts that must not. What the pattern tolerates is recorded too, because a gate
        that reads it as stricter than it is would be a false claim.
    VocabularyAuthorityTest
        The four space and kind words, ``REP_KIND_NAMES``, and the rule that an unknown space
        refuses instead of inventing a third word.
    LodMeaningScopeTest
        Brief item 2: "LOD 0 is the finest" holds inside the voxel rows and fails across the whole
        ladder, because the mesh row carries ``lod_error`` exactly ``0.0`` and is appended last.
        Asserted on hand built ladders, so it does not depend on the shipped assets being visible.
    EmptyProjectionRangeSentenceTest
        Brief item 3: dev6 pins the ``_check_row`` sentence; what is added here is the truth of
        what that sentence states, i.e. whether every row index it calls admissible really is,
        plus the arity every reword candidate has to keep.
    RefusalSurfaceTest
        Brief item 4 and the producer counts of the sentences this round reasons about: a
        duplicated spelling is a finding, so it is asserted rather than reviewed.
    RedGreenDemonstrationTest
        Each pin above shown able to fail, by mutating an in memory copy of a product file.

Red outside the suite, which is the "change one character in a copy" demonstration
    ``ATREEVIEWER_PRODUCT_TREE`` re-points the census at another copy of the ``atreeviewer`` tree
    while the assertions still come from this file, so the red can be produced out of band without
    editing the repository. ``tools/`` is not writable by this round, and the copy script that
    produced the demonstration lived in the forensic record that has since been retired; a tree
    copy plus the environment variable is enough to reproduce it.

Cost policy
    The delivered quick tier already runs past its own 50 s guard on this machine without this file, so
    this module loads no asset, bakes nothing and parses no file twice: the product tree is read once as
    text, filtered by substring, and only the files that really spell a label or one of the reasoned
    about refusals are parsed, with the parse memoised. What that costs is stated in
    ``CostGuardTest``: 92.5 to 198 ms for the cold census and 219.5 to 437 ms of case bodies across the
    runs of round 7, which is the price of a whole tree subject rather than three named call sites, and
    185 ms of the tier's 52.5 s for it. The shipped asset sweep this round needs ran from a probe in
    the forensic record that has since been retired, so its readings are quoted below as dated
    measurements rather than re-runnable from this tree.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from atreeviewer.core import container as C  # noqa: E402
from atreeviewer.core import model as MODEL  # noqa: E402
from atreeviewer.core.errors import AtreeFormatError  # noqa: E402
from atreeviewer.core.model import HierarchyIndex, HierarchyProjection  # noqa: E402

#: The fingerprint of the outward copy freeze, i.e. ``tools/outward_freeze.json``. A
#: different value means somebody changed an outward sentence, which the contract reserves to the
#: leader, so this is a pin on purpose and not a stale number.  Re-frozen for the selection tint
#: pass, which added 23 sentences (the checkable menu item and its tooltip, the status and refusal
#: lines the switch answers with, and the new verb's grammar doc) and reworded none: diffing the
#: two freeze documents removes nothing and adds those 23 (1367 strings in 35 files, 61 775
#: characters). The owner's exemption for a feature that cannot ship without new copy is recorded
#: at docs/CONTRACT.md 10.96.
FROZEN_FINGERPRINT = "0bda48ddd7f84fc2"

#: The label byte bound measured over every label of the four shipped bakes in round 6 and
#: re-measured by round 7's probe (retired with that forensic record). It is a property of those
#: assets, not of the
#: format: ``test_the_bound_is_a_measurement_not_a_guarantee`` keeps it that way.
LABEL_BYTE_BOUND_ON_SHIPPED_BAKES = 30

#: Shape filters for the census. ``needle`` is the substring that decides whether a file is worth
#: parsing at all, ``shape`` then decides per literal, so a comment or a docstring that quotes a
#: label cannot enter the inventory by accident and a file that never mentions a label costs one
#: substring test.
SHAPES = (
    ("voxel", "voxel LOD", re.compile(r"node [^\n]{0,32}voxel LOD")),
    ("mesh", "mesh (", re.compile(r"node [^\n]{0,32}mesh \(")),
)

#: The complete label inventory at the round 7 base: three producers of the voxel sentence, two of
#: the mesh sentence, and nothing else anywhere under ``atreeviewer/``.
EXPECTED_LABELS = (
    ("mesh", "atreeviewer/cli/_fallback.py", "node %d mesh (%d tris)"),
    ("mesh", "atreeviewer/core/model.py", "node %d mesh (%d tris)"),
    ("voxel", "atreeviewer/cli/_fallback.py", "node %d voxel LOD %d (%.4f)"),
    ("voxel", "atreeviewer/core/model.py", "node %d voxel LOD %d (%.4f)"),
    ("voxel", "atreeviewer/ui/facade.py", "node {0} voxel LOD {1} ({2:.4f})"),
)

#: Every sentence this round reasons about, with the file and the number of literals it must hold.
#: Measured at the round 7 base, so a second spelling of one sentence in a new file is a finding.
EXPECTED_REFUSAL_PRODUCERS = (
    ("row %d out of range 0..%d", {"atreeviewer/core/model.py": 1}),
    ("row %d has more ancestors than there are rows, so parent_row is cyclic",
     {"atreeviewer/core/model.py": 1}),
    ("voxel representation index array holds a negative entry", {"atreeviewer/core/model.py": 1}),
    ("representation index %d out of range 0..%d",
     {"atreeviewer/core/model.py": 2, "atreeviewer/core/resource.py": 1,
      "atreeviewer/cli/_fallback.py": 1}),
    ("node index %d out of range 0..%d",
     {"atreeviewer/core/model.py": 1, "atreeviewer/core/resource.py": 1,
      "atreeviewer/cli/_fallback.py": 1}),
)

VOXEL_PATTERN = re.compile(r"^node \d+ voxel LOD \d+ \(\d+\.\d{4}\)$")
MESH_PATTERN = re.compile(r"^node \d+ mesh \(\d+ tris\)$")
LABEL_PATTERNS = (VOXEL_PATTERN, MESH_PATTERN)

#: (node, lod_index, lod_error) triples, chosen to be wide rather than tidy: a level past 9, an
#: error whose fixed point field runs into eight digits, and the zero corners.
VOXEL_OPERANDS = (
    (101, 7, 0.53125),
    (0, 0, 0.0),
    (3, 10, 0.5),
    (3, 0, 1e7),
    (2 ** 31 - 1, 12345, 123456.75),
)
MESH_OPERANDS = ((101, 4210), (0, 0), (2 ** 31 - 1, 1))

VOXEL_CANONICAL = "node @ voxel LOD @ (@)"
MESH_CANONICAL = "node @ mesh (@ tris)"

VOXEL_TEMPLATE = "node %d voxel LOD %d (%.4f)"
MESH_TEMPLATE = "node %d mesh (%d tris)"

#: The reword candidates for the ``_check_row`` sentence, kept here so the arity claim and the
#: findings document agree on the exact bytes. Only the first is a two operand change.
ROW_REWORD_CANDIDATES = (
    "row %d out of range 0..%d",
    "row %d is outside this projection, which holds %d rows",
    "row %d out of range 0..%d of %d rows",
    "row %d out of range, the projection holds %d rows",
)

_TEXTS = {}  # type: dict
_TEXTS_TREE = [""]  # type: list
_LITERALS = {}  # type: dict
_CENSUS = {}  # type: dict
_COLD_CENSUS_MS = [0.0]  # type: list
_WORK = [0.0]  # type: list


# ------------------------------------------------------------ reading the tree
def product_tree():
    # type: () -> Path
    """The product tree the census reads, honouring ``ATREEVIEWER_PRODUCT_TREE``.

    Only ever used to point the *read* at another copy, which is how the out of band red
    demonstration works without touching the repository.
    """
    override = os.environ.get("ATREEVIEWER_PRODUCT_TREE", "")
    if override:
        path = Path(override)
        if not path.is_dir():
            raise AssertionError("ATREEVIEWER_PRODUCT_TREE is not a directory: %r" % (override,))
        return path
    return ROOT / "atreeviewer"


def product_texts():
    # type: () -> dict
    """rel -> source text of every product module, read once per product tree."""
    tree = product_tree()
    if _TEXTS_TREE[0] != str(tree) or not _TEXTS:
        _TEXTS.clear()
        _TEXTS_TREE[0] = str(tree)
        _CENSUS.clear()
        for path in sorted(tree.rglob("*.py")):
            _TEXTS["atreeviewer/" + path.relative_to(tree).as_posix()] = \
                path.read_text(encoding="utf-8")
    return _TEXTS


def read_product(rel):
    # type: (str) -> str
    """Source of one product file, read only."""
    texts = product_texts()
    if rel not in texts:
        raise AssertionError("%s is not in the product tree at %s" % (rel, product_tree()))
    return texts[rel]


def literals(rel, text=None):
    # type: (str, str) -> tuple
    """Every string literal of one file, as (lineno, value), parsed once per distinct text.

    The parse is memoised because the label census and the refusal counts walk the same handful of
    files, and ``atreeviewer/core/model.py`` alone costs about ten milliseconds to parse.
    """
    body = read_product(rel) if text is None else text
    key = (rel, len(body), hash(body))
    cached = _LITERALS.get(key)
    if cached is not None:
        return cached
    out = []  # type: list
    for node in ast.walk(ast.parse(body)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.append((int(node.lineno), node.value))
    found = tuple(out)
    _LITERALS[key] = found
    return found


def scan_text(rel, text):
    # type: (str, str) -> tuple
    """Literals in one source file that spell a label sentence, with their line numbers."""
    found = []  # type: list
    for line, value in literals(rel, text):
        for kind, _needle, shape in SHAPES:
            if shape.search(value):
                found.append((kind, rel, line, value))
                break
    return tuple(found)


def label_literals(replace=None):
    # type: (tuple) -> tuple
    """Every label spelling under the product tree, as (kind, rel, lineno, literal).

    ``replace`` is a tuple of ``(rel, text)`` pairs standing in for a file's contents, so a mutated
    copy can be censused without writing anything: the memoised base is reused and only the named
    files are parsed.
    """
    product_texts()
    key = _TEXTS_TREE[0]
    base = _CENSUS.get(key)
    if base is None:
        started = time.perf_counter()
        rows = []  # type: list
        for rel, text in sorted(product_texts().items()):
            if not any(needle in text for _kind, needle, _shape in SHAPES):
                continue
            rows.extend(scan_text(rel, text))
        base = tuple(sorted(rows))
        _CENSUS[key] = base
        _COLD_CENSUS_MS[0] = (time.perf_counter() - started) * 1000.0
    if not replace:
        return base
    touched = {rel for rel, _text in replace}
    out = [row for row in base if row[1] not in touched]
    for rel, text in replace:
        out.extend(scan_text(rel, text))
    return tuple(sorted(out))


def inventory(rows=None):
    # type: (tuple) -> list
    """The census reduced to the comparable part: sorted (kind, rel, literal), line free."""
    rows = label_literals() if rows is None else rows
    return sorted((kind, rel, text) for kind, rel, _line, text in rows)


def literal_counts(sentence):
    # type: (str) -> dict
    """rel -> how often one exact sentence is spelled as a literal, over the whole tree.

    Files are filtered by substring first and only a hit is parsed, so the count is of literals
    and not of prose mentions, and the tree costs one text scan.
    """
    counts = {}  # type: dict
    for rel, text in sorted(product_texts().items()):
        if sentence not in text:
            continue
        hits = sum(1 for _line, value in literals(rel, text) if value == sentence)
        if hits:
            counts[rel] = hits
    return counts


def canonical(text):
    # type: (str) -> str
    """One template with the placeholders collapsed, so the two spelling styles can be compared.

    ``%d``/``%.4f`` and ``{0}``/``{2:.4f}`` all become ``@``, which makes the ui facade's
    ``.format`` spelling comparable with the two ``%`` spellings. Precision and operand order are
    not hidden by this: the exact literal is separately pinned by the inventory.
    """
    text = re.sub(r"%[-+ #0]*\d*(?:\.\d+)?[dfeEgGcrsa]", "@", text)
    text = re.sub(r"\{\d*(?::[-+ #0]*\d*(?:\.\d+)?[dfeEgGcrsa]?)?\}", "@", text)
    return text


def render(template, operands):
    # type: (str, tuple) -> str
    """Render an extracted template with type correct operands, refusing an arity surprise."""
    if "{" in template:
        return template.format(*operands)
    return template % operands


def literals_of(kind, rel=None):
    # type: (str, str) -> tuple
    """The extracted label literals of one kind, optionally restricted to one file."""
    return tuple(text for k, r, _line, text in label_literals()
                 if k == kind and (rel is None or r == rel))


# ------------------------------------------------------------- the frozen copy
def freeze_document():
    # type: () -> dict
    path = ROOT / "tools" / "outward_freeze.json"
    if not path.is_file():
        raise AssertionError("the outward copy baseline is missing at %s" % path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("format") != "atreeviewer-outward-freeze/1":
        raise AssertionError("unexpected outward copy baseline format %r" % (doc.get("format"),))
    return doc


def file_digest(bodies):
    # type: (list) -> str
    digest = hashlib.sha256()
    for body in bodies:
        digest.update(body.encode("utf-8", "replace"))
        digest.update(b"\x00")
    return digest.hexdigest()[:16]


def tree_fingerprint(copy):
    # type: (dict) -> str
    digest = hashlib.sha256()
    for rel in sorted(copy):
        digest.update(("%s\t%s\n" % (rel, file_digest(copy[rel]))).encode("utf-8"))
    return digest.hexdigest()[:16]


# ------------------------------------------------------------- hand built data
def leaf_node(count=1):
    # type: (int) -> np.ndarray
    """``count`` legal leaf rows: no children, no mesh, one voxel row each."""
    nodes = np.zeros(max(count, 1), dtype=C.NODE_DTYPE)
    nodes["child0"][:] = C.K_INVALID_INDEX
    nodes["child1"][:] = C.K_INVALID_INDEX
    nodes["mesh_representation_index"][:] = C.K_INVALID_INDEX
    nodes["instance_index"][:] = 0
    nodes["voxel_index_offset"][:] = 0
    nodes["voxel_index_count"][:] = 1
    return nodes[:count]


def ladder(errors, with_mesh=True, num_tris=4210, extra_rows=0):
    # type: (list, bool, int, int) -> HierarchyIndex
    """One leaf node whose voxel span holds ``errors`` in stored order, plus a mesh row.

    ``extra_rows`` appends representation rows no node references, which is the only way to reach
    the "space is unknown" refusal without a file. The span column carries the stored indices: the
    label path reads the position and never sorts the errors, so this shape is enough to ask every
    question this module asks.
    """
    levels = len(errors)
    rows = levels + (1 if with_mesh else 0) + extra_rows
    nodes = leaf_node(1)
    nodes["voxel_index_count"][:] = levels
    representations = np.zeros(max(rows, 1), dtype=C.REPRESENTATION_DTYPE)
    if levels:
        representations["lod_error"][:levels] = errors
    if with_mesh:
        nodes["mesh_representation_index"][:] = levels
        representations["num_tris"][levels] = num_tris
    instances = np.zeros(1, dtype=C.INSTANCE_DTYPE)
    span = np.arange(levels, dtype=np.uint32) if levels else np.zeros(0, dtype=np.uint32)
    return HierarchyIndex(nodes, representations, instances, span)


def ladder_rows(errors, **kwargs):
    # type: (list, dict) -> list
    """The ``RepresentationId`` ladder one hand built tree answers for node 0."""
    return list(ladder(errors, **kwargs).representations(0))


def lod_number(label):
    # type: (str) -> int
    return int(re.search(r"voxel LOD (\d+) \(", label).group(1))


# --------------------------------------------------------------------- timing
class _StringAuthorityTest(unittest.TestCase):
    """Shared timing bookkeeping, so the module can report what the tier really pays."""

    def setUp(self):
        self._t0 = time.perf_counter()

    def tearDown(self):
        _WORK[0] += time.perf_counter() - self._t0


# --------------------------------------------------------------------- the census
class LabelLiteralCensusTest(_StringAuthorityTest):
    """The whole tree, counted: exactly the recorded label spellings, no more and no less."""

    def test_product_tree_holds_exactly_the_recorded_labels(self):
        got = inventory()
        self.assertEqual(got, sorted(EXPECTED_LABELS),
                         "the outward label inventory drifted, the census reported %s" % (got,))

    def test_the_voxel_sentence_has_three_producers_and_the_mesh_sentence_two(self):
        per_kind = {}
        for kind, _rel, _line, _text in label_literals():
            per_kind[kind] = per_kind.get(kind, 0) + 1
        self.assertEqual(per_kind.get("voxel", 0), 3, "voxel label producers changed: %s" % per_kind)
        self.assertEqual(per_kind.get("mesh", 0), 2, "mesh label producers changed: %s" % per_kind)

    def test_each_producer_file_spells_each_sentence_once(self):
        pairs = [(rel, kind) for kind, rel, _line, _text in label_literals()]
        self.assertEqual(len(pairs), len(set(pairs)),
                         "one file spells one label sentence twice: %s" % (pairs,))

    def test_the_ui_facade_is_the_only_braced_spelling(self):
        spellings = literals_of("voxel")
        self.assertEqual(len(spellings), 3, "expected three voxel producers: %s" % (spellings,))
        self.assertEqual(sum(1 for text in spellings if "{" in text), 1,
                         "the braced spelling count moved: %s" % (spellings,))
        self.assertEqual(sum(1 for text in spellings if "%" in text), 2,
                         "the percent spellings carry the frozen text: %s" % (spellings,))

    def test_the_mesh_sentence_has_exactly_one_spelling(self):
        self.assertEqual(sorted(set(literals_of("mesh"))), [MESH_TEMPLATE])
        self.assertEqual(literals_of("mesh"), (MESH_TEMPLATE, MESH_TEMPLATE))

    def test_the_core_templates_are_the_frozen_texts(self):
        self.assertEqual(literals_of("voxel", "atreeviewer/core/model.py"), (VOXEL_TEMPLATE,))
        self.assertEqual(literals_of("mesh", "atreeviewer/core/model.py"), (MESH_TEMPLATE,))

    def test_the_fallback_producer_is_the_core_sentence_verbatim(self):
        self.assertEqual(literals_of("voxel", "atreeviewer/cli/_fallback.py"),
                         literals_of("voxel", "atreeviewer/core/model.py"))
        self.assertEqual(literals_of("mesh", "atreeviewer/cli/_fallback.py"),
                         literals_of("mesh", "atreeviewer/core/model.py"))

    def test_a_fourth_producer_is_drift_the_site_pins_cannot_see(self):
        """Drift by addition: a module nobody names re-spells the sentence."""
        extra = ("atreeviewer/core/extra.py", 'VALUE = "node %d voxel LOD %d (%.4f)"\n')
        rows = label_literals(replace=(extra,))
        self.assertEqual(len(inventory(rows)), len(EXPECTED_LABELS) + 1)
        self.assertNotEqual(inventory(rows), sorted(EXPECTED_LABELS))


class RefusalSurfaceTest(_StringAuthorityTest):
    """A sentence with two spellings is two authorities, so the count is the assertion."""

    ROW_SENTENCE = "row %d out of range 0..%d"
    NEGATIVE_SENTENCE = "voxel representation index array holds a negative entry"

    def test_the_reasoned_sentences_have_the_recorded_producers(self):
        for sentence, want in EXPECTED_REFUSAL_PRODUCERS:
            with self.subTest(sentence=sentence):
                self.assertEqual(literal_counts(sentence), want,
                                 "%r is spelled in a different place than the record says"
                                 % (sentence,))

    def test_the_row_range_sentence_is_not_widened_into_a_second_shape(self):
        for text in ROW_REWORD_CANDIDATES[1:]:
            with self.subTest(variant=text):
                self.assertEqual(literal_counts(text), {},
                                 "%r exists, so the reword impact note is stale" % text)

    def test_the_mesh_label_is_not_reused_as_a_kind_word_source(self):
        # The kind words are module constants; a second literal spelling a label in another
        # module would give the CLI envelope and the outliner a way to disagree.
        self.assertEqual(sorted({rel for kind, rel, _l, _t in label_literals() if kind == "mesh"}),
                         ["atreeviewer/cli/_fallback.py", "atreeviewer/core/model.py"])


# ------------------------------------------------------------------- rendering
class CanonicalRenderTest(_StringAuthorityTest):
    """One sentence, three producers, byte for byte, read out of the source not retyped."""

    def test_the_three_voxel_producers_render_identical_bytes(self):
        spellings = sorted(set(literals_of("voxel")))
        self.assertEqual(len(spellings), 2, "expected the percent and the braced spelling")
        for node, lod, error in VOXEL_OPERANDS:
            rendered = {render(text, (node, lod, error)) for text in spellings}
            self.assertEqual(len(rendered), 1,
                             "the voxel producers disagree at (%d, %d, %r): %s"
                             % (node, lod, error, sorted(rendered)))
            self.assertEqual(rendered.pop(), MODEL.voxel_label(node, lod, error),
                             "the extracted text is not what the live producer prints")

    def test_the_mesh_producers_render_identical_bytes(self):
        spellings = sorted(set(literals_of("mesh")))
        self.assertEqual(len(spellings), 1, "the mesh sentence must hold one spelling")
        for node, tris in MESH_OPERANDS:
            rendered = {render(text, (node, tris)) for text in spellings}
            self.assertEqual(len(rendered), 1)
            self.assertEqual(rendered.pop(), MODEL.mesh_label(node, tris))

    def test_the_two_spellings_of_the_voxel_sentence_are_the_same_sentence(self):
        forms = {}
        for kind, _rel, _line, text in label_literals():
            forms.setdefault(kind, set()).add(canonical(text))
        self.assertEqual(forms["voxel"], {VOXEL_CANONICAL},
                         "the canonical voxel form moved: %s" % (forms,))
        self.assertEqual(forms["mesh"], {MESH_CANONICAL},
                         "the canonical mesh form moved: %s" % (forms,))

    def test_the_degraded_reader_still_agrees_with_the_core(self):
        core = literals_of("voxel", "atreeviewer/core/model.py")[0]
        fallback = literals_of("voxel", "atreeviewer/cli/_fallback.py")[0]
        facade = literals_of("voxel", "atreeviewer/ui/facade.py")[0]
        self.assertEqual(core, fallback,
                         "the degraded reader and the core label are one frozen text")
        self.assertEqual(canonical(core), canonical(facade))
        self.assertNotEqual(core, facade, "the facade keeps its own spelling style")

    def test_each_producer_literal_is_a_string_dev2_froze(self):
        copy = freeze_document()["copy"]
        for _kind, rel, _line, text in label_literals():
            self.assertIn(text, copy[rel], "%s is not in the outward copy for %s" % (text, rel))

    def test_the_outward_copy_still_sums_to_the_frozen_point(self):
        doc = freeze_document()
        copy = {rel: list(bodies) for rel, bodies in doc["copy"].items()}
        self.assertEqual(tree_fingerprint(copy), doc["fingerprint"])
        self.assertEqual(doc["fingerprint"], FROZEN_FINGERPRINT,
                         "the outward copy freeze moved off its frozen point")
        self.assertEqual(sum(len(body) for bodies in copy.values() for body in bodies),
                         doc["characters"])
        self.assertEqual(sum(len(bodies) for bodies in copy.values()), doc["strings"])


# ------------------------------------------------------------------- patterns
class LabelPatternAuthorityTest(_StringAuthorityTest):
    """LABEL_PATTERNS is the shape authority; a near miss must not pass it."""

    def test_live_labels_match_the_patterns(self):
        for node, lod, error in VOXEL_OPERANDS:
            text = MODEL.voxel_label(node, lod, error)
            self.assertRegex(text, VOXEL_PATTERN)
            self.assertNotIn("\n", text)
            self.assertNotIn("\r", text)
            text.encode("ascii")
        for node, tris in MESH_OPERANDS:
            self.assertRegex(MODEL.mesh_label(node, tris), MESH_PATTERN)

    def test_the_number_is_not_width_limited(self):
        self.assertRegex(MODEL.voxel_label(3, 12345, 0.5), VOXEL_PATTERN)
        self.assertRegex(MODEL.voxel_label(3, 0, 1e7), VOXEL_PATTERN)
        self.assertIn("(10000000.0000)", MODEL.voxel_label(3, 0, 1e7))

    def test_the_pattern_is_padding_tolerant_by_construction(self):
        # Recorded so no gate reads the pattern as a statement about the producer's formatting:
        # a zero padded index passes it, even though the product cannot print one.
        self.assertRegex("node 03 voxel LOD 3 (0.5000)", VOXEL_PATTERN)
        self.assertNotEqual(MODEL.voxel_label(3, 3, 0.5), "node 03 voxel LOD 3 (0.5000)")

    def test_near_miss_texts_are_rejected(self):
        rejected = (
            "node 3 voxel LOD 3 (0.5)",        # two decimals
            "node 3 voxel LOD 3 (0.50000)",    # five decimals
            "node 3 voxel lod 3 (0.5000)",     # case
            "node 3 voxel LOD0 (0.5000)",      # lost separator
            "node3 voxel LOD 3 (0.5000)",      # lost space
            "node 3 voxel LOD 3 (0.5000) ",    # trailing space
            "node 3 voxel LOD 3 0.5000",       # lost parens
            "node -1 voxel LOD 3 (0.5000)",    # a negative node cannot be a row
            "node 3 mesh (42 tris)",           # the other sentence
            "",
        )
        for text in rejected:
            with self.subTest(text=text):
                self.assertIsNone(VOXEL_PATTERN.match(text), "%r must not match" % text)

    def test_the_mesh_pattern_rejects_a_lod_number(self):
        for text in ("node 3 mesh (42 tris) LOD 0", "node 3 voxel mesh (42 tris)",
                     "node 3 mesh (42.0 tris)", "node 3 mesh (42 Tris)"):
            with self.subTest(text=text):
                self.assertIsNone(MESH_PATTERN.match(text))

    def test_the_bound_is_a_measurement_not_a_guarantee(self):
        # The product is not length limited, so a freeze gate may not read the asset bound as a
        # maximum: 30 bytes is the longest label the four shipped bakes really print, and tier A
        # reaches it on its four digit node indices.
        self.assertEqual(len(MODEL.voxel_label(1023, 7, 0.53125).encode("utf-8")),
                         LABEL_BYTE_BOUND_ON_SHIPPED_BAKES)
        self.assertEqual(len(MODEL.voxel_label(101, 7, 0.53125).encode("utf-8")), 29)
        wide = MODEL.voxel_label(2 ** 31 - 1, 12345, 123456.75)
        self.assertGreater(len(wide.encode("utf-8")), LABEL_BYTE_BOUND_ON_SHIPPED_BAKES)
        self.assertRegex(wide, VOXEL_PATTERN)


# ------------------------------------------------------------------ vocabulary
class VocabularyAuthorityTest(_StringAuthorityTest):
    """Four words carry the outward kind and space vocabulary, and no fifth is reachable."""

    def test_the_vocabulary_words_are_the_recorded_ones(self):
        self.assertEqual((MODEL.SPACE_LOCAL, MODEL.SPACE_ASSEMBLY), ("local", "assembly"))
        self.assertEqual((MODEL.KIND_MESH, MODEL.KIND_VOXEL), ("mesh", "voxel"))
        self.assertEqual(MODEL.REP_KIND_NAMES, {0: None, 1: "voxel", 2: "mesh"})

    def test_the_kind_words_are_the_words_the_labels_spell(self):
        self.assertIn(MODEL.KIND_VOXEL, literals_of("voxel", "atreeviewer/core/model.py")[0])
        self.assertIn(MODEL.KIND_MESH, literals_of("mesh", "atreeviewer/core/model.py")[0])

    def test_an_unreferenced_row_refuses_instead_of_naming_a_third_space(self):
        index = ladder([0.25], with_mesh=False, extra_rows=1)
        self.assertIn(index.space_name(0), (MODEL.SPACE_LOCAL, MODEL.SPACE_ASSEMBLY))
        with self.assertRaises(AtreeFormatError) as caught:
            index.space_name(1)  # in range, but no node references it
        self.assertIn("is not referenced by any node, so its space is unknown",
                      str(caught.exception))
        self.assertEqual(sorted((MODEL.SPACE_LOCAL, MODEL.SPACE_ASSEMBLY)),
                         ["assembly", "local"])

    def test_an_out_of_range_index_reports_the_range_sentence(self):
        index = ladder([0.25], with_mesh=False, extra_rows=1)
        with self.assertRaises(AtreeFormatError) as caught:
            index.space_name(9)
        self.assertEqual(str(caught.exception), "representation index 9 out of range 0..1")

    def test_the_projection_answers_kind_names_only_from_the_table(self):
        projection = HierarchyProjection(leaf_node(2), np.zeros(2, dtype=C.REPRESENTATION_DTYPE),
                                         np.asarray([0, 1], dtype=np.uint32))
        names = [projection.rep_kind_name(row) for row in (0, 1)]
        self.assertEqual(names, [MODEL.KIND_VOXEL, MODEL.KIND_VOXEL])
        self.assertTrue(set(names) <= set(MODEL.REP_KIND_NAMES.values()))


# ---------------------------------------------------------------------- item 2
class LodMeaningScopeTest(_StringAuthorityTest):
    """"LOD 0 is the finest" holds inside the voxel rows; the mesh row defeats the rest."""

    def test_inside_the_voxel_rows_lod_zero_is_the_least_error(self):
        rows = ladder_rows([0.05, 0.25, 0.5])
        voxel = [row for row in rows if row.kind == MODEL.KIND_VOXEL]
        self.assertEqual([row.label for row in voxel],
                         ["node 0 voxel LOD 0 (0.0500)",
                          "node 0 voxel LOD 1 (0.2500)",
                          "node 0 voxel LOD 2 (0.5000)"])
        self.assertEqual([lod_number(row.label) for row in voxel], [0, 1, 2])
        self.assertIs(min(voxel, key=lambda row: row.lod_error), voxel[0])

    def test_across_the_whole_ladder_the_mesh_row_is_the_least_error(self):
        rows = ladder_rows([0.05, 0.25, 0.5])
        self.assertEqual(rows[-1].kind, MODEL.KIND_MESH)
        self.assertEqual(rows[-1].lod_error, 0.0)
        self.assertIs(min(rows, key=lambda row: row.lod_error), rows[-1])
        self.assertIsNot(min(rows, key=lambda row: row.lod_error), rows[0])
        # An unscoped statement of the rule is therefore false on a legal tree, which is why the
        # mesh label carries no LOD number and no error field of its own.
        self.assertIsNone(VOXEL_PATTERN.match(rows[-1].label))
        self.assertRegex(rows[-1].label, MESH_PATTERN)

    def test_the_lod_number_is_a_stored_position_not_an_error_rank(self):
        # A span that runs down and back up is still numbered 0, 1, 2 in stored order, so the
        # number never claims an ordering the file did not keep.
        rows = ladder_rows([0.25, 0.05, 0.5])
        numbers = [lod_number(row.label) for row in rows if row.kind == MODEL.KIND_VOXEL]
        self.assertEqual(numbers, [0, 1, 2])
        self.assertEqual([round(row.lod_error, 4) for row in rows[:3]], [0.25, 0.05, 0.5])
        errors = [row.lod_error for row in rows if row.kind == MODEL.KIND_VOXEL]
        self.assertNotEqual(errors.index(min(errors)), numbers.index(min(numbers)))

    def test_the_number_separates_rows_whose_error_text_is_identical(self):
        rows = [row for row in ladder_rows([0.25, 0.25]) if row.kind == MODEL.KIND_VOXEL]
        fields = [re.search(r"\(\d+\.\d{4}\)", row.label).group(0) for row in rows]
        self.assertEqual(fields[0], fields[1], "the tie has to be present for this case")
        self.assertEqual(len({row.label for row in rows}), 2,
                         "the LOD number is load bearing: %s" % ([row.label for row in rows],))
        deep = ladder_rows([0.25, 0.25, 0.25])
        self.assertEqual(len({row.label for row in deep}), len(deep))

    def test_a_reversed_span_still_prints_lod_zero_first(self):
        # The direction claim lives in the container gate, not in the sentence: a file that
        # skipped the gate would still print LOD 0 for its coarsest row.
        rows = ladder_rows([0.5, 0.25, 0.05])
        self.assertEqual(rows[0].label, "node 0 voxel LOD 0 (0.5000)")
        self.assertEqual(rows[-2].label, "node 0 voxel LOD 2 (0.0500)")
        self.assertEqual(rows[-1].kind, MODEL.KIND_MESH)

    def test_the_single_level_corner(self):
        rows = ladder_rows([0.0])
        self.assertEqual(rows[0].label, "node 0 voxel LOD 0 (0.0000)")
        self.assertEqual([row.kind for row in rows], [MODEL.KIND_VOXEL, MODEL.KIND_MESH])

    def test_a_voxel_only_ladder_has_no_mesh_row_to_confuse_the_rule(self):
        rows = ladder_rows([0.05, 0.25], with_mesh=False)
        self.assertEqual([row.kind for row in rows], [MODEL.KIND_VOXEL, MODEL.KIND_VOXEL])
        self.assertIs(min(rows, key=lambda row: row.lod_error), rows[0])

    def test_the_error_field_is_the_stored_float_not_the_input(self):
        # 0.05 is not representable, and the label shows the fixed four digit rounding of the
        # stored float32, which is the only reason a tie is possible at all.
        rows = ladder_rows([0.05])
        self.assertNotEqual(rows[0].lod_error, 0.05)
        self.assertEqual(rows[0].label, "node 0 voxel LOD 0 (0.0500)")
        self.assertEqual(VOXEL_PATTERN.match(rows[0].label).group(0), rows[0].label)


# ---------------------------------------------------------------------- item 3
class EmptyProjectionRangeSentenceTest(_StringAuthorityTest):
    """The ``_check_row`` sentence: pinned by dev6; here measured against its own claim."""

    SENTENCE = "row %d out of range 0..%d"

    def test_the_sentence_promises_a_range_the_empty_projection_does_not_have(self):
        projection = HierarchyProjection(leaf_node(0), np.zeros(1, dtype=C.REPRESENTATION_DTYPE))
        self.assertEqual(projection.row_count, 0)
        self.assertEqual(self._refusal(projection, 3), "row 3 out of range 0..0")
        # The promise of "0..0" is that row 0 exists. It does not, so the bound names a row the
        # projection cannot serve, and the refusal of the very row it names reads the same.
        self.assertIsNone(self._try(projection, 0))
        self.assertEqual(self._refusal(projection, 0), "row 0 out of range 0..0")

    def test_the_sentence_is_truthful_once_a_row_exists(self):
        projection = HierarchyProjection(leaf_node(3), np.zeros(3, dtype=C.REPRESENTATION_DTYPE),
                                         np.asarray([0, 1, 2], dtype=np.uint32))
        self.assertEqual(projection.row_count, 3)
        self.assertEqual(self._refusal(projection, 5), "row 5 out of range 0..2")
        for row in (0, 1, 2):
            self.assertEqual(self._try(projection, row), row,
                             "the sentence called row %d admissible and it is not" % row)
        self.assertEqual(self._refusal(projection, -1), "row -1 out of range 0..2")

    def test_the_reword_candidates_and_the_arity_each_one_needs(self):
        self.assertEqual(render(self.SENTENCE, (3, 0)), "row 3 out of range 0..0")
        for text in ROW_REWORD_CANDIDATES:
            operands = tuple(range(3, 3 + text.count("%d")))
            with self.subTest(text=text):
                rendered = render(text, operands)
                self.assertNotIn("\n", rendered)
                self.assertNotIn("\r", rendered)
                rendered.encode("ascii")
                self.assertGreaterEqual(len(rendered), len("row 3 out of range 0..0"))
        # One candidate keeps the two operands of the current call site, so only that one is a
        # pure byte change; the three operand candidate reaches into the raise statement.
        self.assertEqual(sorted({text.count("%d") for text in ROW_REWORD_CANDIDATES}), [2, 3])
        self.assertEqual(ROW_REWORD_CANDIDATES[0].count("%d"), 2)

    def test_every_public_row_argument_answers_the_same_sentence(self):
        projection = HierarchyProjection(leaf_node(0), np.zeros(1, dtype=C.REPRESENTATION_DTYPE))
        for name in ("subtree_rows", "children", "ancestors", "rep_kind_name"):
            with self.subTest(name=name):
                with self.assertRaises(AtreeFormatError) as caught:
                    getattr(projection, name)(3)
                self.assertEqual(str(caught.exception), "row 3 out of range 0..0")

    def test_the_sentence_is_inside_the_outward_copy(self):
        self.assertIn(self.SENTENCE, freeze_document()["copy"]["atreeviewer/core/model.py"])

    def test_the_product_already_prints_an_empty_range_unclamped_elsewhere(self):
        # "0..-1" is not a new spelling this round would introduce: every sibling range refusal
        # passes ``count - 1`` without a clamp, so an empty table already reads "0..-1" today.
        # model.py:_check_row is the only one of the five that clamps, which is the whole defect.
        index = ladder([], with_mesh=False, extra_rows=1)
        self.assertEqual(index.representation_count, 1)
        self.assertEqual(self._space_refusal(index, 9), "representation index 9 out of range 0..0")
        empty_nodes = leaf_node(1)
        empty_nodes["voxel_index_count"][:] = 0
        empty = HierarchyIndex(empty_nodes, np.zeros(0, dtype=C.REPRESENTATION_DTYPE),
                               np.zeros(1, dtype=C.INSTANCE_DTYPE), np.zeros(0, dtype=np.uint32))
        self.assertEqual(empty.representation_count, 0)
        self.assertEqual(self._space_refusal(empty, 3),
                         "representation index 3 out of range 0..-1")

    def test_an_unclamped_bound_would_not_move_the_frozen_text(self):
        # The recommended candidate changes the argument, not the literal, so the outward copy is
        # byte for byte what dev2 froze: same template, same string count, same fingerprint.
        entries = freeze_document()["copy"]["atreeviewer/core/model.py"]
        self.assertEqual(entries.count(self.SENTENCE), 1)
        self.assertEqual(render(self.SENTENCE, (3, 0 - 1)), "row 3 out of range 0..-1")
        self.assertRegex("row 3 out of range 0..-1", re.compile(r"^row -?\d+ out of range 0\.\.-?\d+$"))

    def _space_refusal(self, index, row):
        # type: (HierarchyIndex, int) -> str
        try:
            index.space_name(row)
        except AtreeFormatError as error:
            return str(error)
        raise AssertionError("index %d was accepted by a table that must refuse it" % row)

    def _refusal(self, projection, row):
        # type: (HierarchyProjection, int) -> str
        try:
            projection._check_row(row)
        except AtreeFormatError as error:
            return str(error)
        raise AssertionError("row %d was accepted by a projection that must refuse it" % row)

    def _try(self, projection, row):
        # type: (HierarchyProjection, int) -> object
        try:
            return projection._check_row(row)
        except AtreeFormatError:
            return None


# ---------------------------------------------------------------------- item 4
class NegativeEntryGuardSurfaceTest(_StringAuthorityTest):
    """The guard's outward half: the sentence, its single producer, and what a file cannot do."""

    SENTENCE = "voxel representation index array holds a negative entry"

    def test_signed_arrays_are_refused_by_that_sentence(self):
        for array in (np.asarray([-1], dtype=np.int64), np.asarray([-1], dtype=np.int8),
                      np.asarray([-1], dtype=np.int32), np.asarray([-1.0], dtype=np.float64),
                      [-1]):
            with self.subTest(spelling=type(array).__name__):
                with self.assertRaises(AtreeFormatError) as caught:
                    HierarchyProjection(leaf_node(1),
                                        np.zeros(1, dtype=C.REPRESENTATION_DTYPE), array)
                self.assertEqual(str(caught.exception), self.SENTENCE)

    def test_an_unsigned_overflow_reports_a_different_sentence(self):
        with self.assertRaises(AtreeFormatError) as caught:
            HierarchyProjection(leaf_node(1), np.zeros(1, dtype=C.REPRESENTATION_DTYPE),
                                np.asarray([0xFFFFFFFF], dtype=np.uint32))
        self.assertIn("names representation", str(caught.exception))
        self.assertNotIn(self.SENTENCE, str(caught.exception))

    def test_the_container_columns_cannot_reach_the_guard(self):
        offset = np.dtype(C.NODE_DTYPE.fields["voxel_index_offset"][0])
        count = np.dtype(C.NODE_DTYPE.fields["voxel_index_count"][0])
        self.assertEqual(offset.kind, "u", "the voxel offset column stopped being unsigned: %s" % offset)
        self.assertEqual(count.kind, "u", "the voxel count column stopped being unsigned: %s" % count)
        span = np.asarray([0xFFFFFFFF], dtype=np.uint32).astype(np.int64)
        self.assertGreater(span.min(), 0, "an unsigned read cannot go negative")

    def test_the_guard_sentence_has_one_producer_and_is_frozen(self):
        self.assertEqual(literal_counts(self.SENTENCE), {"atreeviewer/core/model.py": 1})
        self.assertIn(self.SENTENCE, freeze_document()["copy"]["atreeviewer/core/model.py"])


# ------------------------------------------------------------------- the teeth
class RedGreenDemonstrationTest(_StringAuthorityTest):
    """Each pin shown able to fail on an in memory copy, without editing the product."""

    def test_label_case_drift_turns_the_inventory_pin_red(self):
        rows = self._mutate_core("voxel LOD %d (%.4f)", "voxel Lod %d (%.4f)")
        core = [text for _kind, rel, _line, text in rows if rel == "atreeviewer/core/model.py"]
        # The reworded sentence no longer matches the shape, so the census loses the producer: one
        # lost entry is the red, and the mesh half of the same file is untouched.
        self.assertEqual(core, [MESH_TEMPLATE], "the core census rows after the change: %s" % core)

    def test_precision_drift_turns_the_inventory_pin_red(self):
        self._mutate_core(VOXEL_TEMPLATE, "node %d voxel LOD %d (%.3f)")

    def test_a_spacing_change_survives_the_shape_and_breaks_the_canonical_pin(self):
        # This is the drift a shape filter cannot see: the line still matches, so only the
        # canonical form and the byte comparison notice the lost space.
        rows = self._mutate_core(VOXEL_TEMPLATE, "node %dvoxel LOD %d (%.4f)")
        forms = {canonical(text) for _kind, rel, _line, text in rows
                 if rel == "atreeviewer/core/model.py"}
        self.assertNotIn(VOXEL_CANONICAL, forms, "the canonical form survived: %s" % sorted(forms))
        node, lod, error = VOXEL_OPERANDS[0]
        mutated = [text for _k, rel, _l, text in rows
                   if rel == "atreeviewer/core/model.py" and canonical(text) != MESH_CANONICAL][0]
        self.assertNotEqual(render(mutated, (node, lod, error)), MODEL.voxel_label(node, lod, error))

    def test_operand_order_drift_turns_the_render_pin_red(self):
        # The template is unchanged here, so only the render comparison can see the swap: this is
        # the case a text equality pin alone would miss.
        source = read_product("atreeviewer/core/model.py")
        call = '"' + VOXEL_TEMPLATE + '" % (node, lod_index, lod_error)'
        self.assertIn(call, source, "the core label call site moved")
        swapped = source.replace(call, '"' + VOXEL_TEMPLATE + '" % (node, lod_error, lod_index)')
        template = [row[3] for row in scan_text("atreeviewer/core/model.py", swapped)
                    if row[0] == "voxel"][0]
        node, lod, error = VOXEL_OPERANDS[0]
        self.assertEqual(template, VOXEL_TEMPLATE, "the swap must not touch the template text")
        self.assertNotEqual(render(template, (node, error, lod)), MODEL.voxel_label(node, lod, error),
                            "the swap is invisible to the render pin")

    def test_removing_a_producer_turns_the_producer_count_pin_red(self):
        stripped = read_product("atreeviewer/cli/_fallback.py").replace(
            '"' + VOXEL_TEMPLATE + '"', '"no label"')
        rows = label_literals(replace=(("atreeviewer/cli/_fallback.py", stripped),))
        per_kind = {}
        for kind, _rel, _line, _text in rows:
            per_kind[kind] = per_kind.get(kind, 0) + 1
        self.assertEqual(per_kind.get("voxel", 0), 2,
                         "the census still counts three voxel producers after removal: %s" % per_kind)
        self.assertNotEqual(inventory(rows), sorted(EXPECTED_LABELS))

    def _mutate_core(self, old, new):
        source = read_product("atreeviewer/core/model.py")
        self.assertIn(old, source, "the mutation target is not in the product any more")
        mutated = source.replace(old, new)
        self.assertNotEqual(mutated, source)
        rows = label_literals(replace=(("atreeviewer/core/model.py", mutated),))
        self.assertNotEqual(inventory(rows), sorted(EXPECTED_LABELS),
                            "the inventory pin could not see %r -> %r" % (old, new))
        return rows


# --------------------------------------------------------------------- cost
class CostGuardTest(_StringAuthorityTest):
    """The quick tier is the reason this module loads no asset, so the cost is asserted.

    The allowance is wider than the 150 ms dev6 published for ``tests/test_refusal_surfaces.py``,
    and the reason is worth stating: this module's subject is the whole product tree, so its fixed
    cost is the AST parse of the files that really spell a label (model, _fallback, facade and
    container, about 100 ms together) instead of a bake plus two readers. dev6 bills its fixtures in
    ``setUpModule`` and keeps its case bodies at 150 ms; here the census is paid inside the case
    bodies, and the module still loads no asset and bakes nothing. Measured at the round 7 base over
    three runs: 92.5 to 198 ms for the cold census, 219.5 to 437 ms of case bodies, and 185 to 440 ms
    of suite wall clock inside ``tests/selftest.py --quick`` against dev6's 59 to 94 ms for 26 cases.
    The spread is the machine, not the module: the tier that measured 185 ms started under a 1.64x load
    witness and the one that measured 440 ms ran while other members were working.
    """

    ALLOWANCE_MS = 600.0
    COLD_CENSUS_MS = 400.0

    def test_the_census_found_something_before_the_cost_is_meaningful(self):
        self.assertTrue(label_literals(), "the census is empty, so no cost figure means anything")

    def test_the_cold_census_stays_inside_the_allowance(self):
        self.assertGreater(_COLD_CENSUS_MS[0], 0.0, "the census never ran")
        self.assertLess(_COLD_CENSUS_MS[0], self.COLD_CENSUS_MS,
                        "a cold census cost %.1f ms" % _COLD_CENSUS_MS[0])

    def test_a_mutated_census_is_cheap(self):
        start = time.perf_counter()
        self._mutate_core(VOXEL_TEMPLATE, "node %d voxel LOD %d (%.2f)")
        self.assertLess((time.perf_counter() - start) * 1000.0, 120.0)

    def _mutate_core(self, old, new):
        source = read_product("atreeviewer/core/model.py")
        return label_literals(replace=(("atreeviewer/core/model.py", source.replace(old, new)),))


def tearDownModule():
    stream = sys.stdout
    stream.write(os.linesep)
    stream.write("tests/test_model_strings.py measured cost" + os.linesep)
    stream.write("    %-48s %7.1f ms" % ("case bodies, summed (the tier pays this)",
                                          _WORK[0] * 1000.0) + os.linesep)
    stream.write("    %-48s %7.1f ms" % ("cold label census (inside the first case)",
                                          _COLD_CENSUS_MS[0]) + os.linesep)
    stream.write("    %-48s %7d entries" % ("label census", len(label_literals())) + os.linesep)
    stream.write("    quick tier allowance for this file: %.1f ms" % CostGuardTest.ALLOWANCE_MS
                 + os.linesep)
    if _WORK[0] * 1000.0 >= CostGuardTest.ALLOWANCE_MS:
        stream.write("    BUDGET EXCEEDED: case bodies are %.1f ms over the allowance"
                     % (_WORK[0] * 1000.0 - CostGuardTest.ALLOWANCE_MS) + os.linesep)
    stream.flush()


if __name__ == "__main__":
    unittest.main(verbosity=2)
