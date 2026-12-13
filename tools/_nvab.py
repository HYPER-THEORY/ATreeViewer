"""Scratch A/B: mesh vs voxel normal channels on a real asset.

    python tools/_nvab.py [asset] [node]

Not a gate; a measurement. Prints the mean foreground RGB of every
representation of one node for vertex_normal and world_normal, and the angle
between the mesh answer and each voxel answer.

Round 3 repair (reviewer1 R3): the rows this probe prints come from
:meth:`HeadlessController.representations`, whose key is ``representation_index``
since the rename. Reading the retired key raised ``KeyError`` and the file measured
nothing, so it is listed with the current spelling here as well.
"""

from __future__ import annotations

import math
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.cli.controller import HeadlessController  # noqa: E402
from atreeviewer.render import offscreen  # noqa: E402

WIDTH = 800
HEIGHT = 600


def decode(rgb):
    """Channel bytes back to the normal direction the shader wrote."""
    n = (np.asarray(rgb, np.float64) / 255.0 - 0.5) * 2.0
    return n


def mean_normal(arr):
    """Mean decoded direction over the foreground, plus the painted pixel count."""
    mask = arr[..., 3] > 0
    count = int(mask.sum())
    if not count:
        return None, 0
    dirs = decode(arr[..., :3][mask])
    acc = dirs.sum(axis=0)
    norm = float(np.linalg.norm(acc))
    return (acc / norm if norm > 1e-9 else acc), count


def angle_deg(a, b):
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-9 or nb < 1e-9:
        return float("nan")
    cos = float(np.clip(np.dot(a, b) / (na * nb), -1.0, 1.0))
    return math.degrees(math.acos(cos))


def spread(arr):
    mask = arr[..., 3] > 0
    if not int(mask.sum()):
        return None
    dirs = decode(arr[..., :3][mask])
    return np.percentile(dirs, [5, 50, 95], axis=0).tolist()


def hemi(arr, c, width, height):
    """Share of the foreground whose displayed normal faces away from the eye.

    The shader's view_dir runs from the eye into the scene, so a front facing
    normal has a negative dot with it. Rebuilding that direction per pixel from
    the same matrices the frame used makes the two sided question measurable:
    how much of what is on screen points away from the camera.
    """
    mask = arr[..., 3] > 0
    if not int(mask.sum()):
        return None
    view, proj, eye = c.camera_matrices(width, height)
    inv = np.linalg.inv(np.asarray(proj, np.float64) @ np.asarray(view, np.float64))
    xs = (np.arange(width) + 0.5) / width * 2.0 - 1.0
    ys = 1.0 - (np.arange(height) + 0.5) / height * 2.0
    gx, gy = np.meshgrid(xs, ys)
    ones = np.ones_like(gx)
    clip = np.stack([gx, gy, ones, ones], axis=-1)
    far = np.einsum("ij,...j->...i", inv, clip)
    far = far[..., :3] / far[..., 3:4]
    dirs = far - np.asarray(eye, np.float64)[None, None, :]
    dirs = dirs / np.maximum(np.linalg.norm(dirs, axis=-1, keepdims=True), 1e-12)
    n = decode(arr[..., :3])
    # A decoded vector with no length claims nothing, and its dot with the view
    # direction then takes whatever sign the camera happens to have. Under the rule
    # before docs/CONTRACT.md 10.66 a voxel draw handed one back wherever the byte said
    # the axis was spread, so this filter was the difference between a measured field and
    # a hole in the picture; with the lobe's visible mean painted from the record the
    # filter is empty and a nonzero count is itself the finding.
    claim = np.linalg.norm(n, axis=-1) > 0.02
    dot = np.einsum("hwd,hwd->hw", dirs, n)
    live = mask & claim
    if not int(live.sum()):
        return None
    away = dot[live] > 0.0
    return float(away.mean())


def axis_report(arr, label):
    """How much of the frame sits on one of the six axis directions."""
    mask = arr[..., 3] > 0
    if not int(mask.sum()):
        return
    dirs = decode(arr[..., :3][mask])
    dirs = dirs / np.maximum(np.linalg.norm(dirs, axis=1, keepdims=True), 1e-9)
    best = np.abs(dirs).max(axis=1)
    near = float((best > 0.95).mean())
    signed = np.argmax(np.abs(dirs), axis=1)
    lanes = ["+X", "-X", "+Y", "-Y", "+Z", "-Z"]
    share = []
    for i, lane in enumerate(lanes):
        axis, sign = i // 2, 1 - (i % 2) * 2
        hit = (signed == axis) & (np.sign(dirs[np.arange(len(dirs)), axis]) == sign)
        share.append(float(hit.mean()))
    print("   %-12s axis-aligned=%.3f  lanes=%s" % (
        label, near, " ".join("%s %.2f" % (l, s) for l, s in zip(lanes, share))))


