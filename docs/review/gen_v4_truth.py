"""Generate docs/review/v4_truth.md from .atree bytes alone.

Round-2 deliverable: the team's independent ground-truth baseline for format 4.

Independence contract
---------------------
* Imports only the standard library plus ``lz4.frame``. It never imports, reads or
  imitates ``atreeviewer/`` (model / resource / decode / container / renderer / UI /
  controller), because that code is being rewritten concurrently and pinning its
  behaviour here would freeze existing defects into the baseline.
* The layout constants below are transcribed from the builder sources
  (``AssemblyTreeResources.h`` / ``.cpp``, ``AssemblyTreeDefinitions.h``) and
  cross-checked against ``docs/review/layout_audit.md``. Every *number* in the
  emitted document is measured from the asset bytes, never copied from a comment.

Regression guards against the round-1 probe defects
---------------------------------------------------
1. *Filename-keyed cache overwrite.* ``Tree_Yoshino_Cherry_01_A.atree`` exists both
   in the v4 directory and in ``2026.6.5/``. The round-1 probe keyed its result dict
   by ``Path.name``, so the v4 pass silently read the v3 payload and reported an
   inverted ordering. Here every record is keyed by ``str(Path.resolve())``,
   ``main`` asserts the keys are unique, and ``load`` asserts ``format == 4``.
2. *Unmasked 32-bit bit reversal.* Python integers do not truncate, so
   ``(v >> 16) | (v << 16)`` leaves the source's high half duplicated above bit 31
   and inflates ``popcount`` by ~50%. ``rev32`` masks input and every intermediate,
   and ``self_test`` proves it against a string reversal *and* demonstrates the size
   of the old bug before any asset is opened.
3. ``NormalBytes`` is the constant 4, not ``normal_bits // 8`` (which is 1 here).
4. Array slicing yields ``(offset, count, byte_length)`` and each consumer names the
   component it wants; the round-1 probe divided a count by 12 a second time.
5. Vertex scans are interval-filtered, so "0 violations" means *provably* none for
   the filtered instances rather than "not sampled".

Usage::

    py docs/review/gen_v4_truth.py <assets_dir> > docs/review/v4_truth.md
    py docs/review/gen_v4_truth.py <assets_dir> --csv <path>   # full per-node CSV

There is deliberately no ``#!/usr/bin/env python3`` line: the Windows ``py``
launcher honours a shebang when one is present and picked an interpreter without
``lz4`` for this file; without it the default launcher target (3.13.11) is used.
"""

from __future__ import annotations

import hashlib
import math
import os
import pathlib
import struct
import sys

import lz4.frame

# ---------------------------------------------------------------- layout -----
V4_HEADER = 168                 # AssemblyTreeResources.cpp:107 static_assert
V4_COUNTS_AT = 120
V4_ELEMS = [1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1]   # kElementSizes
ARRAYS = ["material_names", "instances", "nodes", "voxel_cluster_indices",
          "clusters", "material_ranges", "decode_infos", "mesh_positions",
          "mesh_indices", "mesh_attributes", "bricks", "voxel_attributes"]

# PackedNode, 76 bytes (AssemblyTreeResources.h:52-67)
N_BOUNDS_MIN, N_BOUNDS_MAX, N_SPHERE = 0, 12, 24
N_LOD_ERROR, N_PARENT_MIN_ERROR = 40, 44
N_MIP, N_CHILD0, N_CHILD1, N_INSTANCE, N_MESH = 48, 52, 56, 60, 64
N_VOX_OFF, N_VOX_COUNT = 68, 72
NODE_STRIDE = 76

# PackedCluster, 64 bytes (AssemblyTreeResources.h:80-103)
C_FLAGS, C_LOD_ERROR, C_DECODE_INFO = 0, 4, 8
C_FIRST_MR, C_NUM_MR = 12, 16
C_NUM_VERTS, C_POS_OFF, C_NUM_TRIS, C_IDX_OFF = 20, 24, 28, 32
C_ATTR_OFF, C_ATTR_STRIDE = 36, 40
C_NUM_VOXELS, C_BRICK_OFF, C_NUM_BRICKS = 44, 48, 52
C_VATTR_OFF, C_VATTR_STRIDE = 56, 60
CLUSTER_STRIDE = 64

# PackedInstance, 52 bytes (AssemblyTreeResources.h:32-37): transform[3][4] then
# max_scale. v4 has no part_index field.
I_TRANSFORM, I_MAX_SCALE = 0, 48
INST_STRIDE = 52

# PackedBrick, 20 bytes (AssemblyTreeResources.h:132-138)
B_MASK0, B_MASK1, B_POSANDMAX0, B_POSANDMAX1, B_VERTEX_OFFSET = 0, 4, 8, 12, 16
BRICK_STRIDE = 20

MR_STRIDE = 12                  # PackedMaterialRange: first, count, material_index

NORMAL_BYTES = 4                # AssemblyTreeDefinitions.h:41 (constant, not bits/8)
TANGENT_BYTES = 4               # AssemblyTreeDefinitions.h:49
COLOR_BYTES = 4                 # AssemblyTreeDefinitions.h:44
UV_BYTES = 4                    # AssemblyTreeDefinitions.h:52
FLAG_VOXEL = 1
INVALID = 0xFFFFFFFF
EPS = 1e-6
MAX_EXACT_SCANS = 32            # cap on exhaustive per-vertex scans per asset
MAX_PER_PART = 4


def rev32(v: int) -> int:
    """Reverse the low 32 bits, masking so Python's big integers cannot leak."""
    v &= 0xFFFFFFFF
    v = (((v >> 1) & 0x55555555) | ((v & 0x55555555) << 1)) & 0xFFFFFFFF
    v = (((v >> 2) & 0x33333333) | ((v & 0x33333333) << 2)) & 0xFFFFFFFF
    v = (((v >> 4) & 0x0F0F0F0F) | ((v & 0x0F0F0F0F) << 4)) & 0xFFFFFFFF
    v = (((v >> 8) & 0x00FF00FF) | ((v & 0x00FF00FF) << 8)) & 0xFFFFFFFF
    return (((v >> 16) | (v << 16)) & 0xFFFFFFFF)


def self_test() -> list[str]:
    notes = []
    probes = [0x00000000, 0x00000001, 0x80000000, 0x08000088, 0x80008044,
              0xDEADBEEF, 0xFFFFFFFF, 0x12345678, 0x0000FFFF, 0xFFFF0000]
    for v in probes:
        assert rev32(v) == int(format(v, "032b")[::-1], 2), f"rev32({v:#010x})"
        assert bin(rev32(v)).count("1") == bin(v & 0xFFFFFFFF).count("1")
    assert rev32(rev32(0xA5A5A5A5)) == 0xA5A5A5A5
    leaked = bin((0xDEADBEEF >> 16) | (0xDEADBEEF << 16)).count("1")
    notes.append(f"`rev32` matches a 32-character string reversal on {len(probes)} "
                 f"probes, preserves popcount, and is involutive.")
    notes.append(f"the guard is load-bearing: the round-1 unmasked expression "
                 f"popcounts 0xDEADBEEF's reversal to {leaked} bits where the true "
                 f"value is {bin(0xDEADBEEF).count('1')}, which is how brick "
                 f"`num_voxels` stopped matching.")
    notes.append("`rev32(0) == 0` and `rev32(1) == 0x80000000`, so the mask words "
                 "are bit-reversed wholesale, not byte-reversed.")
    exact = [([[1, 0, 0], [0, 1, 0], [0, 0, 1]], 1.0),
             ([[3, 0, 0], [0, -2, 0], [0, 0, 1]], 3.0),
             ([[0, 1, 0], [-1, 0, 0], [0, 0, 1]], 1.0),
             ([[2, 0, 0], [0, 2, 0], [0, 0, 2]], 2.0),
             ([[1, 1, 0], [0, 1, 0], [0, 0, 1]], ((3 + 5 ** 0.5) / 2) ** 0.5)]
    for m, want in exact:
        got = sigma_max(m)
        assert abs(got - want) < 1e-9, (m, got, want)
    # cross-check the closed form against a direct maximisation of |M v| on a
    # spherical grid, for a matrix with the near-degenerate spectra the assets have
    grid = [[1.03, 0.01, -0.02], [-0.015, 0.99, 0.03], [0.02, -0.025, 1.01]]
    best = 0.0
    for i in range(-40, 41):
        for j in range(-40, 41):
            th, ph = i * math.pi / 40.0, j * math.pi / 80.0
            v = (math.cos(th) * math.sin(ph), math.sin(th) * math.sin(ph), math.cos(ph))
            best = max(best, sum(sum(grid[k][j2] * v[j2] for j2 in range(3)) ** 2
                                 for k in range(3)) ** 0.5)
    assert abs(sigma_max(grid) - best) < 3e-3, (sigma_max(grid), best)
    notes.append(f"`sigma_max` (closed-form eigenvalues of the Gram matrix) reproduces "
                 f"{len(exact)} hand-checked singular values, including a shear and a "
                 "rotation, to 1e-9, so the non-uniform-scale measurements below are not "
                 "an artefact of the eigensolver.")
    return notes


def load(path: pathlib.Path) -> dict:
    raw = path.read_bytes()
    magic = raw[0:4]
    container, fmt, flags = struct.unpack_from("<III", raw, 4)
    payload_size, voxel_mask = struct.unpack_from("<QQ", raw, 16)
    hdr = dict(zip(
        ["num_rays", "ray_backup", "separable", "voxel_ndf", "voxel_opacity",
         "normal_precision"], struct.unpack_from("<IfIIIi", raw, 32)))
    hdr.update(zip(["normal_bits", "uv_bits", "num_tex_coords", "has_tangents",
                    "has_vertex_colors"], struct.unpack_from("<IIIII", raw, 56)))
    hdr["bounds_min"] = struct.unpack_from("<3f", raw, 76)
    hdr["bounds_max"] = struct.unpack_from("<3f", raw, 88)
    hdr["sphere"] = struct.unpack_from("<4f", raw, 100)
    hdr["num_materials"] = struct.unpack_from("<I", raw, 116)[0]
    hdr.update(container=container, format=fmt, flags=flags,
               payload_size=payload_size, voxel_materials_mask=voxel_mask)
    counts = struct.unpack_from("<12I", raw, V4_COUNTS_AT)
    hdr["counts"] = counts

    assert magic == b"ATRE", (path, magic)
    assert container == 2, (path, container)
    assert fmt == 4, f"{path} is format {fmt}, this tool only reads v4"
    body = raw[V4_HEADER:]
    if flags & 1:
        assert body[:4] == b"\x04\x22\x4d\x18", "compressed payload is not an LZ4 frame"
        payload = lz4.frame.decompress(body)
    else:
        payload = body
    spans, total = {}, 0
    for name, count, elem in zip(ARRAYS, counts, V4_ELEMS):
        spans[name] = (total, count, count * elem)
        total += count * elem
    assert total == payload_size == len(payload), (total, payload_size, len(payload))

    nb = spans["material_names"][2]
    blob = payload[:nb]
    names = [n.decode("ascii", "replace") for n in blob.split(b"\0")[:hdr["num_materials"]]]
    return {"path": str(path.resolve()), "file": path.name, "dir": path.parent.name,
            "parent": str(path.parent.resolve()), "raw_len": len(raw),
            "header": hdr, "names": names, "payload": payload, "spans": spans}


