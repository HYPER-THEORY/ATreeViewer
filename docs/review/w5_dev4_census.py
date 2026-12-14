"""S5-D1 task 1 and 3: a fourth witness for the shipped numbers, and a shape diff of my own fixture.

Run: py -X utf8 docs/review/w5_dev4_census.py [--assets DIR] [--twice]

``--assets DIR`` is optional: with no argument the shipped directory is resolved by
``assets_dir`` below, which is the same rule ``tests/fixtures/synth_atree.assets_dir`` uses, so
the probe runs from any checkout or worktree on any machine and prints no absolute root.

Three things happen here, deliberately with three different amounts of trust:

1. A standard-library-plus-lz4 parse of the four shipped ``.atree`` files that imports
   nothing from ``atreeviewer/`` and nothing from ``tests/fixtures/``. Offsets and element
   sizes are transcribed from docs/FORMAT.md sections 2, 3, 5 and 6, so if the product
   reader and a review document agree on a wrong offset, this probe disagrees with both.
   It prints the twelve counts, the payload equation, both attribute-stream identities, the
   voxel totals by three independent routes (byte total / header stride, ``sum(num_voxels)``,
   and the brick mask popcounts), and the tie census.

2. ``synth_atree.asset_layout`` over the shipped file, over the replica my writer builds from
   ``BAKE_EVIDENCE``, and ``BAKE_EVIDENCE`` itself -- field by field, including the fields
   ``verify_bake_evidence`` does not compare. That is the only way to answer "does the fixture
   still represent the bake, or does it only represent itself".

3. With ``--twice``, part 1 runs twice into two buffers and prints whether they are identical,
   which is the reproducibility claim being tested rather than assumed.

The output is sorted, fixed-width and free of timestamps except the file mtimes the manifest
records, so two runs can be diffed byte for byte.
"""

from __future__ import annotations

import glob
import hashlib
import os
import struct
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests", "fixtures"))

#: docs/FORMAT.md section 3: table order is write order, these are kElementSizes.
SLOTS = [
    ("material_names", 1),
    ("instances", 52),
    ("nodes", 76),
    ("voxel_representation_indices", 4),
    ("representations", 64),
    ("material_ranges", 12),
    ("decode_infos", 64),
    ("mesh_positions", 12),
    ("mesh_indices", 4),
    ("mesh_attributes", 1),
    ("bricks", 20),
    ("voxel_attributes", 1),
]
INV = 0xFFFFFFFF

#: The three sibling probes (``w5_dev4_range_law.py``, ``w5_dev4_shape_gap.py``,
#: ``w5_dev4_replica_stability.py``) measure the same two populations: a shipped bake and the
#: uncompressed replica this writer builds from ``BAKE_EVIDENCE``. They are here rather than in a
#: fourth file because the answer each probe prints has to come from one resolution rule, and a
#: machine path in a tracked review file is a static-rule violation (``tests/test_static_checks.py``
#: ``test_no_machine_absolute_paths``), so no probe may spell one out.
TIERS = ("A", "B", "C", "D")


def assets_dir(explicit=None):
    # type: (Optional[str]) -> str
    """The shipped asset directory, resolved by argument, then environment, then the fixture rule.

    ``--assets DIR`` wins, then ``ATREEVIEWER_ASSETS``, then ``synth_atree.assets_dir``, which walks
    up from the checkout looking for ``assets/yoshino_cherry_01``. The last one is what makes a
    linked worktree and the primary checkout agree without a constant: ``assets/`` is gitignored, so
    a worktree sees the parent checkout's copy.
    """
    import synth_atree as S

    return S.assets_dir(explicit)


def scratch_dir():
    # type: () -> str
    """Where a probe writes its scratch: ``cache/selftest``, which is gitignored."""
    target = os.path.join(ROOT, "cache", "selftest")
    if not os.path.isdir(target):
        os.makedirs(target)
    return target


