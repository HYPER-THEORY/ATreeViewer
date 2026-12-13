"""Read-only survey of the shipped .atree assets against the v3 and v4 layouts.

This is inventory tooling for docs/v4_gaplist.md, not product code. It imports
nothing from atreeviewer, so it keeps measuring the bytes instead of measuring
what the current reader is able to see. Two header description tables live here:

  v3  - what atreeviewer/core/container.py pins on the current baseline
        (240 byte head, 56 byte instance, builder_version, max_cluster_bricks)
  v4  - what ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.cpp pins
        (168 byte head, 52 byte instance)

Usage::

    py tools/_v4survey.py                 # every asset under the assets dir
    py tools/_v4survey.py --order         # LOD ordering evidence only
    py tools/_v4survey.py --dir <path>    # explicit directory

Nothing is written.
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import sys

import numpy as np

try:
    from lz4 import frame as lz4frame
except Exception:  # pragma: no cover - environment dependent
    lz4frame = None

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

V3_SIZES = (1, 56, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)
V4_SIZES = (1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)

V4_INSTANCE_DTYPE = np.dtype(
    [("transform", "<f4", (3, 4)), ("max_scale", "<f4")]
)
assert V4_INSTANCE_DTYPE.itemsize == 52

V4_NODE_DTYPE = np.dtype(
    [
        ("bounds_min", "<f4", (3,)),
        ("bounds_max", "<f4", (3,)),
        ("lod_sphere", "<f4", (4,)),
        ("lod_error", "<f4"),
        ("parent_min_error", "<f4"),
        ("mip_level", "<u4"),
        ("child0", "<u4"),
        ("child1", "<u4"),
        ("instance_index", "<u4"),
        ("mesh_cluster_index", "<u4"),
        ("voxel_index_offset", "<u4"),
        ("voxel_index_count", "<u4"),
    ]
)
assert V4_NODE_DTYPE.itemsize == 76

V4_CLUSTER_DTYPE = np.dtype(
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
assert V4_CLUSTER_DTYPE.itemsize == 64

K_INVALID = 0xFFFFFFFF


def read_head(path):
    # type: (str) -> dict
    """Parse the first 168 bytes both ways plus the common 16 byte prefix."""
    with open(path, "rb") as handle:
        blob = handle.read()
    container_version, format_version, flags = struct.unpack_from("<III", blob, 4)
    (payload_size,) = struct.unpack_from("<Q", blob, 16)
    # The count table sits where the layout says it sits, so the same 48 bytes
    # land at 120 on a v4 head and at 188 on a v3 head.
    offset = 120 if format_version == 4 else 188
    counts = None
    if offset + 48 <= len(blob):
        counts = list(struct.unpack_from("<12I", blob, offset))
    return {
        "path": path,
        "file_size": len(blob),
        "container_version": container_version,
        "format_version": format_version,
        "flags": flags,
        "payload_size": payload_size,
        "counts": counts,
        "blob": blob,
    }


def v3_head(blob):
    # type: (bytes) -> dict
    builder_version = blob[32:96].split(b"\x00")[0].decode("latin-1")
    return {
        "builder_version": builder_version,
        "max_cluster_bricks": struct.unpack_from("<I", blob, 116)[0],
    }


def decompress(head):
    # type: (dict) -> bytes
    blob = head["blob"]
    body = blob[240:] if head["format_version"] == 3 else blob[168:]
    if head["flags"] & 1:
        if lz4frame is None:
            raise RuntimeError("lz4 is not importable")
        return lz4frame.decompress(body)
    return body


def slice_arrays(payload, sizes, counts):
    # type: (bytes, tuple, list) -> dict
    out = {}
    pos = 0
    for name, size, count in zip(ARRAY_NAMES, sizes, counts):
        out[name] = (pos, count, size, count * size)
        pos += count * size
    out["_total"] = pos
    return out


def order_evidence(payload, counts, sizes):
    # type: (bytes, list, tuple) -> dict
    """Compare the stored voxel span order with descending lod_error order."""
    nodes = np.frombuffer(
        payload,
        dtype=V4_NODE_DTYPE,
        count=counts[2],
        offset=_offset(counts, sizes, 2),
    )
    vci = np.frombuffer(
        payload,
        dtype="<u4",
        count=counts[3],
        offset=_offset(counts, sizes, 3),
    )
    clusters = np.frombuffer(
        payload,
        dtype=V4_CLUSTER_DTYPE,
        count=counts[4],
        offset=_offset(counts, sizes, 4),
    )
    errors = clusters["lod_error"].astype(np.float64)
    is_voxel = (clusters["flags"].astype(np.uint64) & np.uint64(1)) != 0

    spans = int(np.count_nonzero(nodes["voxel_index_count"] > 0))
    monotonic_down = 0
    monotonic_up = 0
    mixed = 0
    tie_spans = 0
    non_decreasing = 0
    non_increasing = 0
    starts_coarse = 0
    starts_fine = 0
    multi = 0
    span_lengths = {}
    worst = None
    for row in nodes:
        count = int(row["voxel_index_count"])
        if count <= 0:
            continue
        span_lengths[count] = span_lengths.get(count, 0) + 1
        start = int(row["voxel_index_offset"])
        ids = vci[start:start + count].astype(np.int64)
        if ids.size != count:
            continue
        seq = errors[ids]
        diffs = np.diff(seq)
        if bool(np.all(diffs < 0)):
            monotonic_down += 1
        elif bool(np.all(diffs > 0)):
            monotonic_up += 1
        else:
            mixed += 1
            if worst is None:
                worst = [
                    int(row["mip_level"]),
                    [int(v) for v in ids],
                    [round(float(v), 6) for v in seq],
                ]
        if bool(np.any(diffs == 0)):
            tie_spans += 1
        if count > 1:
            multi += 1
            if bool(np.all(diffs >= 0)):
                non_decreasing += 1
            if bool(np.all(diffs <= 0)):
                non_increasing += 1
            if seq[0] > seq[-1]:
                starts_coarse += 1
            elif seq[0] < seq[-1]:
                starts_fine += 1

    # Does the stored order match "LOD0 is the finest", i.e. increasing error?
    first_is_finest = 0
    last_is_finest = 0
    for row in nodes:
        count = int(row["voxel_index_count"])
        if count < 2:
            continue
        ids = vci[int(row["voxel_index_offset"]):int(row["voxel_index_offset"]) + count].astype(np.int64)
        seq = errors[ids]
        if seq[0] == seq.min():
            first_is_finest += 1
        if seq[-1] == seq.min():
            last_is_finest += 1

    return {
        "spans": spans,
        "multi_level_spans": multi,
        "strictly_decreasing_error": monotonic_down,
        "strictly_increasing_error": monotonic_up,
        "neither": mixed,
        "non_decreasing_error": non_decreasing,
        "non_increasing_error": non_increasing,
        "starts_coarse": starts_coarse,
        "starts_fine": starts_fine,
        "spans_with_ties": tie_spans,
        "span_lengths": span_lengths,
        "first_entry_is_finest": first_is_finest,
        "last_entry_is_finest": last_is_finest,
        "first_mixed_example": worst,
        "voxel_clusters": int(np.count_nonzero(is_voxel)),
        "mesh_clusters": int(counts[4] - np.count_nonzero(is_voxel)),
        "nodes": int(counts[2]),
        "instances": int(counts[1]),
        "leaf_nodes": int(np.count_nonzero(nodes["child0"] == K_INVALID)),
    }


def _offset(counts, sizes, index):
    # type: (list, tuple, int) -> int
    return sum(c * s for c, s in zip(counts[:index], sizes[:index]))


def cluster_run_layout(counts, sizes, payload):
    # type: (list, tuple, bytes) -> dict
    """Test the builder promise: mesh, then that part's voxel levels fine->coarse."""
    clusters = np.frombuffer(
        payload,
        dtype=V4_CLUSTER_DTYPE,
        count=counts[4],
        offset=_offset(counts, sizes, 4),
    )
    is_voxel = (clusters["flags"].astype(np.uint64) & np.uint64(1)) != 0
    kinds = np.where(is_voxel, 1, 0)
    runs = []
    index = 0
    total = int(kinds.size)
    while index < total:
        kind = int(kinds[index])
        end = index + 1
        while end < total and int(kinds[end]) == kind:
            end += 1
        runs.append((kind, index, end - index))
        index = end
    mesh_runs = [r for r in runs if r[0] == 0]
    # The builder promise is: one mesh, then that part's voxel levels, per part,
    # and a trailing block of voxel levels owned by the internal nodes. A mesh run
    # wider than one, or a mesh after a mesh, means the promise does not hold and
    # representation ownership cannot be read off the cluster order.
    mesh_runs_wider_than_one = sum(1 for r in mesh_runs if r[2] != 1)
    adjacent_mesh_runs = sum(
        1 for a, b in zip(runs, runs[1:]) if a[0] == 0 and b[0] == 0
    )
    return {
        "cluster_count": total,
        "runs": len(runs),
        "mesh_runs": len(mesh_runs),
        "mesh_runs_wider_than_one": mesh_runs_wider_than_one,
        "adjacent_mesh_runs": adjacent_mesh_runs,
        "instances": int(counts[1]),
        "voxel_runs": sum(1 for r in runs if r[0] == 1),
        "run_shape_first_12": [[int(k), int(o), int(n)] for k, o, n in runs[:12]],
    }


