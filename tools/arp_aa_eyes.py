"""By-eye and byte verification of 5fc21e3's alpha-lane change on the tier D cherry.

Two captures per AA arm. The EYES capture runs the shipped jitter (taa.jitter 1.0)
and is for looking at: the RGBA PNG, the alpha lane as grayscale, the frame
composited over magenta, and a 3x nearest-neighbour crop of the window with the
densest alpha gradient. The BYTE capture freezes taa.jitter at 0 -- the brief's own
mitigation for the run-position seam, since the two shader states are captured in
two processes whose jitter counters start at different global frame counts -- and
saves the raw .npy for the byte comparison.

Arms: ``taa`` is ARP on the shipped defaults (the temporal arm); ``smaa`` is
``taa.enable=false`` on an enabled ARP, which routes the same tone pass through
the fs_smaa_edge/fs_smaa_weights degrade path. Usage:

    python -I tools/arp_aa_eyes.py --tag after  --outdir cache/dev5b/eyes
    python -I tools/arp_aa_eyes.py --tag before --outdir cache/dev5b/eyes
    python -I tools/arp_aa_eyes.py --compare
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
}
WINDOW = 128
SCALE = 3


def sha256(pixels: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(pixels).tobytes()).hexdigest()[:16]


def alpha_stats(alpha: np.ndarray) -> dict:
    a = alpha.astype(np.int32)
    partial = int(np.count_nonzero((a > 0) & (a < 255)))
    hard = 0
    hard += int(np.count_nonzero((a[:, :-1] == 0) & (a[:, 1:] == 255)))
    hard += int(np.count_nonzero((a[:, :-1] == 255) & (a[:, 1:] == 0)))
    hard += int(np.count_nonzero((a[:-1, :] == 0) & (a[1:, :] == 255)))
    hard += int(np.count_nonzero((a[:-1, :] == 255) & (a[1:, :] == 0)))
    return {"partial": partial, "hard_steps": hard,
            "distinct_bytes": int(len(np.unique(a))),
            "covered": int(np.count_nonzero(a == 255)),
            "empty": int(np.count_nonzero(a == 0))}


def crop_box(alpha: np.ndarray) -> tuple:
    """The WINDOW-square with the densest alpha gradient, clamped inside."""
    g = np.zeros_like(alpha, np.int64)
    g[:, :-1] += np.abs(alpha[:, 1:].astype(np.int64) - alpha[:, :-1])
    g[:-1, :] += np.abs(alpha[1:, :].astype(np.int64) - alpha[:-1, :])
    h, w = g.shape
    ww = min(WINDOW, w)
    wh = min(WINDOW, h)
    integral = np.zeros((h + 1, w + 1), np.int64)
    integral[1:, 1:] = np.cumsum(np.cumsum(g, axis=0), axis=1)
    sums = integral[wh:, ww:] - integral[:-wh, ww:] - integral[wh:, :-ww] \
        + integral[:-wh, :-ww]
    y, x = np.unravel_index(int(np.argmax(sums)), sums.shape)
    return int(x), int(y), ww, wh


def save_crops(pixels: np.ndarray, outdir: str, name: str) -> dict:
    from PIL import Image

    rgb = pixels[:, :, :3].astype(np.float64)
    alpha = pixels[:, :, 3]
    x, y, ww, wh = crop_box(alpha)
    crop_rgb = rgb[y:y + wh, x:x + ww]
    crop_a = alpha[y:y + wh, x:x + ww].astype(np.float64) / 255.0
    comp = np.concatenate([
        np.round(crop_rgb * crop_a[..., None]
                 + np.asarray([255.0, 0.0, 255.0]) * (1.0 - crop_a[..., None]))
    ], axis=2).astype(np.uint8)
    comp = np.repeat(np.repeat(comp, SCALE, axis=0), SCALE, axis=1)
    Image.fromarray(comp, "RGB").save(
        os.path.join(outdir, "%s_crop_magenta.png" % name))
    gray = np.repeat(alpha[y:y + wh, x:x + ww][:, :, None], 3, axis=2)
    gray = np.repeat(np.repeat(gray, SCALE, axis=0), SCALE, axis=1)
    Image.fromarray(gray, "RGB").save(
        os.path.join(outdir, "%s_crop_alpha.png" % name))
    full_rgb = pixels[:, :, :3].astype(np.float64)
    full_a = alpha.astype(np.float64) / 255.0
    full = np.round(full_rgb * full_a[..., None]
                    + np.asarray([255.0, 0.0, 255.0]) * (1.0 - full_a[..., None])
                    ).astype(np.uint8)
    Image.fromarray(full, "RGB").save(os.path.join(outdir, "%s_magenta.png" % name))
    ag = np.repeat(alpha[:, :, None], 3, axis=2)
    Image.fromarray(ag, "RGB").save(os.path.join(outdir, "%s_alpha.png" % name))
    return {"crop_box": [x, y, ww, wh]}


def capture(harness, sets, name, outdir, frames) -> dict:
    stats = {}
    state = harness.apply(True, list(sets))
    stage = harness.renderer._arp.stage("taa") if \
        getattr(harness.renderer, "_arp", None) else None
    pixels = harness.sample()
    for _ in range(max(0, frames - 1)):
        pixels = harness.sample()
    arr = np.asarray(pixels, np.uint8)
    np.save(os.path.join(outdir, "%s.npy" % name), arr)
    from atreeviewer.render.offscreen import save_png
    save_png(arr, os.path.join(outdir, "%s.png" % name))
    stats["sha"] = sha256(arr)
    stats["alpha"] = alpha_stats(arr[:, :, 3])
    stats["crop"] = save_crops(arr, outdir, name)
    stats["history_frames"] = int((stage.stats() or {}).get("history_frames") or 0) \
        if stage is not None else -1
    stats["renderer_enable"] = bool(state.get("renderer_enable"))
    stats["renderer_active"] = bool(state.get("renderer_active"))
    stats["pumped"] = int(state.get("pumped_frames") or 0)
    print("  %-12s sha %s  alpha %s  hist %d"
          % (name, stats["sha"], stats["alpha"], stats["history_frames"]))
    return stats


def run(tag: str, outdir: str, frames: int, width: int, height: int) -> None:
    import arp_visual_check as V

    os.makedirs(outdir, exist_ok=True)
    asset, origin = V.resolve_asset("D")
    print("asset %s (%s)  %dx%d  frames %d" % (asset, origin, width, height, frames))
    harness = V.PictureHarness(asset, width, height, "base_color", budget=1800.0)
    harness.open()
    print("draw %s" % harness.set_draw_nodes("mesh", "leaves")["chosen"])
    harness.fit_subject(0.80)
    report = {"tag": tag, "size": [width, height], "arms": {}}
    for bg in (False, True):
        # The transparent path is where the alpha lane lives: an opaque clear
        # writes coverage 1.0 into every texel and the readback alpha is a flat
        # 255 (measured before this loop existed -- every capture came back
        # distinct_bytes 1). The shipped switch, driven directly.
        harness.renderer.set_background_enabled(bool(bg))
        label = "bgoff" if not bg else "bgon"
        for arm, sets in ARMS.items():
            print("arm %s %s (jitter on, the eyes)" % (arm, label))
            report["arms"]["%s_%s_jit" % (arm, label)] = capture(
                harness, sets, "%s_%s_%s_jit" % (tag, arm, label), outdir, frames)
            print("arm %s %s (taa.jitter frozen at 0, the byte claim)" % (arm, label))
            report["arms"]["%s_%s_f0" % (arm, label)] = capture(
                harness, sets + (("taa.jitter", "0.0"),),
                "%s_%s_%s_f0" % (tag, arm, label), outdir, frames)
    path = os.path.join(outdir, "report_%s.json" % tag)
    with open(path, "w") as handle:
        json.dump(report, handle, indent=1)
    print("wrote %s" % path)


def compare(outdir: str) -> None:
    report = {"arms": {}}
    for arm in ARMS:
        for label in ("bgoff", "bgon"):
            name = "%s_%s_f0" % (arm, label)
            before = np.load(os.path.join(outdir, "before_%s.npy" % name))
            after = np.load(os.path.join(outdir, "after_%s.npy" % name))
            if before.shape != after.shape:
                print("arm %s: shape changed %s -> %s"
                      % (name, before.shape, after.shape))
                continue
            rgb_eq = bool(np.array_equal(before[:, :, :3], after[:, :, :3]))
            a_eq = bool(np.array_equal(before[:, :, 3], after[:, :, 3]))
            diff = np.abs(before.astype(np.int16) - after.astype(np.int16))
            moved = int(np.count_nonzero(diff.max(axis=2)))
            row = {"rgb_byte_identical": rgb_eq, "alpha_byte_identical": a_eq,
                   "moved_any_lane": moved,
                   "max_delta": int(diff.max()),
                   "alpha_before": alpha_stats(before[:, :, 3]),
                   "alpha_after": alpha_stats(after[:, :, 3])}
            report["arms"][name] = row
            print("%-16s rgb identical %s  alpha identical %s  moved %d  max %d"
                  % (name, rgb_eq, a_eq, moved, row["max_delta"]))
            print("       alpha before %s" % row["alpha_before"])
            print("       alpha after  %s" % row["alpha_after"])
    with open(os.path.join(outdir, "compare.json"), "w") as handle:
        json.dump(report, handle, indent=1)
    print("wrote %s" % os.path.join(outdir, "compare.json"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", default="", help="before | after")
    parser.add_argument("--outdir", default=os.path.join(ROOT, "cache", "dev5b", "eyes"))
    parser.add_argument("--frames", type=int, default=32)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--compare", action="store_true")
    args = parser.parse_args(argv)
    if args.compare:
        compare(args.outdir)
        return 0
    if not args.tag:
        parser.error("--tag before|after (or --compare)")
    run(args.tag, args.outdir, args.frames, args.width, args.height)
    return 0


if __name__ == "__main__":
    sys.exit(main())
