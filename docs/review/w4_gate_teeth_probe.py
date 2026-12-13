"""Reviewer seat 2, round 4: are the two new value gates sensitive, or merely green?

A gate that cannot turn red is decoration. This probe drives the shipped checks with defects
they claim to catch, in memory, and reports whether each one reacts.

* ``tools/_ladder_scan.check_one`` claims four things per node (stored order, label from
  stored position, mesh last, both readers identical). The R-6 reader defect was a ladder
  inversion, so an inversion is the defect this gate must catch: patch it back into the oracle
  and call the gate's own ``check_one``.
* the parity class skips ``material_names`` inside its array loop and compares the decoded
  names earlier. Patch the name decoder itself, at an index that exists, and see whether any
  case in the class reacts.

usage:  py docs/review/w4_gate_teeth_probe.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import harness  # noqa: E402
import test_cli_end_to_end as CASES  # noqa: E402
from atreeviewer.cli import _fallback  # noqa: E402

spec = importlib.util.spec_from_file_location("ladder_scan_teeth", os.path.join(ROOT, "tools", "_ladder_scan.py"))
scan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scan)

CASE = "test_the_two_readers_agree_on_values_not_just_on_shapes"
SHAPE = "test_fallback_reader_agrees_with_the_core_reader"
PARITY_CASES = (
    "test_fallback_reader_agrees_with_the_core_reader",
    CASE,
    "test_the_fallback_never_replaces_the_default_reader",
)


def run_one(name):
    result = unittest.TextTestRunner(stream=open(os.devnull, "w"), verbosity=0).run(
        unittest.TestSuite([CASES.FallbackParityTest(name)]))
    text = ""
    for tb in list(result.errors) + list(result.failures):
        text = str(tb[1])
    return ("ERROR" if result.errors else "FAIL" if result.failures else "OK"), (
        (text.strip().splitlines() or [""])[-1])


def main():
    path = harness.asset_file("D")

    print("== A. the gate on the shipped tree, then on an inverted oracle ladder ==")
    report = []
    clean = scan.check_one("D", path, report)
    print("  clean  : %s" % clean)
    print("  listed : %d findings" % len(report))

    reverse_impl = _fallback.FallbackResource.representations

    def inverted(self, node):
        return list(reversed(reverse_impl(self, int(node))))

    _fallback.FallbackResource.representations = inverted
    try:
        report = []
        dirty = scan.check_one("D", path, report)
        sample = report[:2]
        parity_case, _ = run_one(CASE)
        parity_shape, _ = run_one(SHAPE)
    finally:
        _fallback.FallbackResource.representations = reverse_impl
    print("  inverted: %s" % dirty)
    for line in sample:
        print("    %s" % line.replace("\n", " | ")[:220])
    print("  => the gate reacts: %s" % (
        "yes" if (dirty.get("reader divergences") or dirty.get("stored order breaks")
                  or dirty.get("label numbering breaks")) else "NO, it is blind"))
    print("  the same inversion past the parity class: %s=%s  %s=%s" % (
        CASE, parity_case, SHAPE, parity_shape))

    print()
    print("== B. material_names, changed on the decode path ==")
    original = _fallback.FallbackResource._read_material_names
    original = getattr(original, "__func__", original)

    def renamed(payload, offset, size, count):
        names = list(original(payload, offset, size, count))
        if names:
            names[0] = names[0] + "Probe"
        return names

    _fallback.FallbackResource._read_material_names = staticmethod(renamed)
    try:
        states = []
        for name in PARITY_CASES:
            state, tail = run_one(name)
            states.append((name, state, tail))
    finally:
        _fallback.FallbackResource._read_material_names = staticmethod(original)
    for name, state, tail in states:
        print("  %-58s %s%s" % (name, state, ("  <- " + tail[:110]) if state != "OK" else ""))
    reacts = [n for n, s, _ in states if s != "OK"]
    print("  => the name blob is watched by: %s" % (", ".join(reacts) if reacts else "NOTHING in this class"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