def replica_path(tag, regenerate=True):
    # type: (str, bool) -> str
    """The uncompressed replica of one tier, written by the fixture writer and returned by path.

    Uncompressed on purpose: the byte arithmetic of ``measure`` is then direct, and the payload
    needs no frame decode. A replica is regenerated rather than reused by default, because the
    point of these probes is what the writer emits today.
    """
    import synth_assets as A

    path = os.path.join(scratch_dir(), "dev4_w6_replica_%s.atree" % tag)
    if regenerate or not os.path.isfile(path):
        A.write_bake_asset(path, compress=False, **A.bake_evidence_kwargs(tag))
    return path


def relative(path):
    # type: (str) -> str
    """A path in a probe's own output, with no machine root in it."""
    try:
        return os.path.relpath(str(path), ROOT).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


#: docs/review/gen_bake_manifest.py quotes these per tier; part 3 checks them without reading
#: that file, so a disagreement says which of the two derivations moved.
DEV8 = {
    "A": dict(bytes=56686507, payload=75679092, nodes=2361, reps=1236, vci=8888,
              bricks=299451, vattr=18986220, voxels=1582185, instances=1181,
              mat_rng=2472, decode=1236, mpos=1362151, midx=5749113, mattr=10897208,
              names=108, sha="20311c3d8aa70546047cd8b40d2f24549e07fcc489494334d8fb909103f4abce",
              mtime="2026-12-13T07:51:49Z"),
    "B": dict(bytes=54330066, payload=72576144, nodes=1573, reps=842, vci=5656,
              bricks=253500, vattr=16955484, voxels=1412957, instances=787,
              mat_rng=1684, decode=842, mpos=1362151, midx=5749113, mattr=10897208,
              names=108, sha="71ad639df4ecf71988eff0bdb86cfbed0929a36451c11636ad26c95fd21612ed",
              mtime="2026-12-13T07:59:32Z"),
    "C": dict(bytes=10462304, payload=13755860, nodes=1235, reps=637, vci=4039,
              bricks=89597, vattr=6136764, voxels=511397, instances=618,
              mat_rng=1274, decode=637, mpos=151558, midx=639228, mattr=1212464,
              names=108, sha="06fea5620e63468457a1d521e224b4b15e3cd1c2d5abbe1cb251da5ff13af3a0",
              mtime="2026-12-13T08:05:36Z"),
    "D": dict(bytes=6567570, payload=8734432, nodes=291, reps=165, vci=920,
              bricks=34853, vattr=2390724, voxels=199227, instances=146,
              mat_rng=330, decode=165, mpos=151558, midx=639228, mattr=1212464,
              names=108, sha="80568f377664f445e24125a2f006fed5c27dc0e5ec265a3fd12339211ca98d2c",
              mtime="2026-12-13T08:07:40Z"),
}

#: tests/test_cli_end_to_end.py ASSET_D and tests/test_core_format.py TRUTH, transcribed.
DEV5 = {
    "A": dict(instances=1181, nodes=2361, reps=1236, bricks=299451, voxels=1582185,
              payload=75679092, triangles=1916371),
    "B": dict(instances=787, nodes=1573, reps=842),
    "C": dict(instances=618, nodes=1235, reps=637),
    "D": dict(instances=146, nodes=291, reps=165, bricks=34853, voxels=199227,
              mesh_vertices=151558, mesh_indices=639228, mesh_attributes=1212464,
              triangles=213076),
}


def bits(value):
    return bin(value).count("1")