def main():
    # type: () -> int
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default=None)
    parser.add_argument("--order", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cand = args.dir or os.path.join(root, "assets", "yoshino_cherry_01")
    if not os.path.isdir(cand):
        cand = os.path.join(
            os.path.dirname(os.path.dirname(root)), "assets", "yoshino_cherry_01"
        )
    if not os.path.isdir(cand):
        print("no asset directory found, tried the worktree and its parent")
        return 2
    files = []
    for name in sorted(os.listdir(cand)):
        if name.endswith(".atree"):
            files.append(os.path.join(cand, name))
    sub = os.path.join(cand, "2026.6.5")
    if os.path.isdir(sub) and args.dir is None:
        for name in sorted(os.listdir(sub)):
            if name.endswith(".atree"):
                files.append(os.path.join(sub, name))
    report = []
    for path in files:
        head = read_head(path)
        counts = head["counts"]
        entry = {
            "name": os.path.basename(os.path.dirname(path)) + "/" + os.path.basename(path),
            "file_size": head["file_size"],
            "container_version": head["container_version"],
            "format_version": head["format_version"],
            "flags": head["flags"],
            "payload_size": head["payload_size"],
            "counts": counts,
        }
        if head["format_version"] == 3:
            entry.update(v3_head(head["blob"]))
            entry["sum_v3_sizes"] = sum(c * s for c, s in zip(counts or [], V3_SIZES))
            if args.order:
                payload = decompress(head)
                entry["payload_actual"] = len(payload)
                entry["order"] = order_evidence(payload, counts, V3_SIZES)
                entry["cluster_runs"] = cluster_run_layout(counts, V3_SIZES, payload)
        else:
            entry["sum_v4_sizes"] = sum(c * s for c, s in zip(counts or [], V4_SIZES))
            entry["sum_if_read_with_v3_sizes"] = sum(
                c * s for c, s in zip(counts or [], V3_SIZES)
            )
            entry["bytes_at_32_as_text"] = head["blob"][32:96].split(b"\x00")[0].decode(
                "latin-1", "replace"
            )[:40]
            if args.order:
                payload = decompress(head)
                entry["payload_actual"] = len(payload)
                entry["order"] = order_evidence(payload, counts, V4_SIZES)
                entry["cluster_runs"] = cluster_run_layout(counts, V4_SIZES, payload)
        report.append(entry)
    if args.json:
        print(json.dumps(report, indent=1, sort_keys=True))
    else:
        for entry in report:
            print(json.dumps(entry, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
