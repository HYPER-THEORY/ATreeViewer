"""Task 1 proof: is `vis.cells` pixel-free? One session, one camera, both switch states.

The claim in fadd533 is that a culled voxel box covers no sample centre of the visibility
target, so it stores no id and writes no depth, so the FRAME is the same bytes whether the box
is submitted or not. That is a byte-level claim and it deserves a byte-level answer, at both
arms and both framings, with the differing-byte count stated rather than a verdict word.

One process, one renderer, one fitted camera. The pair is taken with `taa.enable false` and
`smaa.threshold 1.0` so the AA chain cannot average a real difference into invisibility, and
again at the shipped ARP defaults so the claim is also checked on the frame a person sees.
The switch is flipped through the CLI grammar (`arp vis.cells <bool>`), which is what re-plans
the draw set: `raster.py` carries the answer in the set identity on purpose.

    PY=/c/Users/tianyi.he/AppData/Local/Programs/Python/Python311/python.exe
    QT_QPA_PLATFORM=offscreen ATREEVIEWER_FULL=1 \
      ATREEVIEWER_ASSETS=F:/PerLeafLab/ATreeViewer/assets/yoshino_cherry_01 \
      "$PY" tools/ab_cells.py --arm voxel0 --fill 0.80 --tag acc
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_spec = importlib.util.spec_from_file_location(
    "avc", os.path.join(ROOT, "tools", "arp_visual_check.py"))
avc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(avc)


def _arr(pixels):
    a = np.asarray(pixels)
    return a


def _diff(left, right):
    """Byte and texel truth about two frames of the same shape."""
    a, b = _arr(left), _arr(right)
    if a.shape != b.shape:
        return {"error": "shape %s against %s" % (a.shape, b.shape)}
    same_shape = a.shape
    per_byte = (a != b)
    differing_bytes = int(per_byte.sum())
    if a.ndim == 3:
        per_texel = per_byte.any(axis=2)
    else:
        per_texel = per_byte
    texels = int(per_texel.sum())
    total_texels = int(per_texel.size)
    total_bytes = int(a.size)
    if differing_bytes:
        delta = np.abs(a.astype(np.int32) - b.astype(np.int32))
        maximum = int(delta.max())
        dsum = int(delta.sum())
        coords = np.argwhere(per_texel)
        box = [int(coords[:, 1].min()), int(coords[:, 0].min()),
               int(coords[:, 1].max()) + 1, int(coords[:, 0].max()) + 1]
        tex = np.argwhere(per_texel)
        where = {"rows": sorted(set(int(y) for y in coords[:, 0]))[:12],
                 "cols": sorted(set(int(x) for x in coords[:, 1]))[:12],
                 "texels": [[int(y), int(x), [int(v) for v in a[y, x]],
                             [int(v) for v in b[y, x]]]
                            for (y, x) in tex[:24]]}
    else:
        maximum = 0
        dsum = 0
        box = None
        where = {}
    return {"shape": list(same_shape), "total_texels": total_texels,
            "total_bytes": total_bytes, "differing_bytes": differing_bytes,
            "differing_texels": texels, "max_channel_delta": maximum,
            "abs_delta_sum": dsum, "bbox": box, "sample": where}


def _vis_lane(renderer):
    """The visibility stage's own counter block, unwrapped from the StagePair nesting."""
    arp = (renderer.stats() or {}).get("arp") or {}
    stages = arp.get("stages") or {}
    vis = dict(stages.get("visibility") or {})
    for member in (vis.get("members") or {}).values():
        if isinstance(member, dict):
            for key, value in member.items():
                vis.setdefault(key, value)
    return vis


_CUM = ("index_slots", "primitives", "vertex_slots", "vertex_records", "draws_culled",
        "draws_skipped", "frames", "cell_dispatches", "cell_calls", "draw_set_switches",
        "pipeline_binds", "cell_capacity_refused", "cell_grid_refused")
# Everything else the lane publishes is a LAST PLAN value, not a running total: cell_rows,
# cell_boxes, cell_blocks, draws, draw_calls, instances, the buffer sizes and the pipeline
# tables. Differencing those produces a number about nothing, so they pass through unchanged.


def _slots(renderer):
    """The visibility lane's integer counters, read after the frames this state drew."""
    lane = _vis_lane(renderer)
    return dict((key, value) for key, value in lane.items() if isinstance(value, int))


def _slots_delta(before, after):
    out = {}
    for key, value in after.items():
        base = before.get(key)
        if key in _CUM and isinstance(base, int):
            out[key] = value - base
        else:
            out[key] = value
    return out