def measure(path):
    """Every number part 1 prints, from the bytes and docs/FORMAT.md only."""
    import lz4.frame

    raw = open(path, "rb").read()
    magic, container, fmt, flags = struct.unpack_from("<4sIII", raw, 0)
    payload_size = struct.unpack_from("<Q", raw, 16)[0]
    mask = struct.unpack_from("<I", raw, 24)[0]
    num_rays, = struct.unpack_from("<I", raw, 32)
    normal_bits, uv_bits, num_tex_coords, has_tangents, has_vertex_colors = \
        struct.unpack_from("<5I", raw, 56)
    num_materials = struct.unpack_from("<I", raw, 116)[0]
    counts = list(struct.unpack_from("<12I", raw, 120))
    blob = lz4.frame.decompress(raw[168:]) if flags & 1 else raw[168:]

    offsets, o = [], 0
    for (name, element), count in zip(SLOTS, counts):
        offsets.append(o)
        o += element * count
    eq = dict(sum_sections=o, payload_size=payload_size, agrees=(o == payload_size),
              decompressed=len(blob), blob_matches_payload=(len(blob) == payload_size))

    nodes_off, vci_off, reps_off, bricks_off = offsets[2], offsets[3], offsets[4], offsets[10]
    n_nodes, n_reps, n_bricks = counts[2], counts[4], counts[10]

    stride = 4 + (4 if has_tangents else 0) + 4 + 4 * num_tex_coords
    voxel_rows = mesh_rows = 0
    sum_num_voxels = sum_num_bricks = sum_m_verts = sum_m_tris = 0
    mesh_attr_bytes = voxel_attr_bytes = 0
    strides_seen = set()
    rows = []
    for i in range(n_reps):
        base = reps_off + i * 64
        rflags, lod_error = struct.unpack_from("<If", blob, base)
        if rflags & 1:
            voxel_rows += 1
            num_voxels, brick_offset, num_bricks, voff, vstride = \
                struct.unpack_from("<5I", blob, base + 44)
            sum_num_voxels += num_voxels
            sum_num_bricks += num_bricks
            voxel_attr_bytes += num_voxels * vstride
            strides_seen.add(int(vstride))
            rows.append((i, list(range(brick_offset, brick_offset + num_bricks)), lod_error))
        else:
            mesh_rows += 1
            num_verts, _, num_tris = struct.unpack_from("<3I", blob, base + 20)
            a_off, a_stride = struct.unpack_from("<2I", blob, base + 36)
            sum_m_verts += num_verts
            sum_m_tris += num_tris
            mesh_attr_bytes += num_verts * a_stride

    pop = 0
    empty = full = 0
    for i in range(n_bricks):
        base = bricks_off + i * 20
        m0, m1 = struct.unpack_from("<2I", blob, base)
        popcount = bits(m0) + bits(m1)
        pop += popcount
        empty += 1 if popcount == 0 else 0
        full += 1 if popcount == 64 else 0

    # The per-node ladder, read the way docs/FORMAT.md section 6 describes the span.
    spans = []
    leaf_nodes = internal_nodes = 0
    for i in range(n_nodes):
        base = nodes_off + i * 76
        child0, child1, instance_index, mesh_rep = struct.unpack_from("<4I", blob, base + 56)
        voff, vcnt = struct.unpack_from("<2I", blob, base + 68)
        if instance_index != INV:
            leaf_nodes += 1
        else:
            internal_nodes += 1
        if vcnt == 0 or voff == INV:
            continue
        errs = []
        for k in range(vcnt):
            rid = struct.unpack_from("<I", blob, vci_off + 4 * (voff + k))[0]
            rflags, lod_error = struct.unpack_from("<If", blob, reps_off + rid * 64)
            if not rflags & 1:
                continue
            errs.append(lod_error)
        if errs:
            spans.append(errs)

    coarse = sum(1 for e in spans if len(e) > 1 and e[-1] == e[-2])
    fine = sum(1 for e in spans if len(e) > 1 and e[0] == e[1])
    interior = sum(1 for e in spans
                   for j in range(1, len(e) - 1) if e[j] == e[j - 1] or e[j] == e[j + 1])
    descending = sum(1 for e in spans if any(e[j + 1] < e[j] for j in range(len(e) - 1)))
    increasing = sum(1 for e in spans if any(e[j + 1] > e[j] for j in range(len(e) - 1)))

    return dict(
        path=path, name=os.path.basename(path),
        tier=os.path.basename(path).split("_")[-1].split(".")[0],
        bytes=len(raw), mtime=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(
            os.stat(path).st_mtime)),
        sha=hashlib.sha256(raw).hexdigest(), magic=magic.decode("ascii", "replace"),
        container=container, fmt=fmt, flags=flags, payload_size=payload_size,
        mask=mask, num_rays=num_rays, normal_bits=normal_bits, uv_bits=uv_bits,
        num_tex_coords=num_tex_coords, has_tangents=has_tangents,
        has_vertex_colors=has_vertex_colors, num_materials=num_materials,
        counts=dict(zip([s[0] for s in SLOTS], counts)), eq=eq,
        mesh_rows=mesh_rows, voxel_rows=voxel_rows,
        sum_num_voxels=sum_num_voxels, sum_num_bricks=sum_num_bricks,
        popcount=pop, empty_bricks=empty, full_bricks=full,
        voxel_strides=sorted(strides_seen), stride=int(stride),
        voxel_attr_bytes=voxel_attr_bytes, mesh_attr_bytes=mesh_attr_bytes,
        sum_m_verts=sum_m_verts, sum_m_tris=sum_m_tris,
        leaf_nodes=leaf_nodes, internal_nodes=internal_nodes,
        spans=len(spans), single=sum(1 for e in spans if len(e) == 1),
        coarse=coarse, fine=fine, interior=interior, descending=descending,
        increasing=increasing, max_ladder=max((len(e) for e in spans), default=0),
        ladder_hist=sorted({len(e) for e in spans}),
    )


