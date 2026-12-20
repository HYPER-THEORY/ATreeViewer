"""The shape law a synthetic bake has to keep (owner dev4, docs/review/w6_fixture_shape.md).

Run it as part of the suite::

    python tests/selftest.py --quiet

or on its own, which also prints the histogram table the review note quotes::

    python tests/test_fixture_shape.py --print

A shipped v5 bake splits a representation row's elements once per material, but the count is no
longer one number for every row. Read off the four files, ``num_material_ranges`` (docs/FORMAT.md 5,
the 12 byte ``PackedMaterialRange`` group named by the 56 byte representation record at offsets 12
and 16) is 2 on every one of the 7 / 7 / 3 / 3 mesh rows, and 0, 1 or 2 on the voxel rows: the empty
proxy levels take none, and a voxel row whose source only used one material takes one. So the range
table is no longer twice the row count, it is the sum of the per row counts, and the two happen to be
close but not equal -- 2407 ranges over 1231 rows on A, 1650 over 837 on B, 1260 over 639 on C and
324 over 167 on D. A two range row names the two mask materials, in the fixture always as the ordered
pair (0, 1); the shipped files carry that order apart from two tier C rows the census recorded as
(1, 0), which is a fact about that bake, not a licence for a reader to demand one order. No range is
empty, and the ranges of a row tile that row's own elements with no gap.

The fixture did not do that. ``tests/fixtures/synth_assets.py`` cycled materials down a row, so a row
of one element collapsed onto a single range and a row of alternating materials split into three.
Measured before the change, in ``docs/review/w5_dev4_range_law.txt``::

    A real    rows=1231  hist={0: 6, 1: 43, 2: 1182}  sum(num)=2407  table=2407  contiguous=yes
    A replica rows=1231 hist={2: 1231}                sum(num)=2462  table=2462  contiguous=yes

Format 4 had the opposite shape: the shipped files split every row, and the fixture that did not was
the outlier this suite was written to catch. Format 5 removed the second attribute stream and let a
voxel row keep one material when its source only had one, so a one range row is now the common case
and the equality this file used to assert between the table length and twice the row count is simply
false. What survives the change is the part that was ever a law: a row's ranges start at its own
first element, run back to back, name a material the mask allows, and cover the row's element count
exactly. That matters because the reader branches on the range list: the element range expansion in
``render.geometry``, the per element material column in ``core.model`` and the material mask check in
``core.container`` take a different path per count, and a fixture that only ever writes one of the
three counts exercises one third of them.

What this suite pins, in this order:

1. the range law itself, on the fixture's own bytes, measured by opening the container with the
   merged reader in ``atreeviewer/core`` and not through the writer's plan, so a writer that
   believes it split and did not is caught;
2. that mesh rows take the pair and voxel rows take none, one or two, that a two range row names
   distinct materials, and that the groups of consecutive rows are back to back in the table;
3. that the manifest states the same histogram the arrays do, and that ``write_bake_asset`` refuses
   to publish an asset that breaks the law -- the enforcement is a gate, not a comment;
4. that the two rulings the law must not disturb still hold on the same asset: a span stored fine to
   coarse, and a tie answered by the earliest stored row;
5. on the shipped assets, when they are checked out, that the replica built from
   ``bake_evidence_kwargs`` obeys the same range law as the real file. Parity of a small replica
   against a shipped bake cannot mean equal counts -- the writer lays a full binary tree where the
   shipped BVH keeps single-child interior nodes, so tier D has 162 rows against 167 and 774 index
   words against 779 -- so the comparison is stated as the laws both sides hold, per kind, with the
   shipped absolute constants still pinned on the real half. The delivered tier rebuilds tier D
   only and says so; ``--full`` and ``python tests/test_fixture_shape.py --print`` cover all four.
   Without the assets that half says so out loud and skips; it never substitutes a fixture number
   for a real one.

Round 7 adds a second law, the one on the node side of the same container (probe
``docs/review/w8_ladder_shape.py``). ``voxel_index_count`` (docs/FORMAT.md 5, offset 72 of the 76 byte
node record) is not two. Split by node kind, the shipped files say a leaf -- the node whose
``child0`` is the invalid index, docs/FORMAT.md:316 -- stores its archetype's whole ladder, and an
internal node stores exactly one proxy row::

    A real leaf n=1181  hist={4: 251, 5: 572, 6: 264, 7: 94}  branch hist={1: 1186}  indices=7292
    D real leaf n=146   hist={4: 101, 5: 45}                  branch hist={1: 150}   indices=779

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
from atreeviewer.core import container as C  # noqa: E402
from atreeviewer.core.errors import AtreeFormatError  # noqa: E402
from atreeviewer.core.resource import AtreeResource  # noqa: E402

#: The law, as a count and a tuple, so a failure message names both. In format 5 this is the
#: mesh row's count: a voxel row may name one range, or none on a level that collapsed.
LAW = A.SHIPPED_RANGE_COUNT
TUPLE = (0, 1)

#: FORMAT 5 replaced the v4 ``flags`` bit test with a plain ``type`` column on the representation
#: record: 0 is a mesh row and 1 is a voxel row. The measurement below reads a container through
#: the merged reader, so the sentinel and the leaf marker are the product's own constants rather
#: than a second spelling in this file.
REPRESENTATION_TYPE_VOXEL = C.REPRESENTATION_TYPE_VOXEL

#: The node kind sentinel and the count the round 6 brief mistook for the law. A leaf is a node whose
#: ``child0`` holds the invalid index (docs/FORMAT.md:316), and 2 is what a shipped bake never stores.
INVALID = int(C.K_INVALID_INDEX)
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

#: ``representations`` and ``material_ranges`` on the four shipped files, counted off the bytes by a
#: standalone v5 struct walk and re-measured by the asset case below. They are here so the printed
#: table has a column to fail against on a machine that has no assets. The second row is not the first
#: times two: format 5 lets a voxel row name one range, or none when the level collapsed.
SHIPPED_ROWS = {"A": 1231, "B": 837, "C": 639, "D": 167}
SHIPPED_RANGES = {"A": 2407, "B": 1650, "C": 1260, "D": 324}
#: The per tier histogram of ``num_material_ranges``, split by representation kind. A mesh row is
#: always the pair; a voxel row is 0 on the empty proxy levels the bake keeps, 1 when its source
#: used a single material, 2 when it used both.
SHIPPED_RANGE_HIST = {
    "A": ({"2": 7}, {"0": 6, "1": 43, "2": 1175}),
    "B": ({"2": 7}, {"0": 2, "1": 20, "2": 808}),
    "C": ({"2": 3}, {"0": 2, "1": 14, "2": 620}),
    "D": ({"2": 3}, {"0": 2, "1": 6, "2": 156}),
}

#: ``voxel_index_count`` per node on the four shipped files, split by node kind and counted by
#: ``docs/review/w8_ladder_shape.py``. This is the ladder length, which is a different field from the
#: ``num_material_ranges`` the table above counts, and the two were confused in one round of review:
#: no shipped node stores 2, a leaf stores the ladder of its archetype and a branch node stores 1.
#: The totals 7292 / 4701 / 3426 / 779 are ``counts[voxel_representation_indices]``, which is the sum
#: of the two histograms below times their keys.
SHIPPED_NODE_SHAPE = {
    "A": (
        {4: 251, 5: 572, 6: 264, 7: 94},
        {1: 1186},
        7292,
    ),
    "B": (
        {4: 200, 5: 414, 6: 172, 7: 1},
        {1: 792},
        4701,
    ),
    "C": (
        {4: 286, 5: 332},
        {1: 622},
        3426,
    ),
    "D": (
        {4: 101, 5: 45},
        {1: 150},
        779,
    ),
}

_SKIP_ASSETS = os.environ.get("ATREEVIEWER_SKIP_ASSETS", "") == "1"
_FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"
_ASSETS = [t for t in TIERS if not _SKIP_ASSETS and harness.has_asset(t)]
#: Which tiers the parity class rebuilds. A four tier replica costs 5.6 s, which is not what a
#: default tier running under a shared 50 s guard should spend on a shape check, so the delivered
#: tier measures tier D -- the cheapest one that still carries a 167 row table -- and names the
#: rest. ``--full`` and ``--print`` both cover all four.
PARITY_TIERS = _ASSETS if (_FULL or not _ASSETS) else _ASSETS[-1:]
_ASSET_NOTE = (
    "NOT MEASURED: the shipped assets were not read, so the replica-vs-real half of this suite did "
    "not run (looked under %s; ATREEVIEWER_SKIP_ASSETS=%s)"
    % (harness.assets_dir().replace("\\", "/"), os.environ.get("ATREEVIEWER_SKIP_ASSETS", ""))
)


def measure(path: str):
    """The range law of one asset, read back from its arrays.

    The arrays come from ``AtreeResource.load``, which is the reader the shipped products use.
    That is the right second opinion for every asset the model gate accepts; an asset it refuses
    -- a double-claimed row is a refusal at load since CONTRACT.md 10.86 entered the container --
    is measured by ``measure_bytes`` on this file's own arrays instead. Neither route reads the
    writer's plan, and that separation is the whole point of the suite.

    Returns the per row histogram of ``num_material_ranges`` split by representation kind, the
    histogram of the material index tuple each row names, the number of empty ranges, the rows
    whose ranges do not tile their own elements, the rows whose range count and element count
    disagree about holding anything (``hollow``), the pair rows naming one material twice
    (``dup_pairs``), the range table length and the representation row count. The element base of
    a row is ``num_tris`` for a mesh and ``num_bricks`` for a voxel one, which is what
    docs/FORMAT.md 5 says ``first_element`` is relative to.
    """
    res = AtreeResource.load(path)
    reps = res.representation_rows
    ranges = res.material_ranges
    hist = {}
    mesh_hist = {}
    voxel_hist = {}
    tuples = {}
    singles = set()
    empty = 0
    untiled = []
    hollow = 0
    dup_pairs = 0
    for index in range(len(reps)):
        row = reps[index]
        owned = int(row["num_material_ranges"])
        first = int(row["first_material_range"])
        mine = ranges[first : first + owned]
        hist[owned] = hist.get(owned, 0) + 1
        is_voxel = int(row["type"]) == REPRESENTATION_TYPE_VOXEL
        bucket = voxel_hist if is_voxel else mesh_hist
        bucket[owned] = bucket.get(owned, 0) + 1
        counts = [int(v) for v in mine["num_elements"].tolist()]
        key = tuple(int(v) for v in mine["material_index"].tolist())
        tuples[key] = tuples.get(key, 0) + 1
        if owned == 1 and key:
            singles.add(key[0])
        if owned == LAW and len(set(key)) != owned:
            dup_pairs += 1
        empty += sum(1 for v in counts if v == 0)
        elements = (
            int(row["num_bricks"]) if is_voxel else int(row["num_tris"])
        )
        hollow += int((owned == 0) != (elements == 0))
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
    out = {
        "hist": hist,
        "mesh_hist": mesh_hist,
        "voxel_hist": voxel_hist,
        "mesh_rows": sum(mesh_hist.values()),
        "voxel_rows": sum(voxel_hist.values()),
        "singles": singles,
        "range_twos": hist.get(LAW, 0),
        "tuples": tuples,
        "empty": empty,
        "untiled": untiled,
        "hollow": hollow,
        "dup_pairs": dup_pairs,
        "group_breaks": breaks,
        "ranges": int(len(ranges)),
        "rows": int(len(reps)),
        "sum_num": sum(k * v for k, v in hist.items()),
    }
    out.update(_node_shape(res.nodes, len(res.voxel_representation_indices)))
    return out


def _node_shape(rows, index_words):
    # type: (object, int) -> dict
    """The ``voxel_index_count`` census of a node table, split by node kind.

    A leaf is the node whose ``child0`` holds the invalid index, and the same walk has to settle
    the census whether the rows came from ``AtreeResource`` or from the fixture's own dtype view,
    because the one asset whose record must be checked against its bytes is refused by the reader.
    """
    vci_hist = {}
    leaf_hist = {}
    branch_hist = {}
    for row in rows:
        value = int(row["voxel_index_count"])
        vci_hist[value] = vci_hist.get(value, 0) + 1
        bucket = leaf_hist if int(row["child0"]) == INVALID else branch_hist
        bucket[value] = bucket.get(value, 0) + 1
    return {
        "nodes": int(len(rows)),
        "leaves": sum(leaf_hist.values()),
        "internals": sum(branch_hist.values()),
        "vci_hist": vci_hist,
        "leaf_hist": leaf_hist,
        "branch_hist": branch_hist,
        "twos": leaf_hist.get(LADDER_TWO, 0) + branch_hist.get(LADDER_TWO, 0),
        "span_total": sum(k * v for k, v in vci_hist.items()),
        "vci_total": int(index_words),
    }


def measure_bytes(path: str):
    # type: (str) -> dict
    """The node half of ``measure`` for files the merged reader refuses to model.

    Since CONTRACT.md 10.86 moved into the container, a representation row claimed by both a leaf
    and an internal node raises at load (``FixtureNodeShapeTest`` pins that refusal as the format 5
    law it is). The rows on disk are unmoved by the refusal, and ``synth_atree.asset_tables`` walks
    the format 5 payload with the fixture's own dtypes and no model gate, so the record-versus-
    bytes comparison stays possible on exactly the asset that proves it.
    """
    tables = S.asset_tables(path)
    return _node_shape(tables["nodes"], len(tables["voxel_representation_indices"]))


def _small_plan():
    """The cheapest plan that still carries the law and a tie.

    Two archetypes, one ladder each, one leaf per ladder. The law is a per row statement, so it needs
    rows and a tie rather than the 1231 rows of a tier A replica, and the quick tier shares a 45 s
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

    def test_mesh_rows_carry_the_pair_and_voxel_rows_carry_at_most(self):
        # type: () -> None
        """FORMAT 5: 2 on every mesh row, 1 or 2 on a voxel row that holds anything."""
        self.assertEqual(
            self.measured["mesh_hist"],
            {LAW: self.measured["mesh_rows"]},
            "num_material_ranges on the mesh rows is %s, the shipped answer is %d on all of them"
            % (sorted(self.measured["mesh_hist"].items()), LAW),
        )
        self.assertGreater(self.measured["mesh_rows"], 0, "the asset holds no mesh row")
        self.assertTrue(
            set(self.measured["voxel_hist"]) <= {0, 1, LAW},
            "a voxel row names %s ranges, which no shipped tier ever does"
            % sorted(self.measured["voxel_hist"]),
        )
        self.assertEqual(
            self.measured["rows"],
            self.measured["mesh_rows"] + self.measured["voxel_rows"],
            "the kind split %d + %d is not the row count %d"
            % (self.measured["mesh_rows"], self.measured["voxel_rows"], self.measured["rows"]),
        )

    def test_the_range_table_is_the_sum_of_the_row_counts(self):
        # type: () -> None
        self.assertEqual(
            self.measured["sum_num"],
            self.measured["ranges"],
            "the per row counts add up to %d but the table holds %d rows"
            % (self.measured["sum_num"], self.measured["ranges"]),
        )
        self.assertLessEqual(
            self.measured["ranges"], LAW * self.measured["rows"],
            "material_ranges %d exceeds two per row over %d rows, so a row counted itself twice"
            % (self.measured["ranges"], self.measured["rows"]),
        )

    def test_a_two_range_row_splits_into_the_ordered_material_pair(self):
        # type: () -> None
        self.assertEqual(
            self.measured["tuples"].get(TUPLE, 0),
            self.measured["range_twos"],
            "%d rows name two ranges but %d of them order them as %s; the shipped answer is the "
            "ordered pair and the ids a single range row names are %s"
            % (self.measured["range_twos"], self.measured["tuples"].get(TUPLE, 0), list(TUPLE),
               sorted(self.measured["singles"])),
        )
        self.assertEqual(
            sum(self.measured["tuples"].values()), self.measured["rows"],
            "the material index tuples cover %d rows, not %d"
            % (sum(self.measured["tuples"].values()), self.measured["rows"]),
        )
        # A count named "twos" elsewhere in this file means NODES storing two indices, which is
        # the ladder confusion round 7 was written to end; pair rows are counted by ``range_twos``.
        self.assertNotEqual(
            self.measured["range_twos"],
            self.measured["twos"],
            "the asset has the same number of pair rows as of nodes storing two indices, so the "
            "two laws this suite keeps apart can no longer be told apart by measurement",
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
        # type: () -> None
        """The fixture has to reach every count a shipped bake reaches, not only the pair.

        Format 4 made this an equality against one number because a shipped row never carried
        anything else. Format 5 carries one range rows and empty rows too, so a fixture that only
        ever writes the pair leaves the short paths -- the element range expansion in
        ``render.geometry``, the per element material column, the mask check -- with no coverage,
        which is the same gap this suite was written to close, now pointing the other way.
        """
        self.assertTrue(
            1 in self.measured["voxel_hist"] and LAW in self.measured["voxel_hist"],
            "the asset's voxel rows carry %s ranges, so a shipped count goes untested"
            % sorted(self.measured["voxel_hist"]),
        )
        self.assertIn(
            0,
            self.measured["voxel_hist"],
            "the asset's voxel rows carry %s ranges; a shipped bake also keeps a level that names "
            "no range at all -- the empty proxy row behind the root's zero-voxel choice -- and the "
            "fixture is the only place the reader meets one outside the shipped files"
            % sorted(self.measured["voxel_hist"]),
        )
        self.assertEqual(
            self.measured["hollow"],
            0,
            "%d rows name a range over nothing, or hold something and name none: 0 ranges is the "
            "empty row and nothing else" % self.measured["hollow"],
        )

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
        published = {tuple(v): int(c) for v, c in stated["material_tuples"]}
        self.assertEqual(
            published,
            self.measured["tuples"],
            "the manifest publishes the material tuples %s and the range table names %s"
            % (sorted(published.items()), sorted(self.measured["tuples"].items())),
        )
        self.assertIn(TUPLE, published, "no row of this asset names the ordered material pair")
        self.assertTrue(
            any(len(key) == 1 for key in published),
            "a format 5 bake keeps voxel rows that name one material, and an asset whose every row "
            "names the pair leaves the single range path of the reader untested: %s"
            % sorted(published)
        )
        self.assertTrue(
            all(max(key, default=-1) < stated["num_materials"] for key in published),
            "the asset names a material outside its own mask of %d: %s"
            % (stated["num_materials"], sorted(published))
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
            self.assertIn("the shipped law is 2 on every mesh row", message)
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
        # the single range helper has its own, shorter floor: a one range row is legal from one
        # element up, and the nothing-to-name case is the empty row, written as an empty list
        with self.assertRaises(ValueError) as caught:
            A.single_range_bricks(0)
        self.assertIn("non empty material range", str(caught.exception))
        self.assertIn("needs 1 element", str(caught.exception))
        self.assertEqual(len(A.single_range_bricks(1)), 1, "a one brick single range row is refused")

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

        Format 5 added a second half to the same fact. The double claim is now refused AT LOAD by
        stage 6 of ``core.container.validate_tree`` (CONTRACT.md 10.86), so ``AtreeResource.load``
        will not hand this file's arrays back at all. The record is therefore cross-checked against
        ``measure_bytes`` -- the fixture's own dtype walk of the payload, independent of the product
        reader -- and the refusal itself is asserted on the same bytes, because a plan the reader
        cannot model is exactly the case where "record equals plan" would be a lie.
        """
        path = harness.unique_path("fixture_shape_node_shared", "shape")
        try:
            manifest = _write(path, shared_levels=1)
            law = manifest["bake_case"].get("node_shape_law")
            self.assertIsNotNone(
                law, "the claimed row asset carries no node shape record either"
            )
            got = measure_bytes(path)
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
            self.assertEqual(
                got["span_total"],
                got["vci_total"],
                "the bytes' spans add to %d and the index array holds %d words"
                % (got["span_total"], got["vci_total"]),
            )
            self.assertEqual(
                law["twos"],
                got["twos"],
                "the recorded count of nodes storing two indices %d is not the node table's %d"
                % (law["twos"], got["twos"]),
            )
            with self.assertRaises(AtreeFormatError) as caught:
                measure(path)
            self.assertIn(
                "claimed by both a leaf and an internal node",
                str(caught.exception),
                "the merged reader refused the double claim asset for a reason other than the "
                "ambiguous space: %s" % caught.exception,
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
        """What parity with a shipped bake can honestly state, measured on both sides.

        The original form compared ten fields for equality between the real tier and the replica.
        That was already false arithmetic under format 4 -- ``write_bake_asset`` lays a full binary
        tree (one internal node per pair of children) where the shipped BVH keeps single-child
        interior nodes, so tier D is 145 branches and 162 rows against the shipped 150 and 167 --
        and equality of COUNTS was never the law the range table states. What this asserts instead:
        the range law holds on the shipped bytes exactly as the census records it (mesh rows the
        pair, voxel rows the {0, 1, 2} split, tiling, distinct pair ids, nothing hollow), the replica
        holds the same law over its own smaller table, the replica reaches every count the shipped
        tier reaches so the reader's branches are exercised on both populations, and the shipped
        side keeps its one order-defiance on record: the two tier C pair rows read (1, 0), which a
        law that demanded (0, 1) on shipped data would have to get wrong.
        """
        if not PARITY_TIERS:
            self.skipTest(_ASSET_NOTE)
        for tag in sorted(self.replicas):
            real = measure(harness.asset_file(tag))
            self.assertEqual(real["untiled"], [], "tier %s ships ranges that do not tile" % tag)
            self.assertEqual(real["group_breaks"], [], "tier %s ships a range table with a gap" % tag)
            self.assertEqual(real["empty"], 0, "tier %s ships a zero length range" % tag)
            self.assertEqual(
                real["hollow"], 0,
                "tier %s ships rows whose range count and element count disagree about holding "
                "anything (%d of them)" % (tag, real["hollow"]),
            )
            self.assertEqual(
                real["dup_pairs"], 0,
                "tier %s ships a two range row that names one material twice" % tag,
            )
            self.assertEqual(
                real["mesh_hist"],
                {LAW: real["mesh_rows"]},
                "tier %s ships %s across its mesh rows, the law is %d on every mesh row"
                % (tag, sorted(real["mesh_hist"].items()), LAW),
            )
            self.assertEqual(
                set(real["voxel_hist"]),
                {0, 1, LAW},
                "tier %s voxel rows reach %s of the counts a v5 bake reaches"
                % (tag, sorted(real["voxel_hist"])),
            )
            self.assertEqual(
                real["tuples"].get(tuple(reversed(TUPLE)), 0),
                2 if tag == "C" else 0,
                "tier %s ships %d reversed pair rows; the census recorded exactly two, on tier C, "
                "and any other count means the shipped files were re-baked"
                % (tag, real["tuples"].get(tuple(reversed(TUPLE)), 0)),
            )
            replica = measure(self.replicas[tag])
            self.assertEqual(replica["untiled"], [], "tier %s replica ranges do not tile" % tag)
            self.assertEqual(
                replica["group_breaks"], [], "tier %s replica range table has a gap" % tag,
            )
            self.assertEqual(replica["empty"], 0, "tier %s replica ships a zero length range" % tag)
            self.assertEqual(
                replica["hollow"], 0, "tier %s replica holds an empty row that names a range" % tag
            )
            self.assertEqual(
                replica["dup_pairs"], 0,
                "tier %s replica has a two range row naming one material twice" % tag,
            )
            self.assertEqual(
                replica["mesh_hist"],
                {LAW: replica["mesh_rows"]},
                "tier %s replica carries %s on its mesh rows" % (tag, sorted(replica["mesh_hist"].items())),
            )
            self.assertEqual(
                set(replica["voxel_hist"]),
                set(real["voxel_hist"]),
                "tier %s replica voxel rows reach %s of the counts and the shipped file reaches %s; "
                "the writer built this half so the short paths run on bake bytes too"
                % (tag, sorted(replica["voxel_hist"]), sorted(real["voxel_hist"])),
            )
            self.assertTrue(
                set(replica["tuples"]) <= {TUPLE, (TUPLE[0],), ()},
                "tier %s replica names material tuples %s; the writer orders its pairs, singles "
                "material 0 and empty levels nothing, so anything else means a new path appeared"
                % (tag, sorted(replica["tuples"])),
            )
            self.assertEqual(
                replica["sum_num"],
                replica["ranges"],
                "tier %s replica: per row counts add to %d, the table holds %d"
                % (tag, replica["sum_num"], replica["ranges"]),
            )
            self.assertLess(
                replica["rows"],
                real["rows"],
                "tier %s replica now claims %d rows against the shipped %d; a full binary tree has "
                "fewer branch nodes than the shipped BVH, so growing past it means a plan moved"
                % (tag, replica["rows"], real["rows"]),
            )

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
                SHIPPED_RANGES[tag],
                "tier %s has %d ranges for %d rows, the census said %d"
                % (tag, real["ranges"], real["rows"], SHIPPED_RANGES[tag]),
            )
            self.assertLess(
                real["ranges"],
                LAW * SHIPPED_ROWS[tag],
                "tier %s has %d ranges, which is the format 4 double per row and not the format 5 "
                "sum of a mesh pair and a voxel row that may name one range or none"
                % (tag, real["ranges"]),
            )
            self.assertEqual(
                [real["mesh_hist"], real["voxel_hist"]],
                [
                    {int(k): v for k, v in SHIPPED_RANGE_HIST[tag][0].items()},
                    {int(k): v for k, v in SHIPPED_RANGE_HIST[tag][1].items()},
                ],
                "tier %s ships %s on the mesh rows and %s on the voxel rows, the census said %s"
                % (tag, sorted(real["mesh_hist"].items()), sorted(real["voxel_hist"].items()),
                   SHIPPED_RANGE_HIST[tag]),
            )

    def test_the_ladder_length_is_a_separate_law_and_it_was_already_right(self):
        """What ``voxel_index_count`` actually is on a shipped bake, stated as a number.

        A range law reading of the census can be mistaken for a claim that every node stores two
        voxel representation indices. It is not: split by node kind (``docs/review/w8_ladder_shape.py``)
        a leaf stores the ladder of its archetype -- 4, 5, 6 or 7 rows in tier A, 4 or 5 in tier D --
        and a branch node stores one, its proxy row. The value 2 names no shipped span at all. The
        shipped file's index array is its own count -- 7292 / 4701 / 3426 / 779 -- and the replica's
        is smaller, because its tree is: what the two populations have in common, and what stayed
        after the round 7 equality was retired, is that the SPANS sum to each array and the ladder
        LENGTHS per node kind are the same set of numbers on both sides.
        """
        if not PARITY_TIERS:
            self.skipTest(_ASSET_NOTE)
        for tag in sorted(self.replicas):
            # Shipped first, replica second: the shipped half of this measurement stands on its own,
            # so it is asserted before the replica is even opened. Nothing is loosened -- both
            # halves are still required.
            real = measure(harness.asset_file(tag))
            self.assertNotEqual(
                real["vci_hist"],
                {LAW: real["nodes"]},
                "tier %s stores exactly %d indices on every node, which contradicts the census this "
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
            self.assertEqual(real["twos"], 0, "tier %s shipped nodes store two on %d" % (tag, real["twos"]))
            replica = measure(self.replicas[tag])
            self.assertEqual(
                replica["span_total"],
                replica["vci_total"],
                "tier %s replica: its node spans add to %d but its own index array holds %d words"
                % (tag, replica["span_total"], replica["vci_total"]),
            )
            self.assertEqual(
                set(replica["leaf_hist"]),
                set(real["leaf_hist"]),
                "tier %s replica leaves reach ladder lengths %s and the shipped file reaches %s; "
                "the ladders come from BAKE_EVIDENCE, so a new length or a missing one means the "
                "replica no longer states the shipped ladder set"
                % (tag, sorted(replica["leaf_hist"]), sorted(real["leaf_hist"])),
            )
            self.assertEqual(
                set(replica["branch_hist"]),
                set(real["branch_hist"]),
                "tier %s branch nodes store proxy spans %s and the replica stores %s, and one level "
                "per branch is the shipped reading both sides have to share"
                % (tag, sorted(real["branch_hist"]), sorted(replica["branch_hist"])),
            )
            self.assertEqual(replica["twos"], 0, "tier %s replica stores two on %d nodes" % (tag, replica["twos"]))

    def test_the_shipped_node_shape_and_its_replica_agree_by_kind(self):
        """The ladder distribution of ``docs/review/w8_ladder_shape.py``, asserted on both sides.

        Three things at once, all of them measurements rather than prose: the shipped file still has
        the histogram the probe recorded -- leaf, branch and total, exactly, and that pin does not
        depend on the replica at all -- the replica reproduces the LEAF half exactly, because the
        ladders and leaf counts come out of ``BAKE_EVIDENCE`` itself, and the branch half agrees in
        its per-kind law with the only count the writer cannot reproduce: a shipped BVH keeps
        single-child interior nodes (tier D: 150 of them for 146 leaves) where
        ``_emit_binary_tree`` lays a full binary tree with leaves minus one, so the difference
        between the two populations is stated AS arithmetic -- every extra shipped branch node
        contributes exactly one proxy row and one index word -- instead of hidden behind an equality
        that was false the day it was written.
        """
        if not PARITY_TIERS:
            self.skipTest(_ASSET_NOTE)
        for tag in sorted(self.replicas):
            # Same ordering rule as the ladder test above: whatever the shipped file can answer is
            # asserted before the replica is opened, so the recorded constants stay pinned
            # regardless of what the writer does.
            real = measure(harness.asset_file(tag))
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
                real["twos"],
                0,
                "tier %s has %d nodes storing exactly two voxel indices, so the round 6 reading was "
                "right and this assertion was written against the wrong field" % (tag, real["twos"]),
            )
            replica = measure(self.replicas[tag])
            self.assertEqual(
                replica["leaf_hist"],
                leaf,
                "tier %s replica leaves store %s, the shipped file and the probe say %s; the ladder "
                "lengths and leaf counts are published in BAKE_EVIDENCE and rebuilt from them, so "
                "this half of the shape is a promise the writer can keep exactly"
                % (tag, sorted(replica["leaf_hist"].items()), sorted(leaf.items())),
            )
            self.assertEqual(
                replica["twos"],
                0,
                "tier %s replica stores two on %d nodes" % (tag, replica["twos"]),
            )
            self.assertTrue(
                all(value == BRANCH_LEVELS for value in replica["branch_hist"]),
                "tier %s replica branch nodes store %s, and a proxy span is %d level%s"
                % (tag, sorted(replica["branch_hist"].items()), BRANCH_LEVELS,
                   "s" if BRANCH_LEVELS != 1 else ""),
            )
            # The writer's tree law, stated on the replica's own numbers: full binary means the
            # branch nodes are exactly the leaves minus one, which is the one structural fact the
            # shipped BVHs do not carry and the reason the counts below differ.
            self.assertEqual(
                replica["internals"],
                replica["leaves"] - 1,
                "tier %s replica has %d branch nodes for %d leaves, so it is no longer the full "
                "binary tree whose difference from the shipped BVH the next assertion computes"
                % (tag, replica["internals"], replica["leaves"]),
            )
            self.assertEqual(
                real["vci_total"] - replica["vci_total"],
                (real["internals"] - replica["internals"]) * BRANCH_LEVELS,
                "tier %s: the index arrays differ by %d words for %d extra branch nodes at %d word"
                "s each -- the whole gap has to be the shipped BVH's single-child interiors, and a"
                " remainder means a span stopped storing its ladder or its proxy"
                % (tag, real["vci_total"] - replica["vci_total"], real["internals"] - replica["internals"],
                   BRANCH_LEVELS),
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
