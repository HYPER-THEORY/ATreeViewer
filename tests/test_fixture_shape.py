"""The shape law a synthetic bake has to keep (owner dev4, docs/review/w6_fixture_shape.md).

Run it as part of the suite::

    python tests/selftest.py --quiet

or on its own, which also prints the histogram table the review note quotes::

    python tests/test_fixture_shape.py --print

A shipped v4 bake splits every representation row's elements once per material. Read off the four
files, ``num_material_ranges`` (docs/FORMAT.md 5, the 12 byte ``PackedMaterialRange`` group named by
the 64 byte representation record at offsets 12 and 16) is 2 on every one of the 1236 / 842 / 637 /
165 rows, the two ``material_index`` values are always the ordered pair (0, 1), no range is empty,
and the ranges of a row tile that row's own elements with no gap. ``material_ranges`` is therefore
exactly twice ``representations`` in all four files: 2472 / 1684 / 1274 / 330.

The fixture did not do that. ``tests/fixtures/synth_assets.py`` cycled materials down a row, so a row
of one element collapsed onto a single range and a row of alternating materials split into three.
Measured before the change, in ``docs/review/w5_dev4_range_law.txt``::

    A real    rows=1236  hist={2: 1236}         sum(num)=2472  table=2472  contiguous=yes
    A replica rows=1236  hist={1: 1206, 2: 30}  sum(num)=1266  table=1266  contiguous=yes

so 97.6 per cent of the rows of the tier the parity and fault corpora are built on took a path no
shipped file ever takes. That matters because the reader branches on the range list: the element
range expansion in ``render.geometry``, the per element material column in ``core.model`` and the
material mask check in ``core.container`` are exercised only on a one range row by a fixture of that
shape, while a shipped asset always hands them two.

What this suite pins, in this order:

1. the range law itself, on the fixture's own bytes, measured through ``synth_atree.asset_tables``
   and not through the writer's plan, so a writer that believes it split and did not is caught;
2. that mesh rows and voxel rows are both covered, that a row's two ranges name distinct materials,
   and that the groups of consecutive rows are back to back in the table;
3. that the manifest states the same histogram the arrays do, and that ``write_bake_asset`` refuses
   to publish an asset that breaks the law -- the enforcement is a gate, not a comment;
4. that the two rulings the law must not disturb still hold on the same asset: a span stored fine to
   coarse, and a tie answered by the earliest stored row;
5. on the shipped assets, when they are checked out, that the replica built from
   ``bake_evidence_kwargs`` matches the real file on the range law row for row. The delivered tier
   rebuilds tier D only and says so; ``--full`` and ``python tests/test_fixture_shape.py --print``
   cover all four. Without the assets that half says so out loud and skips; it never substitutes a
   fixture number for a real one.

Round 7 adds a second law, the one on the node side of the same container (probe
``docs/review/w8_ladder_shape.py``). ``voxel_index_count`` (docs/FORMAT.md 4, offset 72 of the 76 byte
node record) is not two. Split by node kind, the shipped files say a leaf -- the node whose
``child0`` is the invalid index, docs/FORMAT.md:316 -- stores its archetype's whole ladder, and an
internal node stores exactly one proxy row::

    A real leaf n=1181  hist={5: 251, 6: 509, 7: 63, 8: 264, 9: 94}   branch hist={1: 1180}  indices=8888
    D real leaf n=146   hist={5: 101, 6: 45}                          branch hist={1: 145}   indices=920

The value 2 appears in no shipped histogram, and a replica of the shape the round 6 note described
would therefore be a shape no shipped bake has. That half of the suite is ``FixtureNodeShapeTest``:
the writer publishes ``bake_case["node_shape_law"]`` with both histograms measured from the rows it
wrote, the tests re-measure them from the file and refuse a mismatch, and ``write_bake_asset`` refuses
an asset whose leaf spans are not their archetype's ladder or whose branch spans are not its stated
level count. ``ShippedShapeParityTest.test_the_shipped_node_shape_and_its_replica_agree_by_kind``
then pins the four shipped histograms by name, so a ladder length that drifts fails instead of being
noticed only in a review document.

Nothing here writes outside ``cache/selftest``, and no shipped asset is opened for writing.
"""

from __future__ import annotations

