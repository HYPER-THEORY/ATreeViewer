"""Reviewer seat 2, round 4: run the PRE-FIX guard verbatim, across hash seeds.

w4_seed_probe.py re-implements the old selection expression, which is evidence about the
expression but not about the test that shipped. The leader reported "not reproduced under
local seeds 0..7", so this probe runs the actual method body from ``5879036^`` -- the file
is read with ``git show``, compiled with ``__file__`` pointing at the real tests directory
so every path constant still resolves to the reviewed tree, and executed as a unittest case.
No file in the repo is modified: the old code lives only in this process.

usage:  for s in 0 1 2 3 4 5 6 7; do PYTHONHASHSEED=$s py docs/review/w4_seedrepro_probe.py; done
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TESTS = os.path.join(ROOT, "tests")
sys.path.insert(0, ROOT)
sys.path.insert(0, TESTS)

CASE = "test_cited_frames_exist_in_the_acceptance_tool"


def load_old():
    src = subprocess.run(
        ["git", "show", "5879036^:tests/test_static_rules.py"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    if src.returncode != 0:
        raise SystemExit("git show failed: %s" % src.stderr[:200])
    namespace = {
        "__file__": os.path.join(TESTS, "test_static_rules.py"),
        "__name__": "static_rules_prefix",
    }
    exec(compile(src.stdout, "static_rules_prefix_5879036_parent", "exec"), namespace)
    return namespace


def run(namespace, name):
    cls = namespace["RequirementMatrixTest"] if isinstance(namespace, dict) else getattr(namespace, "RequirementMatrixTest")
    if not hasattr(cls, name):
        return "NO_SUCH_CASE", ""
    result = unittest.TextTestRunner(stream=open(os.devnull, "w"), verbosity=0).run(
        unittest.TestSuite([cls(name)]))
    text = ""
    for tb in list(result.errors) + list(result.failures):
        text = str(tb[1])
    return ("ERROR" if result.errors else "FAIL" if result.failures else "OK"), (
        (text.strip().splitlines() or [""])[-1])


def main():
    old = load_old()
    sys.path.insert(0, TESTS)
    import test_static_rules as new  # the shipped, fixed module

    old_state, old_tail = run(old, CASE)
    new_state, new_tail = run(new, CASE)
    families = sorted(old["_frame_universe"]()[1])
    print("seed=%-3s pre_fix=%-5s post_fix=%-5s families=%s" % (
        os.environ.get("PYTHONHASHSEED"), old_state, new_state, families))
    if old_state != "OK":
        print("   pre-fix tail: %s" % old_tail[:200])
    if new_state != "OK":
        print("   post-fix tail: %s" % new_tail[:200])
    return 0


if __name__ == "__main__":
    sys.exit(main())
