"""Reviewer seat 2, round 4: what can the frame-family guard still see?

The leader's fix (5879036) made the family choice deterministic and added a stemless refusal.
That leaves the question the GPU gate depends on: does this guard actually prove a cited
frame is produced by the acceptance tool, or does the degenerate ``*`` family (built from
``visual_acceptance.py:1552``'s ``"%s_regrab" % step_id``) make the claim vacuous?

Four mutations of the in-memory map answer it. Each one changes a cited frame id to something
the tool does not write and asks whether the shipped guard turns red. Nothing on disk changes:
``REQUIREMENT_FRAMES`` is patched in the loaded module's namespace only, and the original dict
is restored in a finally block.

usage:  py docs/review/w4_map_hole_probe.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TESTS = os.path.join(ROOT, "tests")
sys.path.insert(0, ROOT)
sys.path.insert(0, TESTS)

spec = importlib.util.spec_from_file_location("tsr_hole", os.path.join(TESTS, "test_static_rules.py"))
tsr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tsr)

CASE = "test_cited_frames_exist_in_the_acceptance_tool"
PROBE_ROW = "5.3"


def run():
    class Guard(tsr.RequirementMatrixTest):
        pass

    result = unittest.TextTestRunner(stream=open(os.devnull, "w"), verbosity=0).run(
        unittest.TestSuite([Guard(CASE)]))
    text = ""
    for tb in list(result.errors) + list(result.failures):
        text = str(tb[1])
    return ("ERROR" if result.errors else "FAIL" if result.failures else "OK"), (
        (text.strip().splitlines() or [""])[-1])


def main():
    literals, families, strings = tsr._frame_universe()
    print("families=%s" % sorted(families))
    print("degenerate '*' present: %s   literal step ids: %d" % ("*" in families, len(literals)))
    real = tsr.REQUIREMENT_FRAMES[PROBE_ROW]
    print("row %s cites: %s" % (PROBE_ROW, real))
    sample = "06_channel_vertex_color"
    matched = [f for f in families if sample.startswith(f[:-1])]
    print("frame %s matches %d families %s -> the '*' family alone would answer 'known' for ANY frame: %s"
          % (sample, len(matched), matched, any(sample == f[:-1] or sample.startswith(f[:-1]) for f in families)))

    mutations = (
        ("M1 frame with no family at all", "99_bogus_repro_frame"),
        ("M2 real family, suffix the tool never offers", "06_channel_bogus_suffix"),
        ("M3 real family, suffix is a real channel name but no such shot", "06_channel_base_color"),
        ("M4 real family, suffix is a real layout name", "10_layout_bogus_layout"),
    )
    print()
    print("== mutation table: a green row means the guard cannot see that defect ==")
    for label, frame in mutations:
        tsr.REQUIREMENT_FRAMES[PROBE_ROW] = (frame,)
        try:
            state, tail = run()
        finally:
            tsr.REQUIREMENT_FRAMES[PROBE_ROW] = real
        print("  %-56s cite %-28s -> %-5s %s" % (label, frame, state, tail[:120]))

    print()
    print("== is the known assertion alive at all? ==")
    tsr.REQUIREMENT_FRAMES[PROBE_ROW] = ("99_bogus_repro_frame",)
    try:
        class NoSuffix(tsr.RequirementMatrixTest):
            @classmethod
            def setUpClass(cls):
                super().setUpClass()
                cls.frame_families = {f for f in cls.frame_families if f != "*"}
        result = unittest.TextTestRunner(stream=open(os.devnull, "w"), verbosity=0).run(
            unittest.TestSuite([NoSuffix(CASE)]))
        print("  with the '*' family removed from the universe and a bogus frame: %s" % (
            "ERROR/FAIL" if (result.errors or result.failures) else "OK"))
        for tb in list(result.errors) + list(result.failures):
            print("    %s" % (str(tb[1]).strip().splitlines() or [""])[-1][:170])
    finally:
        tsr.REQUIREMENT_FRAMES[PROBE_ROW] = real

    print()
    print("== what removing '*' does to the SHIPPED map (no mutation) ==")
    result = unittest.TextTestRunner(stream=open(os.devnull, "w"), verbosity=0).run(
        unittest.TestSuite([NoSuffix(CASE)]))
    print("  unmutated map, '*' family removed: %s" % ("RED" if (result.errors or result.failures) else "GREEN"))
    for tb in list(result.errors) + list(result.failures):
        print("    %s" % (str(tb[1]).strip().splitlines() or [""])[-1][:200])
    return 0


if __name__ == "__main__":
    sys.exit(main())
