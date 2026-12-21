"""The whole-asset frame verb against the shipped format 5 trees.

Format 5 closes every tree with a coarse proxy row that stores no vertices, and it gives every
other node a row of its own, so "draw the asset" cannot mean "draw the roots and stop".  These
cases read the shipped tiers through the command path, so they hold without the synthetic fixture
layer, and they draw tier D: it is the smallest of the four, and naming its geometry-bearing nodes
costs this module a couple of seconds on this machine.  No shipped absolute count is pinned here,
because the counts are a property of the bake and the assertions are not.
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


def one(controller, line):
    # type: (object, str) -> dict
    """The data of the last reply of one command line, refusing out loud if it failed."""
    replies = controller.run_line(line)
    self_ok, _name, data, _ms, err = replies[-1]
    if not self_ok:
        raise AssertionError("'%s' refused: %s" % (line, err))
    return data


class DrawAllCoverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # type: () -> None
        if not harness.has_asset(TIER):
            raise unittest.SkipTest("tier %s is not present to draw" % TIER)
        cls.controller = controller_module.HeadlessController()
        one(cls.controller, "load %s" % harness.asset_file(TIER))


    def test_the_cover_paints_a_frame(self):
        # type: () -> None
        controller = self.controller
        one(controller, "node draw all")
        pixels = one(controller, "render 64 48")["pixels"]
        self.assertGreater(pixels["covered_pixels"], 0,
                           "the whole-asset verb left a blank frame: %s" % pixels["coverage"])
        # The floor is the one that mattered: naming the roots alone painted nothing at all, and a
        # frame that answers a shaded asset with one flat tone is the same failure in another costume.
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
