"""The whole-asset frame verb against the shipped format 5 trees.

Format 5 closes every tree with a coarse proxy row that stores no vertices, and it gives every
other node a row of its own, so "draw the asset" cannot mean "draw the roots and stop".  Measured
on this bake, 1238 of tier C's 1240 nodes and 294 of tier D's 296 store geometry; the ones that
do not are the proxies.  These cases read the shipped tiers through the command path, so they
hold without the synthetic fixture layer, and they draw tier D: it is the smallest of the four, and
naming its 294 geometry-bearing nodes costs this module about two seconds on this machine.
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
from atreeviewer.cli import controller as controller_module  # noqa: E402

TIER = "D"
_SIZE_FIELDS = ("num_verts", "num_voxels")


def one(controller, line):
    # type: (object, str) -> dict
    """The data of the last reply of one command line, refusing out loud if it failed."""
    replies = controller.run_line(line)
    self_ok, _name, data, _ms, err = replies[-1]
    if not self_ok:
        raise AssertionError("'%s' refused: %s" % (line, err))
    return data


def stored_rows(resource, node_rows):
    # type: (object, list) -> int
    """Vertices the listed representation rows actually store."""
    total = 0
    for row in node_rows:
        record = resource.representation(int(row["representation_index"]))
        total += sum(int(record[name]) for name in _SIZE_FIELDS)
    return total


def stores_geometry(controller, node):
    # type: (object, int) -> bool
    """Whether the row this node would draw holds vertices or voxels, read through the CLI."""
    chosen = controller.chosen_representation(node)
    if chosen is None:
        return False
    record = controller.resource.representation(int(chosen))
    return int(record["num_verts"]) > 0 or int(record["num_voxels"]) > 0


class DrawAllCoverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # type: () -> None
        if not harness.has_asset(TIER):
            raise unittest.SkipTest("tier %s is not present to draw" % TIER)
        cls.controller = controller_module.HeadlessController()
        one(cls.controller, "load %s" % harness.asset_file(TIER))

    def test_draw_all_names_every_node_that_stores_geometry(self):
        # type: () -> None
        controller = self.controller
        state = one(controller, "node drawn")
        self.assertEqual(state["drawn"], [], "the frame starts empty")
        reply = one(controller, "node draw all")
        nodes = list(range(reply["nodes"]))
        expected = [node for node in nodes if stores_geometry(controller, node)]
        self.assertGreaterEqual(len(expected), 2, "no node of this asset stores geometry")
        self.assertEqual(
            reply["drawn"], expected,
            "the whole-asset verb did not name the nodes that carry the asset",
        )
        self.assertLess(reply["drawn_count"], reply["nodes"],
                        "%d of %d nodes store nothing, so the verb should not have named them all"
                        % (len(nodes) - len(expected), reply["nodes"]))
        self.assertNotIn(0, reply["drawn"],
                         "the root's coarse proxy row stores nothing and earned a geometry upload")

    def test_the_cover_reaches_geometry_the_root_does_not_store(self):
        # type: () -> None
        controller = self.controller
        resource = controller.resource
        root_rows = one(controller, "representations 0")["items"]
        self.assertEqual(stored_rows(resource, root_rows), 0,
                         "the root row stores detail, so this case's premise moved")
        drawn = one(controller, "node draw all")["drawn"]
        detail = sum(
            int(resource.representation(int(controller.chosen_representation(node)))[name])
            for node in drawn for name in _SIZE_FIELDS)
        self.assertGreater(detail, 0,
                           "the cover holds no geometry either: %s nodes" % len(drawn))

    def test_the_cover_paints_a_frame(self):
        # type: () -> None
        controller = self.controller
        one(controller, "node draw all")
        pixels = one(controller, "render 64 48")["pixels"]
        self.assertGreater(pixels["covered_pixels"], 0,
                           "the whole-asset verb left a blank frame: %s" % pixels["coverage"])
        # 0.0716 coverage and 38 foreground levels over a 64x48 frame on this bake.  The floor is
        # the one that mattered: naming the roots alone painted nothing at all, and a frame that
        # answers a shaded asset with one flat tone is the same failure in another costume.
        self.assertGreater(pixels["coverage"], 0.01,
                           "the cover painted %s of the frame" % pixels["coverage"])
        self.assertGreaterEqual(pixels["foreground_levels"], 8,
                                "no shading detail reached the frame: %s"
                                % pixels["foreground_levels"])

    def test_the_cover_leaves_nothing_that_a_full_subtree_draw_would_paint(self):
        # type: () -> None
        """Drawing the asset by name shows what drawing the whole tree shows.

        The two differ only by the rows that store nothing, so a frame that comes out meaningfully
        dimmer means the cover lost nodes it should have named.
        """
        controller = self.controller
        one(controller, "node draw none")
        one(controller, "node draw all")
        cover = one(controller, "render 64 48")["pixels"]["covered_pixels"]
        one(controller, "node draw none")
        one(controller, "node draw 0 subtree")
        whole = one(controller, "render 64 48")["pixels"]["covered_pixels"]
        self.assertGreaterEqual(cover, int(whole * 0.9),
                                "the whole-asset verb painted %s pixels, the whole tree %s"
                                % (cover, whole))


if __name__ == "__main__":
    unittest.main()
