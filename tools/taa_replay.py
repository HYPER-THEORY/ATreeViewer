"""CPU replay of the ARP temporal pass, both history addressings.

Answers the design ruling question "what owns a TAA history slot" with a
deterministic model of ``arp_post.wgsl`` ``cs_taa`` instead of a GPU series:
the same scene is rasterised frame after frame with the real
``ids.jitter_sequence`` (Halton 2/3, amplitude ``taa.jitter``), and the pass
is replayed per texel in float64 with the rgba16float store rounding the GPU
applies to every intermediate. Nothing else on the machine can move a byte,
and all three implementations run side by side over identical inputs:

``slot``       the shipped task-arp5 addressing: the history is indexed by
               DISPLAY slots, the reprojection starts from the world point
               behind the UNJITTERED centre (``arp_post_base_world``), the
               history sample is cut into the 3x3 box of the current image,
               a still frame freezes once its window is full (storing the raw
               history), and the coverage lane is weighted by the frame's own
               coverage (the 6faf78e rule).
``canonical``  the task-arp8 addressing: the thread runs on the UNJITTERED
               grid, the current sample is resampled at ``coord + jitter``
               (coverage by the alpha-weighted bilinear mass of the live
               straddling taps, colour by the Catmull-Rom kernel over a 4x4),
               a host-proved-still frame reads its own slot with the ceiling
               dropped (fresh share ``1 / frames``) and its box anchored on
               the thread's own coordinate, a moving frame reprojects with
               the rounding fix, and nothing ever freezes.
``base``       the merge base ``d968aa3`` pass: jittered-inverse unprojection,
               an ``i32()`` truncated point fetch, plain min/max box scaled
               about the neighbourhood mid, exponential average forever, no
               coverage weighting, no freeze. This is the implementation
               dev2's run-position measurement was taken on.

The raster model is what the shear defines: a world point ``x`` lands at
display slot ``x + m_t + j_t``, so display slot ``s`` shows
``scene(s - m_t - j_t)``, point-sampled at the texel centre, single-sample,
depth 1.0 (sky) where nothing is, rgb black at empties exactly as
``cs_composite_sky`` leaves them for a transparent clear.

Ground truth for every error metric is the pixel-integrated scene: an 8x8
supersample of each texel footprint at the frame's own pose, which is what a
perfect antialiased still of that pose would show.

Nothing here imports wgpu or Qt; the numbers are reproducible by
construction. Scenarios: runpos, converge, blur, ghost.
"""

from __future__ import annotations

import argparse
import json
import math
import sys

import numpy as np

HALTON_BASES = (2, 3)
GT_SUB = 8


def halton(index: int, base: int) -> float:
    """The 1-based van-der-Corput term, exact replica of ``ids.halton``."""
    number, result, factor = int(index), 0.0, 1.0
    while number:
        number, remainder = divmod(number, int(base))
        factor /= float(base)
        result += remainder * factor
    return result


def jitter_sequence(index: int, amplitude: float):
    """``ids.jitter_sequence`` verbatim: frame ``index``'s sub-texel offset."""
    reach = float(amplitude)
    return ((halton(index + 1, HALTON_BASES[0]) * 2.0 - 1.0) * reach,
            (halton(index + 1, HALTON_BASES[1]) * 2.0 - 1.0) * reach)


def f16(array):
    """Round through rgba16float, the store every ARP intermediate passes."""
    return np.asarray(array, np.float64).astype(np.float16).astype(np.float64)


# ---------------------------------------------------------------------------
# Scene: two overlapping rotated leaf cards over sky, broad gradient, interior
# stripes just above Nyquist. World position in texel units; a camera at
# translation m shows scene(x - m).
# ---------------------------------------------------------------------------