def per_pixel(fields, reps, mesh_index, label):
    """Agreement between the mesh field and each voxel field, pixel by pixel.

    The mean direction of a frame hides what a viewer shows: two fields can average
    to the same vector and still disagree over half their pixels. Here every pixel
    painted by both representations contributes one angle, so the median and the
    tail are the numbers that describe the picture.
    """
    base = fields[mesh_index]
    if base is None:
        return
    for r in reps:
        got = fields[r["index"]]
        if r["kind"] == "mesh" or got is None:
            continue
        common = base[1] & got[1]
        n = int(common.sum())
        if not n:
            print("   %-13s idx=%d no common pixels" % (label, r["index"]))
            continue
        a = base[0][common]
        b = got[0][common]
        # A pixel whose direction has no length made no claim, so it is not a
        # disagreement and its share is reported beside the agreement. For the
        # normal channels that share has been 0.000 since 10.59 gave a degenerate
        # axis the normal of the surface it lies in; the
        # column stays because a voxel draw that starts blanking directions again
        # is exactly what it was built to catch.
        live = (np.linalg.norm(a, axis=1) > 0.1) & (np.linalg.norm(b, axis=1) > 0.1)
        nodata = 1.0 - float(live.mean())
        a, b = a[live], b[live]
        if not len(a):
            print("   %-13s idx=%d n=%-7d every pixel is no data" % (label, r["index"], n))
            continue
        cos = np.clip((a * b).sum(axis=1), -1.0, 1.0)
        deg = np.degrees(np.arccos(cos))
        # The unsigned share separates a wrong sign from a wrong axis: a pixel that
        # agrees up to sign only failed the hemisphere, not the direction.
        unsigned = np.degrees(np.arccos(np.clip(np.abs(cos), 0.0, 1.0)))
        print("   %-13s idx=%d n=%-7d nodata=%.3f median=%5.1f p90=%5.1f <20d %.3f <45d %.3f |.|<20d %.3f" % (
            label, r["index"], n, nodata, float(np.median(deg)), float(np.percentile(deg, 90)),
            float((deg < 20.0).mean()), float((deg < 45.0).mean()),
            float((unsigned < 20.0).mean())))


def main() -> int:
    asset = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        _ROOT, "assets", "yoshino_cherry_01", "Tree_Yoshino_Cherry_01_A.atree"
    )
    node = int(sys.argv[2]) if len(sys.argv) > 2 else -1
    c = HeadlessController()
    c.load(asset)
    res = c.resource
    if node < 0:
        for n in range(res.node_count()):
            kinds = {r.kind for r in res.representations(int(n))}
            if "mesh" in kinds and "voxel" in kinds:
                node = int(n)
                break
    reps = c.representations(node)
    # The rename wave retired the vocabulary this script was written against: a representation row
    # now carries ``representation_index``, ``kind``, ``lod_error`` and ``space`` (controller.py
    # 1239-1247), and there is no cluster column at all.  Normalise once so the rest of the script
    # keeps its short key instead of failing on the first print.
    for one in reps:
        one["index"] = int(one.get("representation_index", one.get("index", -1)))
    print("asset", os.path.basename(asset), "node", node)
    for r in reps:
        print("  rep=%-5s %-6s space=%-9s lod=%s" % (
            r["representation_index"], r["kind"], r["space"], r["lod_error"]))
    mesh = [r for r in reps if r["kind"] == "mesh"]
    if not mesh:
        print("no mesh representation on this node")
        return 1
    try:
        for row in c.materials():
            print("  mat %-22s double_sided=%-5s clip=%-7s model=%-8s nm=%s ns=%s" % (
                row.get("name"), row.get("double_sided"), row.get("alpha_clip"),
                row.get("model"), bool(row.get("normal_map_path")),
                row.get("normal_strength")))
    except Exception as exc:
        print("  materials unavailable:", exc)
    # ``AtreeResource.assembly_bounds(node, representation_index)`` (core/resource.py:789)
    # takes the table row, which is what this script frames on.
    bounds = res.assembly_bounds(node, int(mesh[0]["representation_index"]))
    lo = np.asarray(bounds[0], np.float64)
    hi = np.asarray(bounds[1], np.float64)
    zoom = float(os.environ.get("NVAB_ZOOM", "1.0"))
    if zoom != 1.0:
        mid = 0.5 * (lo + hi)
        lo = mid + (lo - mid) * zoom
        hi = mid + (hi - mid) * zoom
    lo = [float(v) for v in lo]
    hi = [float(v) for v in hi]
    print("focus box", [round(v, 3) for v in lo], [round(v, 3) for v in hi])
    c.draw_nodes([node])
    c.drive_camera("focus", lo + hi)
    renderer = c._ensure_renderer(WIDTH, HEIGHT)
    renderer.set_background_enabled(False)
    shots = os.path.join(_ROOT, "cache", "nvab")
    if not os.path.isdir(shots):
        os.makedirs(shots)
    for channel in ("vertex_normal", "world_normal"):
        c.set_channel(channel)
        got = {}
        fields = {}
        for r in reps:
            c.choose(node, r["index"])
            pay = c.render(WIDTH, HEIGHT, pixel_evidence=False)
            arr = offscreen.render_to_array(c.renderer)
            name = "%s_%s_%d.png" % (channel, r["kind"], r["index"])
            c._write_png(arr, os.path.join(_ROOT, "cache", "nvab", name), WIDTH, HEIGHT)
            if pay["items"] == 0:
                print("   no items drawn")
            mean, count = mean_normal(arr)
            got[r["index"]] = mean
            dirmap = decode(arr[..., :3])
            fields[r["index"]] = (dirmap, arr[..., 3] > 0)
            print("%-13s %-6s px=%-7d mean=%s" % (
                channel, r["kind"], count,
                "None" if mean is None else np.round(mean, 3).tolist()))
            if channel == "vertex_normal":
                print("               p5/50/95 %s" % (spread(arr),))
                away = hemi(arr, c, WIDTH, HEIGHT)
                print("               facing away=%.3f" % (0.0 if away is None else away))
            axis_report(arr, "%s %d" % (r["kind"], r["index"]))
        base = got[mesh[0]["index"]]
        for r in reps:
            if r["kind"] == "mesh" or got[r["index"]] is None or base is None:
                continue
            print("   angle mesh vs %-6s idx=%d: %.1f deg" % (
                r["kind"], r["index"], angle_deg(base, got[r["index"]])))
        per_pixel(fields, reps, mesh[0]["index"], channel)
    c.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