def fmt_row(tag, m):
    """The stable text block part 1 prints for one asset."""
    c = m["counts"]
    lines = [
        "asset %s file=%s" % (tag, m["name"]),
        "  identity bytes=%d mtime=%s sha256=%s" % (m["bytes"], m["mtime"], m["sha"]),
        "  header magic=%s container=%d format=%d flags=%d payload_size=%d mask=0x%x"
        % (m["magic"], m["container"], m["fmt"], m["flags"], m["payload_size"], m["mask"]),
        "  quantum num_materials=%d num_rays=%d normal_bits=%d uv_bits=%d tex_coords=%d "
        "tangents=%d vertex_colors=%d vattr_stride=%d" % (
            m["num_materials"], m["num_rays"], m["normal_bits"], m["uv_bits"],
            m["num_tex_coords"], m["has_tangents"], m["has_vertex_colors"], m["stride"]),
        "  counts " + " ".join("%s=%d" % (name, c[name]) for name, _ in SLOTS),
        "  payload sum_sections=%d agrees=%s decompressed=%d blob_matches=%s" % (
            m["eq"]["sum_sections"], m["eq"]["agrees"], m["eq"]["decompressed"],
            m["eq"]["blob_matches_payload"]),
        "  voxels by_bytes=%d by_num_voxels=%d by_popcount=%d strides=%s remainder=%d" % (
            c["voxel_attributes"] // m["stride"], m["sum_num_voxels"], m["popcount"],
            m["voxel_strides"], c["voxel_attributes"] % m["stride"]),
        "  attribute_identities voxel_stream=%d==sum(num_voxels*stride)=%d mesh_stream=%d"
        "==sum(num_verts*stride)=%d" % (
            c["voxel_attributes"], m["voxel_attr_bytes"], c["mesh_attributes"],
            m["mesh_attr_bytes"]),
        "  bricks header=%d sum(num_bricks)=%d empty=%d full=%d" % (
            c["bricks"], m["sum_num_bricks"], m["empty_bricks"], m["full_bricks"]),
        "  mesh rows=%d voxel rows=%d vertices=%d triangles=%d" % (
            m["mesh_rows"], m["voxel_rows"], c["mesh_positions"],
            c["mesh_indices"] // 3),
        "  tree nodes=%d leaves=%d internal=%d spans=%d single=%d max_ladder=%d ladder_lengths=%s" % (
            c["nodes"], m["leaf_nodes"], m["internal_nodes"], m["spans"], m["single"],
            m["max_ladder"], m["ladder_hist"]),
        "  ties coarse=%d fine=%d interior_equal=%d descending=%d increasing=%d" % (
            m["coarse"], m["fine"], m["interior"], m["descending"], m["increasing"]),
    ]
    return lines


def compare_sources(measured):
    """Part 2: my numbers against dev8's document and dev5's pins."""
    lines = ["== source comparison (mine vs dev8 bake_manifest.md vs dev5 tests pins)"]
    key = {"nodes": "nodes", "representations": "reps", "voxel_representation_indices": "vci",
           "bricks": "bricks", "instances": "instances", "material_ranges": "mat_rng",
           "decode_infos": "decode", "mesh_positions": "mpos", "mesh_indices": "midx",
           "mesh_attributes": "mattr", "voxel_attributes": "vattr"}
    for m in measured:
        tag = m["tier"]
        eight = DEV8.get(tag, {})
        five = DEV5.get(tag, {})
        lines.append("  %s" % tag)
        for slot, name in key.items():
            got = m["counts"][slot]
            for label, table in (("dev8", eight), ("dev5", five)):
                if name in table:
                    mark = "ok" if table[name] == got else "DIFF"
                    lines.append("    %-4s %-10s mine=%-10d %s=%-10d %s" % (
                        label, name, got, label, table[name], mark))
        for label, table, fields in (
                ("dev8", eight, (("bytes", m["bytes"]), ("payload", m["payload_size"]),
                                 ("voxels", m["counts"]["voxel_attributes"] // m["stride"]),
                                 ("sha", m["sha"]))),
                ("dev5", five, (("voxels", m["counts"]["voxel_attributes"] // m["stride"]),
                                ("payload", m["payload_size"]),
                                ("triangles", m["counts"]["mesh_indices"] // 3)))):
            for name, got in fields:
                if name in table:
                    mark = "ok" if table[name] == got else "DIFF"
                    lines.append("    %-4s %-10s mine=%-12s %s=%-12s %s" % (
                        label, name, str(got)[:12], label, str(table[name])[:12], mark))
        if m["mtime"] != eight.get("mtime"):
            lines.append("    dev4  mtime      mine=%-20s dev8=%-20s DIFF" % (
                m["mtime"], eight.get("mtime")))
    return lines


def fixture_vs_real():
    """Part 3: the shipped layout, my published table, and my writer's replica, field by field."""
    import synth_atree as S
    import synth_assets as A

    out = ["== fixture versus real bytes (asset_layout on both, and the published table)"]
    keys = ("nodes", "representations", "voxel_representation_indices", "instances",
            "voxel_rows", "mesh_rows")
    fields = ("archetype_mesh_rows", "ladders", "leaves", "internal_first_row",
              "tied_archetypes", "tied_nodes", "voxel_rule_split_nodes", "claim_conflicts",
              "span_entries_out_of_range", "span_marker_entries", "ladder_rows_contiguous",
              "ladder_block_range", "reply_lists", "monotonic_reply_lists",
              "nonmonotonic_reply_lists", "reply_lists_mesh_tail",
              "reply_lists_mesh_last_by_index", "leaf_nodes", "internal_nodes",
              "format_version", "flags")
    for tag in sorted(A.BAKE_EVIDENCE):
        evidence = A.BAKE_EVIDENCE[tag]
        real_path = os.path.join(assets_dir(None), "Tree_Yoshino_Cherry_01_%s.atree" % tag)
        if not os.path.isfile(real_path):
            out.append("  %s SHIPPED FILE ABSENT %s" % (tag, relative(real_path)))
            continue
        real = S.asset_layout(real_path)
        rep_at = replica_path(tag)
        rep = S.asset_layout(rep_at)
        out.append("  %s real=%s replica=%s" % (tag, relative(real_path),
                                                os.path.basename(rep_at)))
        for name in keys:
            got_r = int(real["counts"][name]) if name in real["counts"] else None
            out.append("    count %-28s real=%-8s replica=%-8s table=%-8s %s" % (
                name, got_r, int(rep["counts"][name]), evidence.get(name, "-"),
                "ok" if got_r == int(rep["counts"][name]) else "SHAPE-DIFF"))
        for name in fields:
            r, p = real.get(name), rep.get(name)
            if isinstance(r, list) and len(r) > 12:
                r = "len=%d" % len(r)
            if isinstance(p, list) and len(p) > 12:
                p = "len=%d" % len(p)
            same = (r == p)
            out.append("    field %-28s real=%-22s replica=%-22s %s" % (
                name, str(r)[:22], str(p)[:22], "ok" if same else "ORDER-or-SHAPE"))
        # Archetype identity is the mesh row, not the position in the first-leaf order:
        # docs/review/gen_v4_truth.py and synth_assets.verify_bake_evidence both sort by mesh
        # row before comparing, so this probe has to as well or it reports a permutation as a
        # shape difference. Both orders are printed anyway, because the permutation itself is
        # a fixture-versus-real divergence a test could pin by accident.
        def aligned(layout):
            order = sorted(range(len(layout["archetype_mesh_rows"])),
                           key=lambda i: layout["archetype_mesh_rows"][i])
            return [layout["archetypes"][i] for i in order], order

        real_arch, real_order = aligned(real)
        rep_arch, rep_order = aligned(rep)
        out.append("    order first-leaf mesh rows real=%s replica=%s" % (
            real["archetype_mesh_rows"], rep["archetype_mesh_rows"]))
        out.append("    order tied archetype index real=%s replica=%s (sorted-by-mesh-row: "
                   "real=%s replica=%s)" % (
                       real["tied_archetypes"], rep["tied_archetypes"],
                       [real_order.index(i) for i in real["tied_archetypes"]]
                       if real["tied_archetypes"] else [],
                       [rep_order.index(i) for i in rep["tied_archetypes"]]
                       if rep["tied_archetypes"] else []))
        for i in range(max(len(real_arch), len(rep_arch))):
            r = real_arch[i] if i < len(real_arch) else None
            p = rep_arch[i] if i < len(rep_arch) else None
            if r is None or p is None:
                out.append("    ladder mesh#%d real=%s replica=%s SHAPE-DIFF" % (i, r, p))
                continue
            same = (r["mesh_row"] == p["mesh_row"] and r["span"] == p["span"]
                    and r["lod_errors"] == p["lod_errors"]
                    and len(r["leaf_nodes"]) == len(p["leaf_nodes"])
                    and bool(r["tie_groups"]) == bool(p["tie_groups"]))
            out.append("    ladder mesh#%-25s real=(row %d, %d levels, %d leaves, tie=%s, "
                       "last=%.9g) replica=(row %d, %d levels, %d leaves, tie=%s, last=%.9g) %s" % (
                           i, r["mesh_row"], len(r["span"]), len(r["leaf_nodes"]),
                           bool(r["tie_groups"]), r["lod_errors"][-1],
                           p["mesh_row"], len(p["span"]), len(p["leaf_nodes"]),
                           bool(p["tie_groups"]), p["lod_errors"][-1],
                           "ok" if same else "SHAPE-DIFF"))
    return out


def truth_source():
    """reviewer1's docs/review/v4_truth.md, parsed out of the document rather than retyped.

    Two tables and one sentence are machine readable there: section 2's fingerprint rows
    (file bytes, sha256, last write, counts[3], counts[4]), section 2b's header rows (cont,
    fmt, flags, file bytes, payload_size, names, instances, nodes, vci, reps, mat_rng, decode,
    bricks) and section 8's tie census sentence. Anything v4_truth does not publish is reported
    as ``absent`` rather than as agreement.
    """
    import re

    path = os.path.join(ROOT, "docs", "review", "v4_truth.md")
    text = open(path, encoding="utf-8").read()
    rows = {}
    captured = set()  # type: set
    head_keys = ("container", "format", "flags", "bytes", "payload_size", "names",
                 "instances", "nodes", "vci", "reps", "mat_rng", "decode", "bricks")
    for line in text.splitlines():
        if not line.startswith("| Tree_Yoshino_Cherry_01_"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        tier = cells[0].split("_")[-1].split(".")[0]
        row = rows.setdefault(tier, {})
        # Several tables in that document key on the asset file name, and only one of them is
        # the header row: the guard is that every one of the thirteen columns is a plain
        # integer and that this tier has not been captured yet.
        if len(cells) >= 14 and tier not in captured:
            values = [c[:-1] if c.endswith("B") else c for c in cells[1:14]]
            if all(re.match(r"^\d+$", v) for v in values):
                for name, value in zip(head_keys, values):
                    row[name] = int(value, 0) if value.startswith("0x") else int(value)
                captured.add(tier)
        if len(cells) == 6 and len(cells[2]) > 40:
            row["bytes"] = int(cells[1])
            row["sha"] = cells[2].strip("`")
            row["mtime_local"] = cells[3]
            row["vci"] = int(cells[4])
            row["reps"] = int(cells[5])
    tie = re.search(r"(\d+) of (\d+) nodes \(?\d+\.\d+%\)? carry a duplicate coarse-end value "
                    r"\(A (\d+), B (\d+), C (\d+), D (\d+)\)", text)
    fine = re.search(r"The fine end is unique on every node \((\d+) ties out of (\d+)\)", text)
    ladder = re.search(r"the longest voxel ladder is (\d+)", text)
    if tie:
        rows["TOTAL"] = {"coarse_total": int(tie.group(1)),
                         "spans_total": int(tie.group(2)),
                         "A_coarse": int(tie.group(3)), "B_coarse": int(tie.group(4)),
                         "C_coarse": int(tie.group(5)), "D_coarse": int(tie.group(6))}
        rows["TOTAL"]["fine_total"] = int(fine.group(1)) if fine else None
        rows["TOTAL"]["max_ladder"] = int(ladder.group(1)) if ladder else None
        rows["TOTAL"]["matched"] = dict(tie=bool(tie), fine=bool(fine), ladder=bool(ladder))
    return rows, os.path.relpath(path, ROOT).replace("\\", "/")


def compare_truth(measured):
    """Part 2b: my numbers against reviewer1, field by field, with absences named."""
    rows, rel = truth_source()
    lines = ["== source comparison (mine vs reviewer1 %s)" % rel]
    field_of = {"nodes": "nodes", "reps": "reps", "vci": "vci", "bricks": "bricks",
                "instances": "instances", "mat_rng": "mat_rng", "decode": "decode",
                "bytes": "bytes", "payload_size": "payload_size", "names": None}
    for m in measured:
        tag = m["tier"]
        truth = rows.get(tag)
        if not truth:
            lines.append("  %s REVIEWER1 ROW ABSENT" % tag)
            continue
        lines.append("  %s" % tag)
        mine = {"nodes": m["counts"]["nodes"], "reps": m["counts"]["representations"],
                "vci": m["counts"]["voxel_representation_indices"],
                "bricks": m["counts"]["bricks"], "instances": m["counts"]["instances"],
                "mat_rng": m["counts"]["material_ranges"],
                "decode": m["counts"]["decode_infos"],
                "bytes": m["bytes"], "payload_size": m["payload_size"],
                "names": m["counts"]["material_names"], "container": m["container"],
                "format": m["fmt"], "flags": m["flags"]}
        for name in ("container", "format", "flags", "bytes", "payload_size", "names",
                     "instances", "nodes", "vci", "reps", "mat_rng", "decode", "bricks"):
            got = mine[name]
            mark = "ok" if truth.get(name) == got else ("absent" if name not in truth else "DIFF")
            lines.append("    r1 %-13s mine=%-10s v4_truth=%-10s %s" % (
                name, got, truth.get(name, "-"), mark))
        if "sha" in truth:
            lines.append("    r1 %-13s mine=%-10s v4_truth=%-10s %s" % (
                "sha256", m["sha"][:10], truth["sha"][:10],
                "ok" if truth["sha"] == m["sha"] else "DIFF"))
        local = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(
            os.stat(m["path"]).st_mtime))
        lines.append("    r1 %-13s mine=%-10s v4_truth=%-10s %s" % (
            "mtime_local", local[:10] + " " + local[11:], truth.get("mtime_local", "-")[:17],
            "ok" if truth.get("mtime_local") == local else "DIFF"))
    total = rows.get("TOTAL")
    if total:
        lines.append("  census")
        lines.append("    r1 sentences     parsed %s (an unparsed sentence is an untested claim, "
                     "not agreement)" % (total["matched"],))
        lines.append("    r1 coarse_total  mine=%-10s v4_truth=%-10s %s" % (
            sum(m["coarse"] for m in measured), total["coarse_total"],
            "ok" if sum(m["coarse"] for m in measured) == total["coarse_total"] else "DIFF"))
        lines.append("    r1 spans_total   mine=%-10s v4_truth=%-10s %s" % (
            sum(m["spans"] for m in measured), total["spans_total"],
            "ok" if sum(m["spans"] for m in measured) == total["spans_total"] else "DIFF"))
        lines.append("    r1 fine_total    mine=%-10s v4_truth=%-10s %s" % (
            sum(m["fine"] for m in measured), total["fine_total"],
            "ok" if sum(m["fine"] for m in measured) == total["fine_total"] else "DIFF"))
        for tag in ("A", "B", "C", "D"):
            got = [m["coarse"] for m in measured if m["tier"] == tag][0]
            lines.append("    r1 %s_coarse     mine=%-10s v4_truth=%-10s %s" % (
                tag, got, total["%s_coarse" % tag],
                "ok" if got == total["%s_coarse" % tag] else "DIFF"))
        got = max(m["max_ladder"] for m in measured)
        lines.append("    r1 max_ladder    mine=%-10s v4_truth=%-10s %s" % (
            got, total["max_ladder"], "ok" if got == total["max_ladder"] else "DIFF"))
        for tag, field in (("voxels", None), ("vattr", None), ("mpos", None), ("midx", None),
                           ("mattr", None), ("triangles", None)):
            lines.append("    r1 %-13s v4_truth publishes no such number (absent, not agreement)"
                         % tag)
    return lines


def main():
    argv = sys.argv[1:]
    assets = None
    if "--assets" in argv:
        assets = argv[argv.index("--assets") + 1]
    if not assets:
        assets = assets_dir(None)
    paths = sorted(glob.glob(os.path.join(assets, "Tree_Yoshino_Cherry_01_?.atree")))
    if not paths:
        print("no shipped assets under %s" % relative(assets))
        print("  pass --assets DIR or set ATREEVIEWER_ASSETS; see tests/fixtures/synth_atree.assets_dir")
        return 2
    print("assets: %s (%d files)" % (relative(assets), len(paths)))

    def run_once():
        lines = ["== independent parse (stdlib + lz4, no atreeviewer, no fixtures)"]
        measured = [measure(p) for p in paths]
        for m in measured:
            lines.extend(fmt_row(m["tier"], m))
        totals = dict(spans=sum(m["spans"] for m in measured),
                      coarse=sum(m["coarse"] for m in measured),
                      fine=sum(m["fine"] for m in measured),
                      nodes=sum(m["counts"]["nodes"] for m in measured),
                      reps=sum(m["counts"]["representations"] for m in measured),
                      vci=sum(m["counts"]["voxel_representation_indices"] for m in measured),
                      bricks=sum(m["counts"]["bricks"] for m in measured),
                      voxels=sum(m["counts"]["voxel_attributes"] // m["stride"]
                                 for m in measured),
                      payload=sum(m["payload_size"] for m in measured),
                      file_bytes=sum(m["bytes"] for m in measured))
        lines.append("  TOTAL " + " ".join("%s=%d" % kv for kv in sorted(totals.items())))
        lines.append("  leader-census claim: spans=5460 coarse=95 fine=0 -> %s" % (
            "ok" if (totals["spans"], totals["coarse"], totals["fine"]) == (5460, 95, 0)
            else "DIFF"))
        lines.extend(compare_sources(measured))
        lines.extend(compare_truth(measured))
        return lines

    first = run_once()
    if "--twice" in argv:
        second = run_once()
        same = first == second
        # mtime is a file fact, so an identical run pair must agree on it too.
        print("== reproducibility: two runs of this probe, %d lines each, identical=%s" % (
            len(first), same))
        if not same:
            for a, b in zip(first, second):
                if a != b:
                    print("  FIRST  %s\n  SECOND %s" % (a, b))
    print("\n".join(first))
    fixture = fixture_vs_real()
    print("\n".join(fixture))
    return 0


if __name__ == "__main__":
    sys.exit(main())