class Scene(object):
    def __init__(self, width, height):
        self.width = int(width)
        self.height = int(height)
        self.colour_a = (0.86, 0.52, 0.62)
        self.colour_b = (0.96, 0.76, 0.34)

    def _memberships(self, x, y):
        ca, sa = math.cos(math.radians(24.0)), math.sin(math.radians(24.0))
        ax = (x - self.width * 0.44) * ca + (y - self.height * 0.50) * sa
        ay = -(x - self.width * 0.44) * sa + (y - self.height * 0.50) * ca
        in_a = (np.abs(ax) < self.width * 0.34) & \
               (np.abs(ay) < self.height * 0.22)
        cb, sb = math.cos(math.radians(-38.0)), math.sin(math.radians(-38.0))
        bx = (x - self.width * 0.60) * cb + (y - self.height * 0.44) * sb
        by = -(x - self.width * 0.60) * sb + (y - self.height * 0.44) * cb
        in_b = (np.abs(bx) < self.width * 0.17) & \
               (np.abs(by) < self.height * 0.13)
        return in_a, in_b

    def coverage(self, x, y):
        in_a, in_b = self._memberships(x, y)
        return (in_a | in_b).astype(np.float64)

    def depth(self, x, y):
        in_a, in_b = self._memberships(x, y)
        return np.where(in_b, 0.35, np.where(in_a, 0.55, 1.0))

    def colour(self, x, y):
        in_a, in_b = self._memberships(x, y)
        tex = 0.80 + 0.20 * np.sin(2.0 * math.pi * (0.90 * x + 0.40 * y))
        grad = 0.82 + 0.18 * (y / float(max(self.height - 1, 1)))
        rgb = tex[..., None] * grad[..., None]
        return np.where(in_b[..., None],
                        np.asarray(self.colour_b) * rgb,
                        np.where(in_a[..., None],
                                 np.asarray(self.colour_a) * rgb, 0.0))


def _grid(width, height):
    cols = np.tile(np.arange(width, dtype=np.float64) + 0.5, (height, 1))
    rows = (np.arange(height, dtype=np.float64) + 0.5)[:, None] \
        * np.ones((1, width))
    return cols, rows


def raster(scene, mx, my, jx, jy):
    """One single-sample jittered frame, the composite's output."""
    gx, gy = _grid(scene.width, scene.height)
    x = gx - jx - mx
    y = gy - jy - my
    cov = scene.coverage(x, y)
    dep = np.where(cov > 0.0, scene.depth(x, y), 1.0)
    rgb = f16(scene.colour(x, y))
    return rgb, dep, cov


def ground_truth(scene, mx, my):
    """The pixel-integrated frame at this pose (8x8 supersample)."""
    gx, gy = _grid(scene.width, scene.height)
    acc = np.zeros((scene.height, scene.width, 3))
    cov = np.zeros((scene.height, scene.width))
    for i in range(GT_SUB):
        for k in range(GT_SUB):
            sx = gx - 0.5 + (i + 0.5) / GT_SUB
            sy = gy - 0.5 + (k + 0.5) / GT_SUB
            c = scene.coverage(sx, sy)
            cov += c
            acc += scene.colour(sx, sy) * c[..., None]
    cov /= float(GT_SUB * GT_SUB)
    return acc / float(GT_SUB * GT_SUB), cov


def display_bytes(rgb):
    """sRGB encode and quantise: the bytes a capture carries."""
    c = np.clip(np.asarray(rgb, np.float64), 0.0, 1.0)
    enc = np.where(c <= 0.0031308, c * 12.92,
                   1.055 * np.power(c, 1.0 / 2.4) - 0.055)
    return np.round(np.clip(enc, 0.0, 1.0) * 255.0).astype(np.int32)


def _luma(rgb):
    rgb = np.asarray(rgb, np.float64)
    return rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722


def _bilinear_at(tex, cx, cy):
    """``arp_post_history_at``: zero weights at a texel centre."""
    height, width = tex.shape[0], tex.shape[1]
    px = np.clip(cx - 0.5, 0.0, width - 1.0)
    py = np.clip(cy - 0.5, 0.0, height - 1.0)
    lo_x = np.floor(px).astype(np.int64)
    lo_y = np.floor(py).astype(np.int64)
    up_x = np.minimum(lo_x + 1, width - 1)
    up_y = np.minimum(lo_y + 1, height - 1)
    fx = px - lo_x
    fy = py - lo_y
    a = tex[lo_y, lo_x]
    b = tex[lo_y, up_x]
    c = tex[up_y, lo_x]
    d = tex[up_y, up_x]
    ab = a * (1.0 - fx)[..., None] + b * fx[..., None]
    cd = c * (1.0 - fx)[..., None] + d * fx[..., None]
    return ab * (1.0 - fy)[..., None] + cd * fy[..., None]


