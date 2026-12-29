"""dev1b: the GPU cull's own survivor count, read back once after a settled frame.

`arp_vis_cells.wgsl`'s header quotes "196,479 of 2,336,559 boxes survive". The 2,336,559 is
the row table's live box count (``cell_boxes``); the 196,479 came from a numpy re-implementation
of the corner test against the live draw set (``cache/mine4/subtexel.py``), written BEFORE the
cull ran on a card, and it has never been checked against what the cull itself computes. The
draw's instance count -- the survivor list's length -- is computed on the GPU into lane 1 of the
16 byte argument buffer and is deliberately never read back in production. This probe reads it
ONCE after the frame settles, the way a debug tool may, without changing the shipped encode.

    QT_QPA_PLATFORM=offscreen ATREEVIEWER_FULL=1 \
      ATREEVIEWER_ASSETS=F:/PerLeafLab/ATreeViewer/assets/yoshino_cherry_01 \
      PY tools/cell_survivors.py
"""

from __future__ import annotations

import json
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "avc", os.path.join(ROOT, "tools", "arp_visual_check.py"))
avc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(avc)


def _args_lane1(device, args_buffer):
    """Lane 1 (the instance count the bases dispatch wrote) via one staging copy."""
    staging = device.create_buffer(size=16, usage=1 | 8)  # MAP_READ | COPY_DST
    encoder = device.create_command_encoder()
    encoder.copy_buffer_to_buffer(args_buffer, 0, staging, 0, 16)
    device.queue.submit([encoder.finish()])
    staging.map_sync("read")
    raw = bytes(staging.read_mapped(0, 16))
    staging.unmap()
    lanes = struct.unpack("<4I", raw)
    return lanes


def main():
    from atreeviewer.render.device import get_device

    width, height = 1280, 720
    asset, tier = avc.resolve_asset("D")
    scene = avc.PictureHarness(asset, width, height, "base_color",
                               materials=True, budget=3000.0)
    scene.open()
    drawn = scene.set_draw_nodes("voxel0", "leaves")
    fit = scene.fit_subject(0.80)
    scene.apply(True, [("taa.enable", "false"), ("smaa.threshold", "1.0"),
                       ("vis.cells", "true")])
    scene.push()
    for _ in range(4):
        scene.sample()

    device = get_device()[1]
    pair = scene.renderer._arp.stage("visibility")
    stage = pair.members[0][1]
    args_buffer = stage._cell_args_buffer
    lanes = _args_lane1(device, args_buffer)

    stats = scene.renderer_stats() or {}
    arp = stats.get("arp") or {}
    stages = (arp.get("stages") or {})
    vis_stats = dict(stages.get("visibility") or {})
    for member in (vis_stats.get("members") or {}).values():
        if isinstance(member, dict):
            for key, value in member.items():
                vis_stats.setdefault(key, value)
    out = {
        "args_lanes_u32": list(lanes),
        "survivor_boxes": lanes[1],
        "cell_boxes": vis_stats.get("cell_boxes"),
        "cell_rows": vis_stats.get("cell_rows"),
        "cell_blocks": vis_stats.get("cell_blocks"),
        "cell_list_bytes": vis_stats.get("cell_list_bytes"),
        "cell_scratch_bytes": vis_stats.get("cell_scratch_bytes"),
        "index_slots_unculled_one_frame": vis_stats.get("index_slots"),
        "frames": arp.get("frames"),
        "notes": [str(t) for t in (arp.get("notes") or [])],
        "draw_set": {k: drawn.get(k) for k in ("named_nodes", "chosen", "items")},
        "framing": {k: fit.get(k) for k in ("target", "extent", "coverage")},
    }
    boxes = out["cell_boxes"]
    if boxes and out["survivor_boxes"]:
        out["box_survival_ratio"] = round(out["survivor_boxes"] / float(boxes), 6)
        out["box_culled_ratio"] = round(1.0 - out["survivor_boxes"] / float(boxes), 6)
        out["slots_unculled"] = boxes * 36
        out["slots_surviving"] = out["survivor_boxes"] * 36
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
