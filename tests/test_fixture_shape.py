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

1. the law itself, on the fixture's own bytes, measured through ``synth_atree.asset_tables`` and not
   through the writer's plan, so a writer that believes it split and did not is caught;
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

#: The four shipped tiers, in the order the review note lists them.
TIERS = ("A", "B", "C", "D")

#: ``representations`` on the four shipped files, counted off the bytes by
#: ``docs/review/w5_dev4_range_law.txt`` and re-measured by the asset case below. They are here so the
#: printed table has a column to fail against on a machine that has no assets.
SHIPPED_ROWS = {"A": 1236, "B": 842, "C": 637, "D": 165}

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
    # measurement settles both questions from one read.
    nodes = tables[S.ARRAY_NAMES[S.SLOT_NODES]]
    vci_hist = {}
    for value in nodes["voxel_index_count"].tolist():
        vci_hist[int(value)] = vci_hist.get(int(value), 0) + 1
    return {
        "hist": hist,
        "tuples": tuples,
        "empty": empty,
        "untiled": untiled,
        "group_breaks": breaks,
        "ranges": int(len(ranges)),
        "rows": int(len(reps)),
        "nodes": int(len(nodes)),
        "vci_hist": vci_hist,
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
        voxel representation indices. It does not: a leaf stores one, an internal node stores the
        length of its ladder, and the shipped values run 1, 5, 6, 7, 8 and 9. The fixture already
        reproduced that histogram exactly -- the round 6 census compared
        ``voxel_representation_indices`` at 8888 / 5656 / 4039 / 920 and found no difference -- so
        the shape that was missing is the range split, and pinning the ladder length here keeps the
        two from being confused again.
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
                1,
                real["vci_hist"],
                "tier %s has no node with a one level span, which contradicts every shipped read "
                "so far" % tag,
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


def print_histogram() -> int:
    """The table ``docs/review/w6_fixture_shape.md`` quotes, in the census file's own columns.

    Writes replicas under ``cache/selftest`` and reads the shipped assets. A machine without the
    assets prints the replica half and names the tier whose shipped side was not measured, rather
    than leaving a blank line that reads like agreement.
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
            continue
        real = measure(harness.asset_file(tag))
        print(_line(tag, "real", real))
        print(_line(tag, "replica", rep))
        print("%s node shape   real vci_hist=%-42s replica vci_hist=%-42s indices=%d/%d"
              % (tag, repr(dict(sorted(real["vci_hist"].items()))),
                 repr(dict(sorted(rep["vci_hist"].items()))),
                 real["vci_total"], rep["vci_total"]))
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