def _box3x3(rgb, centre_x, centre_y):
    """Per-channel min/max over the clamped 3x3 around integer positions."""
    height, width = rgb.shape[0], rgb.shape[1]
    bmin = np.full(rgb.shape, np.inf)
    bmax = np.full(rgb.shape, -np.inf)
    cx = np.clip(centre_x.astype(np.int64), 0, width - 1)
    cy = np.clip(centre_y.astype(np.int64), 0, height - 1)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            sample = rgb[np.clip(cy + dy, 0, height - 1),
                         np.clip(cx + dx, 0, width - 1)]
            bmin = np.minimum(bmin, sample)
            bmax = np.maximum(bmax, sample)
    return bmin, bmax


def _cr_weights(f):
    """``arp_post_cr_w``: the four Catmull-Rom taps of a fractional offset."""
    f = np.asarray(f, np.float64)
    f2, f3 = f * f, f * f * f
    return (-0.5 * f3 + f2 - 0.5 * f,
            1.5 * f3 - 2.5 * f2 + 1.0,
            -1.5 * f3 + 2.0 * f2 + 0.5 * f,
            0.5 * f3 - 0.5 * f2)


def _clamp_history(back_rgb, cur_rgb, bmin, bmax, half):
    """``arp_post_clamp_history``: shrunken box, widened to hold cur."""
    mid = (bmin + bmax) * 0.5
    low = np.minimum(mid - half, cur_rgb)
    high = np.maximum(mid + half, cur_rgb)
    return np.clip(back_rgb, low, high)


# ---------------------------------------------------------------------------
# Pass models, branch for branch with the WGSL.
# ---------------------------------------------------------------------------

def taa_slot(resolved, dep, hist_rgb, hist_a, frames, history, clamp_p,
             dx, dy):
    """task-arp5 ``cs_taa``. dx/dy: camera translation this frame (texels)."""
    height, width = dep.shape
    cols, rows = _grid(width, height)
    cols_i = cols.astype(np.int64)
    rows_i = rows.astype(np.int64)
    covered = np.where(dep >= 1.0 - 1.0e-6, 0.0, 1.0)
    if frames <= 1:
        return f16(resolved), f16(covered)
    sky = dep >= 1.0 - 1.0e-6
    reach = ~sky
    travel = np.where(reach, math.sqrt(dx * dx + dy * dy), 0.0)
    cur = np.asarray(resolved, np.float64)
    hist_rgb = np.asarray(hist_rgb, np.float64)
    hist_a = np.asarray(hist_a, np.float64)
    # Reprojection: the world point behind the UNJITTERED centre of this slot
    # sits at display position coord - delta_m in the previous frame.
    back_rgb = _bilinear_at(hist_rgb, cols - dx, rows - dy)
    back_a = _bilinear_at(hist_a[..., None], cols - dx, rows - dy)[..., 0]
    bmin, bmax = _box3x3(cur, cols_i, rows_i)
    mid = (bmin + bmax) * 0.5
    extent = (bmax - bmin) * 0.5
    half = extent + extent * max(clamp_p, 0.05) + np.abs(mid) * 0.01 + 1.0e-4
    clamped_rgb = np.where(reach[..., None],
                           np.clip(back_rgb, mid - half, mid + half), back_rgb)
    clamped_a = np.where(reach, back_a, hist_a)
    span = float(max(8, int(1.0 / max(1.0e-3, 1.0 - min(history, 0.999))) + 1))
    if history >= 0.999:
        span = 4096.0
    keep = np.array([False])
    if history > 0.0 and frames >= span:
        keep = travel <= 0.05
        if keep.all():
            return f16(hist_rgb), f16(hist_a)
    fresh = 1.0 - min(history, 1.0 - 1.0 / min(float(frames), span))
    aw = covered * fresh
    ah = np.clip(clamped_a, 0.0, 1.0) * (1.0 - fresh)
    cover = aw + ah
    rgb = np.where((cover > 0.0)[..., None],
                   (cur * aw[..., None] + clamped_rgb * ah[..., None])
                   / np.maximum(cover, 1.0e-12)[..., None], cur)
    out_rgb = np.where(keep[..., None], hist_rgb, rgb)
    out_a = np.where(keep, hist_a, cover)
    return f16(out_rgb), f16(out_a)


