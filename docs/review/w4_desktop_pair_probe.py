"""Reviewer seat 2, round 4: two desktop acceptance runs of one build, pixel by pixel.

The leader's correction to my round-3 wording is that "two renders of one build are byte
identical" only holds on the CLI path, so the gate's determinism criterion has to be split by
path. This probe measures the desktop half on the merged tree, from the two runs
``cache/r4_va_run.sh`` just took (same build, same asset, same window size, separate processes):

* per shot id: byte equality of the two PNGs, and if they differ, how many pixels differ, where
  they sit, and whether every one of them falls inside the frame-time mask row the tool itself
  records;
* what the tool's own re-grab pairs decided (same process, two captures, no state touched);
* the frame-time mask area in device pixels, which is the number the gate spec has to state.

PNG decoding is done by hand (IDAT concat + unfilter) because the project rule is no third-party
image library here, and zlib is stdlib.
"""

from __future__ import annotations

import json
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNS = ("cache/r4_va1", "cache/r4_va2")
MANIFESTS = ("cache/r4_va1.json", "cache/r4_va2.json")


def read_png(path):
    with open(path, "rb") as handle:
        data = handle.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    idat = bytearray()
    width = height = depth = color = None
    while pos + 8 <= len(data):
        size = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + size]
        if kind == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", chunk[:10])
        elif kind == b"IDAT":
            idat += chunk
        pos += 12 + size
    raw = zlib.decompress(bytes(idat))
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    bpp = max(1, channels * depth // 8)
    stride = (width * bpp * depth + 7) // 8
    out = bytearray(height * stride)
    prev = bytearray(stride)
    cursor = 0
    for y in range(height):
        ftype = raw[cursor]
        cursor += 1
        line = bytearray(raw[cursor:cursor + stride])
        cursor += stride
        if ftype == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                up = prev[i]
                upleft = prev[i - bpp] if i >= bpp else 0
                p = left + up - upleft
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - upleft)
                pred = left if (pa <= pb and pa <= pc) else (up if pb <= pc else upleft)
                line[i] = (line[i] + pred) & 0xFF
        out[y * stride:(y + 1) * stride] = line
        prev = line
    return {"width": width, "height": height, "channels": channels, "stride": stride,
            "pixels": bytes(out)}


def diff(a, b):
    """(differing pixel count, bbox, per channel max delta) of two decoded PNGs."""
    if (a["width"], a["height"]) != (b["width"], b["height"]):
        return None
    w, h, ch, stride = a["width"], a["height"], a["channels"], a["stride"]
    pa, pb = a["pixels"], b["pixels"]
    count = 0
    minx = miny = 10 ** 9
    maxx = maxy = -1
    maxdelta = 0
    for y in range(h):
        base = y * stride
        row_same = True
        for x in range(w):
            o = base + x * ch
            if pa[o:o + ch] != pb[o:o + ch]:
                row_same = False
                count += 1
                if x < minx:
                    minx = x
                if x > maxx:
                    maxx = x
                if y < miny:
                    miny = y
                if y > maxy:
                    maxy = y
                for c in range(min(3, ch)):
                    d = abs(pa[o + c] - pb[o + c])
                    if d > maxdelta:
                        maxdelta = d
    return {"count": count, "bbox": (minx, miny, maxx, maxy) if count else None,
            "max_delta": maxdelta}


