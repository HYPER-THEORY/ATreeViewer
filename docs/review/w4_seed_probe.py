"""Round-6 / S4-R1: is ``test_cited_frames_exist_in_the_acceptance_tool`` hash-seed stable?

Commit 5879036 replaced ``matched[0]`` (an element of a set, so the seed chose it) with a
ranked choice: longest stem first, stemless family last, plus an assertion that refuses a
cover resting only on the stemless family.  This probe measures three things the test result
alone cannot:

1. whether the degenerate family ``"*"`` is really in the universe (it comes from the one
   ``shot("%s_regrab" % step_id, ...)`` call at ``tools/visual_acceptance.py:1552``);
2. which cited frame matches more than one family -- the only frame the seed could move;
3. what the old selection and the new selection each answer for that frame, per seed, and
   whether the old one ever fails where the new one passes.

It re-implements only the *selection*, from the same ``_frame_universe()`` and
``REQUIREMENT_FRAMES`` the test reads, so the flakiness is reproduced rather than asserted.
The real test is run separately under ``py -m unittest``; see ``w4_truth_recheck.md``.

usage:  PYTHONHASHSEED=3 py docs/review/w4_seed_probe.py
   or:  for s in 0 1 2 3 4 5 6 7; do PYTHONHASHSEED=$s py docs/review/w4_seed_probe.py; done
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location(
    "test_static_rules_seed", os.path.join(ROOT, "tests", "test_static_rules.py")
)
tsr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tsr)

from atreeviewer.cli import protocol  # noqa: E402  (the module already fixes sys.path)

literals, families, strings = tsr._frame_universe()
print("seed=%s families=%d stemless_family_present=%s literals=%d"
      % (os.environ.get("PYTHONHASHSEED"), len(families), "*" in families, len(literals)))
if "*" in families:
    print("  degenerate family '*' comes from the shot whose id is built from a bare variable")

old_rows = []
new_rows = []
old_fail = new_fail = ambiguous = 0
for requirement, frames in sorted(tsr.REQUIREMENT_FRAMES.items()):
    if frames[0] == "gap":
        continue
    for frame in frames:
        if frame.endswith("*") or frame in literals:
            continue
        matched = [f for f in families if frame.startswith(f[:-1])]
        if not matched:
            continue
        if len(matched) > 1:
            ambiguous += 1
            print("  AMBIGUOUS row %s frame %s matched_in_set_order=%s ranked=%s"
                  % (requirement, frame, matched,
                     sorted(matched, key=lambda f: (len(f) == 1, -len(f)))))
        old_stem = matched[0][:-1]
        old_suffix = frame[len(old_stem):]
        old_ok = (
            old_suffix in strings
            or old_suffix in protocol.CHANNELS
            or old_suffix in protocol.LAYOUTS
        )
        old_rows.append((requirement, frame, old_stem, old_ok))
        if not old_ok:
            old_fail += 1
        ranked = sorted(matched, key=lambda f: (len(f) == 1, -len(f)))
        new_stem = ranked[0][:-1]
        new_suffix = frame[len(new_stem):]
        new_ok = bool(new_stem) or len(matched) > 1
        new_ok = new_ok and (
            new_suffix in strings
            or new_suffix in protocol.CHANNELS
            or new_suffix in protocol.LAYOUTS
        )
        new_rows.append((requirement, frame, new_stem, new_ok))
        if not new_ok:
            new_fail += 1
print("  cited family rows=%d multi_family_rows=%d old_fail=%d new_fail=%d "
      "old_choice_sha=%s new_choice_sha=%s"
      % (len(old_rows), ambiguous, old_fail, new_fail,
         hashlib.sha256(repr(sorted(old_rows)).encode()).hexdigest()[:16],
         hashlib.sha256(repr(sorted(new_rows)).encode()).hexdigest()[:16]))
