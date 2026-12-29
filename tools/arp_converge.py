"""Static-camera convergence on the GPU, one frame at a time.

Every sample is exactly one accumulation step: ``renderer.render()`` draws one
frame and ``read_pixels(converge=False)`` copies the target without the pump,
so the series is the pass's own schedule and not N pumps of it. Three arms on
the tier D cherry at the fitted pose:

  taa     the shipped defaults (taa.jitter 1.0, history 0.85)
  smaa    the live degrade arm (taa.enable=false, smaa.threshold 0.08)
  inert   the AA-inert control (taa.enable=false, smaa.threshold 1.0 -- the
          edge detector still runs, the gate never blends)

Per pair: moved texels, mean LSB, max LSB, and the stage's history_frames.
The freeze shows as a pair of exactly zero. The tail answers "does the counter
reach 32 while the content is still moving". The final frames are saved as
PNGs and their RGB edge energy is compared against the inert control: a
converged frame softer than the un-antialiased control is structural blur;
one as sharp as it is an 8-sample under-convergence.

    python -I tools/arp_converge.py [--frames 48]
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

ARMS = {
    "taa": (),
    "smaa": (("taa.enable", "false"),),
    "inert": (("taa.enable", "false"), ("smaa.threshold", "1.0")),
}


def sha256(pixels: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(pixels).tobytes()).hexdigest()[:16]


def edge_energy(rgb: np.ndarray) -> dict:
    """Luma gradient sums and hard-step counts, the blur vs sharpness pair."""
    luma = (rgb[:, :, 0].astype(np.float64) * 0.2126
            + rgb[:, :, 1].astype(np.float64) * 0.7152
            + rgb[:, :, 2].astype(np.float64) * 0.0722)
    gx = np.abs(np.diff(luma, axis=1))
    gy = np.abs(np.diff(luma, axis=0))
    return {"grad_sum": round(float(gx.sum() + gy.sum()), 3),
            "hard_steps": int(np.count_nonzero(gx > 40.0))
            + int(np.count_nonzero(gy > 40.0))}


def run(outdir: str, frames: int, width: int, height: int) -> None:
    import arp_visual_check as V

    os.makedirs(outdir, exist_ok=True)
    asset, origin = V.resolve_asset("D")
    print("asset %s (%s)  %dx%d  %d frames per arm" % (asset, origin, width, height, frames))
    harness = V.PictureHarness(asset, width, height, "base_color", budget=1800.0)
    harness.open()
    print("draw %s" % harness.set_draw_nodes("mesh", "leaves")["chosen"])
    harness.fit_subject(0.80)
    renderer = harness.renderer
    report = {"size": [width, height], "frames": frames, "arms": {}}
    for arm, sets in ARMS.items():
        harness.apply(True, list(sets))
        # apply()'s entry render went through the readback pump, so its frame is
        # already converged. Drop the history and let this loop own the schedule:
        # every sample below is exactly one render() and one unpumped readback.
        stage = renderer._arp.stage("taa")
        inner = getattr(stage, "inner", stage)
        inner._clear("probe-restart")
        prev = None
        series = []
        final = None
        for index in range(frames):
            renderer.render()
            pixels = np.asarray(renderer.read_pixels(converge=False), np.uint8)
            if prev is not None:
                delta = np.abs(pixels[:, :, :3].astype(np.int16)
                               - prev[:, :, :3].astype(np.int16)).max(axis=2)
                series.append({"pair": index,
                               "moved": int(np.count_nonzero(delta)),
                               "mean": round(float(delta.mean()), 4),
                               "max": int(delta.max())})
            prev = pixels.copy()
            final = pixels
        stage = renderer._arp.stage("taa")
        hist = int((stage.stats() or {}).get("history_frames") or 0)
        zero_pairs = [s["pair"] for s in series if s["moved"] == 0]
        tail = series[-8:]
        tail_mean = round(float(np.mean([s["mean"] for s in tail])), 4)
        print("arm %-6s pairs %d  first zero pair %s  tail mean %.4f LSB  "
              "hist %d  sha %s"
              % (arm, len(series),
                 zero_pairs[0] if zero_pairs else "none", tail_mean, hist,
                 sha256(final)))
        print("  pairs 1-10: %s" % " ".join(
            "%d:%.3f/%d" % (s["pair"], s["mean"], s["moved"])
            for s in series[:10]))
        print("  pairs 24-33: %s" % " ".join(
            "%d:%.3f/%d" % (s["pair"], s["mean"], s["moved"])
            for s in series[23:33]))
        ee = edge_energy(final[:, :, :3])
        print("  edge energy %.1f  hard steps %d" % (ee["grad_sum"], ee["hard_steps"]))
        from atreeviewer.render.offscreen import save_png
        save_png(final, os.path.join(outdir, "converge_%s.png" % arm))
        report["arms"][arm] = {"series": series, "tail_mean": tail_mean,
                               "history_frames": hist, "sha": sha256(final),
                               "edge": ee}
    inert = report["arms"]["inert"]["edge"]
    for arm in ("taa", "smaa"):
        ee = report["arms"][arm]["edge"]
        share = ee["grad_sum"] / max(inert["grad_sum"], 1.0e-9)
        print("edge energy %s / inert = %.4f  (1.0 == as sharp as the "
              "un-antialiased control)" % (arm, share))
        report["arms"][arm]["edge_vs_inert"] = round(share, 4)
    path = os.path.join(outdir, "converge.json")
    with open(path, "w") as handle:
        json.dump(report, handle, indent=1)
    print("wrote %s" % path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--outdir",
                        default=os.path.join(ROOT, "cache", "dev5b", "converge"))
    parser.add_argument("--frames", type=int, default=48)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    args = parser.parse_args(argv)
    run(args.outdir, args.frames, args.width, args.height)
    return 0


if __name__ == "__main__":
    sys.exit(main())