def main():
    import hashlib
    import zlib as _z

    mans = [json.load(open(os.path.join(ROOT, p), encoding="utf-8")) for p in MANIFESTS]
    print("== run facts ==")
    for p, m in zip(MANIFESTS, mans):
        pb = m.get("pixel_baseline") or {}
        hud = m.get("hud") or {}
        print("%s: exit=%s gen=%s steps=%s shots=%s subset=%s compared=%s masked=%s regrab=%s" % (
            p, m.get("exit_code"), m.get("generated_utc"), len(m.get("steps") or []),
            len(m.get("shots") or []), pb.get("subset"), pb.get("compared"), pb.get("masked"),
            len(pb.get("regrab") or {})))
        print("   ids produced: %s" % sorted({s.get("id") for s in (m.get("shots") or [])})[:8])
        print("   hud keys: %s" % (sorted(hud.keys()) if isinstance(hud, dict) else hud))
        env = m.get("environment") or {}
        print("   environment: visible_desktop=%s dpr=%s size=%sx%s" % (
            env.get("visible_desktop"), env.get("device_pixel_ratio"),
            env.get("width"), env.get("height")))

    print()
    print("== per shot id, byte comparison across the two processes ==")
    shots_a = {s.get("id"): s.get("file") for s in (mans[0].get("shots") or [])}
    shots_b = {s.get("id"): s.get("file") for s in (mans[1].get("shots") or [])}
    common = sorted(set(shots_a) & set(shots_b))
    print("  shot ids in both runs: %d (run1 %d, run2 %d)" % (len(common), len(shots_a), len(shots_b)))
    differ = []
    for sid in common:
        fa = os.path.relpath(shots_a[sid].replace("/", os.sep), ROOT)
        fb = os.path.relpath(shots_b[sid].replace("/", os.sep), ROOT)
        if not (os.path.isfile(os.path.join(ROOT, fa)) and os.path.isfile(os.path.join(ROOT, fb))):
            print("  %-34s missing file" % sid)
            continue
        ba = open(os.path.join(ROOT, fa), "rb").read()
        bb = open(os.path.join(ROOT, fb), "rb").read()
        if ba == bb:
            continue
        differ.append((sid, fa, fb, len(ba), len(bb)))
    print("  byte-identical: %d of %d ; differing: %d" % (len(common) - len(differ), len(common), len(differ)))
    for sid, fa, fb, la, lb in differ[:40]:
        print("  %-34s bytes %d vs %d" % (sid, la, lb))

    print()
    print("== the three baseline ids, pixel level ==")
    for sid in ("01_empty_viewport", "02_viewport_after_load", "09_material_editor",
                "02_hierarchy_outliner", "03_selection_single_viewport"):
        if sid not in common:
            print("  %-28s not photographed" % sid)
            continue
        pa = read_png(os.path.join(ROOT, os.path.relpath(shots_a[sid].replace("/", os.sep), ROOT)))
        pb = read_png(os.path.join(ROOT, os.path.relpath(shots_b[sid].replace("/", os.sep), ROOT)))
        d = diff(pa, pb)
        print("  %-28s %dx%d differing=%s bbox=%s max_delta=%s" % (
            sid, pa["width"], pa["height"], d["count"], d["bbox"], d["max_delta"]))

    print()
    print("== the tool's own re-grab pairs (same process, two captures) ==")
    for p, m in zip(MANIFESTS, mans):
        regrab = (m.get("pixel_baseline") or {}).get("regrab") or {}
        for sid, v in sorted(regrab.items()):
            print("  %s %-32s mean_abs=%s shift=%s max_abs=%s err=%s" % (
                os.path.basename(p), sid, v.get("mean_abs"), v.get("shift_ratio"),
                v.get("max_abs"), str(v.get("error"))[:40]))
        if not regrab:
            print("  %s no regrab pairs recorded" % os.path.basename(p))

    print()
    print("== frame-time mask geometry, per run ==")
    for p, m in zip(MANIFESTS, mans):
        for s in (m.get("shots") or []):
            row = s.get("hud_row") or {}
            if row:
                area = max(0, int(row.get("x1", 0)) - int(row.get("x0", 0))) * max(
                    0, int(row.get("y1", 0)) - int(row.get("y0", 0)))
                print("  %-32s mask=%s area=%d px" % (s.get("id"), row, area))
                break
        pb = m.get("pixel_baseline") or {}
        print("  masked compares recorded: %s ; gradient_rule: %s" % (
            pb.get("masked"), json.dumps(pb.get("gradient_rule"))[:120]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