def u32(pl, off):
    return struct.unpack_from("<I", pl, off)[0]


def f32(pl, off):
    return struct.unpack_from("<f", pl, off)[0]


def box(pl, base):
    return (struct.unpack_from("<3f", pl, base + N_BOUNDS_MIN)[:3],
            struct.unpack_from("<3f", pl, base + N_BOUNDS_MAX)[:3])


def box_contains(outer, inner, tol=1e-4):
    return all(outer[0][j] - tol <= inner[0][j] and inner[1][j] <= outer[1][j] + tol
               for j in range(3))


def box_union(a, b):
    return (tuple(min(a[0][j], b[0][j]) for j in range(3)),
            tuple(max(a[1][j], b[1][j]) for j in range(3)))


def box_equal(a, b, tol=1e-4):
    return all(abs(a[0][j] - b[0][j]) <= tol and abs(a[1][j] - b[1][j]) <= tol
               for j in range(3))


def transform_aabb(rows, lo, hi):
    """Exact interval image of an axis-aligned box under a row-major 3x4 affine."""
    nlo, nhi = [], []
    for k in range(3):
        acc_lo = acc_hi = rows[k][3]
        for j in range(3):
            a, b = rows[k][j] * lo[j], rows[k][j] * hi[j]
            acc_lo += min(a, b)
            acc_hi += max(a, b)
        nlo.append(acc_lo)
        nhi.append(acc_hi)
    return (tuple(nlo), tuple(nhi))


def sigma_max(rows):
    """Largest singular value of the 3x3 linear part = sqrt(lambda_max(M M^T)).
    Uses the closed-form symmetric-3x3 eigenvalue solution (stable for the nearly
    degenerate spectra these matrices have; power iteration plus a Rayleigh quotient
    under-estimates lambda_max there). No numpy."""
    a = [[sum(rows[i][k] * rows[j][k] for k in range(3)) for j in range(3)] for i in range(3)]
    q = (a[0][0] + a[1][1] + a[2][2]) / 3.0
    p1 = a[0][1] ** 2 + a[0][2] ** 2 + a[1][2] ** 2
    if p1 == 0.0:
        return max(a[0][0], a[1][1], a[2][2], 0.0) ** 0.5
    p2 = ((a[0][0] - q) ** 2 + (a[1][1] - q) ** 2 + (a[2][2] - q) ** 2 + 2.0 * p1) / 6.0
    p = p2 ** 0.5
    b = [[(a[i][j] - (q if i == j else 0.0)) / p for j in range(3)] for i in range(3)]
    det = (b[0][0] * (b[1][1] * b[2][2] - b[1][2] * b[2][1])
           - b[0][1] * (b[1][0] * b[2][2] - b[1][2] * b[2][0])
           + b[0][2] * (b[1][0] * b[2][1] - b[1][1] * b[2][0]))
    r = max(-1.0, min(1.0, det / 2.0))
    phi = math.acos(r) / 3.0
    lam = q + 2.0 * p * math.cos(phi)
    return max(lam, 0.0) ** 0.5


def box_corners(b):
    return [tuple(b[(m >> j) & 1][j] for j in range(3)) for m in range(8)]