def taa_canonical(resolved, resolved_a, dep, hist_rgb, hist_a, frames,
                  history, clamp_p, static_grid, jx, jy, dx, dy):
    """task-arp8 ``cs_taa``. static_grid: the host proved this frame still."""
    height, width = dep.shape
    cols, rows = _grid(width, height)
    cols_i = cols.astype(np.int64)
    rows_i = rows.astype(np.int64)
    g_x = cols + jx
    g_y = rows + jy
    p0_x = np.floor(g_x).astype(np.int64)
    p0_y = np.floor(g_y).astype(np.int64)
    fr_x = g_x - p0_x
    fr_y = g_y - p0_y
    src_x = np.clip(np.round(g_x).astype(np.int64), 0, width - 1)
    src_y = np.clip(np.round(g_y).astype(np.int64), 0, height - 1)
    res = np.asarray(resolved, np.float64)
    res_a = np.asarray(resolved_a, np.float64)
    live = res.max(axis=2) > 0.0
    acc_a = np.zeros((height, width))
    acc_rgb = np.zeros((height, width, 3))
    for ddy in (0, 1):
        for ddx in (0, 1):
            xx = np.clip(p0_x + ddx, 0, width - 1)
            yy = np.clip(p0_y + ddy, 0, height - 1)
            w = (fr_x if ddx else (1.0 - fr_x)) * (fr_y if ddy else (1.0 - fr_y))
            w = np.where(live[yy, xx], w * res_a[yy, xx], 0.0)
            acc_a += w
            acc_rgb += res[yy, xx] * w[..., None]
    wx = np.stack(_cr_weights(fr_x))
    wy = np.stack(_cr_weights(fr_y))
    cr_rgb = np.zeros((height, width, 3))
    cr_w = np.zeros((height, width))
    for jj in range(4):
        for ii in range(4):
            xx = np.clip(p0_x + ii - 1, 0, width - 1)
            yy = np.clip(p0_y + jj - 1, 0, height - 1)
            w = wx[ii] * wy[jj]
            w = np.where(live[yy, xx], w, 0.0)
            cr_rgb += res[yy, xx] * w[..., None]
            cr_w += w
    cur_rgb = cr_rgb / np.maximum(cr_w, 1.0e-4)[..., None]
    cur_a = acc_a
    empty = (acc_a <= 1.0e-4) | (cr_w <= 1.0e-4)
    if empty.any():
        cur_rgb = np.where(empty[..., None], res[rows_i, cols_i], cur_rgb)
        cur_a = np.where(empty, res_a[rows_i, cols_i], cur_a)
    if frames <= 1:
        return f16(cur_rgb), f16(cur_a)
    box_x = cols_i if static_grid else src_x
    box_y = rows_i if static_grid else src_y
    bmin, bmax = _box3x3(res, box_x, box_y)
    half = (bmax - bmin) * 0.5 * max(clamp_p, 0.05) + 1.0e-4
    hist_rgb_o = np.asarray(hist_rgb, np.float64)
    hist_a_o = np.asarray(hist_a, np.float64)
    if static_grid:
        hist_rgb_o = _clamp_history(hist_rgb_o, cur_rgb, bmin, bmax, half)
    else:
        hist_rgb_o = cur_rgb.copy()
        hist_a_o = cur_a.copy()
        reach = dep[src_y, src_x] < 1.0 - 1.0e-6
        pc_x = np.clip(np.round(src_x - jx - dx).astype(np.int64), 0, width - 1)
        pc_y = np.clip(np.round(src_y - jy - dy).astype(np.int64), 0, height - 1)
        back_rgb = np.asarray(hist_rgb, np.float64)[pc_y, pc_x]
        back_a = np.asarray(hist_a, np.float64)[pc_y, pc_x]
        hist_rgb_o = np.where(reach[..., None],
                              _clamp_history(back_rgb, cur_rgb, bmin, bmax, half),
                              hist_rgb_o)
        hist_a_o = np.where(reach, back_a, hist_a_o)
    blend = (1.0 - 1.0 / frames) if static_grid else \
        min(history, 1.0 - 1.0 / frames)
    blend = float(np.clip(blend, 0.0, 1.0))
    mixed_rgb = cur_rgb * (1.0 - blend) + hist_rgb_o * blend
    mixed_a = cur_a * (1.0 - blend) + hist_a_o * blend
    return f16(mixed_rgb), f16(mixed_a)


