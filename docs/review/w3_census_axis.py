"""Identify what dev5's reviewer1_reconciliation.node_ladder_census counts.

Usage: py -X utf8 docs/review/w3_census_axis.py <assets_dir> <dev5_constants.json> [asset]

Hypotheses, per node: (h1) union of representation ids over the node's own span and
every ancestor's span; (h2) own span len + number of ancestors with a span;
(h3) distinct lod_error values over the same set; (h4) tree depth to a leaf.
"""

from __future__ import annotations
import sys, json, pathlib, struct, lz4.frame, collections

EL = [1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1]
INV = 0xFFFFFFFF
root = pathlib.Path(sys.argv[1])
asset = sys.argv[3] if len(sys.argv) > 3 else "A"
target = json.load(open(sys.argv[2], encoding="utf-8"))[
    "reviewer1_reconciliation"]["current_" + asset]
p = root / ("Tree_Yoshino_Cherry_01_%s.atree" % asset)
raw = p.read_bytes()
cnt = struct.unpack_from("<12I", raw, 120)
pl = lz4.frame.decompress(raw[168:])
off, o = [], 0
for c, e in zip(cnt, EL):
    off.append(o); o += c * e
nb, vb, cb = off[2], off[3], off[4]
nodes = cnt[2]
rows = []
for i in range(cnt[4]):
    b = cb + i * 64
    fl = struct.unpack_from("<I", pl, b)[0]
    rows.append((bool(fl & 1), struct.unpack_from("<f", pl, b + 4)[0]))
nd = []
for i in range(nodes):
    b = nb + i * 76
    ch = struct.unpack_from("<II", pl, b + 52)
    vo, vc = struct.unpack_from("<II", pl, b + 68)
    span = [struct.unpack_from("<I", pl, vb + 4 * (vo + k))[0] for k in range(vc)]
    nd.append((ch, span))
parent = [None] * nodes
stack = [0]
while stack:
    i = stack.pop()
    for c in nd[i][0]:
        if c != INV:
            parent[c] = i
            stack.append(c)
h1, h2, h3 = collections.Counter(), collections.Counter(), collections.Counter()
for i in range(nodes):
    ids = set()
    errs = set()
    j, anc = i, 0
    while j is not None:
        ids.update(nd[j][1])
        errs.update(round(rows[r][1], 9) for r in nd[j][1])
        if nd[j][1]:
            anc += 1
        j = parent[j]
    h1[len(ids)] += 1
    h2[len(nd[i][1]) + anc] += 1
    h3[len(errs)] += 1
for name, c in (("h1 union of ids over node+ancestors", h1),
                ("h2 own span + ancestor count", h2),
                ("h3 distinct errors over node+ancestors", h3)):
    got = {str(k): v for k, v in c.items()}
    want = {k: v for k, v in target["node_ladder_census"].items()}
    print("%-42s max=%2d sum=%d MATCH=%s" % (name, max(c), sum(c.values()), got == want))
    if got != want:
        ks = sorted(set(got) | set(want), key=int)
        print("     mine:", {k: got.get(k) for k in ks if got.get(k) != want.get(k)})
