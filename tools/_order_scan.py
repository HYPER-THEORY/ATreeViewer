"""Read only probe: does the shipped v4 asset store a node's voxel levels fine
to coarse, or coarse to fine?

Written for the order impact analysis in docs/order_impact.md. It deliberately
does NOT import atreeviewer: the question has to be answered from the bytes and
from the builder's own field table, so that the answer cannot be produced by the
reader that is under change.

Layout sources (both independent of this repo):
  ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.cpp  struct FileHeader
  ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.h    PackedNode, PackedCluster

Usage:
  py tools/_order_scan.py [path ...]
With no arguments it scans the four new assets in assets/yoshino_cherry_01.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

LAYOUTS = {
    # name: (header size, counts offset, element size table)
    "v4": (168, 120, (1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)),
    # The retired layout, kept here only so the same probe can be run against the
    # archived assets and show that the stored direction really flipped.
    "v3": (240, 188, (1, 56, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)),
}
HEADER_SIZE, COUNTS_OFFSET, ELEMENT_SIZES = LAYOUTS["v4"]
PAYLOAD_SIZE_OFFSET = 16
FORMAT_VERSION_OFFSET = 8
FLAGS_OFFSET = 12
FLAG_LZ4 = 1
ARRAY_NAMES = (
    "material_names",
    "instances",
    "nodes",
    "voxel_cluster_indices",
    "clusters",
    "material_ranges",
    "decode_infos",
    "mesh_positions",
    "mesh_indices",
    "mesh_attributes",
    "bricks",
    "voxel_attributes",
)

NODE_DTYPE = np.dtype(
    [
        ("bounds_min", "<f4", (3,)),
        ("bounds_max", "<f4", (3,)),
        ("lod_sphere", "<f4", (4,)),
        ("lod_error", "<f4"),
        ("parent_lod_error", "<f4"),
        ("mip_level", "<u4"),
        ("child0", "<u4"),
        ("child1", "<u4"),
        ("instance_index", "<u4"),
        ("mesh_cluster_index", "<u4"),
        ("voxel_index_offset", "<u4"),
        ("voxel_index_count", "<u4"),
    ]
)
CLUSTER_DTYPE = np.dtype(
    [
        ("flags", "<u4"),
        ("lod_error", "<f4"),
        ("decode_info_index", "<u4"),
        ("first_material_range", "<u4"),
        ("num_material_ranges", "<u4"),
        ("num_verts", "<u4"),
        ("position_offset", "<u4"),
        ("num_tris", "<u4"),
        ("index_offset", "<u4"),
        ("attribute_offset", "<u4"),
        ("attribute_stride", "<u4"),
        ("num_voxels", "<u4"),
        ("brick_offset", "<u4"),
        ("num_bricks", "<u4"),
        ("voxel_attribute_offset", "<u4"),
        ("voxel_attribute_stride", "<u4"),
    ]
)
FLAG_VOXEL = 1


def read_payload(path: Path, layout: str = "v4"):
    header_size, counts_offset, element_sizes = LAYOUTS[layout]
    raw = path.read_bytes()
    if raw[:4] != b"ATRE":
        raise SystemExit("%s: magic is %r, not ATRE" % (path.name, raw[:4]))
    if len(raw) < header_size:
        raise SystemExit("%s: file is %d bytes, shorter than the %d byte header"
                         % (path.name, len(raw), header_size))
    format_version = int(np.frombuffer(raw, "<u4", 1, FORMAT_VERSION_OFFSET)[0])
    flags = int(np.frombuffer(raw, "<u4", 1, FLAGS_OFFSET)[0])
    payload_size = int(np.frombuffer(raw, "<u8", 1, PAYLOAD_SIZE_OFFSET)[0])
    counts = np.frombuffer(raw, "<u4", 12, counts_offset).astype(np.int64)
    tail = raw[header_size:]
    if flags & FLAG_LZ4:
        import lz4.frame

        payload = np.frombuffer(lz4.frame.decompress(tail), dtype=np.uint8)
    else:
        payload = np.frombuffer(tail, dtype=np.uint8)
    return {
        "name": path.name,
        "layout": layout,
        "format_version": format_version,
        "flags": flags,
        "payload_size": payload_size,
        "counts": counts,
        "payload": payload,
        "expected": int(sum(c * s for c, s in zip(counts, element_sizes))),
    }


def slice_arrays(info):
    payload = info["payload"]
    _, _, element_sizes = LAYOUTS[info["layout"]]
    cursor = 0
    out = {}
    for index, name in enumerate(ARRAY_NAMES):
        count = int(info["counts"][index])
        size = count * element_sizes[index]
        out[name] = payload[cursor:cursor + size]
        cursor += size
    return out


def classify(sequence):
    """Return strict direction of a lod_error sequence, ignoring ties."""
    inc = 0
    dec = 0
    for a, b in zip(sequence, sequence[1:]):
        if b > a:
            inc += 1
        elif b < a:
            dec += 1
    if inc and dec:
        return "mixed"
    if inc:
        return "ascending"      # small error first  -> fine to coarse
    if dec:
        return "descending"     # large error first  -> coarse to fine
    return "flat"


def scan(path: Path, show: int, layout: str = "v4"):
    info = read_payload(path, layout)
    arrays = slice_arrays(info)
    nodes = np.frombuffer(arrays["nodes"], dtype=NODE_DTYPE)
    clusters = np.frombuffer(arrays["clusters"], dtype=CLUSTER_DTYPE)
    vci = np.frombuffer(arrays["voxel_cluster_indices"], dtype="<u4")
    print("=" * 78)
    # Reviewer1 R7: this probe keeps the builder's pre-rename column names in its own
    # dtype and array tables, on purpose, so the same code can read an archived v3 asset
    # and show that the stored direction flipped. Everything it *prints* now uses the
    # live viewer names, so a pasted line cannot be mistaken for current vocabulary:
    # ``representations`` and ``voxel_representation_indices`` (NAMING A01/A02), with the
    # offsets and element sizes being the v4 ones.
    print("  NOTE printed names are v4; the probe's own tables keep the builder spelling")
    print("%s  [%s] format_version=%d flags=0x%x"
          % (info["name"], info["layout"], info["format_version"], info["flags"]))
    print("  payload_size header=%d  computed=%d  actual=%d  %s"
          % (info["payload_size"], info["expected"], payload_len(info),
             "OK" if info["payload_size"] == info["expected"] else "MISMATCH"))
    print("  nodes=%d representations=%d voxel_representation_indices=%d"
          % (nodes.size, clusters.size, vci.size))

    leaf = (nodes["child0"] == 0xFFFFFFFF)
    tally = {"ascending": 0, "descending": 0, "flat": 0, "mixed": 0}
    by_kind = {"leaf": {"ascending": 0, "descending": 0, "flat": 0, "mixed": 0},
               "internal": {"ascending": 0, "descending": 0, "flat": 0, "mixed": 0}}
    offsets = set()
    errors = []
    first_examples = []
    ties_max = 0
    ties_min = 0
    tie_nodes = []
    for node in range(nodes.size):
        count = int(nodes["voxel_index_count"][node])
        if count < 2:
            continue
        offset = int(nodes["voxel_index_offset"][node])
        if offset + count > vci.size:
            errors.append("node %d range [%d, %d) outside voxel_representation_indices (%d)"
                          % (node, offset, offset + count, vci.size))
            continue
        ids = vci[offset:offset + count]
        offsets.add(offset)
        seq = [float(clusters["lod_error"][int(c)]) for c in ids]
        kind = classify(seq)
        tally[kind] += 1
        by_kind["leaf" if bool(leaf[node]) else "internal"][kind] += 1
        if seq.count(max(seq)) > 1:
            ties_max += 1
            tie_nodes.append((node, "coarse end", seq))
        if seq.count(min(seq)) > 1:
            ties_min += 1
            tie_nodes.append((node, "fine end", seq))
        if len(first_examples) < show:
            first_examples.append((node, count, ids.tolist(), seq, kind))
    print("  nodes with >= 2 voxel levels: %d" % sum(tally.values()))
    print("    internal: %s" % ", ".join("%s %d" % (k, v) for k, v in by_kind["internal"].items()))
    print("    leaf    : %s" % ", ".join("%s %d" % (k, v) for k, v in by_kind["leaf"].items()))
    print("  distinct voxel_index_offset values among them: %d" % len(offsets))
    for kind in ("ascending", "descending", "flat", "mixed"):
        print("    %-10s %d" % (kind, tally[kind]))
    print("  nodes whose coarsest error is duplicated: %d" % ties_max)
    print("  nodes whose finest error is duplicated: %d" % ties_min)
    for node, which, seq in tie_nodes[:4]:
        print("    tie example node %d at the %s: %s"
              % (node, which, ", ".join("%.6f" % v for v in seq)))
    if errors:
        print("  RANGE ERRORS: %d, first: %s" % (len(errors), errors[0]))
    for node, count, ids, seq, kind in first_examples:
        print("  node %d (%s, %d levels, representation ids %s):" % (node, kind, count, ids))
        print("      lod_error by stored position: %s"
              % ", ".join("%.6f" % v for v in seq))
    # The node's own lod_error field is documented as "error of the node's
    # coarsest voxel level"; check which end of the stored sequence it matches.
    match_first = match_last = match_max = match_min = 0
    checked = 0
    for node in range(nodes.size):
        count = int(nodes["voxel_index_count"][node])
        if count < 2:
            continue
        offset = int(nodes["voxel_index_offset"][node])
        if offset + count > vci.size:
            continue
        ids = vci[offset:offset + count]
        seq = [float(clusters["lod_error"][int(c)]) for c in ids]
        own = float(nodes["lod_error"][node])
        tol = 1e-4 * max(1.0, abs(own))
        checked += 1
        if abs(own - seq[0]) <= tol:
            match_first += 1
        if abs(own - seq[-1]) <= tol:
            match_last += 1
        if abs(own - max(seq)) <= tol:
            match_max += 1
        if abs(own - min(seq)) <= tol:
            match_min += 1
    print("  node.lod_error == stored[0]   on %d / %d multi level nodes" % (match_first, checked))
    print("  node.lod_error == stored[-1]  on %d / %d multi level nodes" % (match_last, checked))
    print("  node.lod_error == max(levels) on %d / %d multi level nodes" % (match_max, checked))
    print("  node.lod_error == min(levels) on %d / %d multi level nodes" % (match_min, checked))
    return tally


def payload_len(info):
    return int(info["payload"].size)


def main(argv):
    layout = "v4"
    gate = False
    positional = []
    for arg in argv[1:]:
        if arg == "--v3":
            layout = "v3"
        elif arg == "--gate":
            gate = True
        elif arg.startswith("-"):
            raise SystemExit("unknown option %s" % arg)
        else:
            positional.append(arg)
    if positional:
        paths = [Path(a) for a in positional]
    else:
        base = Path(__file__).resolve().parents[1] / "assets" / "yoshino_cherry_01"
        if not base.is_dir():
            base = Path("../../assets/yoshino_cherry_01")
        if layout == "v3":
            base = base / "2026.6.5"
        paths = sorted(base.glob("*.atree"))
    if not paths:
        raise SystemExit("no .atree files found")
    for path in paths:
        tally = scan(path, show=3, layout=layout)
        if not gate:
            continue
        # The gate is the sentence 10.82 will freeze: format 4 spans are
        # non-decreasing, format 3 spans were non-increasing, and "mixed" is
        # never legal in either generation.
        expected = "ascending" if layout == "v4" else "descending"
        wrong = sum(v for k, v in tally.items() if k != expected and k != "flat")
        print("GATE %s: %d node span(s) are not %s"
              % (path.name, wrong, "non-decreasing" if layout == "v4" else "non-increasing"))
        if wrong:
            raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv)
