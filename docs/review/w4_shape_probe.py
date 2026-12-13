"""Round-6 / S4-R1 task 3: does ``tools/_rename.py`` still exempt a camelCase retired noun?

Two modes.

``repo``  -- classify every ``keep:upstream-name`` row of the current tree into the two
             ways the classifier can reach that disposition: a literal member of
             ``UPSTREAM_NAMES``, or the shape rule in ``is_upstream()`` (a run that carries a
             retired term, contains ``[a-z][A-Z]`` and has no underscore).  The second group
             is the bypass reviewer2 reported in round 5; this prints it file by file.

``plant`` -- write one retired-noun spelling per line into a throwaway git repo outside the
             tree and run the real gate on it.  One token per line is what makes the answer
             unambiguous: several tokens on one line share that line's disposition.

The tool is imported, not shelled out to, and it is always the copy in *this* tree, so the
answer cannot come from a stale sibling.  Read-only: nothing under the repository is written.

usage:
  py docs/review/w4_shape_probe.py repo
  py docs/review/w4_shape_probe.py plant "<empty temp dir>"
"""
from __future__ import annotations

import collections
import importlib.util
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLANT = '''from __future__ import annotations

a = 1  # comment names meshPartId
b = meshPartId
c = mesh_part_id
d = partIndex
e = tiedParts
f = partId
g = PartId
h = CLUSTER_STRIDE
i = part_rows
j = maxClusterBricks
k = part
l = clusterOrder
'''


def load():
    spec = importlib.util.spec_from_file_location(
        "_rename_shape_probe", os.path.join(ROOT, "tools", "_rename.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def repo(mod):
    hits, degraded = mod.scan_repository(ROOT)
    literal = collections.Counter()
    shape = collections.Counter()
    files = collections.Counter()
    rows = []
    for h in hits:
        if h.kind != mod.KIND_UPSTREAM:
            continue
        if h.run in mod.UPSTREAM_NAMES:
            literal[h.run] += 1
        else:
            shape[h.run] += 1
            files[h.path] += 1
            rows.append(h)
    print("hits total %d, degraded %d" % (len(hits), len(degraded)))
    print("keep:upstream-name rows: literal=%d shape-rule=%d"
          % (sum(literal.values()), sum(shape.values())))
    for tok, n in shape.most_common():
        print("  shape token %-22s %d  is_upstream=%s" % (tok, n, mod.is_upstream(tok)))
    print("shape rows by file:")
    for f, n in files.most_common():
        print("  %-52s %d" % (f, n))
    lines = {}
    for h in rows:
        if h.path not in lines:
            with open(os.path.join(ROOT, h.path), "rb") as fh:
                lines[h.path] = fh.read().decode("utf-8", "replace").splitlines()
    print("shape rows in code or tests (the ones that would hide new residue):")
    hits_code = 0
    for h in rows:
        if not h.path.replace("\\", "/").startswith(("atreeviewer/", "tests/", "tools/")):
            continue
        hits_code += 1
        src = lines[h.path][h.line - 1].strip() if h.line - 1 < len(lines[h.path]) else ""
        print("  %s:%d run=%s | %s" % (h.path, h.line, h.run, src[:110]))
    print("shape rows inside product/test code: %d" % hits_code)


def plant(mod, target):
    os.makedirs(target, exist_ok=True)
    with open(os.path.join(target, "probe.py"), "w", encoding="utf-8") as fh:
        fh.write(PLANT)
    pkg = os.path.join(target, "src", "core")
    os.makedirs(pkg, exist_ok=True)
    with open(os.path.join(pkg, "widget.py"), "w", encoding="utf-8") as fh:
        fh.write(
            "from __future__ import annotations\n"
            "\n"
            "\n"
            "def pick_ladder(meshPartId, rows):\n"
            '    """Reader for a ladder keyed by meshPartId."""\n'
            "    out = []\n"
            "    for row in rows:\n"
            '        if row.get("meshPartId") == meshPartId:\n'
            "            out.append(row)\n"
            "    return out\n"
            "\n"
            "\n"
            "def pick_ladder_snake(mesh_part_id, rows):\n"
            "    out = []\n"
            "    for row in rows:\n"
            '        if row.get("mesh_part_id") == mesh_part_id:\n'
            "            out.append(row)\n"
            "    return out\n"
        )
    subprocess.run(["git", "init", "-q", target], check=True)
    subprocess.run(["git", "-C", target, "add", "-A"], check=True)
    tool = os.path.join(ROOT, "tools", "_rename.py")
    print("$ py tools/_rename.py --root %s --all" % target)
    out = subprocess.run(
        [sys.executable, tool, "--root", target, "--all"],
        capture_output=True, text=True,
    )
    for line in (out.stdout or "").splitlines():
        if re.search(r"(probe\.py|widget\.py):\d+:", line):
            print("  " + line.strip())
    print("$ py tools/_rename.py --root %s --gate  (exit code reported below)" % target)
    gate = subprocess.run(
        [sys.executable, tool, "--root", target, "--gate"],
        capture_output=True, text=True,
    )
    print("  gate exit=%d" % gate.returncode)
    for line in (gate.stdout or "").splitlines():
        if "needing an action" in line or "exempt" in line or "residue " in line:
            print("  " + line.strip())


def main(argv):
    mod = load()
    mode = argv[0] if argv else "repo"
    if mode == "plant":
        if len(argv) < 2:
            raise SystemExit("plant mode needs a target directory")
        plant(mod, argv[1])
    else:
        repo(mod)


if __name__ == "__main__":
    main(sys.argv[1:])
