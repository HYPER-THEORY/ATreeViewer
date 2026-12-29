"""The fs_tone_bg frames<=1 branch, reached at last, and what the coverage gate buys.

The predecessor could never land on frame 1: every capture went through the
readback pump and arrived at the convergence target. This probe clears the
history directly (PostStage._clear on the stage's inner), then takes single
frames with ``read_pixels(converge=False)`` -- one render, one copy, no pump.

The background-on cherry is the fs_tone_bg path: an opaque clear means no
composite pass, and the tone entry that owns the ramp is fs_tone_bg. Frame 1
is the ``frames <= 1u`` branch -- the plain depth gate, ramp texels binary.
From frame 2 the gate is the accumulated coverage lane. What that buys shows
in the pairs: a texel the jitter walks across the silhouette flips its depth
classification between frames, and the base pass's pure depth gate answered
that flip with full ramp <-> full scene at display weight, which is the
0.33 LSB/pair mover dev8 measured on main as 2a370f5's defect. The coverage
gate answers it with a blend, so the mover's amplitude collapses. Measured
here as: per pair, the texels whose ramp membership flips, and the display
delta exactly at those texels.

    python -I tools/arp_tonebg.py [--frames 16]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import numpy as np  # noqa: E402


def run(outdir: str, frames: int, width: int, height: int) -> None:
    import arp_visual_check as V
    from atreeviewer.render import background as bg

    os.makedirs(outdir, exist_ok=True)
    asset, origin = V.resolve_asset("D")
    print("asset %s (%s)  %dx%d  %d frames, background ON (fs_tone_bg path)"
          % (asset, origin, width, height, frames))
    pic = V.PictureHarness(asset, width, height, "base_color", budget=1800.0)
    pic.open()
    print("draw %s" % pic.set_draw_nodes("mesh", "leaves")["chosen"])
    pic.fit_subject(0.80)
    pic.renderer.set_background_enabled(True)
    pic.apply(True, [])
    stage = pic.renderer._arp.stage("taa")
    inner = getattr(stage, "inner", stage)
    inner._clear("probe-restart")
    view, proj = pic.camera_pair()
    expected = np.asarray(bg.expected_bytes(height, width, view, proj))
    print("expected ramp bytes: shape %s  distinct %d"
          % (expected.shape, len(np.unique(expected[:, :, :3].reshape(-1, 3), axis=0))))

    series = []
    for index in range(frames):
        pic.renderer.render()
        px = np.asarray(pic.renderer.read_pixels(converge=False), np.uint8)
        series.append(px)
    ramp = np.all(series[0][:, :, :3].astype(np.int32)
                  == expected[:, :, :3].astype(np.int32), axis=2)
    print("frame 1: ramp-exact texels %d (%.2f%%) -- the frames<=1 depth gate"
          % (int(ramp.sum()), 100.0 * float(ramp.mean())))
    empty_alpha = int(np.count_nonzero(series[0][:, :, 3] == 0))
    print("frame 1: alpha 0 texels %d (background-on path is opaque: expect 0)"
          % empty_alpha)

    rows = []
    for k in range(1, len(series)):
        a, b = series[k - 1], series[k]
        ramp_a = np.all(a[:, :, :3].astype(np.int32)
                        == expected[:, :, :3].astype(np.int32), axis=2)
        ramp_b = np.all(b[:, :, :3].astype(np.int32)
                        == expected[:, :, :3].astype(np.int32), axis=2)
        flip = ramp_a ^ ramp_b
        delta = np.abs(b[:, :, :3].astype(np.int16)
                       - a[:, :, :3].astype(np.int16)).max(axis=2)
        moved_all = int(np.count_nonzero(delta))
        flip_n = int(np.count_nonzero(flip))
        flip_mean = float(delta[flip].mean()) if flip_n else 0.0
        flip_max = int(delta[flip].max()) if flip_n else 0
        rows.append({"pair": k, "flips": flip_n, "flip_mean": round(flip_mean, 3),
                     "flip_max": flip_max, "moved_all": moved_all,
                     "mean_all": round(float(delta.mean()), 4)})
        print("pair %2d  depth flips %5d  delta at flips mean %6.3f max %3d  "
              "|  frame moved %6d mean %.4f"
              % (k, flip_n, flip_mean, flip_max, moved_all, float(delta.mean())))

    from atreeviewer.render.offscreen import save_png
    save_png(series[0], os.path.join(outdir, "tonebg_frame1.png"))
    save_png(series[min(7, frames - 1)], os.path.join(outdir, "tonebg_frame8.png"))
    save_png(series[-1], os.path.join(outdir, "tonebg_last.png"))
    report = {"frames": frames, "ramp_frame1": int(ramp.sum()),
              "pairs": rows}
    with open(os.path.join(outdir, "tonebg.json"), "w") as handle:
        json.dump(report, handle, indent=1)
    print("wrote %s" % os.path.join(outdir, "tonebg.json"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--outdir",
                        default=os.path.join(ROOT, "cache", "dev5b", "tonebg"))
    parser.add_argument("--frames", type=int, default=16)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    args = parser.parse_args(argv)
    run(args.outdir, args.frames, args.width, args.height)
    return 0


if __name__ == "__main__":
    sys.exit(main())
