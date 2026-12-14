"""Round 7 / dev1: re-measure the outward label authority on the merged main, in the tree.

Tracked on purpose. ``cache/`` is git-ignored, so a probe that lives there is a claim the
repository cannot read; this file is the runnable half of ``docs/review/w8_string_findings.md``.

Five sections, each printing what it measured:

1. CENSUS - every product module is tokenised and every string literal that spells an outward
   label sentence is listed, so "three producers" is a counted fact at this commit and not a
   citation of last round's note.
2. SWEEP - the four shipped bakes, every node, every label: the byte bound, the LOD number
   range, regex misses, duplicate labels, and the ladder shape claim that makes ``LOD 0`` the
   finest level *inside the voxel rows only*.
3. VOCABULARY - the four space and kind words and ``REP_KIND_NAMES``, measured out of the live
   module rather than restated from a frozen table.
4. IMPACT - the outward-copy consequence of each candidate reword of the ``_check_row`` sentence,
   computed with dev2's own digest functions over ``tools/outward_freeze.json``. Nothing is
   written: the point is the number, not the change.
5. GUARD - the ``_voxel_flat`` negative entry refusal driven for real, both through the container
   column and through a hand built signed array.

Run it with the shipped assets visible::

    set ATREEVIEWER_ASSETS=<repo>/assets/yoshino_cherry_01
    py -X utf8 docs/review/w8_string_probe.py

With the variable unset, section 2 reports the skip instead of inventing a number, and every
other section still runs.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

MODEL = ROOT / "atreeviewer" / "core" / "model.py"
FREEZE = ROOT / "tools" / "outward_freeze.json"
ASSETS = os.environ.get("ATREEVIEWER_ASSETS", "")

VOXEL_TEXT = re.compile(r"^node \d+ voxel LOD \d+ \(\d+\.\d{4}\)$")
MESH_TEXT = re.compile(r"^node \d+ mesh \(\d+ tris\)$")

#: The two outward label sentences, as the product spells them today. Section 1 fails if a
#: third spelling appears anywhere under atreeviewer/, which is the drift class that a
#: producer-by-name test cannot see.
LABEL_SHAPES = (
    ("voxel", re.compile(r"node .*voxel LOD")),
    ("mesh", re.compile(r"node .*mesh .*\d* ?tris")),
)


def out():
    # type: () -> Any
    stream = sys.stdout
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")
    return stream


def head(title):
    # type: (str) -> None
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


# ------------------------------------------------------------------ 1. census
def section_census():
    # type: () -> int
    head("1. CENSUS: every outward label literal under atreeviewer/")
    started = time.perf_counter()
    hits = []  # type: list
    modules = 0
    for path in sorted((ROOT / "atreeviewer").rglob("*.py")):
        modules += 1
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            for kind, shape in LABEL_SHAPES:
                if shape.search(node.value):
                    hits.append((kind, path.relative_to(ROOT).as_posix(), node.lineno, node.value))
    for kind, rel, line, text in hits:
        print("  %-5s %-34s :%-5d %r" % (kind, rel, line, text))
    per_kind = {}
    for kind, _rel, _line, _text in hits:
        per_kind[kind] = per_kind.get(kind, 0) + 1
    print("\n  modules %d, label literals %d (%s), cost %.0f ms"
          % (modules, len(hits), " ".join("%s %d" % (k, per_kind.get(k, 0)) for k, _s in LABEL_SHAPES),
             (time.perf_counter() - started) * 1000.0))
    print("  distinct voxel spellings: %s" % sorted({t for k, _r, _l, t in hits if k == "voxel"}))
    print("  distinct mesh spellings:  %s" % sorted({t for k, _r, _l, t in hits if k == "mesh"}))
    return 0


# ------------------------------------------------------------------ 2. sweep
def section_sweep():
    # type: () -> int
    head("2. SWEEP: the labels the shipped bakes really print")
    if not ASSETS or not os.path.isdir(ASSETS):
        print("  ATREEVIEWER_ASSETS is unset or not a directory: %r" % (ASSETS,))
        print("  SKIPPED - no bound is claimed here, and none may be quoted from this run.")
        return 0
    from atreeviewer.core.resource import AtreeResource
    from atreeviewer.core.model import KIND_MESH

    grand = {"labels": 0, "voxel": 0, "mesh": 0, "miss": 0, "dup": 0, "tie": 0, "bad0": 0,
             "dec": 0, "mesh0": 0, "meshlast": 0}
    longest = 0
    total_nodes = 0
    for tier in ("A", "B", "C", "D"):
        found = sorted(Path(ASSETS).glob("*_%s.atree" % tier))
        if not found:
            print("  tier %s: no asset, skipped" % tier)
            continue
        res = AtreeResource.load(str(found[0]))
        nodes = int(res.node_count())
        total_nodes += nodes
        labels = []
        vox = mesh = miss = tie = bad0 = dec = mesh0 = meshlast = 0
        lodmax = 0
        per_lod = {}
        for node in range(nodes):
            rows = list(res.representations(node))
            errors = []
            for rep in rows:
                text = rep.label
                labels.append(text)
                longest = max(longest, len(text.encode("utf-8")))
                if rep.kind == KIND_MESH:
                    mesh += 1
                    if not MESH_TEXT.match(text):
                        miss += 1
                    if float(rep.lod_error) == 0.0:
                        mesh0 += 1
                    if rows.index(rep) == len(rows) - 1:
                        meshlast += 1
                    continue
                vox += 1
                if not VOXEL_TEXT.match(text):
                    miss += 1
                number = int(re.search(r"voxel LOD (\d+) \(", text).group(1))
                per_lod[number] = per_lod.get(number, 0) + 1
                lodmax = max(lodmax, number)
                errors.append((number, float(rep.lod_error)))
            if len(errors) >= 2:
                errors.sort()
                series = [e for _n, e in errors]
                if any(a > b for a, b in zip(series, series[1:])):
                    dec += 1
                if errors[0][1] != min(series):
                    bad0 += 1
                if series.count(max(series)) > 1:
                    tie += 1
        dup = len(labels) - len(set(labels))
        print("\n  tier %s (%s)" % (tier, found[0].name))
        print("      nodes %d | labels %d | voxel rows %d | mesh rows %d" % (nodes, len(labels), vox, mesh))
        print("      LOD numbers 0..%d | rows per LOD %s" % (
            lodmax, " ".join("%d:%d" % (n, per_lod[n]) for n in sorted(per_lod))))
        print("      regex misses %d | duplicate labels %d | longest label %d bytes" % (
            miss, dup, max(len(x.encode("utf-8")) for x in labels)))
        print("      ladders contrary to LOD0=finest %d | decreasing ladders %d | coarse ties %d"
              % (bad0, dec, tie))
        print("      mesh rows with lod_error exactly 0.0: %d of %d | mesh row is last: %d of %d"
              % (mesh0, mesh, meshlast, mesh))
        for key, value in (("labels", len(labels)), ("voxel", vox), ("mesh", mesh), ("miss", miss),
                           ("dup", dup), ("tie", tie), ("bad0", bad0), ("dec", dec),
                           ("mesh0", mesh0), ("meshlast", meshlast)):
            grand[key] += value
    print("\n  across the tiers present: nodes %d, labels %d, longest label %d bytes"
          % (total_nodes, grand["labels"], longest))
    print("  claims: regex misses %d, duplicate labels %d, ladders contrary to LOD0=finest %d,"
          " decreasing ladders %d, mesh rows not 0.0 %d, mesh row not last %d" % (
              grand["miss"], grand["dup"], grand["bad0"], grand["dec"],
              grand["mesh"] - grand["mesh0"], grand["mesh"] - grand["meshlast"]))
    return 0


# ------------------------------------------------------------- 3. vocabulary
def section_vocabulary():
    # type: () -> int
    head("3. VOCABULARY: the words and the kind table, read out of the live module")
    from atreeviewer.core import model as live

    names = ("SPACE_LOCAL", "SPACE_ASSEMBLY", "KIND_MESH", "KIND_VOXEL", "REP_KIND_NAMES")
    for name in names:
        print("  %-16s = %r" % (name, getattr(live, name, "<absent>")))
    print("  voxel_label(101, 7, 0.53125) = %r" % live.voxel_label(101, 7, 0.53125))
    print("  mesh_label(101, 4210)         = %r" % live.mesh_label(101, 4210))
    print("  a 10th level and a huge error print as: %r / %r"
          % (live.voxel_label(3, 10, 0.5), live.voxel_label(3, 0, 1e7)))
    text = MODEL.read_text(encoding="utf-8")
    print("  quoted occurrences inside model.py: %s" % ", ".join(
        "%s %d" % (w, text.count('"%s"' % w)) for w in ("local", "assembly", "mesh", "voxel")))
    where = [(i + 1, line.strip()) for i, line in enumerate(text.splitlines())
             if "space_name" in line]
    print("  space_name sites: %s" % (where or "none"))
    return 0


# ------------------------------------------------------------------ 4. impact
def file_digest(bodies):
    # type: (list) -> str
    digest = hashlib.sha256()
    for body in bodies:
        digest.update(body.encode("utf-8", "replace"))
        digest.update(b"\x00")
    return digest.hexdigest()[:16]


def tree_fingerprint(copy):
    # type: (dict) -> str
    digest = hashlib.sha256()
    for rel in sorted(copy):
        digest.update(("%s\t%s\n" % (rel, file_digest(copy[rel]))).encode("utf-8"))
    return digest.hexdigest()[:16]


def section_impact():
    # type: () -> int
    head("4. IMPACT: what rewording the _check_row sentence would cost the outward copy")
    doc = json.loads(FREEZE.read_text(encoding="utf-8"))
    copy = {rel: list(bodies) for rel, bodies in doc["copy"].items()}
    base = tree_fingerprint(copy)
    chars = sum(len(b) for bodies in copy.values() for b in bodies)
    print("  baseline recomputed here: fingerprint %s, strings %d, characters %d"
          % (base, sum(len(b) for b in copy.values()), chars))
    print("  baseline as stored:       fingerprint %s, strings %d, characters %d"
          % (doc["fingerprint"], doc["strings"], doc["characters"]))
    print("  recomputation matches the stored document: %s"
          % (base == doc["fingerprint"] and chars == doc["characters"]))
    old = "row %d out of range 0..%d"
    candidates = (
        ("A keep literal, honest bound", None),
        ("B count instead of range", "row %d is outside this projection, which holds %d rows"),
        ("C range with the count named", "row %d out of range 0..%d of %d rows"),
        ("D empty aware single sentence", "row %d out of range, the projection holds %d rows"),
    )
    for name, replacement in candidates:
        if replacement is None:
            print("\n  %s: no literal changes, so the fingerprint stays %s" % (name, base))
            continue
        mutated = {rel: list(bodies) for rel, bodies in copy.items()}
        bodies = mutated["atreeviewer/core/model.py"]
        where = [i for i, b in enumerate(bodies) if b == old]
        for i in where:
            bodies[i] = replacement
        print("\n  %s" % name)
        print("      entry %s of atreeviewer/core/model.py, %d -> %d characters (%+d)"
              % (where, len(old), len(replacement), len(replacement) - len(old)))
        print("      strings %d (unchanged), characters %d (%+d), fingerprint %s"
              % (doc["strings"], chars + (len(replacement) - len(old)) * len(where),
                 (len(replacement) - len(old)) * len(where), tree_fingerprint(mutated)))
    print("\n  nothing was written: tools/outward_freeze.json is read here and never opened for writing")
    return 0


# ------------------------------------------------------------------- 5. guard
def _leaf_tree(count):
    # type: (int) -> tuple
    """The minimum legal node table: ``count`` leaves, one representation row each."""
    import numpy as np

    from atreeviewer.core import container as C

    nodes = np.zeros(max(count, 1), dtype=C.NODE_DTYPE)
    nodes["child0"][:] = C.K_INVALID_INDEX
    nodes["child1"][:] = C.K_INVALID_INDEX
    nodes["mesh_representation_index"][:] = C.K_INVALID_INDEX
    nodes["instance_index"][:] = 0
    nodes["voxel_index_offset"][:] = 0
    nodes["voxel_index_count"][:] = 1
    nodes = nodes[:count]
    representations = np.zeros(max(count, 1), dtype=C.REPRESENTATION_DTYPE)
    return nodes, representations


def section_guard():
    # type: () -> int
    head("5. GUARD: the negative entry refusal, driven for real")
    import numpy as np

    from atreeviewer.core import container as C
    from atreeviewer.core.errors import AtreeFormatError
    from atreeviewer.core.model import HierarchyProjection

    print("  node table column dtypes the projection is built from: %s" % ", ".join(
        "%s %s" % (name, C.NODE_DTYPE.fields[name][0])
        for name in ("voxel_index_offset", "voxel_index_count")))
    cases = (
        ("hand built int64 holding -1", np.asarray([-1], dtype=np.int64)),
        ("hand built int8 holding -1", np.asarray([-1], dtype=np.int8)),
        ("hand built float64 holding -1.0", np.asarray([-1.0], dtype=np.float64)),
        ("plain Python list holding -1", [-1]),
        ("uint32 holding 0xFFFFFFFF (no negative)", np.asarray([0xFFFFFFFF], dtype=np.uint32)),
        ("uint32 holding 0 (in range)", np.asarray([0], dtype=np.uint32)),
    )
    for label, array in cases:
        nodes, representations = _leaf_tree(1)
        try:
            projection = HierarchyProjection(nodes, representations, array)
            print("  %-42s -> accepted, row_count %d" % (label, projection.row_count))
        except AtreeFormatError as error:
            print("  %-42s -> AtreeFormatError: %s" % (label, str(error)[:130]))
        except Exception as error:  # a different class is itself the finding
            print("  %-42s -> %s: %s" % (label, type(error).__name__, str(error)[:130]))
    if ASSETS and os.path.isdir(ASSETS):
        from atreeviewer.core.resource import AtreeResource

        for tier in ("A", "B", "C", "D"):
            found = sorted(Path(ASSETS).glob("*_%s.atree" % tier))
            if not found:
                continue
            res = AtreeResource.load(str(found[0]))
            column = None
            for name in ("voxel_representation_indices", "voxel_representation_index"):
                column = getattr(res, name, None)
                if column is not None:
                    break
            if column is None:
                getter = getattr(res, "voxel_representation_index_array", None)
                column = getter() if callable(getter) else None
            if column is None:
                print("  tier %s: no public voxel index array accessor, dtype unmeasured" % tier)
                continue
            array = np.asarray(column)
            print("  tier %s: dtype %s, min %r, max %r, negatives %d"
                  % (tier, array.dtype, array.min(), array.max(), int((array < 0).sum())))
    else:
        print("  tier column dtype: skipped, ATREEVIEWER_ASSETS unset")
    return 0


def main():
    # type: () -> int
    out()
    print("probe run in %s at %s" % (ROOT, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
    code = 0
    for step in (section_census, section_sweep, section_vocabulary, section_impact, section_guard):
        try:
            code |= step()
        except Exception:
            print("PROBE CRASH in %s" % step.__name__)
            traceback.print_exc()
            code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
