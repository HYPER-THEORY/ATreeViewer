"""Round-6 / S4-R1 task 2: re-measure the ladder direction and the tie census from bytes.

Independent of ``docs/review/gen_v4_truth.py`` on purpose: this file re-implements the
decode in ~60 lines so the tie counts in ``v4_truth.md`` have a second witness.  It reads
only the container: the 12 counts at header offset 120, the node table (76 bytes/row, the
voxel span at row offset 68/72), the voxel-index table (4 bytes/row) and the representation
table (64 bytes/row, the voxel flag at row offset 0 and ``lod_error`` at row offset 4).

Nothing in ``atreeviewer/`` is imported, so a change in the product readers cannot make
this probe agree with itself.

usage: py docs/review/w4_tie_census.py assets/yoshino_cherry_01
"""
from __future__ import annotations

import hashlib
import pathlib
import struct
import sys

import lz4.frame

#: element sizes of the twelve tables, in header-count order (FORMAT.md section 4)
EL = [1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1]
INV = 0xFFFFFFFF

if len(sys.argv) < 2:
    raise SystemExit("usage: py docs/review/w4_tie_census.py <asset_dir>")
root = pathlib.Path(sys.argv[1])

tot_nodes = 0
tot_coarse = tot_fine = tot_other = tot_desc = tot_single = 0
for path in sorted(root.glob("*.atree")):
    raw = path.read_bytes()
    magic, ver = struct.unpack_from("<4sI", raw, 0)
    payload_size = struct.unpack_from("<Q", raw, 16)[0]
    cnt = struct.unpack_from("<12I", raw, 120)
    blob = lz4.frame.decompress(raw[168:])
    off, o = [], 0
    for c, e in zip(cnt, EL):
        off.append(o)
        o += c * e
    nodes, vci, reps = off[2], off[3], off[4]
    rows = []
    for i in range(cnt[2]):
        base = nodes + i * 76
        vo, vc = struct.unpack_from("<II", blob, base + 68)
        if vc == 0 or vo == INV:
            continue
        errs = []
        for k in range(vc):
            rid = struct.unpack_from("<I", blob, vci + 4 * (vo + k))[0]
            flag = struct.unpack_from("<I", blob, reps + rid * 64)[0]
            if not flag & 1:
                continue  # a mesh row carries no LOD error
            errs.append(struct.unpack_from("<f", blob, reps + rid * 64 + 4)[0])
        if not errs:
            continue
        rows.append(errs)
    coarse = sum(1 for e in rows if len(e) > 1 and e[-1] == e[-2])
    fine = sum(1 for e in rows if len(e) > 1 and e[0] == e[1])
    single = sum(1 for e in rows if len(e) == 1)
    desc = sum(1 for e in rows if any(e[j + 1] < e[j] for j in range(len(e) - 1)))
    other = sum(
        1
        for e in rows
        if any(e[j + 1] == e[j] for j in range(len(e) - 1))
        and not (len(e) > 1 and e[-1] == e[-2])
        and not (len(e) > 1 and e[0] == e[1])
    )
    interior = sum(
        1
        for e in rows
        for j in range(1, len(e) - 1)
        if e[j] == e[j - 1] or e[j] == e[j + 1]
    )
    print("%-34s sha256=%s bytes=%d ver=%d payload=%d nodes=%d vci=%d reps=%d"
          % (path.name, hashlib.sha256(raw).hexdigest()[:16], len(raw), ver,
             payload_size, cnt[2], cnt[3], cnt[4]))
    print("   spans read=%d (single=%d) coarse_ties=%d fine_ties=%d "
          "interior_equal_positions=%d non_nondecreasing=%d duplicate_not_at_either_end=%d"
          % (len(rows), single, coarse, fine, interior, desc, other))
    tot_nodes += len(rows)
    tot_coarse += coarse
    tot_fine += fine
    tot_other += other
    tot_desc += desc
    tot_single += single
print("TOTAL spans=%d coarse_ties=%d fine_ties=%d end_only_violations=%d "
      "non_nondecreasing=%d single_level=%d"
      % (tot_nodes, tot_coarse, tot_fine, tot_other, tot_desc, tot_single))
