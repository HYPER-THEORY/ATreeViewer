"""dev1b: re-measure the material-range intersection on the test's own terms.

`tests/test_advrender_acceptance.py::TestArpFrame::test_every_material_range_of_a_body_
reaches_the_picture` asserts `intersection / union > 0.90` between the shipped chain's
painted mask and the ARP frame's painted mask on the two-range brick body. The predecessor
red at 0.812 with `vis.cells` on; the binding commits (`6adc494`, `32db106`) claim that
fixed. The default is off, so the test passing says nothing about the cull: this probe
drives the same fixture with the switch both ways and prints the ratios.

    QT_QPA_PLATFORM=offscreen ATREEVIEWER_FULL=1 \
      ATREEVIEWER_ASSETS=F:/PerLeafLab/ATreeViewer/assets/yoshino_cherry_01 \
      PY tools/matrange_ab.py
"""

from __future__ import annotations

import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from atreeviewer.render import offscreen  # noqa: E402


def main():
    from tests.test_advrender_acceptance import TestArpFrame

    case = TestArpFrame("test_every_material_range_of_a_body_reaches_the_picture")
    case.setUp()
    try:
        shipped = case.multi_range_renderer()
        ship = offscreen.render_to_array(shipped)
        ship_mask = ship[:, :, 3] > 0
        rows = []
        for cells in (False, True):
            renderer, arp = case.multi_range_arp_frame(**{"vis.cells": cells})
            arp_mask = case.painted(arp)
            intersection = int((arp_mask & ship_mask).sum())
            union = int((arp_mask | ship_mask).sum())
            arp_only = int((arp_mask & ~ship_mask).sum())
            ship_only = int((ship_mask & ~arp_mask).sum())
            stage = dict(renderer._arp.stage("visibility").members) \
                if renderer._arp is not None else {}
            vis = stage.get("visibility") or {}
            rows.append({
                "vis.cells": cells,
                "intersection": intersection,
                "union": union,
                "ratio": round(intersection / float(max(union, 1)), 6),
                "arp_texels": int(arp_mask.sum()),
                "ship_texels": int(ship_mask.sum()),
                "arp_only": arp_only,
                "ship_only": ship_only,
                "index_slots": vis.get("index_slots"),
                "draws": vis.get("draws"),
                "draw_calls": vis.get("draw_calls"),
                "cell_boxes": vis.get("cell_boxes"),
            })
            print(json.dumps(rows[-1]), flush=True)
        floor = 0.90
        verdict = all(r["ratio"] > floor for r in rows)
        print("VERDICT both arms over %.2f: %s" % (floor, verdict))
        return 0 if verdict else 1
    finally:
        case.doCleanups()


if __name__ == "__main__":
    raise SystemExit(main())
