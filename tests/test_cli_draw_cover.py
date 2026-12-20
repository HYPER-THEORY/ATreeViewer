"""The whole-asset frame verb against the shipped format 5 trees.

Format 5 closes every tree with a coarse proxy row that stores no vertices, so "draw the
asset" cannot mean "draw the roots and stop".  Measured on this bake, the roots alone upload
one empty geometry and paint a blank frame, which is what the descent in
``HeadlessController.draw_all`` exists to prevent.  These cases read the shipped tiers
through the command path, so they hold without the synthetic fixture layer.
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

TIERS = ("A", "B", "C", "D")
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


class DrawAllCoverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.present = [tier for tier in TIERS if harness.has_asset(tier)]
        if not cls.present:
            raise unittest.SkipTest("no shipped tier is present to draw")
        cls.sessions = {}
        for tier in cls.present:
            controller = controller_module.HeadlessController()
            one(controller, "load %s" % harness.asset_file(tier))
            cls.sessions[tier] = controller

    def test_draw_all_names_a_cover_smaller_than_the_tree(self):
        # type: () -> None
        for tier in self.present:
            controller = self.sessions[tier]
            state = one(controller, "node drawn")
            self.assertEqual(state["drawn"], [], "%s starts with an empty frame" % tier)
            reply = one(controller, "node draw all")
            self.assertGreaterEqual(reply["drawn_count"], 2,
                                    "%s drew only %s" % (tier, reply["drawn"]))
            self.assertLess(reply["drawn_count"], reply["nodes"],
                            "%s took the whole tree of %d nodes" % (tier, reply["nodes"]))
            self.assertIn(0, reply["drawn"],
                          "%s dropped its root, which is what the verb promises to draw" % tier)

    def test_the_cover_reaches_geometry_the_root_does_not_store(self):
        # type: () -> None
        for tier in self.present:
            controller = self.sessions[tier]
            resource = controller.resource
            root_rows = one(controller, "representations 0")["items"]
            self.assertEqual(stored_rows(resource, root_rows), 0,
                             "%s's root row stores detail, so this case's premise moved" % tier)
            drawn = one(controller, "node draw all")["drawn"]
            detail = sum(
                stored_rows(resource, one(controller, "representations %d" % node)["items"])
                for node in drawn)
            self.assertGreater(detail, 0,
                               "%s's cover holds no geometry either: %s" % (tier, drawn))

    def test_the_cover_paints_a_frame(self):
        # type: () -> None
        controller = self.sessions["D" if "D" in self.present else self.present[0]]
        one(controller, "node draw all")
        frame = one(controller, "render 64 48")
        pixels = frame["pixels"]
        self.assertGreater(pixels["covered_pixels"], 0,
                           "the whole-asset verb left a blank frame: %s" % pixels["coverage"])
        self.assertGreater(pixels["foreground_levels"], 1,
                           "no shading detail reached the frame: %s" % pixels["foreground_levels"])


if __name__ == "__main__":
    unittest.main()
