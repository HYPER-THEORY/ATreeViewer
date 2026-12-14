"""Round 7 / dev1: prove ``tests/test_model_strings.py`` can fail, without editing the product.

The tracked test module is the green half. This script is the red half, and it exists because the
leader's acceptance item says "one changed character in a copy must turn it red" and because a pin
that has only ever been run against the tree it was written from has not been shown to constrain
anything.

What it does, in order, for each mutation:

1. copy ``atreeviewer/`` into a temporary directory (the repository is never written; ``atreeviewer``
   is read only for this round),
2. change exactly one thing in exactly one copied file,
3. run ``tests/test_model_strings.py`` with ``ATREEVIEWER_PRODUCT_TREE`` pointed at the copy, so the
   assertions come from the tracked test and the text comes from the mutant,
4. print the exit status and the failing test names, and check them against the expected class.

A mutation that leaves the suite green is a hole in the pins, so the script exits non zero when that
happens, and exits non zero if a mutant fails a test it was not supposed to touch.

Run it from the repository root::

    py -X utf8 docs/review/w8_label_red_demo.py

The temporary copies hold only ``*.py`` under ``atreeviewer/`` and are removed on exit.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEST = "tests.test_model_strings"

#: (name, file under the copied tree, old, new, class whose test must go red)
MUTATIONS = (
    ("one character, LOD to Lod", "core/model.py", "voxel LOD %d (%.4f)",
     "voxel Lod %d (%.4f)", "LabelLiteralCensusTest"),
    ("one precision digit, %.4f to %.2f", "core/model.py", "%.4f", "%.2f",
     "LabelLiteralCensusTest"),
    ("one space lost inside the sentence", "core/model.py", "node %d voxel",
     "node %d  voxel", "CanonicalRenderTest"),
    ("degraded reader gets its own wording", "cli/_fallback.py", "voxel LOD",
     "voxel LEVEL", "CanonicalRenderTest"),
    ("mesh row learns an LOD number", "core/model.py", "node %d mesh (%d tris)",
     "node %d mesh LOD %d (%d tris)", "LabelLiteralCensusTest"),
    ("the bound clamps at zero instead of the count", "core/model.py",
     "row %d out of range 0..%d", "row %d is outside this projection, which holds %d rows",
     "RefusalSurfaceTest"),
    ("a fourth producer appears in a module nobody names", "core/extra_label.py", None, None,
     "LabelLiteralCensusTest"),
)

#: A new file that re-spells the sentence: the drift class a three way comparison cannot see.
FOURTH_PRODUCER = '''"""Throwaway mutant: a module nobody named that re-spells the frozen label sentence."""

from __future__ import annotations

TEMPLATE = "node %d voxel LOD %d (%.4f)"
'''


def run_suite(product_tree):
    # type: (Path) -> tuple
    """Run the tracked module against one product tree; return (exit status, red test names)."""
    env = dict(os.environ)
    env["ATREEVIEWER_PRODUCT_TREE"] = str(product_tree)
    env["PYTHONIOENCODING"] = "utf-8"
    started = subprocess.Popen(
        [sys.executable or "py", "-X", "utf8", "-m", "unittest", TEST],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    raw = started.communicate()[0].decode("utf-8", "replace")
    # unittest prints "FAIL: test_name (tests.test_model_strings.Class.test_name)", so the whole
    # rest of the line is kept: the class is the part this script has to check.
    red = sorted(set(re.findall(r"^(?:FAIL|ERROR): .*$", raw, re.MULTILINE)))
    tail = [line for line in raw.splitlines() if line.startswith(("Ran ", "OK", "FAILED"))]
    return started.returncode, red, tail, raw


def apply_mutation(target, old, new):
    # type: (Path, str, str) -> int
    text = target.read_text(encoding="utf-8")
    if old not in text:
        raise AssertionError("mutation target %r is not in %s" % (old, target.name))
    hits = text.count(old)
    target.write_text(text.replace(old, new), encoding="utf-8")
    return hits


def main():
    # type: () -> int
    print("round 7 red/green demonstration for tests/test_model_strings.py")
    print("repository under test: %s" % ROOT)
    print("tracked assertions come from %s; product text comes from a temporary copy\n" % TEST)
    source = ROOT / "atreeviewer"
    if not source.is_dir():
        print("FAIL: no atreeviewer/ next to the repository root")
        return 1

    code, red, tail, _raw = run_suite(source)
    print("baseline (unmutated product tree)")
    print("    exit %s, %s" % (code, " ".join(tail)))
    if code != 0:
        print("    the tracked suite is not green on the tree it ships with, so the mutants prove")
        print("    nothing yet. Fix the suite before reading the rest of this output.")
        return 1

    problems = []
    for name, relpath, old, new, expect in MUTATIONS:
        holder = tempfile.mkdtemp(prefix="atreeviewer_mutant_")
        try:
            copy = Path(holder) / "atreeviewer"
            shutil.copytree(str(source), str(copy),
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            target = copy / relpath
            if old is None:
                target.write_text(FOURTH_PRODUCER, encoding="utf-8")
                touched = "created %s" % relpath
            else:
                hits = apply_mutation(target, old, new)
                touched = "%d occurrence(s) in %s: %r -> %r" % (hits, relpath, old, new)
            code, red, tail, _raw = run_suite(copy)
            matched = [case for case in red if expect in case]
            print("\n%s" % name)
            print("    mutation   %s" % touched)
            print("    suite      exit %s, %s" % (code, " ".join(tail)))
            for case in red:
                print("    red        %s" % case)
            if code == 0:
                problems.append("%s: the suite stayed green" % name)
                print("    VERDICT    NOT CAUGHT - the pin is blind here")
            elif not matched:
                problems.append("%s: red, but not in %s (%s)" % (name, expect, red))
                print("    VERDICT    red in the wrong place, expected %s" % expect)
            else:
                print("    VERDICT    RED as expected, and in %s" % expect)
        finally:
            shutil.rmtree(holder, ignore_errors=True)

    code, _red, tail, _raw = run_suite(source)
    print("\nafter the mutants, the tracked tree again")
    print("    exit %s, %s" % (code, " ".join(tail)))
    if problems:
        print("\n%d mutation(s) the pins did not catch:" % len(problems))
        for line in problems:
            print("    %s" % line)
        return 1
    print("\nevery mutation turned the tracked suite red, and the unmutated tree is green")
    return 0


if __name__ == "__main__":
    sys.exit(main())