def taa_base(resolved, dep, hist_rgb, frames, history, clamp_p,
             jx, jy, dx, dy):
    """The merge base ``d968aa3`` pass (attributes dev2's measurement)."""
    height, width = dep.shape
    cols, rows = _grid(width, height)
    cols_i = cols.astype(np.int64)
    rows_i = rows.astype(np.int64)
    cur = np.asarray(resolved, np.float64)
    if frames <= 1:
        return f16(cur)
    sky = dep >= 1.0 - 1.0e-6
    reach = ~sky
    bx = np.clip(np.floor(cols - jx - dx + 0.5).astype(np.int64), 0, width - 1)
    by = np.clip(np.floor(rows - jy - dy + 0.5).astype(np.int64), 0, height - 1)
    bmin, bmax = _box3x3(cur, cols_i, rows_i)
    mid = (bmin + bmax) * 0.5
    half = (bmax - bmin) * 0.5 * max(clamp_p, 0.05) + 1.0e-4
    back_rgb = np.asarray(hist_rgb, np.float64)[by, bx]
    back_rgb = np.where(reach[..., None],
                        np.clip(back_rgb, mid - half, mid + half), cur)
    w = min(history, 1.0 - 1.0 / frames)
    mixed = cur * (1.0 - w) + back_rgb * w
    return f16(mixed)


# ---------------------------------------------------------------------------
# Runs and scenarios
# ---------------------------------------------------------------------------

HISTORY = 0.85
CLAMP = 0.35
SCENE = None


def run_frames(kind, seam, frames, amplitude, motion=None, state0=None):
    """Accumulate ``frames`` frames of SCENE from history seam ``seam``.

    Returns (rgb, alpha) of the last history write slot and the list of
    display-byte frames. ``motion(t)`` gives the camera translation of
    frame t; the default is a still camera.
    """
    height, width = SCENE.height, SCENE.width
    if motion is None:
        motion = lambda t: (0.0, 0.0)
    hist_rgb = np.zeros((height, width, 3))
    hist_a = np.zeros((height, width))
    if state0 is not None:
        hist_rgb, hist_a = state0
    prev_m = motion(0)
    shots = []
    for t in range(frames):
        jx, jy = jitter_sequence(seam + t, amplitude)
        mx, my = motion(t)
        resolved, dep, cov = raster(SCENE, mx, my, jx, jy)
        resolved_a = np.where(dep < 1.0 - 1.0e-6, 1.0, 0.0)
        dx, dy = mx - prev_m[0], my - prev_m[1]
        still = (dx == 0.0 and dy == 0.0)
        if kind == "slot":
            hist_rgb, hist_a = taa_slot(resolved, dep, hist_rgb, hist_a,
                                        t + 1, HISTORY, CLAMP, dx, dy)
        elif kind == "canonical":
            hist_rgb, hist_a = taa_canonical(resolved, resolved_a, dep,
                                             hist_rgb, hist_a, t + 1,
                                             HISTORY, CLAMP, still,
                                             jx, jy, dx, dy)
        elif kind == "base":
            hist_rgb = taa_base(resolved, dep, hist_rgb, t + 1, HISTORY,
                                CLAMP, jx, jy, dx, dy)
        else:
            raise ValueError(kind)
        prev_m = (mx, my)
        shots.append(display_bytes(hist_rgb))
    return hist_rgb, hist_a, shots


def diff_bytes(a, b):
    delta = np.abs(a.astype(np.int32) - b.astype(np.int32)).max(axis=2)
    moved = int(np.count_nonzero(delta))
    return {"moved": moved, "share": moved / float(delta.size),
            "max_delta": int(delta.max()), "mean_abs": float(delta.mean())}


