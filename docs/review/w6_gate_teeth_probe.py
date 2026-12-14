"""Run the round-6 teeth demonstration for real, from the text of its own report.

``docs/review/w6_gate_teeth.md`` carries the plant sources in fenced blocks whose info string is
``plant:<axis> <target path>``. This driver reads them out of that document, writes them into the
scanned scope, runs ``tools/_rename.py`` between every state, and deletes them again. The point of
reading the plants out of the report instead of keeping them here is that the document and the
demonstration cannot drift apart: what section 4 of the report says was planted is literally what
gets planted.

Expected exit codes are asserted, not just printed, so a gate that stopped biting turns this driver
red even if nobody reads the transcript.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DOC = os.path.join(HERE, "w6_gate_teeth.md")
TOOL = os.path.join(ROOT, "tools", "_rename.py")
BLOCK = re.compile(r"^```plant:(\w+) (\S+)\s*\n(.*?)^```", re.M | re.S)

# The one in-place edit is a shipped refusal sentence in a file dev1/dev3 own; it is restored from
# the bytes this process read, and the digest is printed on both sides.
COPY_HOST = os.path.join(ROOT, "atreeviewer", "cli", "controller.py")
OLD_COPY = '"%s is not available: %s has no %s (owner %s)"'
NEW_COPY = '"%s is not available: %s has not %s (owner %s)"'

KEYS = ("gate:", "verdict:", "residue ", "retained technical names", "sites (", "entry ",
        "outward copy", "actionable", "selfcheck ok", "dispatch", "frozen:", "now:",
        "drifted", "no outward", "string(s) no file")


def plants():
    """``{axis: (target path, text)}`` read back out of the report."""
    with open(DOC, "r", encoding="utf-8", newline="") as handle:
        body = handle.read()
    return dict((axis, (target, text)) for axis, target, text in BLOCK.findall(body))


def run(*args):
    proc = subprocess.run([sys.executable, TOOL] + list(args), cwd=ROOT,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          encoding="utf-8")
    return proc.returncode, proc.stdout


def check(args, want, note=""):
    code, out = run(*args)
    picked = [line for line in out.splitlines() if any(key in line for key in KEYS)]
    print("$ py tools/_rename.py %s   -> exit %d (want %d)%s"
          % (" ".join(args), code, want, note))
    for line in picked[-8:]:
        print("    " + line.strip())
    ok = code == want
    if not ok:
        print("    !! unexpected exit code")
    return ok, out


def dispositions(rel_path, limit=12):
    """The file:line:disposition block, which is the part that names the names."""
    code, out = run("--only", rel_path, "--all")
    lines = out.splitlines()
    start = lines.index("file:line:disposition") + 1 if "file:line:disposition" in lines else 0
    print("$ py tools/_rename.py --only %s --all   -> exit %d" % (rel_path, code))
    for line in lines[start:start + limit]:
        print("    " + line.strip())


def digest(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()[:16]


def main():
    set_axis = plants()
    for axis in ("vocab", "copy", "policy"):
        if axis not in set_axis:
            print("no plant:block for %s in %s" % (axis, DOC))
            return 2
    vocab_path = os.path.join(ROOT, set_axis["vocab"][0].replace("/", os.sep))
    policy_path = os.path.join(ROOT, set_axis["policy"][0].replace("/", os.sep))
    results = []
    original = open(COPY_HOST, "rb").read()
    before = digest(COPY_HOST)
    try:
        print("== state 0: nothing planted ==")
        results.append(check(["--selfcheck"], 0)[0])
        results.append(check(["--gate"], 0)[0])
        results.append(check(["--freeze"], 0)[0])

        print("\n== state 1a: retired vocabulary planted in a scanned product file ==")
        with open(vocab_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(set_axis["vocab"][1])
        results.append(check(["--gate"], 1)[0])
        results.append(check(["--lexicon"], 0)[0])
        dispositions(set_axis["vocab"][0])
        print("   copy axis must not move for a vocabulary plant:")
        results.append(check(["--freeze"], 0)[0])

        print("\n== state 1b: same plant plus one user-visible sentence ==")
        with open(vocab_path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(set_axis["copy"][1])
        results.append(check(["--gate"], 1)[0])
        results.append(check(["--freeze"], 1)[0])
        os.remove(vocab_path)

        print("\n== state 1c: one word of an existing refusal sentence, in place ==")
        text = original.decode("utf-8")
        if text.count(OLD_COPY) != 1:
            print("   !! the refusal literal moved (%d occurrences); host file is wrong"
                  % text.count(OLD_COPY))
            results.append(False)
        else:
            with open(COPY_HOST, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text.replace(OLD_COPY, NEW_COPY, 1))
            print("   edited atreeviewer/cli/controller.py:176")
            results.append(check(["--freeze"], 1)[0])
            results.append(check(["--gate"], 1)[0])
            with open(COPY_HOST, "wb") as handle:
                handle.write(original)
            print("   restored: digest %s -> %s, identical: %s"
                  % (before, digest(COPY_HOST), digest(COPY_HOST) == before))

        print("\n== state 1d: rank planted in ladder context, A42 enforced ==")
        with open(policy_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(set_axis["policy"][1])
        results.append(check(["--gate"], 1)[0])
        results.append(check(["--policy"], 0)[0])
        dispositions(set_axis["policy"][0], limit=4)
        os.remove(policy_path)

        print("\n== state 2: plants removed ==")
        results.append(check(["--selfcheck"], 0)[0])
        results.append(check(["--gate"], 0)[0])
        results.append(check(["--freeze"], 0)[0])
    finally:
        for path in (vocab_path, policy_path):
            if os.path.exists(path):
                os.remove(path)
        with open(COPY_HOST, "wb") as handle:
            handle.write(original)
    status = subprocess.run(["git", "-C", ROOT, "status", "--porcelain"],
                            stdout=subprocess.PIPE, text=True).stdout.splitlines()
    print("\nplants left on disk: %s"
          % [p for p in (vocab_path, policy_path) if os.path.exists(p)])
    print("git status --porcelain after the run: %s" % (status or "clean"))
    print("every state hit its expected exit code: %s" % all(results))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
