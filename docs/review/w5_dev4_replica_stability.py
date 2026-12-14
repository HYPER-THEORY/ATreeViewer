"""Round-6 / S5-D1 task 3: is the *fixture* byte-stable, and does it byte-match the bake?

Two questions the shipped-asset checks cannot answer on their own:

1. Does ``write_bake_asset`` emit the same bytes on two runs?  A pin that compares a hash of a
   replica across runs only works if the writer is deterministic, and the writer is mine
   (``tests/fixtures/``), so this is a defect report against my own file, not against the bake.
2. How far is a replica from the shipped file it claims to reproduce?  The layout census in
   ``w5_dev4_census.py`` says the *fields* agree; this file measures the *bytes*, which is what a
   test that hashes an asset would see.

Writes only under ``cache/``.  Nothing in ``assets/`` is opened for writing.  The scratch tree is
named by a repository relative path, because a review document that prints a machine root is a
violation of the static rule it is reviewing (``tests/test_static_checks.py``).

Recovered from round 6 scratch into ``docs/review/``, where its ``ROOT`` was one directory too
shallow (it pointed at ``docs/``), so the fixture packages were unimportable and its scratch landed
inside the tracked tree.  Both come from ``w5_dev4_census`` now.

usage: py -X utf8 docs/review/w5_dev4_replica_stability.py
"""
from __future__ import annotations

import hashlib
import pathlib
import shutil
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from w5_dev4_census import ROOT, TIERS, relative, scratch_dir  # noqa: E402

import synth_assets as A  # noqa: E402
import synth_atree as S  # noqa: E402

PROBE = "docs/review/w5_dev4_replica_stability.py"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def one(tag, out_dir, compress):
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / ("replica_%s.atree" % tag)
    manifest = A.write_bake_asset(str(path), compress=compress, **A.bake_evidence_kwargs(tag))
    return pathlib.Path(manifest.get("path") or path), manifest


def main():
    print("probe: %s" % PROBE)
    print("")
    root = pathlib.Path(scratch_dir()) / "dev4_w6_stability"
    if root.exists():
        shutil.rmtree(root)
    for compress in (False, True):
        name = "uncompressed" if not compress else "lz4"
        first, second = root / ("run1_" + name), root / ("run2_" + name)
        for tag in TIERS:
            p1, m1 = one(tag, first, compress)
            p2, m2 = one(tag, second, compress)
            d1, d2 = digest(p1), digest(p2)
            real = pathlib.Path(S.assets_dir(None)) / ("Tree_Yoshino_Cherry_01_%s.atree" % tag)
            same_layout = all(repr(m1[k]) == repr(m2[k]) for k in m1
                              if k not in ("path", "dir") and "path" not in k and "dir" not in k)
            print("%-12s %s run1=%s run2=%s deterministic=%s manifest_equal=%s"
                  % (name, tag, d1[:16], d2[:16], d1 == d2, same_layout))
            if compress:
                print("%-12s %s real_sha =%s replica_bytes=%d real_bytes=%d bytes_match=%s"
                      % (name, tag, digest(real)[:16], p1.stat().st_size, real.stat().st_size,
                         digest(real) == d1))
        # the bodies are tens of megabytes each and the digests above are the evidence, so the
        # scratch tree goes away as soon as it has been measured
        shutil.rmtree(first)
        shutil.rmtree(second)
    print("scratch kept under %s" % relative(root))
    print("(the run subdirectories are deleted after measuring; %s is gitignored)"
          % relative(pathlib.Path(ROOT) / "cache"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