def experiment_runpos(args):
    """Run-position pair: the same accumulating state, first and second in a
    run, 32 frames each, seam 72 vs 144 -- dev2's window."""
    rows = []
    for kind in ("slot", "canonical", "base"):
        for amplitude, label in ((1.0, "jitter on"), (0.0, "jitter frozen")):
            _r, _a, shots_a = run_frames(kind, 72, args.frames, amplitude)
            _r, _a, shots_b = run_frames(kind, 144, args.frames, amplitude)
            d = diff_bytes(shots_a[-1], shots_b[-1])
            rows.append(dict(kind=kind, jitter=label, **d))
            print("  %-10s %-13s moved %7d (%6.2f%%)  max %3d  mean %.4f"
                  % (kind, label, d["moved"], d["share"] * 100.0,
                     d["max_delta"], d["mean_abs"]))
    return rows


def experiment_converge(args):
    """Static camera: per-pair display deltas, frame 1 to the last."""
    rows = []
    for kind in ("slot", "canonical", "base"):
        _r, _a, shots = run_frames(kind, 900, args.frames, 1.0)
        pairs = [float(np.abs(shots[i].astype(np.int32)
                              - shots[i - 1].astype(np.int32)).max(axis=2).mean())
                 for i in range(1, len(shots))]
        rows.append(dict(kind=kind, pairs=pairs))
        tail = pairs[-3:]
        print("  %-10s pair1 %7.4f  pair4 %7.4f  pair8 %7.4f  tail mean %7.4f"
              " LSB  (pairs %d)"
              % (kind, pairs[0],
                 pairs[3] if len(pairs) > 3 else -1.0,
                 pairs[7] if len(pairs) > 7 else -1.0,
                 float(np.mean(tail)), len(pairs)))
    return rows


def _edge_width(img_bytes):
    """Median 10-90 percent transition width of the card silhouettes, texels.

    Sub-texel by linear interpolation between adjacent columns; only rows with
    a clean step (>= 80 LSB) count, so the sentinel -1 means no row qualified.
    """
    height, width = img_bytes.shape[0], img_bytes.shape[1]
    widths = []
    for r in range(int(height * 0.15), int(height * 0.85), 2):
        row = img_bytes[r].astype(np.float64).mean(axis=1)
        grads = np.abs(np.diff(row))
        x = int(np.argmax(grads))
        if grads[x] < 80.0:
            continue
        left = max(0, x - 4)
        right = min(width, x + 5)
        base, top = float(row[left]), float(row[right])
        if top - base < 80.0:
            continue
        lo_i = hi_i = None
        for k in range(left, right - 1):
            a, b = row[k], row[k + 1]
            if lo_i is None and a < base + 0.1 * (top - base) <= b:
                lo_i = k + (base + 0.1 * (top - base) - a) / (b - a)
            if a < base + 0.9 * (top - base) <= b:
                hi_i = k + (base + 0.9 * (top - base) - a) / (b - a)
                break
        if lo_i is not None and hi_i is not None:
            widths.append(hi_i - lo_i)
    if not widths:
        return -1.0
    return float(np.median(widths))


def experiment_blur(args):
    """Converged still frame vs the pixel-integrated ground truth."""
    gt_rgb, gt_cov = ground_truth(SCENE, 0.0, 0.0)
    covered = gt_cov > 0.0
    rows = []

    def score(rgb, label):
        err = np.abs(display_bytes(gt_rgb).astype(np.int32)
                     - display_bytes(rgb).astype(np.int32)).max(axis=2)
        d = {"kind": label,
             "mean_abs_err": float(err[covered].mean()),
             "edge_width": _edge_width(display_bytes(rgb)),
             "body_luma": float(_luma(rgb)[covered].mean())}
        rows.append(d)
        print("  %-14s mean abs err %7.4f LSB  edge 10-90 width %5.2f texels"
              "  body luma %7.3f"
              % (label, d["mean_abs_err"], d["edge_width"], d["body_luma"]))

    resolved, dep, cov = raster(SCENE, 0.0, 0.0, 0.0, 0.0)
    score(resolved, "raw")
    score(ground_truth(SCENE, 0.0, 0.0)[0], "ground truth")
    for kind in ("slot", "canonical", "base"):
        rgb, _a, _shots = run_frames(kind, 900, args.frames, 1.0)
        score(rgb, kind)
    # The freeze-off control: taa.history 0.999 pushes span to the 4096 cap, so
    # the slot pass never freezes and the schedule reduces to the plain mean of
    # the samples so far. If the mean abs err keeps dropping past the frozen
    # value, the freeze -- not the addressing -- is what caps the still-frame
    # quality of the shipped configuration.
    global HISTORY
    keep_history = HISTORY
    HISTORY = 0.999
    rgb, _a, _shots = run_frames("slot", 900, args.frames, 1.0)
    score(rgb, "slot-unfrozen")
    rgb, _a, _shots = run_frames("slot", 900, args.frames * 2, 1.0)
    score(rgb, "slot-unfrozen2x")
    HISTORY = keep_history
    print("  (ground truth: 8x supersample of the same footprints; the raw "
          "frame is the un-antialiased point sample)")
    return rows


