"""Round-6 string authority audit for atreeviewer/core/model.py.

Not a deliverable; it is the evidence behind the inventory the freeze gate needs. Three sections:

1. STATIC: every string model.py can hand to a reader -- the two label templates, the raise
   messages (with their argument arity), the two runtime-built refusal sentences of
   ``ladder_row_error``, and the four module vocab constants.
2. DYNAMIC: what those templates actually produce on the four shipped bakes -- the observed
   shapes against an exact regex, the number ranges, the byte lengths, uniqueness, and whether
   ``LOD 0`` really is the finest level.
3. COUNTER-EVIDENCE: the checks that would have to fail before "LOD 0 = finest" stopped being
   true of the text, i.e. does the label get its meaning from the number it prints or from the
   order the container happened to store.
"""

from __future__ import annotations

import ast
import os
import re
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

MODEL = ROOT / "atreeviewer" / "core" / "model.py"
ASSETS = Path(os.environ.get("ATREEVIEWER_ASSETS", str(ROOT.parent / "assets" / "yoshino_cherry_01")))

VOXEL_TEXT = re.compile(r"^node \d+ voxel LOD \d+ \(\d+\.\d{4}\)$")
MESH_TEXT = re.compile(r"^node \d+ mesh \(\d+ tris\)$")
NUMBER = re.compile(r"voxel LOD (\d+) \(")