import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _entry in (HERE, os.path.join(HERE, "fixtures")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import harness  # noqa: E402
import synth_assets as A  # noqa: E402
import synth_atree as S  # noqa: E402

#: The law, as a count and a tuple, so a failure message names both.
LAW = A.SHIPPED_RANGE_COUNT
TUPLE = (0, 1)

#: The node kind sentinel and the count the round 6 brief mistook for the law. A leaf is a node whose
#: ``child0`` holds the invalid index (docs/FORMAT.md:316), and 2 is what a shipped bake never stores.
INVALID = int(S.INVALID)
LADDER_TWO = 2
#: The node side of the law, read off the fixture when it names one and off the shipped measurement
#: when it does not. ``getattr`` keeps this module importable against a fixture that records nothing,
#: so the round 7 red run fails on the named assertions below -- which is the point of the record --
#: rather than on an attribute error at import. ``test_the_fixture_names_the_same_law`` is what ties
#: the two spellings together, and it is the first thing to fail if the fixture stops naming it.
BRANCH_LEVELS = getattr(A, "SHIPPED_BRANCH_LEVELS", 1)
LADDER_MIN = getattr(A, "SHIPPED_LADDER_MIN", 2)

#: The four shipped tiers, in the order the review note lists them.
TIERS = ("A", "B", "C", "D")

#: ``representations`` on the four shipped files, counted off the bytes by
#: ``docs/review/w5_dev4_range_law.txt`` and re-measured by the asset case below. They are here so the
#: printed table has a column to fail against on a machine that has no assets.
SHIPPED_ROWS = {"A": 1236, "B": 842, "C": 637, "D": 165}

#: ``voxel_index_count`` per node on the four shipped files, split by node kind and counted by
#: ``docs/review/w8_ladder_shape.py``. This is the ladder length, which is a different field from the
#: ``num_material_ranges`` the table above counts, and the two were confused in one round of review:
#: no shipped node stores 2, a leaf stores the ladder of its archetype and a branch node stores 1.
#: The totals 8888 / 5656 / 4039 / 920 are ``counts[voxel_representation_indices]``, which is the sum
#: of the two histograms below times their keys.
SHIPPED_NODE_SHAPE = {
    "A": (
        {5: 251, 6: 509, 7: 63, 8: 264, 9: 94},
        {1: 1180},
        8888,
    ),
    "B": (
        {5: 200, 6: 413, 7: 1, 8: 172, 9: 1},
        {1: 786},
        5656,
    ),
    "C": (
        {5: 286, 6: 332},
        {1: 617},
        4039,
    ),
    "D": (
        {5: 101, 6: 45},
        {1: 145},
        920,
    ),
}

_SKIP_ASSETS = os.environ.get("ATREEVIEWER_SKIP_ASSETS", "") == "1"
_FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"
_ASSETS = [t for t in TIERS if not _SKIP_ASSETS and harness.has_asset(t)]
#: Which tiers the parity class rebuilds. A four tier replica costs 5.6 s, which is not what a
#: default tier running under a shared 50 s guard should spend on a shape check, so the delivered
#: tier measures tier D -- the cheapest one that still carries a 165 row table -- and names the
#: rest. ``--full`` and ``--print`` both cover all four.
PARITY_TIERS = _ASSETS if (_FULL or not _ASSETS) else _ASSETS[-1:]
_ASSET_NOTE = (
    "NOT MEASURED: the shipped assets were not read, so the replica-vs-real half of this suite did "
    "not run (looked under %s; ATREEVIEWER_SKIP_ASSETS=%s)"
    % (harness.assets_dir().replace("\\", "/"), os.environ.get("ATREEVIEWER_SKIP_ASSETS", ""))
)


def measure(path: str):
    """The range law of one asset, read back from its arrays.

    Returns the per row histogram of ``num_material_ranges``, the histogram of the material index
    tuple each row names, the number of empty ranges, the rows whose ranges do not tile their own
    elements, the range table length and the representation row count. The element base of a row is
    ``num_tris`` for a mesh and ``num_bricks`` for a voxel one, which is what docs/FORMAT.md 5 says
    ``first_element`` is relative to.
    """
    tables = S.asset_tables(path)
    reps = tables[S.ARRAY_NAMES[S.SLOT_REPRESENTATIONS]]
    ranges = tables[S.ARRAY_NAMES[S.SLOT_MATERIAL_RANGES]]
    hist = {}
    tuples = {}
    empty = 0
    untiled = []
    for index in range(len(reps)):
        row = reps[index]
        owned = int(row["num_material_ranges"])
        first = int(row["first_material_range"])
        mine = ranges[first : first + owned]
        hist[owned] = hist.get(owned, 0) + 1
        counts = [int(v) for v in mine["num_elements"].tolist()]
        key = tuple(int(v) for v in mine["material_index"].tolist())
        tuples[key] = tuples.get(key, 0) + 1
        empty += sum(1 for v in counts if v == 0)
        elements = (
            int(row["num_bricks"])
            if int(row["flags"]) & S.REPRESENTATION_FLAG_VOXEL
            else int(row["num_tris"])
        )
        cursor = 0
        tiled = True
        for offset in range(owned):
            if int(mine[offset]["first_element"]) != cursor:
                tiled = False
                break
            cursor += counts[offset]
        if not tiled or cursor != elements:
            untiled.append(index)
    starts = [int(v) for v in reps["first_material_range"].tolist()]
    owned = [int(v) for v in reps["num_material_ranges"].tolist()]
    breaks = [
        index for index in range(1, len(starts))
        if starts[index] != starts[index - 1] + owned[index - 1]
    ]
    # The other quantity a "range law" is easily confused with: how many voxel representation
    # indices a NODE stores, which is the ladder length and is not 2. Counted here so the same
    # measurement settles both questions from one read, and split by node kind because the shipped
    # answer is different for a leaf and for a branch node (docs/review/w8_ladder_shape.py).
    nodes = tables[S.ARRAY_NAMES[S.SLOT_NODES]]
    vci_hist = {}
    leaf_hist = {}
    branch_hist = {}
    for row in nodes:
        value = int(row["voxel_index_count"])
        vci_hist[value] = vci_hist.get(value, 0) + 1
        bucket = leaf_hist if int(row["child0"]) == INVALID else branch_hist
        bucket[value] = bucket.get(value, 0) + 1
    return {
        "hist": hist,
        "tuples": tuples,
        "empty": empty,
        "untiled": untiled,
        "group_breaks": breaks,
        "ranges": int(len(ranges)),
        "rows": int(len(reps)),
        "nodes": int(len(nodes)),
        "leaves": sum(leaf_hist.values()),
        "internals": sum(branch_hist.values()),
        "vci_hist": vci_hist,
        "leaf_hist": leaf_hist,
        "branch_hist": branch_hist,
        "twos": leaf_hist.get(LADDER_TWO, 0) + branch_hist.get(LADDER_TWO, 0),
        "span_total": sum(k * v for k, v in vci_hist.items()),
        "vci_total": int(len(tables[S.ARRAY_NAMES[S.SLOT_VOXEL_REPRESENTATION_INDICES]])),
        "sum_num": sum(k * v for k, v in hist.items()),
    }


def _small_plan():
    """The cheapest plan that still carries the law and a tie.

    Two archetypes, one ladder each, one leaf per ladder. The law is a per row statement, so it needs
    rows and a tie rather than the 1236 rows of a tier A replica, and the quick tier shares a 50 s
    guard with every other suite (contract section 10.8).
    """
    return {
        "archetypes": 2,
        "ladders": [3, 2],
        "leaves": [1, 1],
        "internal_levels": 1,
        "tie_end": "coarse",
        "tie_archetypes": [0],
        "compress": False,
    }


def _write(path, **over):
    # type: (str, object) -> dict
    kwargs = _small_plan()
    kwargs.update(over)
    return A.write_bake_asset(path, **kwargs)


class FixtureRangeLawTest(unittest.TestCase):
    """The law, on bytes the fixture wrote a moment ago."""

    @classmethod
    def setUpClass(cls):
        cls.path = harness.unique_path("fixture_shape_small", "shape")
        started = time.perf_counter()
        cls.manifest = _write(cls.path)
        cls.case = cls.manifest["bake_case"]
        cls.write_s = time.perf_counter() - started
        cls.measured = measure(cls.path)

    @classmethod
    def tearDownClass(cls):
        if os.path.isfile(cls.path):
            os.remove(cls.path)

    def test_every_row_carries_exactly_two_ranges(self):
        self.assertEqual(
            self.measured["hist"],
            {LAW: self.measured["rows"]},
            "num_material_ranges per representation row is %s over %d rows, the shipped law is %d "
            "on every row" % (sorted(self.measured["hist"].items()), self.measured["rows"], LAW),
        )

    def test_the_range_table_is_twice_the_row_count(self):
        self.assertEqual(
            self.measured["ranges"],
            LAW * self.measured["rows"],
            "material_ranges is %d and representations is %d, so the header no longer states one "
            "range group per row" % (self.measured["ranges"], self.measured["rows"]),
        )
        self.assertEqual(
            self.measured["sum_num"],
            self.measured["ranges"],
            "the per row counts add up to %d but the table holds %d rows"
            % (self.measured["sum_num"], self.measured["ranges"]),
        )

    def test_a_row_splits_into_the_ordered_material_pair(self):
        self.assertEqual(
            self.measured["tuples"],
            {TUPLE: self.measured["rows"]},
            "the material indices a row names are %s, the shipped answer is %s on every row"
            % (sorted((list(k), v) for k, v in self.measured["tuples"].items()), list(TUPLE)),
        )

    def test_no_range_is_empty(self):
        self.assertEqual(
            self.measured["empty"],
            0,
            "%d ranges carry zero elements; a shipped row never has one, and a reader that walks "
            "the list then has to invent a meaning for it" % self.measured["empty"],
        )

    def test_the_ranges_of_a_row_tile_its_elements(self):
        self.assertEqual(
            self.measured["untiled"],
            [],
            "rows %s do not cover their own triangles or bricks exactly once"
            % self.measured["untiled"][:6],
        )
        self.assertEqual(
            self.measured["group_breaks"],
            [],
            "first_material_range is not a running sum of num_material_ranges at rows %s"
            % self.measured["group_breaks"][:6],
        )

    def test_mesh_and_voxel_rows_are_both_covered(self):
        tables = S.asset_tables(self.path)
        reps = tables[S.ARRAY_NAMES[S.SLOT_REPRESENTATIONS]]
        kinds = {"voxel": set(), "mesh": set()}
        for index in range(len(reps)):
            row = reps[index]
            kind = "voxel" if int(row["flags"]) & S.REPRESENTATION_FLAG_VOXEL else "mesh"
            kinds[kind].add(int(row["num_material_ranges"]))
        self.assertTrue(kinds["mesh"], "the asset holds no mesh row, so half the law is untested")
        self.assertTrue(kinds["voxel"], "the asset holds no voxel row, so the ladder half is untested")
        self.assertEqual(kinds["mesh"], {LAW}, "mesh rows carry %s ranges" % sorted(kinds["mesh"]))
        self.assertEqual(kinds["voxel"], {LAW}, "voxel rows carry %s ranges" % sorted(kinds["voxel"]))

    def test_the_manifest_states_the_law_the_bytes_show(self):
        stated = self.case["material_range_law"]
        self.assertEqual(
            [tuple(v) for v in stated["histogram"]],
            sorted(self.measured["hist"].items()),
            "the published histogram %s is not what the arrays say %s"
            % (stated["histogram"], sorted(self.measured["hist"].items())),
        )
        self.assertEqual(stated["rows"], self.measured["rows"], "the manifest counts rows apart from the bytes")
        self.assertEqual(stated["ranges"], self.measured["ranges"], "the manifest counts ranges apart from the bytes")
        self.assertEqual(stated["law"], LAW, "the manifest names a law of %s" % stated["law"])
        self.assertEqual(stated["empty_ranges"], 0, "the manifest admits empty ranges")
        self.assertEqual(stated["tiling_breaks"], 0, "the manifest admits rows whose ranges do not tile")
        self.assertEqual(
            [list(k) for k, _v in stated["material_tuples"]],
            [list(TUPLE)],
            "the manifest publishes material tuples %s" % stated["material_tuples"],
        )

    def test_an_asset_that_breaks_the_law_is_refused(self):
        """The gate is enforced, not documented.

        The cheapest illegal row is a mesh whose triangles all carry one material: the row then
        splits into a single range, which is the shape 97.6 per cent of the pre-change replica rows
        had. ``write_bake_asset`` runs ``_check_bake_manifest`` over the arrays it wrote, so it has to
        say so instead of returning a manifest.
        """
        original = A.shipped_range_materials
        path = harness.unique_path("fixture_shape_single", "shape")
        try:
            A.shipped_range_materials = lambda total, start=0: [0] * int(total)
            with self.assertRaises(RuntimeError) as caught:
                _write(path)
            message = str(caught.exception)
            self.assertIn("material ranges per representation row", message)
            self.assertIn("the shipped law is 2 on every row", message)
        finally:
            A.shipped_range_materials = original
            if os.path.isfile(path):
                os.remove(path)

    def test_a_row_too_short_to_split_is_refused_before_writing(self):
        # the two helpers name their own element kind, because "one triangle" and "one brick" are
        # different mistakes and a failure that says "needs 2 elements" helps nobody
        for call, fragment in (
            (A.shipped_range_materials, "needs 2 triangles"),
            (A.shipped_range_bricks, "needs 2 elements"),
        ):
            with self.assertRaises(ValueError) as caught:
                call(LAW - 1)
            self.assertIn("non empty material ranges", str(caught.exception))
            self.assertIn(fragment, str(caught.exception))

    def test_fine_to_coarse_and_the_tie_ruling_survive_the_split(self):
        """The law must not move the two rulings the ladder is the home of.

        A row now carries two material ranges, which changes the range table and nothing else: the
        span of a node is still stored fine to coarse, and an equal ``lod_error`` pair is still
        answered by the row that was stored first.
        """
        self.assertEqual(
            self.case["nonmonotonic_spans"],
            [],
            "nodes %s no longer store their span fine to coarse" % self.case["nonmonotonic_spans"][:6],
        )
        self.assertTrue(self.case["tie_groups"], "the asset was asked for a coarse end tie and has none")
        for group in self.case["tie_groups"]:
            self.assertEqual(
                group["first_stored"],
                min(group["representations"]),
                "the earliest stored row of a tied pair is %d and the smallest id is %d, so the "
                "fixture no longer separates the two rulings it exists to separate"
                % (group["first_stored"], min(group["representations"])),
            )
            self.assertTrue(
                group["ids_ascending"],
                "a tied pair is stored out of creation order, which makes the positional answer and "
                "the id answer coincide and the group prove nothing",
            )
        self.assertEqual(self.case["tie_end"], "coarse", "the tie knob moved off the coarse end")

    def test_the_quick_half_of_this_suite_is_cheap(self):
        """dev5 fights a 50 s guard, so this suite states what it costs.

        ``setUpClass`` timed one small bake write, which is the whole cost of the quick half beyond
        the assertions; the parity class below is the expensive half and it skips when the assets are
        absent, so a quick run pays nothing for it.
        """
        self.assertLess(
            self.write_s,
            0.30,
            "building the shape asset cost %.3f s; the quick half of this file has to stay well "
            "under a third of a second, so shrink the plan rather than raise the guard" % self.write_s,
        )


class FixtureNodeShapeTest(unittest.TestCase):
    """The node side of the census: what ``voxel_index_count`` a node stores, recorded and gated.

    Round 6 measured ``num_material_ranges`` per representation row and a reviewer read it as a
    per-node claim ("a shipped bake stores exactly two voxel indices, the replica mostly one").
    Neither half is true: counted by node kind over the four files (``docs/review/w8_ladder_shape.py``)
    a leaf stores its archetype's ladder (5 to 9 rows in tier A) and a branch node stores one, and the
    number 2 does not occur. That reading existed only in prose, so this class makes it a fact the
    writer states and refuses to break:

    * ``bake_case["node_shape_law"]`` records both histograms, measured from the node array;
    * ``_check_bake_manifest`` refuses an asset whose spans do not sum to the index array, whose leaf
      does not store its archetype ladder, or whose branch does not store its proxy levels;
    * the record is the bytes, not the plan: a claimed row moves the histogram it lands on.
    """

    @classmethod
    def setUpClass(cls):
        cls.path = harness.unique_path("fixture_shape_node", "shape")
        started = time.perf_counter()
        cls.manifest = _write(cls.path)
        cls.case = cls.manifest["bake_case"]
        # ``get`` rather than an index: against a fixture that records nothing this class has to fail
        # on a named assertion, and a KeyError in setUpClass would report the whole class as an error
        # and hide which half of the round 7 work is missing.
        cls.law = cls.case.get("node_shape_law")
        cls.measured = measure(cls.path)
        cls.write_s = time.perf_counter() - started

    @classmethod
    def tearDownClass(cls):
        if os.path.isfile(cls.path):
            os.remove(cls.path)

    def recorded(self):
        """The writer's own statement of the node shape, or a failure that names its absence."""
        self.assertIsNotNone(
            self.law,
            "bake_case records the representation range law and no node shape law, so the ladder "
            "distribution docs/review/w8_ladder_shape.py measured is prose rather than a gate",
        )
        return self.law

    def test_the_fixture_names_the_same_law(self):
        """One spelling of the numbers, in the writer and here."""
        for name, want in (("SHIPPED_BRANCH_LEVELS", BRANCH_LEVELS), ("SHIPPED_LADDER_MIN", LADDER_MIN)):
            self.assertEqual(
                getattr(A, name, None),
                want,
                "synth_assets does not name %s = %d, so the node shape law this suite asserts is not "
                "the law the writer applies" % (name, want),
            )
        self.assertTrue(
            callable(getattr(A, "ladder_span_expectation", None)),
            "the writer states no single function for how many indices a node stores, which is the "
            "seam a test has to be able to aim at to show the gate is live",
        )

    def test_the_node_shape_is_recorded_at_all(self):
        """Goal 3's first half: the distribution is written down, not only observed.

        Before the round 7 fixture change ``bake_case`` carried the range law and nothing about the
        node side, so this assertion is the one that fails first.
        """
        self.assertIn(
            "node_shape_law",
            self.case,
            "bake_case records the representation range law and no node shape law, so a ladder "
            "length drift would be visible only in a review document",
        )
        law = self.recorded()
        for key in ("leaf_histogram", "internal_histogram", "span_total", "index_array",
                    "matches_shipped", "twos"):
            self.assertIn(key, law, "node_shape_law does not record %s" % key)

    def test_the_record_matches_the_bytes_for_both_node_kinds(self):
        law = self.recorded()
        self.assertEqual(
            dict(law["leaf_histogram"]),
            self.measured["leaf_hist"],
            "the writer recorded leaf spans %s and the node table says %s"
            % (law["leaf_histogram"], sorted(self.measured["leaf_hist"].items())),
        )
        self.assertEqual(
            dict(law["internal_histogram"]),
            self.measured["branch_hist"],
            "the writer recorded branch spans %s and the node table says %s"
            % (law["internal_histogram"], sorted(self.measured["branch_hist"].items())),
        )
        self.assertEqual(
            law["leaf_nodes"] + law["internal_nodes"],
            self.measured["nodes"],
            "the two kinds are %d nodes and the table holds %d"
            % (law["leaf_nodes"] + law["internal_nodes"], self.measured["nodes"]),
        )

    def test_a_leaf_stores_a_ladder_and_a_branch_stores_its_levels(self):
        """The small plan asks for ladders [3, 2] and one proxy level; that is what the file holds."""
        self.assertEqual(
            self.measured["leaf_hist"],
            {3: 1, 2: 1},
            "two leaves over archetypes of 3 and 2 levels should store {3: 1, 2: 1}, the table says %s"
            % sorted(self.measured["leaf_hist"].items()),
        )
        self.assertEqual(
            self.measured["branch_hist"],
            {BRANCH_LEVELS: 1},
            "one branch node with internal_levels=%d should store {%d: 1}, the table says %s"
            % (BRANCH_LEVELS, BRANCH_LEVELS, sorted(self.measured["branch_hist"].items())),
        )
        self.assertTrue(
            all(k >= LADDER_MIN for k in self.measured["leaf_hist"]),
            "a leaf span shorter than %d rows is not a ladder: %s"
            % (LADDER_MIN, sorted(self.measured["leaf_hist"].items())),
        )
        self.assertEqual(
            self.recorded()["matches_shipped"],
            True,
            "this asset does not carry the shipped node shape (leaves %s, branches %s), so the "
            "record says so instead of the reader finding out later"
            % (sorted(self.measured["leaf_hist"].items()), sorted(self.measured["branch_hist"].items())),
        )

    def test_the_spans_sum_to_the_index_array(self):
        law = self.recorded()
        self.assertEqual(
            law["span_total"],
            law["index_array"],
            "the node table stores %d indices and the array holds %d"
            % (law["span_total"], law["index_array"]),
        )
        self.assertEqual(
            self.measured["span_total"],
            self.measured["vci_total"],
            "measured from the bytes: spans add to %d, the array is %d words"
            % (self.measured["span_total"], self.measured["vci_total"]),
        )

    def test_the_record_is_the_bytes_and_not_the_plan(self):
        """A shared row is claimed by one leaf and one branch, and both histograms move.

        ``ladders`` says every leaf of an archetype stores the same count, so an asset whose record
        was copied off the plan would still print {3: 1, 2: 1} here. It does not: the claiming leaf
        and the claiming branch each carry one extra row, which is only in the file.
        """
        path = harness.unique_path("fixture_shape_node_shared", "shape")
        try:
            manifest = _write(path, shared_levels=1)
            law = manifest["bake_case"].get("node_shape_law")
            self.assertIsNotNone(
                law, "the claimed row asset carries no node shape record either"
            )
            got = measure(path)
            self.assertEqual(
                dict(law["leaf_histogram"]),
                got["leaf_hist"],
                "the recorded leaf histogram %s is not what the node table says %s"
                % (law["leaf_histogram"], sorted(got["leaf_hist"].items())),
            )
            self.assertIn(
                LADDER_MIN + 2,
                got["leaf_hist"],
                "a leaf that claims a shared row should store its ladder plus one, and the only "
                "leaf ladders here are 2 and 3, so 4 has to appear: %s"
                % sorted(got["leaf_hist"].items()),
            )
            self.assertEqual(
                got["branch_hist"],
                {BRANCH_LEVELS + 1: 1},
                "the branch node claims the shared row too, so it stores %d: %s"
                % (BRANCH_LEVELS + 1, sorted(got["branch_hist"].items())),
            )
            self.assertEqual(
                law["span_total"], law["index_array"], "claims broke the span arithmetic"
            )
        finally:
            if os.path.isfile(path):
                os.remove(path)

    def _patch_expectation(self, replacement):
        """Aim the writer's node span law at something else, and hand back the undo."""
        original = getattr(A, "ladder_span_expectation", None)
        A.ladder_span_expectation = replacement
        return original

    def _restore_expectation(self, original):
        if original is None:
            if hasattr(A, "ladder_span_expectation"):
                del A.ladder_span_expectation
            return
        A.ladder_span_expectation = original

    def test_an_asset_measured_against_a_wrong_ladder_law_is_refused(self):
        """The gate is enforced, not documented.

        ``ladder_span_expectation`` is the one place the writer's node shape law lives. Aimed at the
        reading round 6 was written from -- two indices on every node -- the same bytes are refused,
        which is what makes ``node_shape_law`` a gate rather than a caption.
        """
        path = harness.unique_path("fixture_shape_node_refuse", "shape")
        original = self._patch_expectation(lambda plan, is_leaf, archetype=None, claims_shared=0: LADDER_TWO)
        try:
            with self.assertRaises(RuntimeError) as caught:
                _write(path)
            message = str(caught.exception)
            self.assertIn("does not match its plan", message)
            self.assertTrue(
                "leaf spans at nodes" in message or "branch node spans at nodes" in message,
                "the refusal did not name the node shape: %s" % message,
            )
        finally:
            self._restore_expectation(original)
            if os.path.isfile(path):
                os.remove(path)

    def test_a_leaf_span_shorter_than_a_ladder_is_refused(self):
        """A leaf storing one row is the collapse no shipped file shows, and the write says so."""
        path = harness.unique_path("fixture_shape_node_short", "shape")
        original = self._patch_expectation(
            lambda plan, is_leaf, archetype=None, claims_shared=0: (
                LADDER_MIN - 1 if is_leaf else int(plan["internal_levels"])
            )
        )
        try:
            with self.assertRaises(RuntimeError) as caught:
                _write(path)
            self.assertIn("leaf spans at nodes", str(caught.exception))
        finally:
            self._restore_expectation(original)
            if os.path.isfile(path):
                os.remove(path)


class ShippedShapeParityTest(unittest.TestCase):
    """The same measurement over a shipped bake and over this writer's replica of it."""

    @classmethod
    def setUpClass(cls):
        cls.started = time.perf_counter()
        cls.replicas = {}
        for tag in PARITY_TIERS:
            path = harness.unique_path("fixture_shape_replica_%s" % tag, "shape")
            A.write_bake_asset(path, compress=False, **A.bake_evidence_kwargs(tag))
            cls.replicas[tag] = path
        cls.replica_s = time.perf_counter() - cls.started

    @classmethod
    def tearDownClass(cls):
        for path in getattr(cls, "replicas", {}).values():
            if os.path.isfile(path):
                os.remove(path)

    def test_replica_and_shipped_asset_agree_on_the_range_law(self):
        if not PARITY_TIERS:
            self.skipTest(_ASSET_NOTE)
        for tag in sorted(self.replicas):
            real = measure(harness.asset_file(tag))
            replica = measure(self.replicas[tag])
            for field in ("rows", "ranges", "hist", "tuples", "empty", "sum_num", "nodes",
                          "vci_hist", "vci_total"):
                self.assertEqual(
                    real[field],
                    replica[field],
                    "tier %s disagrees on %s: shipped %s, replica %s"
                    % (tag, field, real[field], replica[field]),
                )
            self.assertEqual(real["untiled"], [], "tier %s ships ranges that do not tile" % tag)
            self.assertEqual(replica["untiled"], [], "tier %s replica ranges do not tile" % tag)

    def test_the_law_matches_the_published_census_counts(self):
        """The numbers of ``docs/review/w5_dev4_range_law.txt``, re-measured rather than quoted.

        A drift in a re-bake shows up here as a named tier rather than as a stale sentence in a
        document, which is the only way a reviewed constant stays honest.
        """
        if not PARITY_TIERS:
            self.skipTest(_ASSET_NOTE)
        for tag in sorted(self.replicas):
            real = measure(harness.asset_file(tag))
            self.assertEqual(
                real["rows"],
                SHIPPED_ROWS[tag],
                "tier %s has %d representation rows, the census said %d"
                % (tag, real["rows"], SHIPPED_ROWS[tag]),
            )
            self.assertEqual(
                real["ranges"],
                LAW * SHIPPED_ROWS[tag],
                "tier %s has %d ranges for %d rows" % (tag, real["ranges"], real["rows"]),
            )
            self.assertEqual(
                real["hist"],
                {LAW: real["rows"]},
                "tier %s ships the histogram %s, which is not the law this suite was written for"
                % (tag, sorted(real["hist"].items())),
            )

    def test_the_ladder_length_is_a_separate_law_and_it_was_already_right(self):
        """What ``voxel_index_count`` actually is on a shipped bake, stated as a number.

        A range law reading of the census can be mistaken for a claim that every node stores two
        voxel representation indices. It is not: split by node kind (``docs/review/w8_ladder_shape.py``)
        a leaf stores the ladder of its archetype -- 5, 6, 7, 8 or 9 rows in tier A, 5 or 6 in tier D
        -- and a branch node stores one, its proxy row. The value 2 names no shipped span at all. The
        fixture already reproduced that pair of histograms exactly -- the round 6 census compared
        ``voxel_representation_indices`` at 8888 / 5656 / 4039 / 920 and found no difference -- so the
        shape that was missing is the range split, and pinning the ladder length here keeps the two
        from being confused again.
        """
        if not PARITY_TIERS:
            self.skipTest(_ASSET_NOTE)
        for tag in sorted(self.replicas):
            real = measure(harness.asset_file(tag))
            replica = measure(self.replicas[tag])
            self.assertNotEqual(
                list(real["vci_hist"]),
                [LAW],
                "tier %s stores exactly %d indices per node, which contradicts the census this "
                "file was written from" % (tag, LAW),
            )
            self.assertIn(
                BRANCH_LEVELS,
                real["branch_hist"],
                "tier %s has no branch node with a one level span, which contradicts every shipped "
                "read so far" % tag,
            )
            self.assertNotIn(
                1,
                real["leaf_hist"],
                "tier %s has a leaf storing one index, which is a collapsed ladder and not a "
                "shipped shape" % tag,
            )
            self.assertEqual(
                real["vci_total"],
                sum(k * v for k, v in real["vci_hist"].items()),
                "tier %s: the spans of the node table add up to %d but the index array holds %d"
                % (tag, sum(k * v for k, v in real["vci_hist"].items()), real["vci_total"]),
            )
            self.assertEqual(
                replica["vci_total"],
                real["vci_total"],
                "tier %s replica index array is %d words, shipped is %d"
                % (tag, replica["vci_total"], real["vci_total"]),
            )

    def test_the_shipped_node_shape_and_its_replica_agree_by_kind(self):
        """The ladder distribution of ``docs/review/w8_ladder_shape.py``, asserted on both sides.

        Three things at once, all of them measurements rather than prose: the shipped file still has
        the histogram the probe recorded, this writer's replica reproduces it exactly, and neither one
        of them is the ``{2: nodes}`` reading the round 6 brief carried. The recorded constants are
        compared as ``{str: int}`` because a JSON style key set is what a reviewer can copy out of the
        probe output.
        """
        if not PARITY_TIERS:
            self.skipTest(_ASSET_NOTE)
        for tag in sorted(self.replicas):
            real = measure(harness.asset_file(tag))
            replica = measure(self.replicas[tag])
            leaf, branch, total = SHIPPED_NODE_SHAPE[tag]
            self.assertEqual(
                real["leaf_hist"],
                leaf,
                "tier %s leaves store %s, docs/review/w8_ladder_shape.py recorded %s"
                % (tag, sorted(real["leaf_hist"].items()), sorted(leaf.items())),
            )
            self.assertEqual(
                real["branch_hist"],
                branch,
                "tier %s branch nodes store %s, which is not the one proxy level per branch the "
                "probe recorded (%s)" % (tag, sorted(real["branch_hist"].items()), sorted(branch.items())),
            )
            self.assertEqual(
                real["vci_total"],
                total,
                "tier %s index array is %d words, recorded %d" % (tag, real["vci_total"], total),
            )
            self.assertEqual(
                [replica["leaf_hist"], replica["branch_hist"], replica["vci_total"]],
                [leaf, branch, total],
                "tier %s replica no longer reproduces the shipped node shape: leaves %s branches %s "
                "indices %d"
                % (tag, sorted(replica["leaf_hist"].items()), sorted(replica["branch_hist"].items()),
                   replica["vci_total"]),
            )
            self.assertEqual(
                real["twos"],
                0,
                "tier %s has %d nodes storing exactly two voxel indices, so the round 6 reading was "
                "right and this assertion was written against the wrong field" % (tag, real["twos"]),
            )
            self.assertEqual(replica["twos"], 0, "tier %s replica stores two on %d nodes" % (tag, replica["twos"]))
            self.assertEqual(
                [real["leaf_hist"], real["branch_hist"]],
                [replica["leaf_hist"], replica["branch_hist"]],
                "tier %s: the two populations differ by node kind, real %s/%s replica %s/%s"
                % (tag, sorted(real["leaf_hist"].items()), sorted(real["branch_hist"].items()),
                   sorted(replica["leaf_hist"].items()), sorted(replica["branch_hist"].items())),
            )

    def test_replica_cost_is_stated_for_the_ledger(self):
        if not PARITY_TIERS:
            self.skipTest(_ASSET_NOTE)
        # not a correctness claim: the replicas are the expensive half of this file, so the run
        # output carries their cost and which tiers this tier actually rebuilt, instead of leaving
        # the number in a cache file nobody can read
        sys.stderr.write(
            "fixture_shape: replicas of tiers %s built in %.2f s (%s tier; --print rebuilds all "
            "four and --full covers %s)\n"
            % (
                ",".join(sorted(PARITY_TIERS)),
                self.replica_s,
                "full" if _FULL else "delivered",
                ",".join(sorted(set(TIERS) - set(PARITY_TIERS))) or "no further tiers",
            )
        )


def _line(tag, label, record):
    # type: (str, str, dict) -> str
    """One census line, in the columns ``docs/review/w5_dev4_range_law.txt`` printed."""
    return "%s %-7s rows=%-5d hist=%-26s sum(num)=%-8d table=%-8d contiguous=%s" % (
        tag,
        label,
        record["rows"],
        repr(dict(sorted(record["hist"].items()))),
        record["sum_num"],
        record["ranges"],
        "yes" if not record["untiled"] else "%d breaks" % len(record["untiled"]),
    )


def _shape_lines(tag, records):
    # type: (str, list) -> list
    """The same tier twice, in the columns ``docs/review/w8_ladder_shape.py`` prints."""
    out = []
    for label, record in records:
        out.append(
            "%s %-7s leaf n=%-5d hist=%-30s"
            % (tag, label, record["leaves"], repr(dict(sorted(record["leaf_hist"].items()))))
        )
        out.append(
            "%s %-7s branch n=%-5d hist=%-20s indices=%d array=%d twos=%d"
            % (
                tag,
                label,
                record["internals"],
                repr(dict(sorted(record["branch_hist"].items()))),
                record["span_total"],
                record["vci_total"],
                record["twos"],
            )
        )
    return out


def print_histogram() -> int:
    """The table ``docs/review/w6_fixture_shape.md`` quotes, in the census file's own columns.

    Writes replicas under ``cache/selftest`` and reads the shipped assets. A machine without the
    assets prints the replica half and names the tier whose shipped side was not measured, rather
    than leaving a blank line that reads like agreement. The node shape half is printed with it, so
    one run shows both laws the round 7 fixture change had to satisfy.
    """
    out = harness.cache_dir("shape")
    for tag in TIERS:
        replica = os.path.join(out, "fixture_shape_print_%s.atree" % tag)
        A.write_bake_asset(replica, compress=False, **A.bake_evidence_kwargs(tag))
        rep = measure(replica)
        os.remove(replica)
        if tag not in _ASSETS:
            print("%s replica rows=%-5d hist=%-26s sum(num)=%-8d table=%-8d contiguous=yes  "
                  "real=NOT MEASURED (%s)"
                  % (tag, rep["rows"], repr(dict(sorted(rep["hist"].items()))), rep["sum_num"],
                     rep["ranges"],
                     "ATREEVIEWER_SKIP_ASSETS" if _SKIP_ASSETS else "no shipped asset"))
            for line in _shape_lines(tag, [("replica", rep)]):
                print(line)
            continue
        real = measure(harness.asset_file(tag))
        print(_line(tag, "real", real))
        print(_line(tag, "replica", rep))
        for line in _shape_lines(tag, [("real", real), ("replica", rep)]):
            print(line)
    missing = [t for t in TIERS if t not in _ASSETS]
    if missing:
        print("not measured: tiers %s (assets dir %s)"
              % (",".join(missing), harness.assets_dir().replace("\\", "/")))
    return 0


if __name__ == "__main__":
    if "--print" in sys.argv:
        sys.exit(print_histogram())
    sys.argv = [sys.argv[0]] + [v for v in sys.argv[1:] if v != "--print"]
    unittest.main(verbosity=2)