def shoot(scene, name, sets, frames):
    """One state at the pose the scene already holds, sampled `frames` times."""
    slots_before = _slots(scene.renderer)
    frames_before = scene.arp_frames()
    applied = scene.apply(True, sets)
    refusals = applied["refusals"]
    if refusals:
        print("REFUSED %s: %s" % (name, refusals), flush=True)
    series = []
    scene.push()
    series.append(scene.sample())
    for _ in range(max(0, frames - 1)):
        series.append(scene.sample())
    from atreeviewer.render.offscreen import save_png
    out_dir = os.path.join(ROOT, "cache", "probe1", "ab")
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    path = os.path.join(out_dir, "%s.png" % name)
    save_png(series[-1], path)
    stats = scene.renderer_stats() or {}
    arp = stats.get("arp") or {}
    view, proj = scene.camera_pair()
    metrics = avc.frame_metrics(series[-1], view, proj)
    cam = np.asarray([np.asarray(view).reshape(-1), np.asarray(proj).reshape(-1)])
    return {"name": name, "pixels": series[-1], "png": path,
            "sha256": avc.sha256_file(path),
            "slots": _slots_delta(slots_before, _slots(scene.renderer)),
            "encodes": int(scene.arp_frames() - frames_before),
            "frames": int(arp.get("frames") or 0),
            "notes": [str(t) for t in (arp.get("notes") or [])],
            "state": {k: v for k, v in (applied["renderer_state"] or {}).items()
                      if k in ("vis.cells", "enable", "taa.enable", "smaa.threshold")},
            "cam": cam, "pose": dict(scene.pose or {}),
            "coverage": metrics.get("coverage"), "black": metrics.get("black"),
            "mean": metrics.get("mean"), "distinct": metrics.get("distinct_colors")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", default="voxel0")
    ap.add_argument("--node-set", default="leaves")
    ap.add_argument("--fill", type=float, default=0.80)
    ap.add_argument("--size", default="1280x720")
    ap.add_argument("--tag", default="acc")
    ap.add_argument("--frames", type=int, default=8)
    ap.add_argument("--aa", default="inert",
                    choices=["inert", "shipped", "both", "same"])
    ap.add_argument("--cells", default="true", choices=["true", "false"])
    ap.add_argument("--repeat", type=int, default=0,
                    help="shoot one state N times and report every pair; the noise floor")
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    width, height = (int(v) for v in args.size.lower().split("x"))
    asset, tier = avc.resolve_asset("D")
    scene = avc.PictureHarness(asset, width, height, "base_color",
                              materials=True, budget=3000.0)
    scene.open()
    drawn = scene.set_draw_nodes(args.arm, args.node_set)
    print("draw set: %s" % json.dumps(
        {k: drawn.get(k) for k in ("named_nodes", "chosen", "skipped", "items", "arm",
                                   "node_set", "reason")}), flush=True)
    fit = scene.fit_subject(args.fill) if args.fill > 0 else scene.hold_framing()
    print("framing: %s" % json.dumps({k: fit.get(k) for k in
                                      ("passes", "target", "extent", "coverage")}), flush=True)
    pose = dict(scene.pose or {})

    if args.repeat > 1:
        # The noise floor of the instrument: the SAME switch state shot N times. A pair that
        # differs here cannot attribute anything to the switch, and the shipped AA chain is the
        # case that has to be measured rather than assumed clean, because a temporal filter whose
        # history survives an apply makes every second shot a different accumulation.
        base = ([("taa.enable", "false"), ("smaa.threshold", "1.0")]
                if args.aa in ("inert", "same", "both") else [])
        shots = []
        for i in range(args.repeat):
            if i:
                scene.apply_pose(pose)
            shots.append(shoot(scene, "%s_rep%d" % (args.arm, i),
                               base + [("vis.cells", args.cells)], args.frames))
        print("rep camera max delta %s" % np.abs(
            np.asarray([s0["cam"] for s0 in shots]) -
            np.asarray(shots[0]["cam"])).max())
        print("rep pose identical %s" % all(s0["pose"] == shots[0]["pose"] for s0 in shots))
        for i in range(len(shots)):
            for j in range(i + 1, len(shots)):
                d = _diff(shots[i]["pixels"], shots[j]["pixels"])
                print("REPAIR %d-%d cells=%s %s" % (i, j, args.cells,
                                                    json.dumps({k: d[k] for k in
                                                                ("differing_bytes",
                                                                 "differing_texels",
                                                                 "max_channel_delta")})))
        return 0
    modes = (("inert", "shipped") if args.aa == "both"
             else ("inert",) if args.aa == "same" else (args.aa,))
    rows = {}
    for mode in modes:
        base = [("taa.enable", "false"), ("smaa.threshold", "1.0")] if mode == "inert" else []
        first = args.cells if mode == "same" else "true"
        on = shoot(scene, "%s_%s_%s_on" % (args.arm, args.tag, mode),
                   base + [("vis.cells", first)], args.frames)
        scene.apply_pose(pose)
        # ``same`` re-shoots the switched-ON state instead of the off one: it answers whether the
        # indirect cell form reproduces itself, which is the question the 4 texels the keep-all
        # experiment moved ask about. A self pair that differs means submission order between the
        # cull's workgroups is deciding which of two equal-depth boxes wins a sample, and no
        # amount of care about which boxes are culled can make that byte free.
        off_state = args.cells if mode == "same" else "false"
        off = shoot(scene, "%s_%s_%s_off" % (args.arm, args.tag, mode),
                    base + [("vis.cells", off_state)], args.frames)
        diff = _diff(on["pixels"], off["pixels"])
        rows[mode] = {
            "arm": args.arm, "node_set": args.node_set, "fill": args.fill,
            "size": args.size, "aa": mode, "tag": args.tag,
            "on": {k: on[k] for k in ("png", "sha256", "slots", "encodes", "state",
                                      "coverage", "notes")},
            "off": {k: off[k] for k in ("png", "sha256", "slots", "encodes", "state",
                                        "coverage", "notes")},
            "diff": diff,
            "pose_matches": [avc.pose_matches(scene.pose_state(), pose)],
        }
        print("PNG on  %s sha %s" % (on["png"], on["sha256"][:16]))
        print("PNG off %s sha %s" % (off["png"], off["sha256"][:16]))
        print("slots on  %s encodes %s" % (json.dumps(on["slots"]), on["encodes"]))
        print("slots off %s encodes %s" % (json.dumps(off["slots"]), off["encodes"]))
        print("DIFF %s %s" % (mode, json.dumps(diff)))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, indent=1)
    bad = [m for m, r in rows.items() if r["diff"].get("differing_bytes") != 0]
    return 3 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
