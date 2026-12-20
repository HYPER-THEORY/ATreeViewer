"""The whole-asset frame verb on a proxy root no shipped asset is needed to make.

``node draw all`` names every node whose chosen representation row stores at least one vertex or
voxel, and it falls back to naming the roots when no node stores anything.  The first half of that
rule is a claim about a tree whose root closes with a coarse proxy row, and the only file carrying
one was the shipped bake: :mod:`tests.test_cli_draw_cover` reads tier D and raises ``SkipTest``
without it.  The synthetic stand-ins were no substitute, because they give their root a NON empty
proxy row, so on those bytes "every storing node" and "the roots" name the same set and the rule
passes by accident.

Both halves are pinned here on files the fixture layer writes in milliseconds:

* ``synth_assets.write_bake_asset`` with ``internal_levels=1`` closes the tree with the empty row
  of the format 5 range law.  Its root therefore resolves to a row holding zero vertices and zero
  voxels while three leaves hold a mesh row and the inner branch holds a pair row: five nodes, four
  of which carry the asset.
* ``synth_assets.write_hollow_asset`` is the shape no earlier writer could state -- every node has
  a row and no row holds anything -- which is the only way to reach the fallback half without a
  shipped file.

No shipped asset is opened, read, or needed by this module, and nothing writes outside
``cache/selftest``.  Measured cost is the fixture's own: two assets of three to five nodes and two
32x24 frames, which share the device the suites before this one already warmed.
"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for entry in (ROOT, HERE, os.path.join(ROOT, "tests", "fixtures")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import harness  # noqa: E402
import synth_assets as A  # noqa: E402
from atreeviewer.cli import controller as controller_module  # noqa: E402

_SIZE_FIELDS = ("num_verts", "num_voxels")
#: The plan the premise asset is written from.  Two archetypes is the cheapest bake that still
#: separates a leaf's mesh row from a branch's proxy, and ``internal_levels=1`` is what leaves the
#: root with the empty proxy alone, so that "coarsest of the span" and "the only row" agree.
BAKE_PLAN = {
    "archetypes": 2,
    "ladders": [2, 2],
    "leaves": [2, 1],
    "internal_levels": 1,
    "compress": False,
}


def one(controller, line):
    # type: (object, str) -> dict
    """The data of the last reply of one command line, refusing out loud if it failed."""
    replies = controller.run_line(line)
    ok, _name, data, _ms, err = replies[-1]
    if not ok:
        raise AssertionError("'%s' refused: %s" % (line, err))
    return data


def chosen_sizes(controller, node):
    # type: (object, int) -> tuple
    """What the row this node would draw stores, read through the same two doors the verb reads.

    ``chosen_representation`` then ``representation`` is how :meth:`HeadlessController.draw_all`
    decides, so the expectation is derived from the asset rather than from a list of node ids that
    would have to be edited the moment the writer's layout moves.
    """
    chosen = controller.chosen_representation(int(node))
    if chosen is None:
        # A node that resolves to no row at all stores nothing, which is the same answer to the
        # verb's rule; the None row stays visible so a caller can tell it from an empty row.
        return (None, (0, 0))
    record = controller.resource.representation(int(chosen))
    return (chosen, tuple(int(record[name]) for name in _SIZE_FIELDS))


def storing_nodes(controller, total):
    # type: (object, int) -> list
    """Every node whose chosen row holds a vertex or a voxel."""
    return [node for node in range(total) if sum(chosen_sizes(controller, node)[1]) > 0]


def skipped_nodes(controller, total):
    # type: (object, int) -> list
    """Every node whose chosen row holds nothing, which is the class the verb is meant to drop."""
    return [node for node in range(total) if sum(chosen_sizes(controller, node)[1]) == 0]


def root_nodes(controller):
    # type: (object) -> list
    """The roots as the asset states them: the nodes nobody names as a child."""
    rows = one(controller, "nodes %d" % controller.node_count())["items"]
    named = {int(child) for row in rows for child in row["children"]}
    return sorted({int(row["node"]) for row in rows} - named)


class ProxyRootDrawAllTest(unittest.TestCase):
    """A bake the fixture closed with an empty proxy row, driven through the CLI.

    This is the case the shipped tier could not make offline: the root's own row stores nothing, so
    naming the roots is a blank frame and naming the storing nodes is the asset.
    """

    @classmethod
    def setUpClass(cls):
        cls.path = harness.unique_path("cli_draw_proxy_bake", "draw_proxy")
        cls.manifest = A.write_bake_asset(cls.path, **BAKE_PLAN)
        cls.case = cls.manifest["bake_case"]
        cls.controller = controller_module.HeadlessController()
        one(cls.controller, "load %s" % cls.path.replace("\\", "/"))
        cls.total = cls.controller.node_count()
        cls.roots = root_nodes(cls.controller)
        cls.root = cls.roots[0]

    @classmethod
    def tearDownClass(cls):
        controller = getattr(cls, "controller", None)
        if controller is not None:
            controller.dispose()
        if os.path.isfile(cls.path):
            os.remove(cls.path)

    def test_the_written_file_closes_with_a_root_row_that_stores_nothing(self):
        # type: () -> None
        """The premise, read back from the file this class wrote a moment ago."""
        self.assertEqual(len(self.roots), 1, "this premise needs one root, the tree says %s" % self.roots)
        row, sizes = chosen_sizes(self.controller, self.root)
        self.assertEqual(
            sizes, (0, 0),
            "the root's chosen row %s stores %s, so naming the roots would not be a blank frame "
            "and this suite would be pinning nothing" % (row, sizes),
        )
        storing = storing_nodes(self.controller, self.total)
        self.assertGreaterEqual(
            len(storing), 2,
            "only %s of %d nodes store geometry, so there is nothing to name but the root"
            % (storing, self.total),
        )
        self.assertNotIn(self.root, storing, "the root stores something, which the assertion above denies")
        # The empty row is the proxy the writer planned, and the writer states it as its own fact:
        # one row of the file names no material range at all, and it is the first proxy.
        self.assertEqual(
            row, self.case["proxy_rows"][0],
            "the root draws %s, which is not the coarse proxy row %s the plan laid"
            % (row, self.case["proxy_rows"]),
        )
        self.assertEqual(self.case["material_range_law"]["empty_rows"], 1, self.case["material_range_law"])
        self.assertEqual(self.case["node_shape_law"]["empty_spans"], 0, self.case["node_shape_law"])

    def test_draw_all_names_the_storing_nodes_and_leaves_the_proxy_root_out(self):
        # type: () -> None
        one(self.controller, "node draw none")
        reply = one(self.controller, "node draw all")
        expected = storing_nodes(self.controller, self.total)
        self.assertEqual(
            reply["drawn"], expected,
            "the whole-asset verb named %s; the rows that store geometry are %s"
            % (reply["drawn"], expected),
        )
        self.assertEqual(reply["changed"], expected, "an empty frame should take the whole answer as new")
        self.assertNotIn(
            self.root, reply["drawn"],
            "the root's coarse proxy row %s stores neither vertices nor voxels, and naming it "
            "uploads an empty geometry" % chosen_sizes(self.controller, self.root)[0],
        )
        self.assertLess(
            reply["drawn_count"], self.total,
            "every node was named, so the verb did not read the rows: %s of %d"
            % (reply["drawn_count"], self.total),
        )
        self.assertEqual(
            skipped_nodes(self.controller, self.total), [self.root],
            "this asset is meant to hold exactly one empty proxy, the root's",
        )
        self.assertEqual(
            [node for node in reply["drawn"] if node in self.roots], [],
            "the verb answered with the roots again, which is the rule this file exists to replace",
        )

    def test_the_proxy_root_alone_paints_nothing_and_the_named_nodes_paint(self):
        # type: () -> None
        """What the rule is worth to a person: the frame, not the reply.

        The old naming put the one root on the frame, and the one root is an empty proxy, so a
        viewer built on it showed an empty window over an asset that has geometry in it.
        """
        one(self.controller, "node draw none")
        one(self.controller, "node draw %d" % self.root)
        roots_only = one(self.controller, "render 32 24")
        self.assertEqual(roots_only["items"], 1, roots_only)
        harness.assert_undrawn(roots_only["pixels"], "the frame named by the roots alone")
        one(self.controller, "node draw none")
        reply = one(self.controller, "node draw all")
        whole = one(self.controller, "render 32 24")
        self.assertEqual(whole["items"], reply["drawn_count"], whole)
        coverage = harness.assert_geometry_drawn(whole["pixels"], what="the whole-asset frame")
        self.assertGreater(
            whole["pixels"]["covered_pixels"], roots_only["pixels"]["covered_pixels"],
            "naming the storing nodes painted %s pixels and naming the root painted %s, so this "
            "asset does not separate the two rules"
            % (whole["pixels"]["covered_pixels"], roots_only["pixels"]["covered_pixels"]),
        )
        self.assertGreater(coverage, 0.0, coverage)


class HollowFallbackTest(unittest.TestCase):
    """A tree in which nothing stores anything, which is the only road to the fallback.

    ``write_bake_asset`` cannot state this shape -- every one of its leaves carries a mesh row --
    so the fixture layer gained ``write_hollow_asset`` for it: one empty row per node, the mesh
    lane left absent on the leaves, which FORMAT.md 7 permits and no shipped tier uses.
    """

    @classmethod
    def setUpClass(cls):
        cls.path = harness.unique_path("cli_draw_proxy_hollow", "draw_proxy")
        cls.manifest = A.write_hollow_asset(cls.path, leaves=3, compress=False)
        cls.case = cls.manifest["hollow_case"]
        cls.controller = controller_module.HeadlessController()
        one(cls.controller, "load %s" % cls.path.replace("\\", "/"))
        cls.total = cls.controller.node_count()
        cls.roots = root_nodes(cls.controller)

    @classmethod
    def tearDownClass(cls):
        controller = getattr(cls, "controller", None)
        if controller is not None:
            controller.dispose()
        if os.path.isfile(cls.path):
            os.remove(cls.path)

    def test_no_node_of_the_hollow_file_stores_anything(self):
        # type: () -> None
        """The fallback premise: a row for every node and nothing in any of them."""
        self.assertEqual(self.case["store_rows"], [], self.case)
        self.assertEqual(self.case["nodes"], self.total, self.case)
        for node in range(self.total):
            row, sizes = chosen_sizes(self.controller, node)
            self.assertIsNotNone(
                row,
                "node %d resolves to no row at all, so this file tests the absent choice rather "
                "than the empty one the fallback is stated over" % node,
            )
            self.assertEqual(
                sizes, (0, 0),
                "node %d resolves to row %s, which stores %s, so draw_all has a reason to name it "
                "and the fallback is not being measured" % (node, row, sizes),
            )
        self.assertEqual(storing_nodes(self.controller, self.total), [])

    def test_draw_all_answers_with_the_roots_instead_of_an_empty_set(self):
        # type: () -> None
        one(self.controller, "node draw none")
        reply = one(self.controller, "node draw all")
        self.assertEqual(
            reply["drawn"], self.roots,
            "nothing in this asset stores geometry, so the verb was to name the roots %s and it "
            "answered %s" % (self.roots, reply["drawn"]),
        )
        self.assertGreater(reply["drawn_count"], 0, "the fallback left the frame empty: %s" % reply)
        self.assertLess(reply["drawn_count"], self.total, reply)
        for node in self.roots:
            # The root of a hollow tree stores nothing, so naming it here is the fallback speaking
            # and not the storing rule: the two answers are the opposite way round on the bake asset
            # above, which is what makes both cases worth running.
            self.assertIn(node, skipped_nodes(self.controller, self.total))


if __name__ == "__main__":
    unittest.main()
