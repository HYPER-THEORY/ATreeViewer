"""Round-6 / S5-D1 task 2: is ``material_ranges`` two rows per representation a bake law?

The header counts say ``material_ranges`` is exactly ``2 * representations`` on all four shipped
assets (2472/1236, 1684/842, 1274/637, 330/165).  One number per representation row settles
whether that arithmetic is the rule: the ``num_material_ranges`` column of ``PackedCluster``
(docs/FORMAT.md, offset 16) is read for every row of every representation table, in both the
shipped files and the replicas, by the same code.

This file was recovered from round 6 scratch into ``docs/review/``, where it had to be re-wired
before it could run: it imported a sibling module that is not tracked and read its assets and
replicas from two absolute paths, one of which named a machine.  Both now come from
``w5_dev4_census``, which resolves them the way ``tests/fixtures/synth_atree`` does.

History the numbers in ``w5_dev4_range_law.txt`` carry: the first run of this probe, on round 5,
found the fixture replica at 1266/872/648/176 ranges -- 97.7 per cent of tier A rows took a one
range path, because the writer cycled materials down a row.  The round 6 change to
``tests/fixtures/synth_assets.py`` (branch ``dev/4-w7``, merged into ``main``) made the bake rows
obey the shipped law, so a run today prints ``hist={2: rows}`` for the replica too.  See
``docs/review/w6_fixture_shape.md`` sections 2 and 3, and ``w8_dev4_paths.md`` for the side by side
re-run of this probe before and after that change.

usage: py -X utf8 docs/review/w5_dev4_range_law.py [--assets DIR]
"""
from __future__ import annotations

import collections
import os
import pathlib
import struct
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from w5_dev4_census import (  # noqa: E402
    TIERS,
    assets_dir,
    measure,
    relative,
    replica_path,
    scratch_dir,
)

PROBE = "docs/review/w5_dev4_range_law.py"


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
    from w5_dev4_census import SLOTS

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
    rng_lo, rng_hi = off["material_ranges"], off["material_ranges"] + counts["material_ranges"] * 12
    assert 0 <= rng_lo <= rng_hi <= len(blob), "material range table runs past the payload"
    return hist, covered, gaps


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    explicit = argv[argv.index("--assets") + 1] if "--assets" in argv else None
    root = assets_dir(explicit)
    print("probe:   %s" % PROBE)
    print("assets:  %s" % relative(root))
    print("scratch: %s (replicas written by tests/fixtures/synth_assets.write_bake_asset, compress=False)"
          % relative(scratch_dir()))
    print("")
    for tag in TIERS:
        real = os.path.join(root, "Tree_Yoshino_Cherry_01_%s.atree" % tag)
        rep = replica_path(tag)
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
