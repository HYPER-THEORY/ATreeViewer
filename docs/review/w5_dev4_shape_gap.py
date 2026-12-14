"""Round-6 / S5-D1 task 2: how much of a shipped bake does a fixture replica actually carry?

``w5_dev4_census.py`` compares the *layout* fields (node table, span tables, ladder block, reply
lists) and reports where they agree.  This file compares the twelve header counts and the derived
payload totals, which is the question a reviewer asks when a test asserts a number against a
replica: is that number a property of the bake, or a property of my writer?

Builds the replicas through ``w5_dev4_census.replica_path`` (uncompressed, under ``cache/selftest``,
regenerated on every run) and reads the four shipped assets through the same ``measure`` function,
so a difference cannot be a parsing difference and neither population depends on a machine path.

Recovered from round 6 scratch into ``docs/review/``, where it imported an untracked sibling module
and named an absolute assets directory; both are resolved by ``w5_dev4_census`` now.

usage: py -X utf8 docs/review/w5_dev4_shape_gap.py [--assets DIR]
"""
from __future__ import annotations

import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from w5_dev4_census import (  # noqa: E402
    SLOTS,
    TIERS,
    assets_dir,
    measure,
    relative,
    replica_path,
)

PROBE = "docs/review/w5_dev4_shape_gap.py"


def counts_of(m):
    return dict((name, m["counts"][name]) for name, _stride in SLOTS)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    explicit = argv[argv.index("--assets") + 1] if "--assets" in argv else None
    root = assets_dir(explicit)
    print("probe:  %s" % PROBE)
    print("assets: %s" % relative(root))
    print("")
    for tag in TIERS:
        real = measure(os.path.join(root, "Tree_Yoshino_Cherry_01_%s.atree" % tag))
        rep = measure(replica_path(tag))
        rc, pc = counts_of(real), counts_of(rep)
        print("asset %s real=%d bytes replica=%d bytes ratio=%.4f"
              % (tag, real["bytes"], rep["bytes"], float(rep["bytes"]) / real["bytes"]))
        for name, stride in SLOTS:
            a, b = rc[name], pc[name]
            print("    %-30s real=%-10d replica=%-9d %s%s"
                  % (name, a, b, "same" if a == b else "DIFF",
                     "" if stride == 1 else ""))
        print("    %-30s real=%-10d replica=%-9d %s"
              % ("payload_size", real["payload_size"], rep["payload_size"],
                 "same" if real["payload_size"] == rep["payload_size"] else "DIFF"))
        print("    %-30s real=%-10d replica=%-9d %s"
              % ("voxels", real["sum_num_voxels"], rep["sum_num_voxels"],
                 "same" if real["sum_num_voxels"] == rep["sum_num_voxels"] else "DIFF"))
        print("    %-30s real=%-10d replica=%-9d %s"
              % ("sum_num_bricks", real["sum_num_bricks"], rep["sum_num_bricks"],
                 "same" if real["sum_num_bricks"] == rep["sum_num_bricks"] else "DIFF"))
        print("    %-30s real=%-10d replica=%-9d %s"
              % ("sum_m_verts", real["sum_m_verts"], rep["sum_m_verts"],
                 "same" if real["sum_m_verts"] == rep["sum_m_verts"] else "DIFF"))
        print("    %-30s real=%-10d replica=%-9d %s"
              % ("sum_m_tris", real["sum_m_tris"], rep["sum_m_tris"],
                 "same" if real["sum_m_tris"] == rep["sum_m_tris"] else "DIFF"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
