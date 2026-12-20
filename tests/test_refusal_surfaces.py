"""Refusal surfaces: three audit findings turned into executable constraints (owner: dev6).

Run directly, no pytest needed::

    python tests/test_refusal_surfaces.py

v4 round 6 task S6-B1 takes three findings of dev1's round 5 audit and makes them
properties of the tree instead of properties of a review note. Nothing here changes a
shipped sentence: every assertion reads the text the product already produces, so dev2's
outward copy freeze stays exactly at its frozen point while the coverage of it moves from
claimed to measured.

Item 1, the negative entry guard (``atreeviewer/core/model.py:_voxel_flat``)
    Disposition taken: REACHABLE, the guard stays, and it is now covered. The audit is
    correct that no asset can reach it -- the column is an unsigned read in both readers,
    so the ``astype(np.int64)`` cast cannot go negative. It is not dead code: the same
    array is an argument of the public ``HierarchyProjection`` constructor, and a caller
    who hands it a signed array, or an unsigned array wider than the container's, gets
    this sentence instead of the nonsense one the next stage would print. Both halves are
    asserted: ``NegativeVoxelEntryGuardTest`` drives the constructor with hand built
    arrays and pins the bytes; ``VoxelIndexColumnUnsignedTest`` states why a file cannot.

Item 2, the row range sentence on an empty projection (``model.py:_check_row``)
    The refusal is right and the text is misleading: ``max(0, row_count - 1)`` prints a
    bound of ``0`` when there is no row ``0``, so an empty projection says "row 3 out of
    range 0..0". The wording sits inside the outward copy freeze, so it is pinned as it
    is and the fix-or-accept call is written up in ``docs/review/w6_refusal_surfaces.md``
    for the leader. ``EmptyProjectionRowRangeTest`` is the pin.

Item 3, three producers of one LOD label sentence
    ``model.voxel_label``, the CLI degraded reader and the UI fake controller each spell
    the same label. ``LodLabelLockstepTest`` reads the template out of the live source of
    each producer (not a copy of the constant), requires all three to render one sentinel
    identically, requires each one to still be the string dev2 froze, and requires the
    three real callables to answer byte for byte the same for the same node. Sensitivity
    probes inside the same class assert that the comparison rejects a perturbed variant,
    so the pin is shown to be able to fail without editing the product.

Cost policy: contract 10.8 bills the delivered tier 50 s, so this module measures itself.
``CostGuardTest`` replays the whole cost of the module once and fails if that replay
reaches 150 ms; ``tearDownModule`` then prints the sum of the case bodies, which is what
the tier pays, separately from the cold import cost and from the wall clock the harness
spends between the two. The shipped assets stay closed: every array here is hand built or
comes from dev4's small synthetic writer.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import json
import os
import re
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
FIXTURES_DIR = ROOT / "tests" / "fixtures"
if str(FIXTURES_DIR) not in sys.path:
    sys.path.insert(0, str(FIXTURES_DIR))

_IMPORT_T0 = time.perf_counter()

import numpy as np  # noqa: E402

from atreeviewer.cli import _fallback as FB  # noqa: E402
from atreeviewer.core import container as C  # noqa: E402
from atreeviewer.core import model as MODEL  # noqa: E402
from atreeviewer.core.errors import AtreeFormatError  # noqa: E402
from atreeviewer.core.model import HierarchyProjection  # noqa: E402
from atreeviewer.core.resource import AtreeResource  # noqa: E402
from atreeviewer.ui import facade as FACADE  # noqa: E402
from atreeviewer.ui.facade import FakeController  # noqa: E402

from tests.fixtures import synth_assets as SA  # noqa: E402

_IMPORT_SECONDS = time.perf_counter() - _IMPORT_T0

#: What :mod:`atreeviewer.core.container` promises for the column the guard reads.
VOXEL_INDEX_ARRAY = "voxel_representation_indices"

#: The label text every producer must agree on, used only to *find* the template in the
#: live source. It is deliberately a fragment: the pin compares whole templates rendered
#: with sentinels, so no sentence is restated here as an authority.
LABEL_NEEDLE = "voxel LOD"

#: Distinct operands, so a producer that swaps two of them cannot pass. The error value is
#: an exact binary half so ``%.4f`` rounds it the same way in all three spellings.
SENTINELS: Tuple[int, int, float] = (101, 7, 0.53125)

#: The three shipped spellings are found in the live source, never restated here.
_PCT_SPEC = re.compile(r"%(?:[-+ #0]*\d*(?:\.\d+)?)[dfeEgG]")

_WORK_T0 = time.perf_counter()
_TIMINGS: List[Tuple[str, float]] = []
#: Summed test body time, which is what the tier actually pays for. A wall clock between
#: the module import and its teardown is not: under ``tests/selftest.py`` the suites run
#: one after another, so that span measures the harness, not this file (20.5 s of it in
#: the round 6 recording, against 45 ms of cases).
_CASE_SECONDS = [0.0]

_FIXTURE: Dict[str, Any] = {}


def _record(label: str, seconds: float) -> None:
    _TIMINGS.append((label, seconds))


# --------------------------------------------------------------------- helpers
def _source_tree(func: Any) -> ast.AST:
    """The live syntax tree of one callable, refusing quietly if it cannot be read."""
    try:
        source = inspect.getsource(func)
    except (OSError, TypeError) as error:  # pragma: no cover - only a frozen build could
        raise AssertionError("cannot read the live source of %r: %s" % (func, error))
    return ast.parse(textwrap.dedent(source))


def _string_literals(tree: ast.AST, needle: str) -> List[str]:
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and needle in node.value
    ]


def _resolve(module: Any, node: ast.AST) -> Any:
    """Follow a ``name`` or ``name.attr.attr`` call target through module namespaces."""
    if isinstance(node, ast.Name):
        return getattr(module, node.id, None)
    if isinstance(node, ast.Attribute) and isinstance(node.value, (ast.Name, ast.Attribute)):
        base = _resolve(module, node.value)
        return getattr(base, node.attr, None) if base is not None else None
    return None


def shared_template(site: str, func: Any, needle: str = LABEL_NEEDLE,
                    _seen: Tuple[int, ...] = (), _depth: int = 0) -> Tuple[str, str]:
    """The one label template a producer renders, read out of its own live source.

    A producer may hold the literal itself or delegate to one that does -- delegating is
    the shape the lockstep wants, so it is followed, but only into a callable that is
    reachable from a live name and only once per function. Anything else is a failure: a
    site that neither spells the label nor reaches a site that spells it has stopped using
    the shared template, which is exactly what this module exists to catch.
    """
    if id(func) in _seen:
        raise AssertionError("%s reaches the label through a cycle" % site)
    seen = _seen + (id(func),)
    module = sys.modules.get(getattr(func, "__module__", ""), None)
    tree = _source_tree(func)
    found = _string_literals(tree, needle)
    if len(found) == 1:
        return found[0], "%s (%s:%d)" % (site, getattr(module, "__name__", "?"),
                                         func.__code__.co_firstlineno)
    if len(found) > 1:
        raise AssertionError(
            "%s spells the label %d times in one function, the lockstep cannot tell them apart"
            % (site, len(found))
        )
    if _depth >= 3:
        raise AssertionError("%s neither renders the label nor reaches a producer that does" % site)
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            names.append(node.func)
    reached = []
    for call in names:
        target = _resolve(module, call) if module is not None else None
        if not callable(target) or id(target) in seen:
            continue
        try:
            reached.append(shared_template(site, target, needle, seen, _depth + 1))
        except AssertionError:
            continue
    distinct = sorted({template for template, _origin in reached})
    if len(distinct) == 1:
        return reached[0]
    raise AssertionError(
        "%s no longer uses a single shared label template (found %d distinct)"
        % (site, len(distinct))
    )


def render_template(template: str, operands: Sequence[Any] = SENTINELS) -> str:
    """Render one extracted template with the sentinels, in whichever spelling it uses.

    A template that mixes ``%`` and braces, or uses neither, is a shape change the pin has
    to see rather than work around, so it refuses instead of guessing.
    """
    percent = bool(_PCT_SPEC.search(template))
    braced = "{" in template
    if percent == braced:
        raise AssertionError(
            "label template %r is neither a %%-format nor a {}-format, the pin cannot render it"
            % (template,)
        )
    try:
        return (template % tuple(operands)) if percent else template.format(*operands)
    except Exception as error:  # pragma: no cover - wrong arity is itself the finding
        raise AssertionError(
            "label template %r does not take the three label operands in order: %s"
            % (template, error)
        )


def frozen_copy(relative: str) -> List[str]:
    """The outward copy dev2 froze for one product file (``tools/outward_freeze.json``).

    Read as data, never as an import: contract 7 keeps ``tools/**`` out of both the product
    and the self test path. The file is the authority for what the shipped sentences are,
    so comparing a live template against it catches the drift that a three way comparison
    cannot -- all three producers moving together.
    """
    path = ROOT / "tools" / "outward_freeze.json"
    if not path.is_file():
        raise AssertionError("the outward copy baseline is missing at %s" % path)
    data = json.loads(path.read_text(encoding="ascii"))
    if data.get("format") != "atreeviewer-outward-freeze/1":
        raise AssertionError("unexpected outward copy baseline format %r" % (data.get("format"),))
    copy = data.get("copy") or {}
    if relative not in copy:
        raise AssertionError("%s is not in the outward copy baseline" % relative)
    return list(copy[relative])


def leaf_tree(count: int = 1) -> Tuple[np.ndarray, np.ndarray]:
    """A hand built node table of ``count`` leaves plus a two row representation table.

    Shape only: the projection has to survive parent, depth, row and count derivation
    before it ever reads the voxel column, so the tree has to be a legal one.
    """
    nodes = np.zeros(count, dtype=C.NODE_DTYPE)
    nodes["child0"][:] = C.K_INVALID_INDEX
    nodes["child1"][:] = C.K_INVALID_INDEX
    nodes["mesh_representation_index"][:] = C.K_INVALID_INDEX
    nodes["instance_index"][:] = 0
    nodes["voxel_index_offset"][:] = 0
    nodes["voxel_index_count"][:] = 1
    representations = np.zeros(max(count, 1), dtype=C.REPRESENTATION_DTYPE)
    return nodes, representations


# ------------------------------------------------------------------ fixtures
def setUpModule() -> None:
    start = time.perf_counter()
    holder = tempfile.TemporaryDirectory(prefix="atreeviewer_refusal_")
    _FIXTURE["holder"] = holder
    path = os.path.join(holder.name, "refusal_default.atree")
    _FIXTURE["path"] = path
    _FIXTURE["facade"] = FakeController(node_count=9)
    # The default synthetic asset is baked by tests/fixtures/synth_assets.py, which the
    # fixture lane is porting to format 5 right now. Until that writer emits format 5, the
    # bake below is a format 4 file and the merged reader refuses it. The hand built cases
    # in this module never touch it, so the module still loads; only the cases that read the
    # loaded asset stop with a named BLOCKED skip (contract 9.4: keep the assertion, skip the
    # debt, do not loosen it). When the v5 writer lands the bake reads and no case skips.
    try:
        _FIXTURE["manifest"] = SA.write_default_asset(path)
        _FIXTURE["resource"] = AtreeResource.load(path)
        _FIXTURE["fallback"] = FB.FallbackResource(path)
    except AtreeFormatError as error:
        _FIXTURE["blocked"] = str(error)
    _record("fixtures (bake, both readers, the fake controller)", time.perf_counter() - start)


def _loaded_resource(test):
    # type: (Any) -> Any
    """The baked resource, or a BLOCKED skip while the fixture writer still emits format 4."""
    resource = _FIXTURE.get("resource")
    if resource is None:
        test.skipTest(
            "BLOCKED(owner dev4, tests/fixtures/synth_assets v5 writer): %s"
            % _FIXTURE.get("blocked", "no readable default synthetic asset")
        )
    return resource


def _loaded_fallback(test):
    # type: (Any) -> Any
    """The degraded reader over the same bake, or the same BLOCKED skip."""
    fallback = _FIXTURE.get("fallback")
    if fallback is None:
        test.skipTest(
            "BLOCKED(owner dev4, tests/fixtures/synth_assets v5 writer): %s"
            % _FIXTURE.get("blocked", "no readable default synthetic asset")
        )
    return fallback


def tearDownModule() -> None:
    holder = _FIXTURE.pop("holder", None)
    if holder is not None:
        holder.cleanup()
    cases = _CASE_SECONDS[0]
    elapsed = time.perf_counter() - _WORK_T0
    sys.stdout.write(os.linesep)
    sys.stdout.write("tests/test_refusal_surfaces.py measured cost" + os.linesep)
    for label, seconds in _TIMINGS:
        sys.stdout.write("    %-52s %7.1f ms" % (label, seconds * 1000.0) + os.linesep)
    sys.stdout.write("    %-52s %7.1f ms" % ("case bodies, summed (the tier pays this)",
                                             cases * 1000.0) + os.linesep)
    sys.stdout.write("    %-52s %7.1f ms" % ("module imports (cold on this interpreter)",
                                             _IMPORT_SECONDS * 1000.0) + os.linesep)
    sys.stdout.write("    %-52s %7.1f ms" % ("wall clock import to teardown (harness, not cost)",
                                             elapsed * 1000.0) + os.linesep)
    sys.stdout.write("    quick tier allowance for this file: 150.0 ms of case work" + os.linesep)
    if cases * 1000.0 >= 150.0:
        sys.stdout.write("    BUDGET EXCEEDED: case bodies are %.1f ms over the allowance"
                         % (cases * 1000.0 - 150.0) + os.linesep)
    sys.stdout.flush()


class _RefusalSurfaceTest(unittest.TestCase):
    """Shared assertion for the two text rules a refusal sentence has to keep."""

    def setUp(self) -> None:
        self._body_t0 = time.perf_counter()

    def tearDown(self) -> None:
        _CASE_SECONDS[0] += time.perf_counter() - self._body_t0

    def assertSingleLineAscii(self, text: str, what: str) -> None:
        self.assertNotIn("\n", text, "%s must stay one line" % what)
        self.assertNotIn("\r", text, "%s must stay one line" % what)
        text.encode("ascii")  # the same rule tools/check_ascii.py applies to files
        self.assertTrue(text, "%s must not be empty" % what)


# --------------------------------------------------------------------- item 1
class NegativeVoxelEntryGuardTest(_RefusalSurfaceTest):
    """Item 1, the reachable half: a hand built array can still trip the guard."""

    SENTENCE = "voxel representation index array holds a negative entry"

    def test_signed_array_reaches_the_guard_through_the_constructor(self):
        nodes, representations = leaf_tree(1)
        with self.assertRaises(AtreeFormatError) as caught:
            HierarchyProjection(nodes, representations, np.asarray([-1], dtype=np.int64))
        self.assertEqual(str(caught.exception), self.SENTENCE)
        self.assertSingleLineAscii(str(caught.exception), "the negative entry refusal")

    def test_every_signed_spelling_reports_the_same_sentence(self):
        # int8, int16, int32 and a plain Python list all arrive as int64 negatives, and so
        # does a float array: the cast is what the guard looks at, not the declared dtype.
        cases = (
            ("int8", np.asarray([-1], dtype=np.int8)),
            ("int16", np.asarray([-1], dtype=np.int16)),
            ("int32", np.asarray([-1], dtype=np.int32)),
            ("int64", np.asarray([-1], dtype=np.int64)),
            ("float64", np.asarray([-1.0], dtype=np.float64)),
            ("list", [-1]),
            ("two rows", np.asarray([0, -3], dtype=np.int64)),
        )
        for label, array in cases:
            nodes, representations = leaf_tree(1)
            with self.subTest(array=label):
                with self.assertRaises(AtreeFormatError) as caught:
                    HierarchyProjection(nodes, representations, array)
                self.assertEqual(str(caught.exception), self.SENTENCE)

    def test_unsigned_overflow_reports_it_as_a_negative_entry(self):
        # The guard is not only about signed arrays. A column wider than uint32 can hold a
        # value the int64 cast wraps below zero, and the refusal names the sign because
        # that is what the reader can no longer use. This is the case the container cannot
        # produce (its column is uint32) but an in process caller can.
        nodes, representations = leaf_tree(1)
        with self.assertRaises(AtreeFormatError) as caught:
            HierarchyProjection(nodes, representations, np.asarray([2 ** 63], dtype=np.uint64))
        self.assertEqual(str(caught.exception), self.SENTENCE)

    def test_the_silence_this_guard_prevents_is_stated(self):
        # Deleting the refusal would not trade one error for another, it would trade it for
        # no error at all: the row arrays the projection derives are uint32, so a negative
        # entry wraps onto the invalid marker and the node reads back as owning no
        # representation. Recorded here so the guard cannot be "simplified" away as
        # unreachable, which is what the round 5 audit suspected it was.
        wrapped = np.asarray([-1], dtype=np.int64).astype(np.uint32)
        self.assertEqual(int(wrapped[0]), int(C.K_INVALID_INDEX))

    def test_the_range_check_still_speaks_first(self):
        # The order is fixed on purpose: a span that runs past the array is the more
        # actionable finding, so it keeps priority over the sign of an entry inside it.
        nodes, representations = leaf_tree(1)
        nodes["voxel_index_count"][:] = 2
        with self.assertRaises(AtreeFormatError) as caught:
            HierarchyProjection(nodes, representations, np.asarray([-1], dtype=np.int64))
        self.assertIn("is outside the voxel representation index array", str(caught.exception))
        self.assertNotEqual(str(caught.exception), self.SENTENCE)

    def test_an_in_range_signed_array_is_accepted(self):
        # The guard tests the cast, not the declared dtype: zero is zero in int64 too.
        nodes, representations = leaf_tree(1)
        projection = HierarchyProjection(nodes, representations, np.asarray([0], dtype=np.int64))
        self.assertEqual(projection.row_count, 1)

    def test_the_sentence_has_exactly_one_producer(self):
        # One site, so "the guard" is a single fact. If a second copy appears, the docstring
        # marking below has to name both, and this case says which file moved.
        tree = _source_tree(HierarchyProjection._voxel_flat)
        copies = _string_literals(tree, "holds a negative entry")
        self.assertEqual(len(copies), 1, "_voxel_flat should spell the refusal once")
        product = ROOT / "atreeviewer" / "core" / "model.py"
        text = product.read_text(encoding="ascii")
        self.assertEqual(text.count(self.SENTENCE), 1,
                         "the negative entry refusal should have one producer in model.py")


class VoxelIndexColumnUnsignedTest(_RefusalSurfaceTest):
    """Item 1, the unreachable half: no read path can hand the guard a negative entry."""

    def test_container_table_declares_the_column_unsigned(self):
        dtypes = C.array_dtypes()
        self.assertIn(VOXEL_INDEX_ARRAY, dtypes)
        dtype = np.dtype(dtypes[VOXEL_INDEX_ARRAY])
        self.assertEqual(dtype.kind, "u", "%s must stay an unsigned column" % VOXEL_INDEX_ARRAY)
        self.assertEqual(dtype.itemsize, 4)
        self.assertEqual(int(np.iinfo(dtype).min), 0)

    def test_loaded_column_cannot_contain_a_negative_cast(self):
        resource = _loaded_resource(self)
        column = resource.voxel_representation_indices
        self.assertEqual(column.dtype.kind, "u")
        cast = np.asarray(column).astype(np.int64)
        self.assertFalse(bool((cast < 0).any()),
                         "an unsigned read cannot cast negative, so the guard is unreachable "
                         "from a file")

    def test_degraded_reader_requests_the_same_unsigned_column(self):
        fallback = _loaded_fallback(self)
        column = fallback.voxel_representation_indices
        self.assertEqual(column.dtype.kind, "u")
        self.assertEqual(column.dtype.itemsize, 4)
        self.assertFalse(bool((column.astype(np.int64) < 0).any()))

    def test_projection_of_the_read_column_never_refuses_on_sign(self):
        # The end to end form of the same claim: build the projection from what the reader
        # actually produced and require that it builds.
        resource = _loaded_resource(self)
        projection = HierarchyProjection(resource.nodes, resource.representation_rows,
                                         resource.voxel_representation_indices)
        self.assertEqual(projection.row_count, len(resource.nodes))


# --------------------------------------------------------------------- item 2
class EmptyProjectionRowRangeTest(_RefusalSurfaceTest):
    """Item 2, pinned as it reads today. The wording is frozen; only the truth of it moves."""

    def test_empty_projection_names_a_range_it_does_not_have(self):
        nodes, representations = leaf_tree(0)
        projection = HierarchyProjection(nodes, representations)
        self.assertEqual(projection.row_count, 0)
        for row in (0, 3):
            with self.subTest(row=row):
                with self.assertRaises(AtreeFormatError) as caught:
                    projection._check_row(row)
                self.assertEqual(str(caught.exception), "row %d out of range 0..0" % row)

    def test_rep_kind_name_reports_through_the_same_check(self):
        nodes, representations = leaf_tree(0)
        projection = HierarchyProjection(nodes, representations)
        with self.assertRaises(AtreeFormatError) as caught:
            projection.rep_kind_name(3)
        self.assertEqual(str(caught.exception), "row 3 out of range 0..0")
        self.assertSingleLineAscii(str(caught.exception), "the row range refusal")

    def test_a_non_empty_projection_states_a_range_that_exists(self):
        # The misleading half is only the empty case: with rows present, 0..row_count - 1 is
        # the inclusive admissible range and says so correctly.
        nodes, representations = leaf_tree(2)
        projection = HierarchyProjection(nodes, representations,
                                         np.asarray([0, 1], dtype=np.uint32))
        self.assertEqual(projection.row_count, 2)
        for row, want in ((-1, "row -1 out of range 0..1"), (2, "row 2 out of range 0..1")):
            with self.subTest(row=row):
                with self.assertRaises(AtreeFormatError) as caught:
                    projection._check_row(row)
                self.assertEqual(str(caught.exception), want)
        self.assertEqual(projection._check_row(1), 1)

    def test_the_row_range_sentence_has_one_producer_and_is_frozen(self):
        text = (ROOT / "atreeviewer" / "core" / "model.py").read_text(encoding="ascii")
        self.assertEqual(text.count("row %d out of range 0..%d"), 1)
        self.assertIn("row %d out of range 0..%d", frozen_copy("atreeviewer/core/model.py"))


# --------------------------------------------------------------------- item 3
class LodLabelLockstepTest(_RefusalSurfaceTest):
    """Item 3: one label sentence, three producers, pinned against each other and the freeze."""

    SITES = (
        ("core model", "atreeviewer/core/model.py", lambda: MODEL.voxel_label),
        ("cli fallback", "atreeviewer/cli/_fallback.py",
         lambda: FB.FallbackResource.representations),
        ("ui facade fake", "atreeviewer/ui/facade.py", lambda: FakeController._voxel_reps),
    )

    def site_templates(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for site, _relative, live in self.SITES:
            template, _origin = shared_template(site, live())
            out[site] = template
        return out

    def test_each_producer_holds_one_label_template(self):
        templates = self.site_templates()
        self.assertEqual(sorted(templates), sorted(site for site, _r, _l in self.SITES))
        for site, template in sorted(templates.items()):
            self.assertIn(LABEL_NEEDLE, template, site)

    def test_the_three_templates_render_one_sentinel_identically(self):
        # Comparing live sources, not a copy of the constant: a fourth copy of the sentence
        # in this file would stay green while all three producers drifted together.
        templates = self.site_templates()
        rendered = dict((site, render_template(template)) for site, template in templates.items())
        distinct = sorted(set(rendered.values()))
        self.assertEqual(
            len(distinct), 1,
            "label producers disagree:" + os.linesep
            + os.linesep.join("    %s spells %r as %r" % (site, templates[site], rendered[site])
                              for site, _template in sorted(templates.items())),
        )

    def test_each_template_is_still_the_copy_dev2_froze(self):
        # The second axis: dev2's baseline pins each site on its own, so a change that moves
        # all three together still fails here even though the comparison above stays green.
        templates = self.site_templates()
        for site, relative, _live in self.SITES:
            template = templates[site]
            self.assertIn(
                template,
                frozen_copy(relative),
                "%s renders a label the outward copy baseline does not contain: %r" % (site, template),
            )

    def test_the_real_producers_answer_byte_for_byte_alike(self):
        # Beyond templates: the callables themselves, each reading its own tables, must agree
        # with the helper. Node and LOD index are never equal in these rows, so a swapped
        # operand pair shows up as a text difference instead of passing by symmetry.
        resource = _loaded_resource(self)
        fallback = _loaded_fallback(self)
        compared = 0
        for node in range(len(resource.nodes)):
            product = [dataclasses.asdict(row) for row in resource.representations(node)]
            degraded = list(fallback.representations(node))
            self.assertEqual(len(product), len(degraded), "node %d row count" % node)
            for position, (left, right) in enumerate(zip(product, degraded)):
                self.assertEqual(left["label"], right["label"],
                                 "node %d row %d: the shipped reader and the degraded reader "
                                 "label the same ladder differently" % (node, position))
                if left["kind"] == "voxel":
                    self.assertEqual(
                        left["label"],
                        MODEL.voxel_label(left["node"], position, left["lod_error"]),
                        "node %d row %d: a voxel label is not what the helper prints for the "
                        "same three operands" % (node, position),
                    )
                compared += 1
        self.assertGreaterEqual(compared, 4, "the label matrix compared too little to mean anything")

        fake = _FIXTURE["facade"]
        fake_rows = 0
        for node in (0, 1, 2, 5):
            for row in fake.representations(node):
                if row["kind"] != "voxel":
                    continue
                self.assertEqual(
                    row["label"],
                    MODEL.voxel_label(row["node"], row["lod_index"], row["lod_error"]),
                    "the fake controller labels node %d away from the helper" % row["node"],
                )
                fake_rows += 1
        self.assertGreaterEqual(fake_rows, 4, "the fake controller produced no ladder to compare")

    def test_the_mesh_label_pair_still_agrees(self):
        # The mesh sentence has two producers, not three, and they are in lockstep today. The
        # fake controller spells its own shorter mesh label; that divergence is recorded in
        # docs/review/w6_refusal_surfaces.md instead of being asserted away here.
        resource = _loaded_resource(self)
        fallback = _loaded_fallback(self)
        checked = 0
        for node in range(len(resource.nodes)):
            product = [dataclasses.asdict(row) for row in resource.representations(node)]
            degraded = list(fallback.representations(node))
            for left, right in zip(product, degraded):
                if left["kind"] != "mesh":
                    continue
                self.assertEqual(left["label"], right["label"],
                                 "node %d mesh label" % node)
                checked += 1
        self.assertGreaterEqual(checked, 1, "the synthetic asset carries no mesh row to compare")
        # The pair is pinned the same way the LOD triple is: read the live template out of the
        # product, then require that same live text in the frozen copy of both producers. A
        # copy of the sentence in this file would stay green while both sites drifted, which is
        # reviewer 2's objection, so the constant never appears here.
        template, _origin = shared_template("core model mesh", MODEL.mesh_label, needle="tris")
        self.assertIn(template, frozen_copy("atreeviewer/core/model.py"))
        self.assertIn(template, frozen_copy("atreeviewer/cli/_fallback.py"))

    # ---- sensitivity probes: the pin has to be able to fail (reviewer 2's rule).
    def test_the_comparison_rejects_a_wording_drift(self):
        templates = self.site_templates()
        anchor = templates["core model"]
        moved = anchor.replace(LABEL_NEEDLE, "voxel level 7")
        self.assertNotEqual(render_template(moved), render_template(anchor))

    def test_the_comparison_rejects_a_precision_drift(self):
        templates = self.site_templates()
        anchor = templates["core model"]
        self.assertIn(
            "%.4f",
            anchor,
            "the anchor template no longer prints four decimals, so this probe has nothing "
            "to move: the label precision moved in place, which is the finding the "
            "lockstep exists to see (docs/review/w6_refusal_surfaces.md)",
        )
        narrowed = anchor.replace("%.4f", "%.3f")
        self.assertNotEqual(render_template(narrowed), render_template(anchor))

    def test_the_comparison_rejects_swapped_operands(self):
        templates = self.site_templates()
        anchor = templates["core model"]
        swapped = render_template(anchor, (SENTINELS[1], SENTINELS[0], SENTINELS[2]))
        self.assertNotEqual(swapped, render_template(anchor))

    def test_the_extractor_refuses_a_site_that_stopped_using_the_template(self):
        def foreign(self, node, lod_index, lod_error):  # noqa: ANN001 - probe only
            return "node %d voxel LOD %d (%.4f) [proxy]" % (node, lod_index, lod_error)

        with self.assertRaises(AssertionError) as caught:
            shared_template("probe", foreign, needle="voxel ladder")
        self.assertIn("probe", str(caught.exception))

    def test_the_extractor_follows_a_producer_that_delegates(self):
        # The wanted end state is one helper and two callers. That refactor must not read as
        # a broken pin, so the extractor follows the call into the product.
        def delegating(self, node, lod_index, lod_error):  # noqa: ANN001 - probe only
            return MODEL.voxel_label(node, lod_index, lod_error)

        template, _origin = shared_template("probe", delegating)
        self.assertEqual(template, self.site_templates()["core model"])


class CostGuardTest(_RefusalSurfaceTest):
    """Contract 10.8: this module bills the delivered tier, so it measures itself.

    The probe replays the whole cost of the module rather than a slice of it -- one bake,
    both readers, the fake controller, the three source extractions, the renders and the
    baseline read -- because class order decides what a cumulative timer would have seen
    when it ran. ``tearDownModule`` prints the real split for the recorded tier.
    """

    ALLOWANCE_MS = 150.0

    def test_the_work_of_this_module_fits_the_allowance(self):
        start = time.perf_counter()
        holder = tempfile.TemporaryDirectory(prefix="atreeviewer_refusal_probe_")
        try:
            path = os.path.join(holder.name, "probe.atree")
            SA.write_default_asset(path)
            try:
                resource = AtreeResource.load(path)
            except AtreeFormatError as error:
                # The cost probe replays a real load, which the format 4 bake cannot give
                # until the fixture lane ships its v5 writer. Skip rather than time a stub.
                self.skipTest(
                    "BLOCKED(owner dev4, tests/fixtures/synth_assets v5 writer): %s" % error)
            fallback = FB.FallbackResource(path)
            fake = FakeController(node_count=9)
        finally:
            holder.cleanup()
        nodes, representations = leaf_tree(1)
        with self.assertRaises(AtreeFormatError):
            HierarchyProjection(nodes, representations, np.asarray([-1], dtype=np.int64))
        empty_nodes, empty_reps = leaf_tree(0)
        projection = HierarchyProjection(empty_nodes, empty_reps)
        with self.assertRaises(AtreeFormatError):
            projection._check_row(3)
        templates = {}
        for site, relative, live in LodLabelLockstepTest.SITES:
            templates[site] = shared_template(site, live())[0]
            self.assertTrue(frozen_copy(relative), "empty baseline rows for %s" % relative)
        self.assertEqual(len(templates), len(LodLabelLockstepTest.SITES))
        for template in templates.values():
            self.assertTrue(render_template(template), "a label rendered empty")
        for node in range(3):
            resource.representations(node)
            fallback.representations(node)
            fake.representations(node)
        cost_ms = (time.perf_counter() - start) * 1000.0
        _record("cost probe (bake, both readers, pin, renders, baseline)", cost_ms / 1000.0)
        self.assertLess(cost_ms, self.ALLOWANCE_MS,
                        "this module replayed once already exceeded its allowance")


if __name__ == "__main__":
    unittest.main(verbosity=2)