def experiment_ghost(args):
    """Pan motion: accumulated error vs ground truth, against no history."""
    rows = []
    for speed in (0.25, 2.0):
        for kind in ("slot", "canonical", "base"):
            # 16 settled still frames seed the history (slot freezes at 8),
            # then the pan continues the same run; frames keeps counting.
            rgb0, a0, _s = run_frames(kind, 900, 16, 1.0)
            acc_errs, raw_errs = [], []
            for t in range(args.frames):
                mx = speed * (t + 1)
                jx, jy = jitter_sequence(900 + 16 + t, 1.0)
                resolved, dep, cov = raster(SCENE, mx, 0.0, jx, jy)
                resolved_a = np.where(dep < 1.0 - 1.0e-6, 1.0, 0.0)
                gt, gt_cov = ground_truth(SCENE, mx, 0.0)
                covered = gt_cov > 0.0
                gt_b = display_bytes(gt).astype(np.int32)
                frames = 17 + t
                if kind == "slot":
                    rgb, a0 = taa_slot(resolved, dep, rgb0, a0, frames,
                                       HISTORY, CLAMP, speed, 0.0)
                    rgb0 = rgb
                elif kind == "canonical":
                    rgb, a0 = taa_canonical(resolved, resolved_a, dep,
                                            rgb0, a0, frames, HISTORY, CLAMP,
                                            False, jx, jy, speed, 0.0)
                    rgb0 = rgb
                else:
                    rgb0 = taa_base(resolved, dep, rgb0, frames, HISTORY,
                                    CLAMP, jx, jy, speed, 0.0)
                    rgb = rgb0
                err = np.abs(gt_b - display_bytes(rgb).astype(np.int32)).max(axis=2)
                acc_errs.append(float(err[covered].mean()))
                raw = np.abs(gt_b - display_bytes(resolved).astype(np.int32)).max(axis=2)
                raw_errs.append(float(raw[covered].mean()))
            rows.append(dict(kind=kind, speed=speed,
                             accumulated=float(np.mean(acc_errs)),
                             no_history=float(np.mean(raw_errs))))
            print("  %-10s pan %4.2f texel/frame: accumulated %7.3f LSB vs "
                  "no-history %7.3f LSB"
                  % (kind, speed, float(np.mean(acc_errs)),
                     float(np.mean(raw_errs))))
    return rows


SCENARIOS = {
    "runpos": "run-position pair, seam 72 vs 144, %d accumulating frames",
    "converge": "static camera per-pair luma deltas over %d frames",
    "blur": "converged still frame vs the pixel-integrated ground truth",
    "ghost": "pan motion: accumulated error vs the ground truth of the pose",
}


def main(argv=None):
    global SCENE
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--width", type=int, default=320)
    parser.add_argument("--height", type=int, default=240)
    parser.add_argument("--frames", type=int, default=32,
                        help="accumulating frames per run (dev2 used 32)")
    parser.add_argument("--only", default="", help="one scenario name")
    parser.add_argument("--json", dest="json_path", default="")
    args = parser.parse_args(argv)
    SCENE = Scene(args.width, args.height)
    names = [args.only] if args.only else list(SCENARIOS)
    report = {}
    for name in names:
        print("== %s: %s" % (name, SCENARIOS[name] % args.frames
                             if "%d" in SCENARIOS[name] else SCENARIOS[name]))
        report[name] = globals()["experiment_" + name](args)
    if args.json_path:
        with open(args.json_path, "w") as handle:
            json.dump(report, handle, indent=1, default=float)
        print("wrote %s" % args.json_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