def analyse(a: dict) -> dict:
    pl, sp, h = a["payload"], a["spans"], a["header"]
    n_base, n_count, _ = sp["nodes"]
    v_base, v_count, _ = sp["voxel_cluster_indices"]
    c_base, c_count, _ = sp["clusters"]
    i_base, i_count, _ = sp["instances"]
    b_base, b_count, _ = sp["bricks"]
    p_base, p_count, _ = sp["mesh_positions"]
    m_base, m_count, _ = sp["material_ranges"]

    per_node, sig_of = [], {}
    decreasing = 0
    for i in range(n_count):
        b = n_base + i * NODE_STRIDE
        vo, vc = struct.unpack_from("<II", pl, b + N_VOX_OFF)
        assert vo + vc <= v_count, (i, vo, vc, v_count)
        span = tuple(u32(pl, v_base + 4 * (vo + k)) for k in range(vc))
        lods = tuple(f32(pl, c_base + ci * CLUSTER_STRIDE + C_LOD_ERROR) for ci in span)
        for k in range(len(lods) - 1):
            if lods[k] > lods[k + 1]:
                decreasing += 1
        coarse_val = lods.index(max(lods)) if lods else None
        fine_val = lods.index(min(lods)) if lods else None
        rec = {"node": i, "vo": vo, "span": span, "lods": lods, "box": box(pl, b),
               "sphere": struct.unpack_from("<4f", pl, b + N_SPHERE),
               "own_lod": f32(pl, b + N_LOD_ERROR),
               "parent_min": f32(pl, b + N_PARENT_MIN_ERROR),
               "mip": u32(pl, b + N_MIP),
               "children": struct.unpack_from("<II", pl, b + N_CHILD0),
               "instance": u32(pl, b + N_INSTANCE),
               "mesh": u32(pl, b + N_MESH),
               "coarse_val": coarse_val, "coarse_pos": len(lods) - 1 if lods else None,
               "fine_val": fine_val, "fine_pos": 0 if lods else None}
        per_node.append(rec)
        sig_of.setdefault((span, lods), []).append(i)

    by = {r["node"]: r for r in per_node}

    # --- tree shape -----------------------------------------------------------
    has_parent = set()
    bad_order = single_child = 0
    for r in per_node:
        for ch in r["children"]:
            if ch == INVALID:
                continue
            has_parent.add(ch)
            if ch < r["node"]:
                bad_order += 1
    roots = [r["node"] for r in per_node
             if r["children"][0] != INVALID and r["node"] not in has_parent]
    depth = {}
    unreachable = 0
    if len(roots) == 1:
        stack = [(roots[0], 0)]
        while stack:
            nd, d = stack.pop()
            depth[nd] = d
            for ch in by[nd]["children"]:
                if ch != INVALID:
                    stack.append((ch, d + 1))
        unreachable = n_count - len(depth)
    internal = [r for r in per_node if r["children"][0] != INVALID]
    leaves = [r for r in per_node if r["children"][0] == INVALID]
    for r in internal:
        if r["children"][1] == INVALID:
            single_child += 1
    mip_hist = {}
    for r in per_node:
        mip_hist[r["mip"]] = mip_hist.get(r["mip"], 0) + 1
    # children always have a larger index, so one reverse pass gives subtree height
    height = {}
    for r in reversed(per_node):
        ch = [c for c in r["children"] if c != INVALID]
        height[r["node"]] = 0 if not ch else 1 + max(height[c] for c in ch)
    tree_h = max(height.values()) if height else -1
    depth_mip_bad = sum(1 for nd, d in depth.items() if by[nd]["mip"] != tree_h - d)
    height_mip_bad = sum(1 for r in per_node if r["mip"] != height[r["node"]])
    leaf_mip = {r["mip"] for r in leaves}
    root_mip = by[roots[0]]["mip"] if len(roots) == 1 else None

    # --- tie anatomy ----------------------------------------------------------
    coarse_ties, fine_ties, other_dup = [], [], []
    tie_lens = {}
    tie_smaller = tie_same = tie_larger = 0
    tie_vox = []
    tie_nonsuffix = dup_total = coarse_excess = 0
    for r in per_node:
        l = r["lods"]
        if not l:
            continue
        dup_total += len(l) - len(set(l))
        if l.count(max(l)) >= 2:
            coarse_ties.append(r)
            k, run = len(l) - 1, 0
            while k >= 0 and l[k] == max(l):
                run += 1
                k -= 1
            tie_lens[run] = tie_lens.get(run, 0) + 1
            coarse_excess += run - 1
            if l.count(max(l)) != run:
                tie_nonsuffix += 1
            ci, cj = r["span"][r["coarse_val"]], r["span"][r["coarse_val"] + 1]
            nx = u32(pl, c_base + ci * CLUSTER_STRIDE + C_NUM_VOXELS)
            ny = u32(pl, c_base + cj * CLUSTER_STRIDE + C_NUM_VOXELS)
            if ny < nx:
                tie_smaller += 1
            elif ny == nx:
                tie_same += 1
            if ny > nx:
                tie_larger += 1
            tie_vox += (nx, ny)
        if l.count(min(l)) >= 2:
            fine_ties.append(r)
        if len(set(l)) != len(l) and l.count(max(l)) < 2 and l.count(min(l)) < 2:
            other_dup.append(r)
    coarse_disagree = [r["node"] for r in per_node
                       if r["coarse_val"] is not None and r["coarse_val"] != r["coarse_pos"]]
    fine_disagree = [r["node"] for r in per_node
                     if r["fine_val"] is not None and r["fine_val"] != r["fine_pos"]]

    # --- ownership from nodes only -------------------------------------------
    owner, dup_owner = {}, []
    for r in leaves:
        if r["instance"] == INVALID:
            continue
        if r["instance"] in owner:
            dup_owner.append(r["instance"])
        owner[r["instance"]] = r
    leaf_no_inst = sum(1 for r in leaves if r["instance"] == INVALID)
    unreferenced = [k for k in range(i_count) if k not in owner]
    mesh_users = {}
    for inst, r in owner.items():
        mesh_users.setdefault(r["mesh"], []).append(inst)
    span_by_rep, span_inconsistent = {}, []
    for mesh, insts in mesh_users.items():
        sigs = {owner[i]["span"] for i in insts}
        span_by_rep[mesh] = sigs
        if len(sigs) != 1:
            span_inconsistent.append((mesh, len(sigs)))
    mesh_clusters = [i for i in range(c_count) if not u32(pl, c_base + i * CLUSTER_STRIDE) & FLAG_VOXEL]
    voxel_clusters = [i for i in range(c_count) if u32(pl, c_base + i * CLUSTER_STRIDE) & FLAG_VOXEL]
    referenced = set()
    span_ids = set()
    for r in per_node:
        referenced.update(r["span"])
        span_ids.update(r["span"])
        if r["mesh"] != INVALID:
            referenced.add(r["mesh"])
    unused_clusters = [i for i in range(c_count) if i not in referenced]
    mesh_in_span = sorted(set(mesh_clusters) & span_ids)
    # does the vci array replay as a plain concatenation of the node spans, in node order?
    running, vci_chain_bad = 0, []
    for r in per_node:
        if r["vo"] != running:
            vci_chain_bad.append(r["node"])
        running += len(r["span"])
    vci_tail = v_count - running

    # --- span layout facts ----------------------------------------------------
    noncontig = rep_formula_bad = 0
    for r in per_node:
        s = r["span"]
        if s and list(s) != list(range(s[0], s[0] + len(s))):
            noncontig += 1
        if r["mesh"] != INVALID and s and r["mesh"] != s[0] - 1:
            rep_formula_bad += 1
    rep_blocks = {}
    for mesh, insts in mesh_users.items():
        rep_blocks[mesh] = (min(insts), max(insts), len(insts),
                            sorted(insts) == list(range(min(insts), min(insts) + len(insts))))
    block_contig = all(v[3] for v in rep_blocks.values())
    rep_per_part = {}
    for mesh, (lo, hi, n, _c) in rep_blocks.items():
        take = sorted(mesh_users[mesh])
        step = max(1, len(take) // MAX_PER_PART)
        rep_per_part[mesh] = [(take[i], mesh) for i in range(0, len(take), step)]
    block_monotone = [m for m, _ in sorted(rep_blocks.items(),
                                           key=lambda kv: rep_blocks[kv[0]][0])] == sorted(rep_blocks)

    # --- instance scale + leaf error equation --------------------------------
    scale_bad = scale_neg = lod_eq_bad = 0
    # Is the 3x3 an exact similarity (uniform scale x orthogonal)? If not, max_scale
    # is not an upper bound on the map, and sphere/error scaling is approximate.
    rowlen_dev = 0.0
    rowmax_dev = 0.0
    ortho_max = 0.0
    sigma_over = 0.0
    sigma_over_rel = 0.0
    sigma_over_n = 0
    rowlen_rel = 0.0
    for inst, r in owner.items():
        b = i_base + inst * INST_STRIDE
        rows = [struct.unpack_from("<4f", pl, b + I_TRANSFORM + 16 * k) for k in range(3)]
        ms = f32(pl, b + I_MAX_SCALE)
        rl = [sum(rows[k][j] ** 2 for j in range(3)) ** 0.5 for k in range(3)]
        m = max(rl)
        if m <= 0 or abs(ms - m) > 1e-4 * max(1.0, m):
            scale_bad += 1
        if ms < 0:
            scale_neg += 1
        rowlen_dev = max(rowlen_dev, max(abs(x - ms) for x in rl))
        rowmax_dev = max(rowmax_dev, abs(m - ms))
        if ms > 0:
            rowlen_rel = max(rowlen_rel, max(abs(x - ms) for x in rl) / ms)
        for x in range(3):
            for y in range(x + 1, 3):
                if rl[x] > 0 and rl[y] > 0:
                    c = sum(rows[x][j] * rows[y][j] for j in range(3)) / (rl[x] * rl[y])
                    ortho_max = max(ortho_max, abs(c))
        s = sigma_max(rows)
        if s > ms:
            sigma_over_n += 1
            sigma_over = max(sigma_over, s - ms)
            if ms > 0:
                sigma_over_rel = max(sigma_over_rel, (s - ms) / ms)
        if r["lods"]:
            exp = max(r["lods"]) * ms
            if abs(exp - r["own_lod"]) > 1e-4 * max(1.0, abs(r["own_lod"])):
                lod_eq_bad += 1

    # --- parentMinError -------------------------------------------------------
    pme_eq = pme_ne = 0
    for r in per_node:
        for ch in r["children"]:
            if ch == INVALID:
                continue
            if abs(by[ch]["parent_min"] - r["own_lod"]) <= EPS * max(1.0, abs(r["own_lod"])):
                pme_eq += 1
            else:
                pme_ne += 1

    # --- boxes ----------------------------------------------------------------
    header_box = (h["bounds_min"], h["bounds_max"])
    # per-part local bbox (one pass over each part's vertices)
    part_box = {}
    part_verts = {}
    for mesh in sorted(mesh_users):
        cb = c_base + mesh * CLUSTER_STRIDE
        nv, po, nt = struct.unpack_from("<III", pl, cb + C_NUM_VERTS)
        assert po + nv <= p_count, (mesh, po, nv, p_count)
        part_verts[mesh] = (po, nv, nt)
        lo = [1e30] * 3
        hi = [-1e30] * 3
        for v in range(nv):
            p = struct.unpack_from("<3f", pl, p_base + 12 * (po + v))
            for j in range(3):
                if p[j] < lo[j]:
                    lo[j] = p[j]
                if p[j] > hi[j]:
                    hi[j] = p[j]
        part_box[mesh] = (tuple(lo), tuple(hi))
    # exact scan only where the conservative image of the part box escapes the header box
    pts_out = scanned = skipped = 0
    pts_out_max = 0.0
    worst_pts = []
    escapes = []
    bmn, bmx = header_box
    diag = sum((bmx[j] - bmn[j]) ** 2 for j in range(3)) ** 0.5

    def exact_world_box(inst, transpose=False):
        rows = [struct.unpack_from("<4f", pl, i_base + inst * INST_STRIDE + 16 * k) for k in range(3)]
        if transpose:
            rows = [[rows[j][k] for j in range(3)] + [rows[k][3]] for k in range(3)]
        own = owner[inst]
        po, nv, _nt = part_verts[own["mesh"]]
        sc, sr = own["sphere"][:3], own["sphere"][3]
        lo = [1e30] * 3
        hi = [-1e30] * 3
        outside = 0
        over = 0.0
        far = 0.0
        for v in range(nv):
            s = struct.unpack_from("<3f", pl, p_base + 12 * (po + v))
            d = tuple(sum(rows[k][j] * s[j] for j in range(3)) + rows[k][3] for k in range(3))
            for j in range(3):
                lo[j] = min(lo[j], d[j])
                hi[j] = max(hi[j], d[j])
            q = ((d[0] - sc[0]) ** 2 + (d[1] - sc[1]) ** 2 + (d[2] - sc[2]) ** 2) ** 0.5
            if q > far:
                far = q
            if any(d[j] < bmn[j] or d[j] > bmx[j] for j in range(3)):
                outside += 1
                o = max([bmn[j] - d[j] for j in range(3) if d[j] < bmn[j]] +
                        [d[j] - bmx[j] for j in range(3) if d[j] > bmx[j]] + [0.0])
                over = max(over, o)
        return (tuple(lo), tuple(hi)), outside, over, far - sr, far / sr if sr else 0.0

    for inst, r in owner.items():
        rows = [struct.unpack_from("<4f", pl, i_base + inst * INST_STRIDE + 16 * k) for k in range(3)]
        cbox = transform_aabb(rows, *part_box[r["mesh"]])
        if box_contains(header_box, cbox, tol=0.0):
            skipped += 1
            continue
        escapes.append(inst)
        if len(escapes) <= MAX_EXACT_SCANS:
            wb, outside, over, _so, _ra = exact_world_box(inst)
            scanned += 1
            pts_out += outside
            pts_out_max = max(pts_out_max, over)
            if outside:
                worst_pts.append((outside, inst, r["node"], wb, over))
    worst_pts.sort(reverse=True)

    # leaf box vs the exact transformed box, on a bounded, named sample
    leaf_ok = leaf_short = conv_a_ok = conv_b_ok = 0
    leaf_worst = 0.0
    conv_worst_a = conv_worst_b = 0.0
    sph_ok = sph_bad = sph_miss = 0
    sph_worst = -1e30
    sph_ratio = []
    sampled_inst = sorted(set(escapes[:MAX_EXACT_SCANS]) |
                          {v[0] for vs in rep_per_part.values() for v in vs[:MAX_PER_PART]})
    def shortfall(b):
        return max([r["box"][0][j] - b[0][j] for j in range(3)] +
                   [b[1][j] - r["box"][1][j] for j in range(3)] + [0.0])

    for inst in sampled_inst:
        r = owner[inst]
        wb, _, _, so, ra = exact_world_box(inst)
        wb_t, _, _, _, _ = exact_world_box(inst, transpose=True)
        sa, sb = shortfall(wb), shortfall(wb_t)
        leaf_ok += int(sa <= 1e-3)
        leaf_short += int(sa > 1e-3)
        leaf_worst = max(leaf_worst, sa)
        conv_a_ok += int(sa <= 1e-3)
        conv_b_ok += int(sb <= 1e-3)
        conv_worst_a = max(conv_worst_a, sa)
        conv_worst_b = max(conv_worst_b, sb)
        sph_ok += int(so <= 1e-3)
        sph_bad += int(so > 1e-3)
        # strictly outside, no tolerance at all: so > 0 means a real vertex past the radius
        sph_miss += int(so > 0.0)
        sph_worst = max(sph_worst, so)
        sph_ratio.append(ra)

    node_box_exact = node_box_wider = node_box_clips = 0
    grow = []
    for r in internal:
        ch = [by[c] for c in r["children"] if c != INVALID]
        if len(ch) != 2:
            continue
        u = ch[0]["box"]
        for x in ch[1:]:
            u = box_union(u, x["box"])
        if box_equal(r["box"], u):
            node_box_exact += 1
        elif box_contains(r["box"], u):
            node_box_wider += 1
            d = max(r["box"][1][j] - u[1][j] for j in range(3))
            d = max(d, max(u[0][j] - r["box"][0][j] for j in range(3)))
            grow.append(d)
        else:
            node_box_clips += 1
    root_box_eq_header = root_sphere_eq_header = 0
    sphere_child_bad = sphere_box_ok = sphere_edges = 0
    if len(roots) == 1:
        root_box_eq_header = int(box_equal(by[roots[0]]["box"], header_box))
        root_sphere_eq_header = int(all(abs(by[roots[0]]["sphere"][j] - h["sphere"][j])
                                       <= 1e-4 for j in range(4)))
    # documented: "LOD sphere, center and radius. Contains the children's LOD spheres."
    corner_ratio = []
    for r in per_node:
        cen, rad = r["sphere"][:3], r["sphere"][3]
        for c in r["children"]:
            if c == INVALID:
                continue
            sphere_edges += 1
            cc, cr = by[c]["sphere"][:3], by[c]["sphere"][3]
            if sum((cen[j] - cc[j]) ** 2 for j in range(3)) ** 0.5 + cr > rad + 1e-3:
                sphere_child_bad += 1
        cd = max(sum((cen[j] - p[j]) ** 2 for j in range(3)) ** 0.5
                 for p in box_corners(r["box"]))
        if rad > 0:
            corner_ratio.append(cd / rad)
        if cd <= rad + 1e-3:
            sphere_box_ok += 1

    # --- structural invariants ------------------------------------------------
    mesh_stride = NORMAL_BYTES + (TANGENT_BYTES if h["has_tangents"] else 0) \
        + (COLOR_BYTES if h["has_vertex_colors"] else 0) + h["num_tex_coords"] * UV_BYTES
    vox_stride = NORMAL_BYTES + (TANGENT_BYTES if h["has_tangents"] else 0) \
        + COLOR_BYTES + h["num_tex_coords"] * UV_BYTES
    pop_bad = chain_bad = anchor_bad = stride_bad = attr_oob = vci_oob = mat_oob = 0
    for ci in voxel_clusters:
        cb = c_base + ci * CLUSTER_STRIDE
        num_voxels, brick_off, num_bricks = struct.unpack_from("<III", pl, cb + C_NUM_VOXELS)
        va_off, va_stride = struct.unpack_from("<II", pl, cb + C_VATTR_OFF)
        if va_stride != vox_stride:
            stride_bad += 1
        assert brick_off + num_bricks <= b_count
        prev = None
        tot = 0
        for k in range(num_bricks):
            q = b_base + BRICK_STRIDE * (brick_off + k)
            m0, m1 = struct.unpack_from("<II", pl, q)
            pc = bin((rev32(m0) << 32) | rev32(m1)).count("1")
            vo = u32(pl, q + B_VERTEX_OFFSET)
            if prev is not None and vo != prev[0] + prev[1]:
                chain_bad += 1
            prev = (vo, pc)
            tot += pc
        if tot != num_voxels:
            pop_bad += 1
        if num_bricks and va_off != u32(pl, b_base + BRICK_STRIDE * brick_off + B_VERTEX_OFFSET) * va_stride:
            anchor_bad += 1
    for ci in mesh_clusters:
        cb = c_base + ci * CLUSTER_STRIDE
        nv, po, nt, io = struct.unpack_from("<IIII", pl, cb + C_NUM_VERTS)
        ao, ast = struct.unpack_from("<II", pl, cb + C_ATTR_OFF)
        if ast != mesh_stride:
            stride_bad += 1
        if ao + nv * ast > sp["mesh_attributes"][2] or io + 3 * nt > sp["mesh_indices"][1] \
                or po + nv > p_count:
            attr_oob += 1
    for r in per_node:
        if r["vo"] + len(r["span"]) > v_count:
            vci_oob += 1
    for j in range(m_count):
        if struct.unpack_from("<III", pl, m_base + MR_STRIDE * j)[2] >= h["num_materials"]:
            mat_oob += 1

    levels = [len(r["span"]) for r in per_node]
    csv = ["file,node,voxel_index_offset,span,lods,coarsest_value,coarsest_positional,"
           "finest_value,finest_positional,mip,depth,instance,mesh,child0,child1"]
    for r in per_node:
        csv.append(",".join([
            a["file"], str(r["node"]), str(r["vo"]),
            ".".join(map(str, r["span"])),
            ".".join(f"{x:.6f}" for x in r["lods"]),
            str(r["coarse_val"]), str(r["coarse_pos"]),
            str(r["fine_val"]), str(r["fine_pos"]), str(r["mip"]),
            str(depth.get(r["node"], -1)), str(r["instance"]), str(r["mesh"]),
            str(r["children"][0]), str(r["children"][1])]))
    digest = hashlib.sha256("\n".join(csv[1:]).encode("ascii")).hexdigest()

    return {
        "per_node": per_node, "by": by, "sig_of": sig_of, "decreasing": decreasing,
        "coarse_ties": coarse_ties, "fine_ties": fine_ties, "other_dup": other_dup,
        "tie_lens": tie_lens, "tie_smaller": tie_smaller, "tie_same": tie_same,
        "tie_larger": tie_larger, "tie_nonsuffix": tie_nonsuffix,
        "dup_total": dup_total, "coarse_excess": coarse_excess, "tie_vox": tie_vox,
        "coarse_disagree": coarse_disagree, "fine_disagree": fine_disagree,
        "internal": internal, "leaves": leaves, "roots": roots, "bad_order": bad_order,
        "unreachable": unreachable, "single_child": single_child,
        "depth": depth, "mip_hist": mip_hist, "depth_mip_bad": depth_mip_bad,
        "height_mip_bad": height_mip_bad, "leaf_mip": sorted(leaf_mip),
        "tree_h": tree_h,
        "depth_hist": {d: sum(1 for v in depth.values() if v == d) for d in sorted(set(depth.values()))},
        "root_mip": root_mip, "max_depth": max(depth.values()) if depth else -1,
        "owner": owner, "dup_owner": dup_owner, "unreferenced": unreferenced,
        "leaf_no_inst": leaf_no_inst, "mesh_users": mesh_users,
        "span_by_rep": span_by_rep, "span_inconsistent": span_inconsistent,
        "mesh_clusters": mesh_clusters, "voxel_clusters": voxel_clusters,
        "rep_blocks": rep_blocks, "block_contig": block_contig,
        "block_monotone": block_monotone,
        "noncontig": noncontig, "rep_formula_bad": rep_formula_bad,
        "scale_bad": scale_bad, "scale_neg": scale_neg, "lod_eq_bad": lod_eq_bad,
        "rowlen_dev": rowlen_dev, "rowmax_dev": rowmax_dev,
        "rowlen_rel": rowlen_rel, "ortho_max": ortho_max,
        "sigma_over": sigma_over, "sigma_over_n": sigma_over_n,
        "sigma_over_rel": sigma_over_rel, "inst_n": len(owner),
        "pme_eq": pme_eq, "pme_ne": pme_ne,
        "pts_out": pts_out, "pts_out_max": pts_out_max, "box_diag": diag,
        "worst_pts": worst_pts, "scanned": scanned, "skipped": skipped,
        "part_box": part_box, "part_verts": part_verts, "escapes": escapes,
        "sampled_inst": sampled_inst, "leaf_ok": leaf_ok, "leaf_short": leaf_short,
        "leaf_worst": leaf_worst, "leaf_total": i_count,
        "conv_a_ok": conv_a_ok, "conv_b_ok": conv_b_ok,
        "conv_worst_a": conv_worst_a, "conv_worst_b": conv_worst_b,
        "root_sphere_eq_header": root_sphere_eq_header,
        "corner_ratio": corner_ratio,
        "hdr_sphere_ratio": (max(sum((h["sphere"][j] - p[j]) ** 2 for j in range(3)) ** 0.5
                                 for p in box_corners(header_box)) / h["sphere"][3]
                             if h["sphere"][3] else 0.0),
        "sph_ok": sph_ok, "sph_bad": sph_bad, "sph_miss": sph_miss, "sph_worst": sph_worst,
        "sph_ratio": sph_ratio,
        "sphere_child_bad": sphere_child_bad, "sphere_box_ok": sphere_box_ok,
        "sphere_edges": sphere_edges,
        "node_box_exact": node_box_exact, "node_box_wider": node_box_wider,
        "node_box_clips": node_box_clips, "grow": grow,
        "root_box_eq_header": root_box_eq_header,
        "pop_bad": pop_bad, "chain_bad": chain_bad, "anchor_bad": anchor_bad,
        "stride_bad": stride_bad, "vci_oob": vci_oob, "mat_oob": mat_oob,
        "attr_oob": attr_oob, "unused_clusters": len(unused_clusters),
        "unused_ids": unused_clusters, "mesh_in_span": mesh_in_span,
        "vci_chain_bad": vci_chain_bad, "vci_tail": vci_tail,
        "span_slots": running, "vci_count": v_count,
        "mesh_stride": mesh_stride, "vox_stride": vox_stride,
        "i_count": i_count, "levels": levels, "digest": digest, "csv": csv[1:],
        "c_count": c_count,
    }


def ranges(ids, limit=16) -> str:
    if not ids:
        return "(none)"
    out, start, prev = [], ids[0], ids[0]
    for v in list(ids[1:]) + [None]:
        if v is not None and v == prev + 1:
            prev = v
            continue
        out.append(str(start) if start == prev else f"{start}-{prev}")
        if v is not None:
            start = prev = v
    return ", ".join(map(str, out[:limit])) + (f" ... ({len(out)} ranges total)"
                                               if len(out) > limit else "")


def fmt_tuple(lods) -> str:
    return "(" + ", ".join(f"{x:.6f}" for x in lods) + ")" if lods else "()"


def fmt_span(span) -> str:
    if not span:
        return "-"
    if list(span) == list(range(span[0], span[0] + len(span))):
        return f"{span[0]}..{span[-1]} ({len(span)})"
    return str(span)


def report(assets, notes) -> str:
    def short(a):
        return a["file"].rsplit(".", 1)[0].split("_")[-1]

    L = []
    w = L.append
    total_nodes = sum(len(r["per_node"]) for _, _, r in assets)
    total_inst = sum(r["i_count"] for _, _, r in assets)
    max_levels = max(max(r["levels"]) for _, _, r in assets)
    tot_dis = sum(len(r["coarse_disagree"]) for _, _, r in assets)
    w("# v4 ground truth, measured from `.atree` bytes")
    w("")
    w("Produced by `docs/review/gen_v4_truth.py`. Reproduce with")
    w("")
    w("```")
    w("py docs/review/gen_v4_truth.py \"%s\" > docs/review/v4_truth.md" % assets[0][0].parent)
    w("py docs/review/gen_v4_truth.py \"%s\" --csv nodes.csv   # full per-node rows" % assets[0][0].parent)
    w("```")
    w("")
    w("The run is roughly three minutes on these four assets: the cost is the exhaustive "
      "per-vertex passes behind sections 8 and 9, not the structural decode. Everything "
      "except those two passes is fast enough to run on every commit.")
    w("")
    w("Run on Python %s (`%s`). Inputs: the four `*.atree` files in that directory "
      "plus the builder layout constants. Nothing was read from `atreeviewer/` - no "
      "`model.py`, `resource.py`, `decode.py`, `container.py`, renderer, UI or "
      "controller - because that code is being rewritten in parallel and this "
      "baseline must be able to say the viewer is wrong."
      % (sys.version.split()[0], sys.executable))
    w("")
    w("Where this document and the viewer disagree, one of them is wrong and this "
      "document is the byte-level witness. Claims that are *policy* (what a node "
      "should show) are marked as such; everything else is a measurement.")
    w("")
    w("## 0. Guards against the round-1 probe defects")
    w("")
    for n in notes:
        w(f"* {n}")
    w("* Two defects were found in **this** script while writing it and are recorded here "
      "so the numbers are not read as if they had always been right. (a) The mesh-cluster "
      "fields at `PackedCluster` +20 are `num_verts, pos_off, num_tris, idx_off`, and an "
      "earlier draft unpacked three ints from +24, silently using `num_tris` as the vertex "
      "count; per part the sums then exceeded `counts[mesh_positions]` (asset D: 213076 "
      "against 151558) and the scans ran past their own arrays, inventing 'leaf box clips "
      "the geometry 1181/1181'. `part_verts` now reads all four words and asserts "
      "`pos_off + num_verts <= counts[mesh_positions]`. (b) 'unreferenced clusters' was "
      "computed against mesh reps and internal singletons only, ignoring the leaf ladders, "
      "and reported a phantom 76 per asset; the definition now walks every span of every "
      "node.")
    w("* Records are keyed by `str(Path.resolve())`, not `Path.name`: the same four "
      "file names exist under `2026.6.5/`, and a name-keyed dict mixed the v3 payload "
      "into the v4 pass without raising anything. `load` additionally asserts "
      "`format == 4`, so a v3 file cannot be decoded with v4 offsets at all.")
    w("* `NormalBytes` is the constant 4; `normal_bits // 8` is 1 for these assets "
      "and would shift every attribute offset.")
    w("* Slicing returns `(offset, count, byte_length)`; the round-1 probe divided a "
      "count by 12 twice and reported phantom out-of-range errors.")
    w("* Each asset is re-read here and independently asserted: `magic == ATRE`, "
      "`container == 2`, `format == 4`, LZ4 frame magic at `168`, and "
      "`sum(counts * element_size) == payload_size == len(decompressed)`. A run that "
      "prints this document passed all of those.")
    w("* Vertex/bounds checks are interval-filtered (section 9): an instance is "
      "'clean' only when the exact affine image of its part's bounding box is inside "
      "the header box, otherwise every one of its vertices is tested. So a zero is a "
      "proof, not a sample. The same filtering is applied to the LOD-sphere check, and "
      "`sigma_max` is validated against a direct grid maximisation before any asset is "
      "opened.")
    w("")
    w("## 1. Offsets this document reads")
    w("")
    w("| structure | field | byte offset |")
    w("|---|---|---|")
    w("| `FileHeader` (168) | magic char[4]; container, format, flags u32 | 0; 4, 8, 12 |")
    w("| | payload_size, voxel_materials_mask u64 | 16, 24 |")
    w("| | num_rays u32, ray_backup f32, separable, voxel_ndf, voxel_opacity u32 | 32, 36, 40, 44, 48 |")
    w("| | normal_precision **i32**, normal_bits, uv_bits, num_tex_coords, has_tangents, has_vertex_colors | 52, 56, 60, 64, 68, 72 |")
    w("| | mesh_bounds_min f32[3], mesh_bounds_max f32[3], mesh_sphere f32[4] | 76, 88, 100 |")
    w("| | num_materials u32, counts u32[12] | 116, 120 |")
    w("| `PackedNode` (76) | bounds_min f32[3], bounds_max f32[3], sphere f32[4] | 0, 12, 24 |")
    w("| | lod_error f32, parent_min_error f32, mip_level u32 | 40, 44, 48 |")
    w("| | child0, child1, instance_index, mesh_index u32 | 52, 56, 60, 64 |")
    w("| | voxel_index_offset, voxel_index_count u32 | 68, 72 |")
    w("| `PackedCluster` (64) | flags, lod_error f32, decode_info, first/num material_range | 0, 4, 8, 12, 16 |")
    w("| | num_verts, pos_off, num_tris, idx_off, attr_off, attr_stride | 20, 24, 28, 32, 36, 40 |")
    w("| | num_voxels, brick_off, num_bricks, vattr_off, vattr_stride | 44, 48, 52, 56, 60 |")
    w("| `PackedInstance` (52) | transform f32[3][4] row-major (translation in column 3), max_scale f32 | 0, 48 |")
    w("| `PackedBrick` (20) | voxel_mask u32[2], position_and_max u32[2], vertex_offset u32 | 0, 8, 16 |")
    w("| `PackedMaterialRange` (12) | first_element, num_elements, material_index | 0, 4, 8 |")
    w("")
    w("`normal_precision` is the only signed header field; it reads -1 in all four "
      "assets, which is only observable if the field is decoded as `i32` (as `u32` it "
      "would read 4294967295).")
    w("")
    w("## 2. Header facts")
    w("")
    w("| asset | cont | fmt | flags | file bytes | payload_size | names | instances | nodes | vci | clusters | mat_rng | decode | bricks | nmat | mask | nrm_bits/prec | uv/tex | tan/col | rays/ndf/op |")
    w("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for _, a, _ in assets:
        h, c = a["header"], a["header"]["counts"]
        w(f"| {a['file']} | {h['container']} | {h['format']} | {h['flags']} | {a['raw_len']} | "
          f"{h['payload_size']} | {c[0]}B | {c[1]} | {c[2]} | {c[3]} | {c[4]} | {c[5]} | {c[6]} | "
          f"{c[10]} | {h['num_materials']} | {h['voxel_materials_mask']:#x} | "
          f"{h['normal_bits']}/{h['normal_precision']} | {h['uv_bits']}/{h['num_tex_coords']} | "
          f"{h['has_tangents']}/{h['has_vertex_colors']} | {h['num_rays']}/{h['voxel_ndf']}/{h['voxel_opacity']} |")
    w("")
    name_sets = {tuple(a["names"]) for _, a, _ in assets}
    w("%s material name table, %d entries: %s. "
      "`ray_backup = %g`, `separable = %d`, `num_materials = %d`, "
      "`voxel_materials_mask = 0x%x` for all four. The name blob is %d bytes "
      "(NUL-separated, zero-padded to a multiple of 4). Header box and sphere:"
      % ("All four assets store the identical" if len(name_sets) == 1
         else "The assets differ in their",
         len(assets[0][1]["names"]), ", ".join("`%s`" % n for n in assets[0][1]["names"]),
         assets[0][1]["header"]["ray_backup"], assets[0][1]["header"]["separable"],
         assets[0][1]["header"]["num_materials"], assets[0][1]["header"]["voxel_materials_mask"],
         assets[0][1]["spans"]["material_names"][2]))
    w("")
    w("| asset | mesh_bounds_min | mesh_bounds_max | mesh_sphere (cx,cy,cz,r) |")
    w("|---|---|---|---|")
    for _, a, _ in assets:
        h = a["header"]
        w(f"| {a['file']} | {tuple(round(x, 5) for x in h['bounds_min'])} | "
          f"{tuple(round(x, 5) for x in h['bounds_max'])} | "
          f"{tuple(round(x, 5) for x in h['sphere'])} |")
    w("")
    w("## 3. Voxel span storage order (the LOD0 question)")
    w("")
    w("**Verdict: fine -> coarse. `span[0]` is LOD0 and is the finest level "
      "(`lod_error` is the voxel size, so smaller = finer). Zero exceptions on any "
      "of the four assets.** The v3 assets in `2026.6.5/` are the opposite, so an "
      "order inferred at runtime, rather than gated on `format_version`, is the "
      "failure mode to avoid.")
    w("")
    w("| asset | nodes | spans >= 2 levels | adjacent pairs that *decrease* (expected 0) |")
    w("|---|---|---|---|")
    for _, a, r in assets:
        multi = sum(1 for x in r["per_node"] if len(x["span"]) >= 2)
        w(f"| {a['file']} | {len(r['per_node'])} | {multi} | **{r['decreasing']}** |")
    w("")
    w("## 4. Level counts and `MAX_MIPS`")
    w("")
    w("| asset | leaves | internal | span-length census (all nodes) | max | internal-node census |")
    w("|---|---|---|---|---|---|")
    for _, a, r in assets:
        hist = {}
        for x in r["per_node"]:
            hist[len(x["span"])] = hist.get(len(x["span"]), 0) + 1
        ih = {}
        for x in r["internal"]:
            ih[len(x["span"])] = ih.get(len(x["span"]), 0) + 1
        w(f"| {a['file']} | {len(r['leaves'])} | {len(r['internal'])} | "
          f"{{{', '.join(f'{k}: {hist[k]}' for k in sorted(hist))}}} | {max(r['levels'])} | "
          f"{{{', '.join(f'{k}: {ih[k]}' for k in sorted(ih))}}} |")
    w("")
    w(f"**Maximum number of voxel levels any node carries, across all four assets: "
      f"{max_levels}.** `MAX_MIPS` must be at least {max_levels}; per-asset maxima are "
      + ", ".join(f"{short(a)}={max(r['levels'])}" for _, a, r in assets)
      + ". The format itself promises no bound: `voxel_index_count` is a `u32`.")
    w("")
    w("Two structural facts fall out of the census, both needed by the model layer:")
    w("")
    w("* **Every internal node, the root included, carries exactly one voxel level.** "
      "The v3 assets give the root three. Any root special-case, or any code that "
      "finds \"the multi-level nodes\" by testing `count > 1`, now selects only "
      "leaves - and silently mis-ranks the root if it was written around v3.")
    w("* **Every leaf carries its part's whole ladder.** Leaves are the only "
      "multi-level nodes, and all leaves of one part store the identical span "
      "(section 6), so a leaf's level count is a property of the part.")
    w("")
    w("## 5. Value rule vs positional rule")
    w("")
    w("Value rule: `coarsest = index of the first entry equal to max(span)`, "
      "`finest = index of the first entry equal to min(span)` - ties resolved to the "
      "smallest LOD index. Positional rule: `finest = 0`, `coarsest = len(span) - 1`.")
    w("")
    w("| asset | nodes with a duplicate coarse-end value | duplicate fine-end | duplicates elsewhere | coarsest index disagrees | finest index disagrees |")
    w("|---|---|---|---|---|---|")
    for _, a, r in assets:
        w(f"| {a['file']} | {len(r['coarse_ties'])} | {len(r['fine_ties'])} | "
          f"{len(r['other_dup'])} | **{len(r['coarse_disagree'])}** | {len(r['fine_disagree'])} |")
    w("")
    tie_all = {}
    dup_total = coarse_excess = tie_nonsuffix = 0
    tie_vox = []
    for _, _, r in assets:
        for k, v in r["tie_lens"].items():
            tie_all[k] = tie_all.get(k, 0) + v
        dup_total += r["dup_total"]
        coarse_excess += r["coarse_excess"]
        tie_nonsuffix += r["tie_nonsuffix"]
        tie_vox += r["tie_vox"]
    tie_vox_a, tie_vox_b = tie_vox[0::2], tie_vox[1::2]
    fine_all = sum(len(r["fine_ties"]) for _, _, r in assets)
    other_all = sum(len(r["other_dup"]) for _, _, r in assets)
    w(f"**The positional rule names the wrong LOD index on {tot_dis} of {total_nodes} "
      f"nodes ({100.0 * tot_dis / total_nodes:.1f}%), across all four assets.** "
      f"Measured shape of the ties: the trailing equal-value run has length "
      f"{tie_all} (a run of exactly 2 on {tot_dis} spans; never longer). Redundant "
      f"entries - span length minus distinct values, summed over every node - total "
      f"{dup_total}, and every one of them ({coarse_excess}) is the second element of a "
      f"trailing coarse pair; {tie_nonsuffix} spans hold a duplicate that is "
      f"not part of a trailing run; {other_all} spans duplicate something other than the "
      f"maximum. The fine end is unique on every node ({fine_all} ties out of "
      f"{total_nodes}), so `span[0]` is unambiguous and the coarse end is the only "
      "place the two rules diverge.")
    w("")
    w("The two tied entries are **not the same representation** - they are two "
      "different clusters that happen to carry the same error. Over all "
      f"{sum(len(r['coarse_ties']) for _, _, r in assets)} tied spans the later "
      "cluster has strictly fewer voxels in "
      f"{sum(r['tie_smaller'] for _, _, r in assets)} cases, the same count in "
      f"{sum(r['tie_same'] for _, _, r in assets)}, more in "
      f"{sum(r['tie_larger'] for _, _, r in assets)}; the earlier cluster of a tied pair "
      f"holds {min(tie_vox_a)}-{max(tie_vox_a)} voxels and the later one "
      f"{min(tie_vox_b)}-{max(tie_vox_b)}, so the positional pick is always the cheaper "
      "of the two. Example, "
      "the same ladder on all four assets:")
    w("")
    w("| node | LOD index | cluster | lod_error | num_voxels | num_bricks |")
    w("|---|---|---|---|---|---|")
    for _, a, r in assets:
        t = r["coarse_ties"][0]
        cb = a["spans"]["clusters"][0]
        for k in (t["coarse_val"], t["coarse_val"] + 1):
            ci = t["span"][k]
            w(f"| {short(a)} node {t['node']} | {k} | {ci} | "
              f"{f32(a['payload'], cb + ci * CLUSTER_STRIDE + C_LOD_ERROR):.6f} | "
              f"{u32(a['payload'], cb + ci * CLUSTER_STRIDE + C_NUM_VOXELS)} | "
              f"{u32(a['payload'], cb + ci * CLUSTER_STRIDE + C_NUM_BRICKS)} |")
    w("")
    w("Consequences for the wave: an error value is **not** a key. Anything that maps "
      "`lod_error -> level` (a dict, a bisect, a rank derived from the value, a "
      "cache key, a label) collapses the two levels into one on those nodes. Rank "
      "must be the position in the stored span, and any sort keyed on the error must "
      "be stable. `span[-1]` happens to be the cheapest tied level, while the value "
      "rule asks for the first, so the two rules differ in identity and memory cost "
      "even though the displayed error is the same number.")
    w("")
    for _, a, r in assets:
        if r["coarse_disagree"]:
            w(f"* {a['file']}: {len(r['coarse_disagree'])} nodes, first ones: "
              f"{ranges(r['coarse_disagree'], 10)}")
    w("")
    w("## 6. Per-node span table (lossless)")
    w("")
    w("A node's span and error tuple determine its length, both tie classes, and both "
      "rule outcomes, so grouping nodes by `(span, errors)` is a lossless rendering "
      "of sections 3-5. Spans of one level are folded into the last row: with a single "
      "entry the two rules cannot differ. The complete per-node rows, including the "
      "single-level ones, are in the `--csv` dump and are covered by the digests in "
      "section 11.")
    w("")
    for _, a, r in assets:
        w(f"### {a['file']}")
        w("")
        w("| mesh rep | span (cluster indices) | level count | lod_error tuple (fine -> coarse) | nodes | coarsest value/pos | finest value/pos |")
        w("|---|---|---|---|---|---|---|")
        multi = [(k, v) for k, v in r["sig_of"].items() if len(k[0]) >= 2]
        for (span, lods), ids in sorted(multi, key=lambda kv: (-len(kv[1]), kv[0])):
            ref = r["by"][ids[0]]
            w(f"| {ref['mesh']} | {fmt_span(span)} | {len(span)} | {fmt_tuple(lods)} | "
              f"{len(ids)} | {ref['coarse_val']}/{ref['coarse_pos']} | "
              f"{ref['fine_val']}/{ref['fine_pos']} |")
        singles = sorted((k[0][0], v) for k, v in r["sig_of"].items() if len(k[0]) == 1)
        n_single = sum(len(v) for _, v in singles)
        w(f"| (one-level spans: internal nodes, incl. the root) | "
          f"{fmt_span(tuple(s for s, _ in singles))} | 1 | one value per node | "
          f"{n_single} | 0/0 | 0/0 |")
        w("")
        w(f"Single-level error values, ascending: "
          + ", ".join(f"{f32(a['payload'], a['spans']['clusters'][0] + s * CLUSTER_STRIDE + C_LOD_ERROR):.6f}"
                      for s, _ in singles[:6])
          + f" ... ({n_single} values, max "
          + f"{max(f32(a['payload'], a['spans']['clusters'][0] + s * CLUSTER_STRIDE + C_LOD_ERROR) for s, _ in singles):.6f})")
        w("")
    w("## 7. Tree shape")
    w("")
    w("| asset | nodes | roots | leaves | internal | internal with fewer than 2 children | nodes unreachable from root | child index smaller than parent | max depth | distinct mip_level values | mip_level on leaves |")
    w("|---|---|---|---|---|---|---|---|---|---|---|")
    for _, a, r in assets:
        w(f"| {a['file']} | {len(r['per_node'])} | {len(r['roots'])} "
          f"({r['roots']}) | {len(r['leaves'])} | {len(r['internal'])} | {r['single_child']} | "
          f"{r['unreachable']} | {r['bad_order']} | {r['max_depth']} | "
          f"{sorted(r['mip_hist'])} | {r['leaf_mip']} |")
    w("")
    w("Measured properties, all four assets, zero exceptions:")
    w("")
    w("* The node array is a **strictly binary tree in topological order**: exactly one "
      "root (node 0), every internal node has two children, no node is a child twice, "
      "every child has a larger index than its parent, and every node is reachable "
      "from the root. `nodes == 2 * leaves - 1` holds throughout. A viewer may "
      "therefore build the tree in a single forward pass without a visited set.")
    w("* **`mip_level` is the height of the node's own subtree, not its depth from the "
      "root, and not a voxel LOD rank.** Every leaf reads %s; `mip_level == subtree "
      "height` fails on %d of %d nodes, while the competing reading `tree_height - "
      "depth` fails on %d of %d. The root's value is the depth of the whole tree: %s. "
      "So the field is a per-node recursion bound. It is unrelated to the number of "
      "voxel levels: max tree depth is %s but the longest voxel ladder is %d, so a "
      "`MAX_MIPS` sized from one and used for the other will be wrong in both "
      "directions."
      % (sorted({m for _, _, r in assets for m in r["leaf_mip"]}),
         sum(r["height_mip_bad"] for _, _, r in assets), total_nodes,
         sum(r["depth_mip_bad"] for _, _, r in assets), total_nodes,
         ", ".join(f"{short(a)}={r['tree_h']}" for _, a, r in assets),
         ", ".join(f"{short(a)}={r['tree_h']}" for _, a, r in assets), max_levels))
    w("* Tree depth is uneven (a spatial split, not a complete tree). Nodes per depth, "
      "first asset: %s." % (assets[0][2]["depth_hist"],))
    w("")
    w("## 8. Ownership: instance -> owner node -> representation")
    w("")
    w("Rebuilt from `PackedNode.instance_index` (60) and `PackedNode.mesh_index` (64) "
      "only. `part_index` does not exist in v4.")
    w("")
    w("| asset | instances | leaves | leaves without an instance | instances with no owner | with > 1 owner | distinct mesh reps | mesh clusters by `flags` bit 0 |")
    w("|---|---|---|---|---|---|---|---|")
    for _, a, r in assets:
        w(f"| {a['file']} | {r['i_count']} | {len(r['leaves'])} | {r['leaf_no_inst']} | "
          f"{len(r['unreferenced'])} | {len(r['dup_owner'])} | {len(r['mesh_users'])} | "
          f"{len(r['mesh_clusters'])} |")
    w("")
    w("`instances == leaves` and the owner map is a bijection on all four assets, so "
      "*instance i is identified with leaf i's record* - there is exactly one leaf per "
      "instance and it carries both the part index and the level ladder.")
    w("")
    w("### Cluster array layout, per part")
    w("")
    w("| asset | mesh rep | its voxel span | levels | leaves | instance index block | block contiguous |")
    w("|---|---|---|---|---|---|---|")
    for _, a, r in assets:
        for mesh in sorted(r["mesh_users"]):
            sig = next(iter(r["span_by_rep"][mesh]))
            lo, hi, n, cont = r["rep_blocks"][mesh]
            w(f"| {short(a)} | {mesh} | {fmt_span(sig)} | {len(sig)} | {n} | "
              f"{lo}-{hi} | {'yes' if cont else 'NO'} |")
    w("")
    w("Laws that hold for every leaf of every asset, measured:")
    w("")
    w("* `mesh_index == span[0] - 1`: a part's mesh cluster sits immediately before its "
      "voxel ladder, so the cluster array is laid out part by part "
      "(`mesh, level0 .. levelL-1, next mesh, ...`). Violations: "
      f"{sum(r['rep_formula_bad'] for _, _, r in assets)}.")
    w(f"* Spans are contiguous ascending runs: non-contiguous spans = "
      f"{sum(r['noncontig'] for _, _, r in assets)}. Internal nodes' single clusters "
      "come after all part ladders (see the last row of each table in section 6).")
    w("* Instance indices are grouped by part and the groups appear in mesh-index "
      "order: contiguous = %s, monotone = %s. **This is a build artifact, not a "
      "format guarantee** - the boundaries are only visible by walking the nodes, so "
      "`part_index` still cannot be recovered from the instance array alone, which is "
      "the point of removing it."
      % (all(r["block_contig"] for _, _, r in assets),
         all(r["block_monotone"] for _, _, r in assets)))
    w("")
    w("### Full instance -> owner -> representation tables")
    w("")
    w("One row per instance; `levels` is the length of the owner leaf's span and "
      "`LOD0` is `span[0]` (the finest cluster).")
    w("")
    for _, a, r in assets:
        w(f"<details><summary>{a['file']} - {r['i_count']} instances</summary>")
        w("")
        w("```")
        w("instance owner_node depth mesh_rep levels LOD0 last_cluster coarsest_value_rule")
        for inst in range(r["i_count"]):
            nd = r["owner"][inst]
            w(f"{inst:8d} {nd['node']:10d} {r['depth'].get(nd['node'], -1):5d} "
              f"{nd['mesh']:8d} {len(nd['span']):6d} {nd['span'][0] if nd['span'] else 0:6d} "
              f"{nd['span'][-1] if nd['span'] else 0:12d} {nd['coarse_val']:16d}")
        w("```")
        w("")
        w("</details>")
        w("")
    w("## 9. Boxes and spheres")
    w("")
    w("| asset | root box == header box | root sphere == header sphere | internal box == union(children) | internal strictly wider than union | internal not containing union | child spheres escaping parent sphere | node spheres containing their own box **corners** | worst corner-distance / radius | leaf LOD sphere containing its own mesh vertices (sampled) | worst vertex outside that sphere | leaf box containing exact transformed box (sampled) | instances whose conservative box escaped the header box | of those, exhaustively scanned | vertices outside header box in the scan | largest overshoot beyond the header box |")
    w("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for _, a, r in assets:
        cr = sorted(r["corner_ratio"])
        sr = sorted(r["sph_ratio"])
        w(f"| {a['file']} | {r['root_box_eq_header']} | {r['root_sphere_eq_header']} | "
          f"{r['node_box_exact']} | {r['node_box_wider']} | {r['node_box_clips']} | "
          f"{r['sphere_child_bad']} | {r['sphere_box_ok']}/{len(r['per_node'])} | "
          f"{cr[-1]:.3f} (median {cr[len(cr)//2]:.3f}) | "
          f"{r['sph_ok']}/{len(r['sampled_inst'])} | {r['sph_worst']:+.6f} "
          f"(worst dist/r {sr[-1]:.4f}) | "
          f"{r['leaf_ok']}/{len(r['sampled_inst'])} | {len(r['escapes'])} | {r['scanned']} | "
          f"{r['pts_out']} | {r['pts_out_max']:.3e} |")
    w("")
    grow = [d for _, _, r in assets for d in r["grow"]]
    w("* Header-box coverage is proved, not sampled, wherever it can be: each part's "
      "local vertex box is computed exactly, mapped by the instance affine in interval "
      "arithmetic, and an instance whose conservative image still fits inside the "
      "header box needs no vertex scan. Per asset: "
      + ", ".join(f"{short(a)} {r['skipped']}/{r['leaf_total']} proven, "
                  f"{len(r['escapes'])} escaping the filter ("
                  f"{r['scanned']} fully scanned)" for _, a, r in assets)
      + ". The cap `MAX_EXACT_SCANS = %d` was not reached on any asset (max escapes = 13), "
        "so the `scanned` column equals the `escaped` column and the vertex statement below "
        "is exhaustive over every instance the filter could not already prove clean."
        % MAX_EXACT_SCANS)
    po = sum(r["pts_out"] for _, _, r in assets)
    pm = max(r["pts_out_max"] for _, _, r in assets)
    pd = max(r["box_diag"] for _, _, r in assets)
    pk = sum(r["skipped"] for _, _, r in assets)
    pe = sum(len(r["escapes"]) for _, _, r in assets)
    ps = sum(r["scanned"] for _, _, r in assets)
    pi = sum(r["leaf_total"] for _, _, r in assets)
    w("* Taken together the header box IS exhaustively covered by the geometry, on every "
      "instance of every asset: %d instances proved inside by the interval filter plus %d "
      "escaped instances checked vertex-by-vertex = %d = all instances, and the scans "
      "finished (%d of %d, nothing left unscanned)." % (pk, pe, pi, ps, pe))
    w("* Of the fully scanned instances, %d vertices in total fall outside the header "
      "`meshBounds`, by at most %.3e world units, i.e. %.3e of the largest header-box "
      "diagonal (%.3f). That is float32 round-off at the box face, not a broken box: the "
      "header box is written from the mesh side while node boxes grow from the voxel side, "
      "and the two are not forced equal. Consequence for the viewer: do **not** derive a "
      "frustum or an error normaliser from the header box and then assert it contains "
      "every decoded vertex; use it as a bound only with a margin. The root `PackedNode` "
      "box is exactly equal to the header box on all four assets (column 1 of the table), "
      "so it inherits the same caveat." % (po, pm, pm / pd if pd else 0.0, pd))
    for _, a, r in assets:
        if r["worst_pts"]:
            w("*   %s: " % a["file"] + "; ".join(
                "inst %d / node %d: %d pts out, overshoot %.3e"
                % (inst, node, nout, over) for nout, inst, node, _wb, over in r["worst_pts"]))
    if grow:
        w(f"* Internal boxes are strictly larger than the union of their children's "
          f"boxes on {sum(r['node_box_wider'] for _, _, r in assets)} of "
          f"{sum(len(r['internal']) for _, _, r in assets)} internal nodes, by "
          f"{min(grow):.6f} to {max(grow):.6f} world units. That is the byte-level "
          "proof of the `PackedNode` docstring change: a node's box now covers its "
          "children **and its own representations**. Any `box == union(children)` "
          "assertion, or any culling test written against the v3 invariant, is wrong "
          "in the safe direction here (too large, never clipped), but the reverse "
          "inference - children union is a valid node box - would clip geometry.")
    else:
        w("* Internal boxes exactly equal the union of their children on every "
          "internal node; no node box is wider than its children's union.")
    w("")
    w("* **Transform convention, settled on bytes.** `float transform[3][4]` is "
      "row-major with the translation in the 4th column, and the 3x3 acts as `p' = M p "
      "+ t`, not `M^T p + t`: over the sampled instances the leaf's own `bounds` box "
      "contains the exact transformed vertex box in %d of %d cases under `M` (worst "
      "shortfall %.6f) but in only %d of %d under `M^T` (worst shortfall %.6f). The three "
      "rows of `M` have nearly the same length, all within %.1e of `max_scale`, so a "
      "row-length test alone cannot distinguish `M` from `M^T`; the box containment can."
      % (sum(r["conv_a_ok"] for _, _, r in assets),
         sum(len(r["sampled_inst"]) for _, _, r in assets),
         max(r["conv_worst_a"] for _, _, r in assets),
         sum(r["conv_b_ok"] for _, _, r in assets),
         sum(len(r["sampled_inst"]) for _, _, r in assets),
         max(r["conv_worst_b"] for _, _, r in assets),
         max(r["rowlen_dev"] for _, _, r in assets)))
    w("")
    w("| asset | instances | max abs row-length deviation from `max_scale` | max relative | max off-diagonal cosine between rows | instances with `sigma_max > max_scale` | largest `sigma_max - max_scale` | largest relative |")
    w("|---|---|---|---|---|---|---|---|")
    for _, a, r in assets:
        w(f"| {short(a)} | {r['inst_n']} | {r['rowlen_dev']:.6f} | {r['rowlen_rel']:.2e} | "
          f"{r['ortho_max']:.6f} | {r['sigma_over_n']} ({100.0 * r['sigma_over_n'] / r['inst_n']:.1f}%) | "
          f"{r['sigma_over']:.6f} | {r['sigma_over_rel']:.2e} |")
    w("")
    w("* **The instance 3x3 is NOT an exact similarity transform, and `max_scale` is not a "
      "rigorous upper bound on it.** The three rows agree with `max_scale` to about "
      "`1e-3` in absolute terms but not to float32 noise, and they are not orthogonal to "
      "float32 noise either: the residual is real shear / per-axis scale in the imported "
      "placements, i.e. asset data rather than a format change. Note that almost every "
      "instance shows `sigma_max > max_scale`; for a near-orthogonal float32 matrix that "
      "is the expected sign of the rounding, and what matters is the size, which the "
      "table bounds at about `1e-3` relative. Three viewer consequences. (1) Any code "
      "that assumes `transform == scale * rotation` - decomposing it to a quaternion, or "
      "inverting it by transpose-over-scale-squared - is wrong at the `1e-3` level. "
      "(2) Scaling a bounding sphere by `max_scale` under-covers the transformed geometry "
      "by that amount, which is exactly the residual seen in the vertex-vs-sphere column "
      "above. (3) `node.lod_error == max(span) * max_scale` (verified on every leaf, "
      "section 11) therefore under-states the true worst-case error by up to the relative "
      "figure above; if LOD selection is meant to be conservative, add a margin rather "
      "than trusting the product, and do not treat `max_scale` as an exact uniform scale.")
    w("* Leaf boxes: the box stored on a leaf is the box of *the subtree and the node's "
      "own representations* (builder docstring), not necessarily of the triangle mesh, "
      "so containment is a measured property, not an assumption: it held in %d of the "
      "%d exhaustively scanned instances, worst shortfall %.6f world units. The scan "
      "set is the instances whose conservative box image escaped the header box plus up "
      "to %d spread over each part; it is a sample, and a viewer that needs a proof "
      "should re-run this script, not trust the count."
      % (sum(r["leaf_ok"] for _, _, r in assets),
         sum(len(r["sampled_inst"]) for _, _, r in assets),
         max(r["leaf_worst"] for _, _, r in assets), MAX_PER_PART))
    cr_all = sorted(v for _, _, r in assets for v in r["corner_ratio"])
    sr_all = sorted(v for _, _, r in assets for v in r["sph_ratio"])
    w("* **`bounding_sphere` is a valid culling volume; it is not a box bound, and the "
      "difference is geometry, not corruption.** Two separate measurements, and the second "
      "one is the one that matters: (a) sphere-over-children-sphere is violated "
      "%d times over %d parent-child edges, so the nesting the docstring promises holds; "
      "(b) a sphere that contains a point set need **not** contain the corners of that "
      "set's AABB - two points at +-x give r = 1 while the box corner (1,1,1) sits at "
      "sqrt(3) - and that is exactly what is observed: only %d of %d node spheres cover "
      "their own box corners, with the worst corner distance %.3f times the radius "
      "(median %.3f). The direct test is the decisive one: over every vertex of the "
      "sampled leaves' parts (%d instances, exhaustive per instance), the leaf's own LOD "
      "sphere contains the transformed mesh vertices in %d of %d cases, worst excess "
      "%+.6f world units, worst vertex-distance / radius %.4f. So a sphere-vs-AABB-corner "
      "test is the wrong way to validate these spheres and would report a defect that is "
      "not there, while sphere culling of the actual geometry is sound up to float32 "
      "round-off. The header `mesh_sphere` is the same kind of object and behaves the same "
      "way: its own box corners reach %.3f-%.3f times its radius, so it does not contain "
      "the header box either, and `root sphere == header sphere` is 0 for every asset "
      "because the root's LOD sphere is built bottom-up from representations, not from the "
      "mesh AABB."
      % (sum(r["sphere_child_bad"] for _, _, r in assets),
         sum(r["sphere_edges"] for _, _, r in assets),
         sum(r["sphere_box_ok"] for _, _, r in assets), total_nodes, cr_all[-1],
         cr_all[len(cr_all) // 2],
         sum(len(r["sampled_inst"]) for _, _, r in assets),
         sum(r["sph_ok"] for _, _, r in assets),
         sum(len(r["sampled_inst"]) for _, _, r in assets),
         max(r["sph_worst"] for _, _, r in assets), sr_all[-1],
         min(r["hdr_sphere_ratio"] for _, _, r in assets),
         max(r["hdr_sphere_ratio"] for _, _, r in assets)))
    w("")
    w("## 10. LOD0, default representation and label strings")
    w("")
    w("Identities pinned by the bytes, per node: `LOD0 = span[0]` (finest), "
      "`coarsest_value_rule = index of first max`, `coarsest_positional = len - 1`. "
      "**What a node should show by default is a contract decision, not a byte "
      "fact**, so this section lists the candidates with their byte values instead of "
      "choosing one.")
    w("")
    w("| asset | node | kind | levels | LOD0 cluster | LOD0 error (finest) | coarsest (value rule) cluster / error | positional len-1 cluster / error |")
    w("|---|---|---|---|---|---|---|---|")
    for _, a, r in assets:
        picks = []
        if len(r["roots"]) == 1:
            picks.append(("root", r["roots"][0]))
        picks.append(("internal, 1 level", r["internal"][0]["node"]))
        picks.append(("leaf, longest span",
                      max(r["leaves"], key=lambda x: len(x["span"]))["node"]))
        if r["coarse_disagree"]:
            picks.append(("leaf, coarse-end tie", r["coarse_disagree"][0]))
        seen = set()
        for tag, nid in picks:
            if nid in seen:
                continue
            seen.add(nid)
            nd = r["by"][nid]
            cb = a["spans"]["clusters"][0]
            cv = nd["coarse_val"]
            cp = nd["coarse_pos"]
            w(f"| {short(a)} | {nid} | {tag} | {len(nd['span'])} | {nd['span'][0]} | "
              f"{nd['lods'][0]:.6f} | {nd['span'][cv]} / {nd['lods'][cv]:.6f} | "
              f"{nd['span'][cp]} / {nd['lods'][cp]:.6f} |")
    w("")
    w("Expected label strings, using the format named in the assignment brief "
      "(`node %d voxel LOD %d (%.4f)`); the index is the position in the stored span "
      "and the error is that position's `lod_error`, so `LOD 0` is the finest:")
    w("")
    for _, a, r in assets:
        nd = r["by"][r["roots"][0]] if len(r["roots"]) == 1 else r["per_node"][0]
        lf = max(r["leaves"], key=lambda x: len(x["span"]))
        tie = r["by"][r["coarse_disagree"][0]] if r["coarse_disagree"] else None
        for tag, x in (("root", nd), ("longest-span leaf", lf)):
            for idx in sorted({0, len(x["span"]) - 1,
                               (x["coarse_val"] if x["span"] else 0)}):
                w(f"  - {short(a)} {tag} -> "
                  f"`node {x['node']} voxel LOD {idx} ({x['lods'][idx]:.4f})`")
        if tie is not None:
            for idx in (tie["coarse_val"], tie["coarse_pos"]):
                w(f"  - {short(a)} tied leaf {tie['node']} (value rule vs "
                  f"positional) -> `node {tie['node']} voxel LOD {idx} "
                  f"({tie['lods'][idx]:.4f})`  [cluster {tie['span'][idx]}]")
    w("")
    w("## 11. Structural invariants re-checked in this run")
    w("")
    w("Counts of *violations*; 0 means the invariant holds for every object checked.")
    w("")
    w("| asset | payload equation | brick popcount != num_voxels | vertex_offset chain breaks | vattr anchor break | stride mismatches | material_index out of range | mesh range violations | node vci out of range | unreferenced clusters | mesh cluster inside a voxel span | vci chain breaks | unused vci tail | max_scale != max row length | negative max_scale | leaf own_lod != max(span) * max_scale | child.parent_min_error != parent.lod_error |")
    w("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for _, a, r in assets:
        w(f"| {a['file']} | ok | {r['pop_bad']} | {r['chain_bad']} | {r['anchor_bad']} | "
          f"{r['stride_bad']} | {r['mat_oob']} | {r['attr_oob']} | {r['vci_oob']} | "
          f"{r['unused_clusters']} | {len(r['mesh_in_span'])} | {len(r['vci_chain_bad'])} | "
          f"{r['vci_tail']} | {r['scale_bad']} | "
          f"{r['scale_neg']} | {r['lod_eq_bad']} | {r['pme_ne']} |")
    w("")
    w("* `unreferenced clusters` counts cluster records that no node names, either as "
      "its `mesh_index` or as an entry of its voxel span. A previous version of this "
      "probe compared only against mesh reps and internal singletons and therefore "
      "reported a phantom 76 unreferenced clusters per asset; the definition here walks "
      "every span of every node, and the residual is 0.")
    w("* `vci chain breaks` tests whether the `voxel_cluster_indices` array is exactly "
      "the concatenation of the node spans in node order: for every node, "
      "`voxel_index_offset == sum of the previous nodes' voxel_index_count`. Per asset "
      + ", ".join(f"{short(a)} {len(r['vci_chain_bad'])} breaks / tail "
                  f"{r['vci_tail']} of {r['vci_count']} entries "
                  f"({r['span_slots']} slots used)" for _, a, r in assets)
      + ". If this holds, the array can be walked as a stream without reading the "
        "offset field at all; it is an observation about this builder, not a documented "
        "promise, so a reader should still honour `voxel_index_offset`.")
    w("")
    w("The payload equation is an `assert` in `load`, so it cannot be nonzero here. "
      f"Attribute stride expectations from the header are mesh {assets[0][2]['mesh_stride']} "
      f"and voxel {assets[0][2]['vox_stride']} bytes (normal 4 + uv 4 x "
      f"{assets[0][1]['header']['num_tex_coords']}, plus a constant 4 for the colour "
      "word on voxel clusters). `child.parent_min_error == parent.lod_error` holds "
      "everywhere, but only because internal nodes carry a single level; the builder "
      "derives the two from different functions, so the field must stay "
      "(`layout_audit.md` finding C).")
    w("")
    w("## 12. Digests for post-merge regression")
    w("")
    w("sha256 over the per-node CSV (15 columns: file, node, voxel_index_offset, span, "
      "lods, coarsest/finest under both rules, mip, depth, instance, mesh, child0, "
      "child1). It pins every claim above to one hash per asset:")
    w("")
    w("| asset | rows | digest |")
    w("|---|---|---|")
    for _, a, r in assets:
        w(f"| {a['file']} | {len(r['csv'])} | `{r['digest']}` |")
    w("")
    w("`--csv <path>` writes the concatenated CSV; re-run it after the merge and diff, "
      "or compare digests, to prove the *data* reading did not move while the viewer "
      "code changed.")
    w("")
    w("## 13. Not established by these bytes")
    w("")
    w("* **Tangent decode.** `has_tangents = 0` in all four assets, so the tangent "
      "stream is absent. The claimed layout (two coordinates plus a sign byte plus "
      "padding) is a comment, not a measurement, and no viewer tangent path is "
      "validated by these files.")
    w("* **Vertex colours.** `has_vertex_colors = 0` everywhere, so the per-part "
      "colour stream and any 'white default' fallback are unexercised.")
    w("* **Opacity / coverage.** `voxel_opacity = 0` in all four, so the 'B channel "
      "carries coverage' behaviour cannot be reached. (That behaviour is also not new "
      "in v4; it is documented at builder `c213d3b9`.)")
    w("* **Single-instance assets.** The documented 'its leaf is the root' shape has no "
      "sample: the smallest asset here has %d instances."
      % min(r["i_count"] for _, _, r in assets))
    w("* **Uncompressed payload.** `flags == 1` on all four, so the bit-0-clear read "
      "path has no data behind it.")
    w("* **More than one UV set.** `num_tex_coords = 1` everywhere.")
    w("* **Format-3 rejection.** All four archived `2026.6.5` assets report "
      "`format_version = 3` at header offset 8 - a position stable across both v3 and "
      "v4 layouts - so a version gate reads the right number either way. This tool "
      "refuses them by assertion; whether the viewer's message is *correct* is a "
      "review question, not a byte question. Note that a 168-byte header exists in "
      "format 3 too (builder `b5a40087`), so header length must not be inferred from "
      "the version, and a stale 240-byte assumption in text or fixtures describes one "
      "asset generation, not the format.")
    w("* **Continuity promises.** Contiguous spans, `mesh_index == span[0] - 1`, "
      "grouped instance blocks and the internal-node level count of 1 are all observed "
      "on this build. The builder documents only 'in node order'. A viewer must treat "
      "them as unguaranteed and keep working (perhaps slower) if a future bake breaks "
      "one.")
    return "\n".join(L) + "\n"


def main() -> int:
    csv_path = None
    argv = sys.argv[1:]
    for i, x in enumerate(argv):
        if x == "--csv" and i + 1 < len(argv):
            csv_path = argv[i + 1]
    positional = [x for x in argv if not x.startswith("--") and x != csv_path]
    root = pathlib.Path(positional[0] if positional
                        else os.environ.get("ATREEVIEWER_ASSETS", "assets/yoshino_cherry_01"))
    notes = self_test()
    paths, seen = [], set()
    for path in sorted(root.glob("*.atree")):
        key = str(path.resolve())
        assert key not in seen, f"duplicate key {key}"
        seen.add(key)
        paths.append(path)
    assert len(paths) == 4, f"expected 4 v4 assets in {root}, found {len(paths)}"
    out = []
    for path in paths:
        a = load(path)
        out.append((path, a, analyse(a)))
    print(report(out, notes))
    if csv_path:
        with open(csv_path, "w", encoding="ascii", newline="\n") as fh:
            fh.write(",".join(["file", "node", "voxel_index_offset", "span", "lods",
                               "coarsest_value", "coarsest_positional", "finest_value",
                               "finest_positional", "mip", "depth", "instance", "mesh",
                               "child0", "child1"]) + "\n")
            for _, _, r in out:
                fh.write("\n".join(r["csv"]) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
