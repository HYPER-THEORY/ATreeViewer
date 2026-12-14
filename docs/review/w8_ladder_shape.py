"""Round-7 / dev-4-w8 goal 3: which node kind stores how many voxel representation indices?

The round 6 brief read the range census as "a shipped bake stores exactly two voxel representation
indices per node, a fixture replica mostly one".  That is a different field from the one the census
counted (``num_material_ranges`` per representation row), and neither half of the sentence is what
the bytes say.  This probe settles it with a stdlib parse of the node table (docs/FORMAT.md 4, the
76 byte record: ``child0`` at 52, ``instance_index`` at 60, ``voxel_index_offset`` at 68,
``voxel_index_count`` at 72), run identically over a shipped file and over a replica:

* a leaf is a node whose ``child0`` is the invalid index (docs/FORMAT.md:316), and it stores its
  archetype's whole ladder, because an instance is where the LOD chain lives;
* an internal node stores ``1``, its own proxy row, because a branch reaches one row per level;
* so a tier is ``{1: internals}`` on the branch side plus the ladder lengths on the leaf side
  (5 to 9 in tier A, 5 and 6 in tier D), and the value 2 appears in no shipped histogram at all.

It also prints what ``tests/fixtures/synth_assets.py`` publishes about that shape in
``bake_case["node_shape_law"]`` next to the measurement, so one run shows whether the fixture states
the law or only obeys it by accident.  Before the round 7 fixture change it printed ``NOT RECORDED``
for every tier, which is the gap goal 3 closes; ``tests/test_fixture_shape.py`` is what turns it
into an assertion.

usage: py -X utf8 docs/review/w8_ladder_shape.py [--assets DIR] [--small]
"""
from __future__ import annotations

import os
import pathlib
import struct
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from w5_dev4_census import SLOTS, TIERS, assets_dir, measure, relative, scratch_dir  # noqa: E402

import synth_assets as A  # noqa: E402

PROBE = "docs/review/w8_ladder_shape.py"

#: docs/FORMAT.md 4: a child lane that names no child, and the node record layout.
INVALID = 0xFFFFFFFF
NODE_STRIDE = 76
NODE_CHILD0 = 52
NODE_VOXEL_COUNT = 72

#: The shipped law, as a sentence and as the number a branch node stores.
SHIPPED_BRANCH_LEVELS = 1


def payload(path):
    # type: (str) -> bytes
    """The payload of one asset, frame decoded when the header says it is compressed."""
    raw = pathlib.Path(path).read_bytes()
    if struct.unpack_from("<I", raw, 12)[0] & 1:
        import lz4.frame

        return lz4.frame.decompress(raw[168:])
    return raw[168:]


def nodes_offset(counts):
    # type: (dict) -> int
    """Where the node table starts: the header counts and the element sizes say so."""
    cursor = 0
    for name, stride in SLOTS:
        if name == "nodes":
            return cursor
        cursor += counts[name] * stride
    raise KeyError("SLOTS has no nodes table")


def split(path):
    # type: (str) -> dict
    """``voxel_index_count`` by node kind, read out of the node table the file carries."""
    counts = measure(path)["counts"]
    blob = payload(path)
    nodes_off = nodes_offset(counts)
    leaf, internal = {}, {}
    leaf_rows = internal_rows = total = 0
    for index in range(counts["nodes"]):
        base = nodes_off + index * NODE_STRIDE
        child0 = struct.unpack_from("<I", blob, base + NODE_CHILD0)[0]
        count = struct.unpack_from("<I", blob, base + NODE_VOXEL_COUNT)[0]
        total += count
        if child0 == INVALID:
            leaf[count] = leaf.get(count, 0) + 1
            leaf_rows += 1
        else:
            internal[count] = internal.get(count, 0) + 1
            internal_rows += 1
    return {
        "leaf": leaf,
        "internal": internal,
        "leaves": leaf_rows,
        "internals": internal_rows,
        "nodes": counts["nodes"],
        "total": total,
        "array": counts["voxel_representation_indices"],
        "twos": leaf.get(2, 0) + internal.get(2, 0),
    }


