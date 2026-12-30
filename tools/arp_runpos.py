"""The run-position pair under the shipped display-slot addressing.

The brief's question: two captures of ONE accumulating state, first-in-run and
second-in-run IN ONE PROCESS, jitter on. The global frame counter that feeds
ids.jitter_sequence is never rewound by a history clear, so the second capture
accumulates a different window of the Halton sequence. Byte-identical where
dev2 measured 11% would be the whole argument for the slot addressing;
reproducing the split confirms the mechanism and is reported plainly.

Three captures of the same state, then the same triple again with
taa.jitter frozen at 0 as the control. Per capture: sha256, the renderer's
global frame count (the seam), differing pixels against capture A, max delta,
and the body-luma means the brief names for byte claims.

    python -I tools/arp_runpos.py [--width 1280 --height 720 --frames 32]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import numpy as np  # noqa: E402


def sha256(pixels: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(pixels).tobytes()).hexdigest()[:16]


def body_luma(pixels: np.ndarray) -> float:
    rgb = pixels[:, :, :3].astype(np.float64)
    covered = pixels[:, :, 3] > 0
    luma = rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722
    return float(luma[covered].mean())


def run(outdir: str, frames: int, width: int, height: int) -> dict:
    import arp_visual_check as V

    os.makedirs(outdir, exist_ok=True)
    asset, origin = V.resolve_asset("D")
    print("asset %s (%s)  %dx%d  %d accumulating frames per capture"
          % (asset, origin, width, height, frames))
    harness = V.PictureHarness(asset, width, height, "base_color", budget=1800.0)
    harness.open()
    print("draw %s" % harness.set_draw_nodes("mesh", "leaves")["chosen"])
    harness.fit_subject(0.80)
    report = {"size": [width, height], "frames": frames, "groups": {}}
    groups = (
        ("jitter-on", ()),
        ("jitter-frozen", (("taa.jitter", "0.0"),)),
        # arp_ao.wgsl rotates its sampling pattern by an R1 sequence indexed by
        # the camera block's frame index, so the AO terms are a second consumer
        # of the seam. A frozen-jitter group with the AO terms off isolates it:
        # if this group is byte-identical where jitter-frozen is not, the
        # residual is the AO rotation and nothing else.
        ("frozen-ao-off", (("taa.jitter", "0.0"), ("gtao.enable", "false"),
                           ("dfao.enable", "false"), ("contact.enable", "false"))),
    )
    for label, extra in groups:
        caps = []
        for index in range(3):
            state = harness.apply(True, list(extra))
            pixels = None
            for _ in range(frames):
                pixels = harness.sample()
            arr = np.asarray(pixels, np.uint8)
            seam = int(getattr(harness.renderer, "_frames", -1))
            stage = harness.renderer._arp.stage("taa")
            entry = {
                "capture": index,
                "sha": sha256(arr),
                "seam_frames": seam,
                "history_frames": int((stage.stats() or {}).get("history_frames") or 0),
                "body_luma": round(body_luma(arr), 6),
                "renderer_state_taa_jitter": (state.get("renderer_state") or {}).get("taa.jitter"),
            }
            if index == 0:
                first = arr
                entry["diff_vs_first"] = {"moved": 0, "share": 0.0, "max_delta": 0}
            else:
                delta = np.abs(arr.astype(np.int16) - first.astype(np.int16)).max(axis=2)
                moved = int(np.count_nonzero(delta))
                entry["diff_vs_first"] = {"moved": moved,
                                          "share": round(moved / float(delta.size), 6),
                                          "max_delta": int(delta.max())}
            caps.append(entry)
            print("  %-13s capture %d  seam %6d  sha %s  moved %5d (%6.2f%%)  max %3d  luma %.6f"
                  % (label, index, seam, entry["sha"],
                     entry["diff_vs_first"]["moved"],
                     entry["diff_vs_first"]["share"] * 100.0,
                     entry["diff_vs_first"]["max_delta"], entry["body_luma"]))
            np.save(os.path.join(outdir, "runpos_%s_%d.npy" % (label, index)), arr)
        report["groups"][label] = caps
    path = os.path.join(outdir, "runpos.json")
    with open(path, "w") as handle:
        json.dump(report, handle, indent=1)
    print("wrote %s" % path)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--outdir",
                        default=os.path.join(ROOT, "cache", "dev5b", "runpos"))
    parser.add_argument("--frames", type=int, default=32)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    args = parser.parse_args(argv)
    run(args.outdir, args.frames, args.width, args.height)
    return 0


if __name__ == "__main__":
    sys.exit(main())
