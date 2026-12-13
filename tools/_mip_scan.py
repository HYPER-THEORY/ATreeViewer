"""Read only probe for the render and UI side of the v4 change.

Three questions, all answered from the bytes rather than from the reader under
change, because the constants being checked here are ceilings the UI and the
overlay were set from:

1. How deep is the node tree, measured the two ways the viewer measures it?
   ``PackedNode.mip_level`` (the value the file states) against the height
   derived from the child links (the value ``ui.hierarchy_outline.derived_mips``
   computes when the column is unusable).  ``ui.hierarchy_outline.MAX_MIPS`` is a
   ceiling over both, so it needs the real maximum, not a guess.
2. How many voxel levels does one node ever own?  That is the depth of the
   representation ladder the outliner menu and the CLI pick list have to show, and
   the number any per-level array in the UI must be sized for.
3. How do the two spaces split?  ``docs/FORMAT.md`` section 6 makes an internal
   node's voxel a pre-merged assembly space proxy and a leaf's rows local, so the
   split is derived from the tree, and the renderer's lane 21 rule is only correct
   if the split is what the prose says.

Usage:
  py tools/_mip_scan.py [path ...]

With no arguments it scans the assets in assets/yoshino_cherry_01, the same
resolution order ``tools/_order_scan.py`` uses.
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import numpy as np

from _order_scan import (
    CLUSTER_DTYPE,
    FLAG_VOXEL,
    NODE_DTYPE,
    read_payload,
    slice_arrays,
)

INVALID = 0xFFFFFFFF


def heights_by_links(nodes):
    """BVH height of every node: 0 at a leaf, 1 + max(child heights) above.

    Iterative on purpose. The shipped trees are ~2400 nodes deep enough that a
    recursive walk is a real risk, and ``derived_mips`` in the UI is iterative for
    the same reason.
    """
    count = int(nodes.size)
    child0 = nodes["child0"]
    child1 = nodes["child1"]
    height = np.full(count, -1, dtype=np.int64)
    for root in range(count):
        if height[root] >= 0:
            continue
        stack = [(root, False)]
        while stack:
            node, visited = stack.pop()
            left = int(child0[node])
            right = int(child1[node])
            kids = [c for c in (left, right) if c != INVALID and 0 <= c < count]
            if visited or not kids:
                height[node] = 0 if not kids else 1 + max(int(height[c]) for c in kids)
                continue
            stack.append((node, True))
            for child in kids:
                if height[child] < 0:
                    stack.append((child, False))
    return height


def scan(path: Path) -> None:
    info = read_payload(path, "v4")
    arrays = slice_arrays(info)
    nodes = np.frombuffer(arrays["nodes"], dtype=NODE_DTYPE)
    clusters = np.frombuffer(arrays["clusters"], dtype=CLUSTER_DTYPE)
    vci = np.frombuffer(arrays["voxel_cluster_indices"], dtype="<u4")
    counts = info["counts"]

    leaf = nodes["child0"] == INVALID
    stated = nodes["mip_level"].astype(np.int64)
    derived = heights_by_links(nodes)
    agree = int(np.count_nonzero(stated == derived))

    depth = nodes["voxel_index_count"].astype(np.int64)
    multi = int(np.count_nonzero(depth >= 2))
    ladder = Counter(int(v) for v in depth if v > 0)

    # Space split, derived the way docs/FORMAT.md section 6 states it.
    assembly = 0
    local = 0
    unowned = 0
    seen = {}
    for node in range(nodes.size):
        owner_is_leaf = bool(leaf[node])
        offset = int(nodes["voxel_index_offset"][node])
        count = int(nodes["voxel_index_count"][node])
        ids = []
        if count and offset != INVALID and offset + count <= vci.size:
            ids = [int(c) for c in vci[offset:offset + count]]
        mesh = int(nodes["mesh_cluster_index"][node])
        if mesh != INVALID and 0 <= mesh < clusters.size:
            ids.append(mesh)
        for cluster in ids:
            claimed = seen.get(cluster)
            if claimed is not None and claimed != owner_is_leaf:
                # A row referenced by both an internal node and a leaf would make the
                # space rule ambiguous; the reader refuses exactly that.
                claimed = None
            seen[cluster] = claimed if claimed is not None else owner_is_leaf
    for value in seen.values():
        if value is None:
            unowned += 1
        elif value:
            local += 1
        else:
            assembly += 1

    voxel_rows = int(np.count_nonzero((clusters["flags"] & FLAG_VOXEL) != 0))
    print("=" * 78)
    # Reviewer1 R7, same note as tools/_order_scan.py: this probe keeps the builder's
    # pre-rename column names in its own dtype and array tables on purpose, so the same
    # code can read an archived v3 asset too. Everything it *prints* now uses the live
    # viewer names, so a pasted line cannot be mistaken for current vocabulary:
    # ``representations`` and ``voxel_representation_indices`` (NAMING A01/A02), with the
    # offsets and element sizes being the v4 ones.
    print("  NOTE printed names are v4; the probe's own tables keep the builder spelling")
    print("%s  fmt=%d  nodes=%d  representations=%d  voxel_representation_indices=%d"
          % (info["name"], info["format_version"], nodes.size, clusters.size, vci.size))
    print("  mip_level stated : max %d, distinct %d, value counts %s"
          % (int(stated.max()), len(set(stated.tolist())),
             ", ".join("%d:%d" % (k, v) for k, v in sorted(Counter(stated.tolist()).items()))))
    print("  mip derived from child links : max %d, agrees with the column on %d / %d nodes"
          % (int(derived.max()), agree, nodes.size))
    print("  nodes per derived mip band : %s"
          % ", ".join("%d:%d" % (k, v) for k, v in sorted(Counter(derived.tolist()).items())))
    print("  leaves=%d internal=%d" % (int(np.count_nonzero(leaf)), int(np.count_nonzero(~leaf))))
    print("  voxel levels per node : max %d, nodes with >= 2 %d, histogram %s"
          % (int(depth.max()), multi,
             ", ".join("%d:%d" % (k, v) for k, v in sorted(ladder.items()))))
    print("  internal nodes with a >= 2 level ladder : %d"
          % int(np.count_nonzero((depth >= 2) & (~leaf))))
    print("  leaves with no mesh : %d"
          % int(np.count_nonzero(leaf & (nodes["mesh_cluster_index"] == INVALID))))
    print("  space split by owner rule : assembly %d, local %d, ambiguous %d, "
          "referenced %d of %d rows (%d voxel, %d mesh)"
          % (assembly, local, unowned, len(seen), clusters.size,
             voxel_rows, int(clusters.size) - voxel_rows))


def main(argv):
    positional = [a for a in argv[1:] if not a.startswith("-")]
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
        scan(path)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