def checks(record):
    # type: (dict) -> str
    """One word per rule the shipped law states, judged on this measurement."""
    return " ".join(
        "%s=%s" % (name, "ok" if held else "FAIL")
        for name, held in (
            ("branch_stores_one", set(record["internal"]) == {SHIPPED_BRANCH_LEVELS}),
            ("leaf_stores_a_ladder", all(k >= 2 for k in record["leaf"])),
            ("no_node_stores_two", record["twos"] == 0),
            ("spans_sum_to_the_array", record["total"] == record["array"]),
            ("kinds_partition_nodes", record["leaves"] + record["internals"] == record["nodes"]),
        )
    )


def hist(pair):
    # type: (dict) -> str
    return repr(dict(sorted(pair.items())))


def stated(case):
    # type: (object) -> str
    """The fixture's own record of the same shape, or an explicit statement that there is none."""
    if not isinstance(case, dict) or "node_shape_law" not in case:
        return "NOT RECORDED (bake_case has no node_shape_law)"
    law = case["node_shape_law"]
    return "leaves=%s branches=%s matches_shipped=%s indices=%d/%d" % (
        hist(dict(law["leaf_histogram"])),
        hist(dict(law["internal_histogram"])),
        law["matches_shipped"],
        law["span_total"],
        law["index_array"],
    )


def bake(tag):
    # type: (str) -> tuple
    """A replica of one tier, with the bake case the writer returned beside it."""
    path = os.path.join(scratch_dir(), "w8_ladder_replica_%s.atree" % tag)
    manifest = A.write_bake_asset(path, compress=False, **A.bake_evidence_kwargs(tag))
    return path, manifest.get("bake_case")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    explicit = argv[argv.index("--assets") + 1] if "--assets" in argv else None
    root = assets_dir(explicit)
    print("probe:  %s" % PROBE)
    print("assets: %s" % relative(root))
    print("rule:   a leaf stores its archetype ladder, a branch node stores %d, "
          "the value 2 is not a shipped span length" % SHIPPED_BRANCH_LEVELS)
    print("")
    for tag in TIERS:
        real = split(os.path.join(root, "Tree_Yoshino_Cherry_01_%s.atree" % tag))
        path, case = bake(tag)
        rep = split(path)
        print("tier %s real    nodes=%-5d leaf n=%-5d hist=%-32s" % (
            tag, real["nodes"], real["leaves"], hist(real["leaf"])))
        print("tier %s real    branch n=%-5d hist=%-22s %s" % (
            tag, real["internals"], hist(real["internal"]), checks(real)))
        print("tier %s replica leaf n=%-5d hist=%-32s" % (
            tag, rep["leaves"], hist(rep["leaf"])))
        print("tier %s replica branch n=%-5d hist=%-22s %s" % (
            tag, rep["internals"], hist(rep["internal"]), checks(rep)))
        same = all(real[key] == rep[key] for key in ("leaf", "internal", "leaves", "internals", "total"))
        print("tier %s replica_matches_shipped_histogram=%s indices=%d/%d" % (
            tag, same, rep["total"], real["total"]))
        print("tier %s as recorded by the writer: %s" % (tag, stated(case)))
        os.remove(path)
        print("")
    if "--small" in argv:
        path = os.path.join(scratch_dir(), "w8_ladder_small.atree")
        manifest = A.write_bake_asset(path, archetypes=3, ladders=[4, 3, 2], leaves=[2, 1, 1],
                                      internal_levels=1, tie_end="coarse", tie_archetypes=[0],
                                      compress=False)
        small = split(path)
        print("small plan ladders=[4,3,2] leaves=[2,1,1] internal_levels=1")
        print("small    %s" % checks(small))
        print("small    as recorded by the writer: %s" % stated(manifest.get("bake_case")))
        os.remove(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
