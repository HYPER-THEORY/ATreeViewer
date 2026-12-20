"""Read only probe: does the shipped format 5 asset store a node's voxel levels
fine to coarse, or coarse to fine?

Written for the LOD order ruling 10.82 of ``docs/CONTRACT.md`` (recorded in
docs/FORMAT.md section 3 and section 7): the stored span walks from the finest
level to the coarsest, so ``lod_error`` is non-decreasing along a node's span.
It deliberately does NOT import atreeviewer: the question has to be answered
from the bytes and from the builder's own field table, so that the answer cannot
be produced by the reader that is under change.

Layout sources (both independent of this repo):
  ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.cpp  struct FileHeader
  ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.h    PackedNode, PackedRepresentation

Usage:
  py tools/_order_scan.py [path ...]
  py tools/_order_scan.py --gate
With no arguments it scans the four shipped assets in assets/yoshino_cherry_01.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

# Format 5 container: 168 byte header, eleven counts at byte 120, element sizes
# ``kElementSizes`` (AssemblyTreeResources.cpp:58), the payload the eleven arrays
# concatenated in table order. There is no other layout to select: this build
# reads format 5 only, and the archived bakes are not part of the deliverable.
HEADER_SIZE = 168
COUNTS_OFFSET = 120
ELEMENT_SIZES = (1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1)
PAYLOAD_SIZE_OFFSET = 16
FORMAT_VERSION_OFFSET = 8
FLAGS_OFFSET = 12
FLAG_LZ4 = 1
ARRAY_NAMES = (
    "material_names",
    "instances",
    "nodes",
    "voxel_representation_indices",
    "representations",
    "material_ranges",
    "decode_infos",
    "mesh_positions",
    "mesh_indices",
    "bricks",
    "attributes",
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
        ("mesh_representation_index", "<u4"),
        ("voxel_index_offset", "<u4"),
        ("voxel_index_count", "<u4"),
    ]
)
# PackedRepresentation, 56 bytes (AssemblyTreeResources.h:82-104). ``type`` is a
# plain enum -- 0 mesh, 1 voxel -- not a flag word, and the one attribute stream
# leaves the row with a single ``attribute_offset``/``attribute_stride`` pair.
REPRESENTATION_DTYPE = np.dtype(
    [
        ("type", "<u4"),
        ("lod_error", "<f4"),
        ("decode_info_index", "<u4"),
        ("first_material_range", "<u4"),
        ("num_material_ranges", "<u4"),
        ("num_verts", "<u4"),
        ("position_offset", "<u4"),
        ("num_tris", "<u4"),
        ("index_offset", "<u4"),
        ("num_voxels", "<u4"),
        ("brick_offset", "<u4"),
        ("num_bricks", "<u4"),
        ("attribute_offset", "<u4"),
        ("attribute_stride", "<u4"),
    ]
)
REPRESENTATION_TYPE_MESH = 0
REPRESENTATION_TYPE_VOXEL = 1


def read_payload(path: Path):
    raw = path.read_bytes()
    if raw[:4] != b"ATRE":
        raise SystemExit("%s: magic is %r, not ATRE" % (path.name, raw[:4]))
    if len(raw) < HEADER_SIZE:
        raise SystemExit("%s: file is %d bytes, shorter than the %d byte header"
                         % (path.name, len(raw), HEADER_SIZE))
    format_version = int(np.frombuffer(raw, "<u4", 1, FORMAT_VERSION_OFFSET)[0])
    if format_version != 5:
        raise SystemExit("%s: format version %d is not supported, this probe reads format 5"
                         % (path.name, format_version))
    flags = int(np.frombuffer(raw, "<u4", 1, FLAGS_OFFSET)[0])
    payload_size = int(np.frombuffer(raw, "<u8", 1, PAYLOAD_SIZE_OFFSET)[0])
    counts = np.frombuffer(raw, "<u4", len(ELEMENT_SIZES), COUNTS_OFFSET).astype(np.int64)
    tail = raw[HEADER_SIZE:]
    if flags & FLAG_LZ4:
        import lz4.frame

        payload = np.frombuffer(lz4.frame.decompress(tail), dtype=np.uint8)
    else:
        payload = np.frombuffer(tail, dtype=np.uint8)
    return {
        "name": path.name,
        "format_version": format_version,
        "flags": flags,
        "payload_size": payload_size,
        "counts": counts,
        "payload": payload,
        "expected": int(sum(c * s for c, s in zip(counts, ELEMENT_SIZES))),
    }


def slice_arrays(info):
    payload = info["payload"]
    cursor = 0
    out = {}
    for index, name in enumerate(ARRAY_NAMES):
        count = int(info["counts"][index])
        size = count * ELEMENT_SIZES[index]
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


def scan(path: Path, show: int):
    info = read_payload(path)
    arrays = slice_arrays(info)
    nodes = np.frombuffer(arrays["nodes"], dtype=NODE_DTYPE)
    representations = np.frombuffer(arrays["representations"], dtype=REPRESENTATION_DTYPE)
    vci = np.frombuffer(arrays["voxel_representation_indices"], dtype="<u4")
    print("=" * 78)
    print("%s  format_version=%d flags=0x%x"
          % (info["name"], info["format_version"], info["flags"]))
    print("  payload_size header=%d  computed=%d  actual=%d  %s"
          % (info["payload_size"], info["expected"], payload_len(info),
             "OK" if info["payload_size"] == info["expected"] else "MISMATCH"))
    print("  nodes=%d representations=%d voxel_representation_indices=%d"
          % (nodes.size, representations.size, vci.size))
    print("  representation rows: %d voxel, %d mesh"
          % (int(np.count_nonzero(representations["type"] == REPRESENTATION_TYPE_VOXEL)),
             int(np.count_nonzero(representations["type"] == REPRESENTATION_TYPE_MESH))))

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
        seq = [float(representations["lod_error"][int(c)]) for c in ids]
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
        seq = [float(representations["lod_error"][int(c)]) for c in ids]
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
    gate = False
    positional = []
    for arg in argv[1:]:
        if arg == "--gate":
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
        paths = sorted(base.glob("*.atree"))
    if not paths:
        raise SystemExit("no .atree files found")
    for path in paths:
        tally = scan(path, show=3)
        if not gate:
            continue
        # The gate is the sentence 10.82 froze and section 7 restates: format 5
        # spans are non-decreasing in lod_error, and "mixed" is never legal.
        wrong = sum(v for k, v in tally.items() if k != "ascending" and k != "flat")
        print("GATE %s: %d node span(s) are not non-decreasing" % (path.name, wrong))
        if wrong:
            raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv)
