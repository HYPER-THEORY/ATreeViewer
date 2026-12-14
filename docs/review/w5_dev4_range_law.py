"""Round-6 / S5-D1 task 2: is ``material_ranges`` two rows per representation a bake law?

The header counts say ``material_ranges`` is exactly ``2 * representations`` on all four shipped
assets (2472/1236, 1684/842, 1274/637, 330/165), while a fixture replica of the same layout writes
1266/872/648/176.  One number per representation row settles which of the two is the rule: the
``num_material_ranges`` column of ``PackedCluster`` (docs/FORMAT.md, offset 16) is read for every
row of every representation table, in both the shipped files and the replicas, by the same code.

usage: py -X utf8 cache/dev4_w6_range_law.py
"""
from __future__ import annotations

import collections
import pathlib
import struct
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from dev4_w6_census import measure  # noqa: E402

INV = 0xFFFFFFFF
ASSETS = pathlib.Path("C:/Users/hyper/Desktop/Projects/PerLeafLab/ATreeViewer/assets/yoshino_cherry_01")


def histogram(path):
    """Per-row ``num_material_ranges`` and ``first_material_range`` shape, from the bytes."""
    counts = measure(path)["counts"]
    raw = pathlib.Path(path).read_bytes()
    flags = struct.unpack_from("<I", raw, 12)[0]
    if flags & 1:
        import lz4.frame

        blob = lz4.frame.decompress(raw[168:])
    else:
        # a fixture replica written with compress=False carries the payload plainly, which is
        # why the same reader code has to branch here instead of assuming the shipped frame
        blob = raw[168:]
    # table starts are cumulative in header order; reconstruct from the element sizes
    from dev4_w6_census import SLOTS

    off, cursor = {}, 0
    for name, stride in SLOTS:
        off[name] = cursor
        cursor += counts[name] * stride
    reps, rng = off["representations"], off["material_ranges"]
    hist = collections.Counter()
    firsts, tile = [], []
    for i in range(counts["representations"]):
        n = struct.unpack_from("<I", blob, reps + i * 64 + 16)[0]
        f = struct.unpack_from("<I", blob, reps + i * 64 + 12)[0]
        hist[n] += 1
        firsts.append(f)
        tile.append((f, n))
    # do the per-row ranges tile the table with no gap and no overlap?
    covered = sum(n for _f, n in tile)
    ordered = sorted(tile)
    gaps = 0
    for (f0, n0), (f1, _n1) in zip(ordered, ordered[1:]):
        if f0 + n0 != f1:
            gaps += 1
    return hist, covered, gaps


def main():
    for tag in ("A", "B", "C", "D"):
        real = str(ASSETS / ("Tree_Yoshino_Cherry_01_%s.atree" % tag))
        rep = str(HERE / "selftest" / ("dev4_w6_replica_%s.atree" % tag))
        for label, path in (("real   ", real), ("replica", rep)):
            hist, covered, gaps = histogram(path)
            print("%s %s rows=%-5d hist=%-26s sum(num)=%-8d table=%-8d contiguous=%s"
                  % (tag, label, sum(hist.values()),
                     dict(sorted(hist.items())), covered,
                     measure(path)["counts"]["material_ranges"],
                     "yes" if gaps == 0 else "%d breaks" % gaps))
    return 0


if __name__ == "__main__":
    sys.exit(main())