def head(title):
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def flatten(node):
    """One comparable template for a string expression, plus its %-argument count."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        base, _arity = flatten(node.left)
        if base is None:
            return None, None
        right = node.right
        arity = len(right.elts) if isinstance(right, ast.Tuple) else 1
        return base, arity
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values), 0
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, 0
    return None, None


def index_of_defs(tree):
    funcs, classes = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[node.lineno] = node.name
        elif isinstance(node, ast.ClassDef):
            classes[node.lineno] = node.name
    return funcs, classes


def owner_of(lineno, funcs, classes):
    fn = cls = "-"
    for ln in sorted(funcs):
        if ln <= lineno:
            fn = funcs[ln]
    for ln in sorted(classes):
        if ln <= lineno:
            cls = classes[ln]
    return cls, fn


def section_static():
    head("1. STATIC inventory of every string model.py can emit")
    tree = ast.parse(MODEL.read_text(encoding="utf-8"))
    funcs, classes = index_of_defs(tree)

    print("\n-- module vocab constants (these words reach the CLI envelope, pick and the UI) --")
    for n in tree.body:
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            names = [t.id for t in n.targets if isinstance(t, ast.Name)]
            print("  :%-5d %-16s = %r" % (n.lineno, "/".join(names), n.value.value))

    print("\n-- label producers: the only user-visible content model.py builds --")
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef) and n.name.endswith("_label"):
            for b in n.body:
                if isinstance(b, ast.Return):
                    tpl, arity = flatten(b.value)
                    print("  :%-5d %-12s arity %d -> %r" % (b.lineno, n.name, arity, tpl))

    print("\n-- ladder_row_error: refusal prose built at runtime, raised as TypeError --")
    holder = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "ladder_row_error")
    body = holder.body[1:] if (holder.body and isinstance(holder.body[0], ast.Expr)
                               and isinstance(holder.body[0].value, ast.Constant)) else holder.body
    for b in ast.walk(ast.Module(body=body, type_ignores=[])):
        if isinstance(b, ast.Constant) and isinstance(b.value, str) and len(b.value) > 20:
            print("  :%-5d %r" % (b.lineno, " ".join(b.value.split())[:210]))

    print("\n-- raise sites --")
    rows, seen = [], {}
    for n in ast.walk(tree):
        if not isinstance(n, ast.Raise) or n.exc is None:
            continue
        exc = n.exc
        kind = exc.func.id if isinstance(exc, ast.Call) and isinstance(exc.func, ast.Name) else "?"
        arg = exc.args[0] if isinstance(exc, ast.Call) and exc.args else exc
        tpl, arity = flatten(arg)
        if tpl is None:
            tpl = "<passed through: %s>" % ast.unparse(arg)[:60]
            arity = -1
        cls, fn = owner_of(n.lineno, funcs, classes)
        key = " ".join(tpl.split())
        rows.append((n.lineno, kind, cls, fn, key, arity))
        seen.setdefault(key, []).append(n.lineno)
    for lineno, kind, cls, fn, tpl, arity in sorted(rows):
        shared = "" if len(seen[tpl]) == 1 else "  (also at %s)" % ", ".join(
            str(x) for x in seen[tpl] if x != lineno)
        print("  :%-5d %-18s %s.%s  args %d%s" % (lineno, kind, cls, fn, arity, shared))
        print("        %r" % (tpl,))
    print("\n  raise sites: %d, distinct templates: %d, reused: %s" % (
        len(rows), len(seen), {k[:40]: v for k, v in seen.items() if len(v) > 1}))

    print("\n-- anything else that could be text --")
    others = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("format", "join"):
            others.append(n.lineno)
        if isinstance(n, ast.Return) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            others.append(n.lineno)
    print("  .format/.join/return-of-literal nodes: %s" % (sorted(others) or "none"))
    fstrings = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.JoinedStr)]
    print("  f-strings: %s" % (fstrings or "none"))


def section_dynamic():
    head("2. DYNAMIC: the labels the four shipped bakes really produce")
    from atreeviewer.core.resource import AtreeResource
    from atreeviewer.core.model import KIND_MESH, mesh_label, voxel_label

    grand = {"voxel": 0, "mesh": 0, "regex misses": 0, "tie tail": 0, "lod0 not min": 0,
             "decreasing": 0, "error 0.0": 0, "0.0000": 0}
    for tier in ("A", "B", "C", "D"):
        path = sorted(ASSETS.glob("*_%s.atree" % tier))[0]
        res = AtreeResource.load(str(path))
        st = dict(lodmax=0, lodmin=1 << 30, maxlen=0, nodes=0, vox=0, mesh=0, miss=0,
                  tie=0, bad0=0, dec=0, zero=0, zero4=0, dup=0)
        per_lod = {}
        error_texts = set()
        labels = []
        for node in range(int(res.node_count())):
            st["nodes"] += 1
            errors = []
            for rep in res.representations(node):
                text = rep.label
                labels.append(text)
                st["maxlen"] = max(st["maxlen"], len(text))
                if rep.kind == KIND_MESH:
                    st["mesh"] += 1
                    if not MESH_TEXT.match(text):
                        st["miss"] += 1
                    continue
                st["vox"] += 1
                if not VOXEL_TEXT.match(text):
                    st["miss"] += 1
                n = int(NUMBER.search(text).group(1))
                per_lod[n] = per_lod.get(n, 0) + 1
                error_texts.add(text[text.index("("):])
                st["lodmax"] = max(st["lodmax"], n)
                st["lodmin"] = min(st["lodmin"], n)
                err = float(rep.lod_error)
                if err == 0.0:
                    st["zero"] += 1
                if "%.4f" % err == "0.0000":
                    st["zero4"] += 1
                errors.append((n, err))
            if len(errors) >= 2:
                errors.sort()
                series = [e for _n, e in errors]
                if any(a > b for a, b in zip(series, series[1:])):
                    st["dec"] += 1
                if errors[0][1] != min(series):
                    st["bad0"] += 1
                top = max(series)
                if series.count(top) > 1:
                    st["tie"] += 1
        st["dup"] = len(labels) - len(set(labels))
        for key in ("vox", "mesh", "miss", "tie", "bad0", "dec", "zero", "zero4"):
            grand[key] = grand.get(key, 0) + st[key]
        print("\n  tier %s (%s)" % (tier, path.name))
        print("      rows printed per LOD number: %s" % (
            " ".join("%d:%d" % (n, per_lod[n]) for n in sorted(per_lod)),))
        print("      distinct error texts in this asset: %d; widest: %r" % (
            len(error_texts), max(error_texts, key=len) if error_texts else "-"))
        print("      nodes %d | voxel rows %d | mesh rows %d" % (st["nodes"], st["vox"], st["mesh"]))
        print("      LOD numbers printed: %d..%d | longest label %d bytes" % (
            st["lodmin"], st["lodmax"], st["maxlen"]))
        print("      labels that miss the frozen regex: %d" % st["miss"])
        print("      labels duplicated inside the asset: %d" % st["dup"])
        print("      ladders whose LOD 0 row is not the least error: %d" % st["bad0"])
        print("      ladders whose errors fall as the LOD number rises: %d" % st["dec"])
        print("      ties at the coarse end: %d | voxel rows with error exactly 0.0: %d"
              " | rows that round to (0.0000): %d" % (st["tie"], st["zero"], st["zero4"]))
    print("\n  across the four tiers: voxel rows %d, mesh rows %d, labels missing the frozen regex %d"
          ", ties %d, ladders contrary to LOD0=finest %d" % (
              grand["vox"], grand["mesh"], grand["miss"], grand["tie"], grand["bad0"]))
    print("  helper sanity: voxel_label(3, 0, 0.5) = %r ; mesh_label(3, 12) = %r" % (
        voxel_label(3, 0, 0.5), mesh_label(3, 12)))
    print("  a 10-level ladder would print: %r (the number is not width-limited anywhere)" % (
        voxel_label(3, 10, 0.5),))
    print("  an error of 1e7 would print:  %r" % (voxel_label(3, 0, 1e7),))


def section_counter():
    head("3. COUNTER-EVIDENCE: where the label's meaning actually comes from")
    from atreeviewer.core.resource import AtreeResource

    print("  the number is enumerate() over the stored span (model.py:714), so the text carries")
    print("  no independent claim about the error; it is right only while stored order is fine->coarse.")
    for rel, needle in (("atreeviewer/core/container.py", "is not stored fine to coarse"),
                        ("atreeviewer/cli/_fallback.py", "is not stored fine to coarse"),
                        ("atreeviewer/core/model.py", "voxel range")):
        text = (ROOT / rel).read_text(encoding="utf-8")
        print("      %-30s refuses with %r: %s" % (rel, needle, needle in text))

    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "synth_assets", str(ROOT / "tests" / "fixtures" / "synth_assets.py"))
    sa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sa)
    out = ROOT / "cache" / "selftest" / "synth"
    out.mkdir(parents=True, exist_ok=True)
    for end in ("both", "fine"):
        path = out / ("rd6_tie_%s.atree" % end)
        manifest = sa.write_tie_asset(str(path), end=end, swap=False)
        res = AtreeResource.load(str(path))
        leaf = int(manifest["tie_case"]["leaf_node"])
        print("\n  tie control (%s), node %d:" % (end, leaf))
        for rep in res.representations(leaf):
            print("      %-34s lod_error=%r kind=%s" % (rep.label, float(rep.lod_error), rep.kind))
        print("      -> two rows of one ladder print identical error text; only the LOD number")
        print("         separates them, so the number is load-bearing for identity, not decoration.")

    print("\n  independent producers of the same frozen sentence in the tree:")
    for rel, needle in (("atreeviewer/core/model.py", '"node %d voxel LOD %d (%.4f)"'),
                        ("atreeviewer/cli/_fallback.py", '"node %d voxel LOD %d (%.4f)"'),
                        ("atreeviewer/ui/facade.py", "voxel LOD {1} ({2:.4f})")):
        text = (ROOT / rel).read_text(encoding="utf-8")
        line = next((i + 1 for i, l in enumerate(text.splitlines()) if needle in l), None)
        print("      %-30s :%s" % (rel, line))


def main():
    for step in (section_static, section_dynamic, section_counter):
        try:
            step()
        except Exception:
            print("PROBE CRASH in %s" % step.__name__)
            traceback.print_exc()
    return 0


if __name__ == "__main__":
    sys.exit(main())
