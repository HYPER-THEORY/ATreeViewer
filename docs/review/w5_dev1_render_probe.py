"""Round-6: can every outward message model.py builds actually be built?

Not a deliverable. A refusal whose template and arguments disagree turns into a ``TypeError``
inside the error path, i.e. the reader loses the sentence that was supposed to explain the
corrupt file. This walks the same AST, extracts each raise template with its %-specs and its
argument count, renders it with type-correct stand-ins, and prints the byte length plus whether
the rendered line survives ``single_line_ascii`` (no newline, ASCII only) -- the property the CLI
envelope needs.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

MODEL = ROOT / "atreeviewer" / "core" / "model.py"
SPEC = re.compile(r"%[-+ #0]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa%]")
SAMPLE = {"d": 7, "i": 7, "u": 7, "o": 7, "x": 7, "X": 7, "e": 1.5, "E": 1.5, "f": 1.5,
          "g": 1.5, "G": 1.5, "c": "a", "r": "x", "s": "x", "a": "x"}


def specs(template):
    return [m.group(0) for m in SPEC.finditer(template) if m.group(0) != "%%"]


def render(template, arity):
    names = [s[-1] for s in specs(template)]
    if len(names) != arity:
        return None, "arity: template wants %d, call passes %d" % (len(names), arity)
    try:
        return template % tuple(SAMPLE[n] for n in names), None
    except Exception as exc:
        return None, "%s: %s" % (type(exc).__name__, exc)


def main():
    tree = ast.parse(MODEL.read_text(encoding="utf-8"))
    rows = []
    holder = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "ladder_row_error")
    body = holder.body[1:] if (holder.body and isinstance(holder.body[0], ast.Expr)
                               and isinstance(holder.body[0].value, ast.Constant)) else holder.body
    for n in ast.walk(tree):
        if isinstance(n, ast.Raise) and n.exc is not None and isinstance(n.exc, ast.Call) and n.exc.args:
            arg = n.exc.args[0]
            if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Mod) and isinstance(arg.left, ast.Constant):
                rows.append((n.lineno, "raise", arg.left.value,
                             len(arg.right.elts) if isinstance(arg.right, ast.Tuple) else 1))
    for n in ast.walk(ast.Module(body=body, type_ignores=[])):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) > 20:
            rows.append((n.lineno, "ladder_row_error", n.value, 3 if "ladder is %s" in n.value else 1))
    broken = 0
    for lineno, where, template, arity in sorted(set(rows)):
        text, problem = render(template, arity)
        flag = ""
        if problem:
            flag = "  BROKEN  %s" % problem
            broken += 1
        elif text is not None and ("\n" in text or any(ord(c) > 127 for c in text)):
            flag = "  NOT SINGLE LINE ASCII"
            broken += 1
        print("  :%-5d %-16s len %3d%s" % (lineno, where, len(text or ""), flag))
        if text:
            print("        %s" % text[:160])
    print("\ntemplates checked: %d, broken: %d" % (len(rows), broken))
    return 0


if __name__ == "__main__":
    sys.exit(main())
