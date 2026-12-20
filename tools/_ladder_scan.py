"""Read only probe for ruling 10.79: what order a representation ladder is in.

    py tools/_ladder_scan.py [--gate] [path ...]

The naming gate cannot see this class of defect at all. A reader that sorts a node's voxel
span and numbers the LOD off the sort position spells every identifier correctly; the only
thing wrong with it is that ``LOD 0`` now means the coarsest level, which is the retired
direction and the exact thing the immutable rule forbids ("LOD0=the finest").

Ruling 10.79 of ``docs/CONTRACT.md`` freezes four claims, and this probe checks all four
against *both* readers, because the bundled fallback reader is a second implementation of
the same rule and rulings 10.82 and 10.88 require the two readers to answer identically:

1. ``representations(node)`` is the container's stored span order, with no sort;
2. LOD index 0 is the finest level, i.e. the label number is the stored position;
3. a node's mesh row, when it has one, comes after every voxel level;
4. the two readers answer the same ladder with the same rows and the same labels.

The stored direction itself is ``tools/_order_scan.py``'s question (it proves format 5
spans are non-decreasing in ``lod_error``). This file assumes that answer and asks whether
the *viewers* of those bytes kept the order.

With no arguments it checks the generated fixtures under cache/selftest/synth and, when the
parent repository is reachable, the shipped assets.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.cli._fallback import FallbackResource  # noqa: E402
from atreeviewer.core.resource import AtreeResource  # noqa: E402

LABEL = re.compile(r"voxel LOD (\d+) \(")
KIND_ORDER = ("voxel", "mesh")


def rows_of(resource, node):
    """One node's ladder as plain tuples, so the two readers compare without types."""
    out = []
    for rep in resource.representations(node):
        if isinstance(rep, dict):
            out.append((str(rep["kind"]), int(rep["representation_index"]),
                        float(rep["lod_error"]), str(rep["label"])))
        else:
            out.append((str(rep.kind), int(rep.representation_index),
                        float(rep.lod_error), str(rep.label)))
    return out


def label_number(label):
    match = LABEL.search(label)
    return None if match is None else int(match.group(1))


def check_one(name, path, report):
    """Run the four 10.79 claims over one asset, appending findings to ``report``."""
    core = AtreeResource.load(str(path))
    fallback = FallbackResource(str(path))
    nodes = int(core.node_count())
    counts = {
        "nodes": nodes,
        "stored order breaks": 0,
        "label numbering breaks": 0,
        "mesh placement breaks": 0,
        "reader divergences": 0,
        "span disagreements": 0,
        "ladders": 0,
    }
    for node in range(nodes):
        stored = [int(v) for v in core.node_voxel_representations(node)]
        fb_stored = [int(v) for v in fallback.node_voxel_representations(node)]
        core_rows = rows_of(core, node)
        fb_rows = rows_of(fallback, node)
        core_vox = [row for row in core_rows if row[0] == "voxel"]
        fb_vox = [row for row in fb_rows if row[0] == "voxel"]
        if core_vox:
            counts["ladders"] += 1
        # The LOD number is a position in the stored span, so every label check below is
        # anchored to the span, never to the order a reader happened to return.
        where = {rep: position for position, rep in enumerate(stored)}

        if fb_stored != stored:
            counts["span disagreements"] += 1
            report.append("%s span disagreement node %d: core %s, fallback %s"
                          % (name, node, stored, fb_stored))

        # 1. stored order, no sort. A reader that sorts by descending error lands here first.
        for label, rows, span in (("core", core_vox, stored), ("fallback", fb_vox, fb_stored)):
            order = [row[1] for row in rows]
            if order != span:
                counts["stored order breaks"] += 1
                report.append("%s %s node %d: returns %s, stored span is %s"
                              % (name, label, node, order, span))

            # 2. the label number is the stored position, so LOD 0 is the finest level.
            for row in rows:
                position = where.get(row[1])
                if position is None or label_number(row[3]) != position:
                    counts["label numbering breaks"] += 1
                    report.append("%s %s node %d: %s sits at stored position %s but labels %r"
                                  % (name, label, node, _brief(row), position, row[3]))

            # 3. mesh last, after every voxel level of that node.
            kinds = [row[0] for row in (core_rows if label == "core" else fb_rows)]
            if kinds.count("mesh") > 1 or ("mesh" in kinds and kinds[-1] != "mesh"):
                counts["mesh placement breaks"] += 1
                report.append("%s %s node %d: kind order %s" % (name, label, node, kinds))

        # 4. both readers answer the same ladder with the same rows and labels.
        if core_rows != fb_rows:
            counts["reader divergences"] += 1
            report.append("%s readers disagree on node %d:\n    core     %s\n    fallback %s"
                          % (name, node,
                             " ".join(_brief(row) for row in core_rows),
                             " ".join(_brief(row) for row in fb_rows)))
    for handle in (core, fallback):
        closer = getattr(handle, "close", None)
        if callable(closer):
            closer()
    return counts


def _brief(row):
    return "%s:%d/%.4f#%s" % (row[0][:1], row[1], row[2], label_number(row[3]))


def default_paths():
    paths = sorted(Path(_ROOT).joinpath("cache", "selftest", "synth").glob("*.atree"))
    shipped = Path(_ROOT) / "assets" / "yoshino_cherry_01"
    if not shipped.is_dir():
        shipped = Path(_ROOT).parents[1] / "assets" / "yoshino_cherry_01"
    if shipped.is_dir():
        paths.extend(sorted(shipped.glob("*.atree")))
    return paths


def main(argv):
    gate = "--gate" in argv
    positional = [a for a in argv[1:] if not a.startswith("-")]
    paths = [Path(a) for a in positional] if positional else default_paths()
    if not paths:
        raise SystemExit("no .atree files found; pass a path")
    report = []  # type: list
    total = {"ladders": 0, "nodes": 0}
    for path in paths:
        per = check_one(path.name, path, report)
        for key, value in per.items():
            total[key] = total.get(key, 0) + value
        print("%s  nodes=%d ladders=%d  order=%d labels=%d mesh=%d spans=%d readers=%d"
              % (path.name, per["nodes"], per["ladders"], per["stored order breaks"],
                 per["label numbering breaks"], per["mesh placement breaks"],
                 per["span disagreements"], per["reader divergences"]))
    print("=" * 74)
    findings = len(report)
    print("10.79 check: %d nodes, %d ladders, %d findings" % (
        total["nodes"], total["ladders"], findings))
    for line in report[:40]:
        print("  " + line)
    if findings > 40:
        print("  ... %d more" % (findings - 40))
    if not findings:
        print("  both readers return the stored span, label from stored position, "
              "mesh last")
    return 1 if (gate and findings) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
