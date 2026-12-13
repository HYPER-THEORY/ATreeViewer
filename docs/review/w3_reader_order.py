"""Do the two readers hand the CLI the same representation list for the same node?

Round-5 / S3-R1, an extension of task 4. The refusal probe
(`docs/review/w3_reader_parity.py`) measures the two readers on illegal bytes. This one
measures them on *legal* bytes, which is where the contract the CLI reads lives:
`atreeviewer/cli/controller.py` calls ``resource.representations(node)`` and passes the
result straight into ``node_row`` and ``_match_representation``, and it does so against
either reader (the fallback is the degraded resource). For every node of a real asset
this probe compares, position by position, the ``representation_index`` sequence, the
``label`` sequence and the ``lod_error`` sequence the two readers return, plus which
position each reader calls LOD 0.

Read-only: nothing here writes to the repository.

usage: py -X utf8 docs/review/w3_reader_order.py [asset_path] [--verbose]
"""

from __future__ import annotations

import os
import sys


def load_both():
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.dirname(os.path.dirname(here)))
    from atreeviewer.core.resource import AtreeResource
    from atreeviewer.cli._fallback import FallbackResource
    return AtreeResource, FallbackResource


def rows(reps):
    """Normalise the two row shapes (dataclass vs dict) into comparable tuples."""
    out = []
    for rep in reps:
        if isinstance(rep, dict):
            out.append(
                (
                    int(rep["representation_index"]),
                    str(rep.get("kind")),
                    float(rep["lod_error"]),
                    str(rep.get("label")),
                )
            )
        else:
            out.append(
                (
                    int(rep.representation_index),
                    str(rep.kind),
                    float(rep.lod_error),
                    str(rep.label),
                )
            )
    return out


def main(argv):
    asset = argv[0] if argv else r"assets\yoshino_cherry_01\Tree_Yoshino_Cherry_01_D.atree"
    verbose = "--verbose" in argv
    core_cls, fallback_cls = load_both()
    core = core_cls.load(asset)
    fallback = fallback_cls.load(asset)
    count = int(core.node_count())
    if count != int(fallback.node_count()):
        print("node count disagrees: %s vs %s" % (count, fallback.node_count()))
        return 2

    compared = order_diff = label_diff = exact = 0
    reversed_voxels = 0
    lod0_moves = 0
    span_diff = 0
    first_bad = None
    for node in range(count):
        a = rows(core.representations(node))
        b = rows(fallback.representations(node))
        if not a and not b:
            continue
        compared += 1
        ids_a = [r[0] for r in a]
        ids_b = [r[0] for r in b]
        vox_a = [r[0] for r in a if r[1] != "mesh"]
        vox_b = [r[0] for r in b if r[1] != "mesh"]
        if ids_a != ids_b:
            order_diff += 1
            if vox_a == list(reversed(vox_b)):
                reversed_voxels += 1
            if first_bad is None:
                first_bad = (node, a, b)
        elif a == b:
            exact += 1
        else:
            label_diff += 1
            if first_bad is None:
                first_bad = (node, a, b)
        # The same representation id is supposed to carry the same LOD number in both
        # readers; count the ids whose number moves.
        map_a = {r[0]: r[3] for r in a}
        map_b = {r[0]: r[3] for r in b}
        if any(map_a[k] != map_b[k] for k in set(map_a) & set(map_b)):
            lod0_moves += 1
        span_a = [int(v) for v in core.node_voxel_representations(node)]
        span_b = [int(v) for v in fallback.node_voxel_representations(node)]
        if span_a != span_b:
            span_diff += 1
        if verbose and order_diff <= 5:
            print("node %d" % node)
            print("  core     %s" % (a,))
            print("  fallback %s" % (b,))

    print("")
    print("asset                     : %s" % asset)
    print("nodes with representations: %d" % compared)
    print("index order identical     : %d" % (compared - order_diff))
    print("index order differs       : %d" % order_diff)
    print("  voxel run exactly flipped: %d" % reversed_voxels)
    print("rows identical verbatim   : %d" % exact)
    print("order ok, label differs   : %d" % label_diff)
    print("nodes where a LOD number moves: %d" % lod0_moves)
    print("node_voxel_representations differs: %d" % span_diff)
    if first_bad is not None:
        node, a, b = first_bad
        print("")
        print("first divergent node %d" % node)
        for i in range(max(len(a), len(b))):
            left = a[i] if i < len(a) else None
            right = b[i] if i < len(b) else None
            print("  position %d  core=%s  fallback=%s" % (i, left, right))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
