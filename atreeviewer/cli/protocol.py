"""Command grammar and JSON reply envelope for the ATreeViewer CLI.

Owner: dev4. Contract section 6: ``python -m atreeviewer.cli --json-stdio`` reads
one command per line from stdin and writes exactly one JSON object per line to
stdout. Anything that is not part of the envelope goes to stderr.

The tokenizer accepts double quoted arguments so Windows paths and material
names with spaces survive, and an unquoted semicolon separates several commands
on one input line, which makes one shot invocations readable.

Two rules of section 6 that only ruling 10.76 puts in writing, because the code
leaked on both of them:

* A reply is **strict JSON**. ``NaN`` and ``Infinity`` are what Python's ``float``
  calls a number that has no JSON form, so :func:`envelope` serializes with
  ``allow_nan=False`` and :func:`parse_envelope` refuses those names on the way back.
  A non-finite value that reaches the envelope anyway -- from a verb this module does
  not gate, or from an asset that stored one -- comes out as a refusal naming the
  field, never as a line ``JSON.parse`` rejects.
* A number a command asks for is a **finite** number. ``float()`` spells ``nan``,
  ``inf`` and ``-inf`` out of thin air, and the orbit camera adds them to itself: an
  accepted one survives every later reply until the session is reloaded.
  :func:`finite_float` is the only door a command argument takes to a float.

The ``representations`` description carries one more rule, the one the format change
moved under it. An .atree file stores a node's voxel levels finest first (LOD0 is the
finest) and appends the mesh after every voxel row, so the list is **not** monotonic in
detail, and equal ``lod_error`` values are common on adjacent levels. Nothing in this
grammar therefore resolves a representation by which end of the list it sits on: the
bare number an argument carries is the stored row's index within that node's list, and
the coarsest and finest levels are answers the reader gives, never positions a caller
guesses at.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Contract section 6 grammar. Kept as data so help output and tests agree.
COMMANDS: Tuple[Tuple[str, str, str], ...] = (
    ("ping", "", "liveness check, returns the process time"),
    ("load", "<path>", "parse an .atree file and reset the session"),
    ("load_async", "<path>", "start a background parse, readiness is reported by info and wait"),
    ("wait", "[timeout_s]", "block until a pending async load finishes"),
    ("info", "", "container header and array table of the loaded asset"),
    ("describe", "[node] [representation]", "asset detail, node summary and representation summary"),
    ("nodes", "[limit]", "node list with children, instance and representation count"),
    ("node", "drawn | draw <node...> [subtree] | undraw <node...> [subtree] | toggle <node...> [subtree] | draw all | draw none", "the draw set: what the viewport holds is exactly this list, it starts empty, and nothing cascades"),
    ("representations", "<node>", "representations of one node, in stored order: voxel levels from LOD0 (finest), then the mesh appended after them"),
    ("select", "<node...>", "replace the selection, no argument clears it"),
    ("unselect", "<node...>", "remove nodes from the selection"),
    ("pick", "[index-or-label] | <node> <index-or-label>", "choose the representation drawn: a lone argument is the representation of the selected node, a leading node picks on that node, a number is that node's representations row first and its representation index otherwise, no argument restores that node's default"),
    ("channel", "[name]", "read or set the visualization channel"),
    ("vertex_color", "<raw|semantic>", "how the vertex color channel is interpreted"),
    ("voxel_backend", "<hardware|compute>", "how voxel representations are drawn"),
    ("voxel_granularity", "<voxel|voxel_brick>", "what a drawn voxel box stands for: one cell or one stored brick"),
    ("debug", "<layer|all|none> [on|off]", "toggle a debug overlay layer"),
    ("camera", "fit|focus <x0> <y0> <z0> <x1> <y1> <z1>|orbit <dx> <dy>|pan <dx> <dy>|zoom <delta>", "drive the orbit camera; focus frames one box, which is what the outliner's camera flight steps through, and a non-finite number is refused because the orbit adds what it is given"),
    ("render", "<width> <height> [png_path]", "draw one frame offscreen and measure the pixels; answers with nothing loaded, and the frame is the background gradient"),
    ("material", "list | show <i> | models | <i> load <t3d-path> | <i> model <name> | <i> param <name> <value...> | <i> reset | <i> map <bc|normal> <path> | <i> clear_map <bc|normal> | <i> alpha_clip <value> | <i> double_sided <on|off>", "material editing: load applies a .T3D material instance to the row"),
    ("tab", "new <hierarchy|viewport|material> [title] | list | hide <index> | show <index>", "tab model"),
    ("layout", "<tabs|split_h|split_v|grid>", "dock layout mode"),
    ("stats", "", "session counters, timings and active backends"),
    ("help", "[command]", "grammar summary"),
    ("quit", "", "leave the REPL"),
)

COMMAND_NAMES = tuple(name for name, _usage, _doc in COMMANDS)

TABS = ("hierarchy", "viewport", "material")
LAYOUTS = ("tabs", "split_h", "split_v", "grid")

#: The two representation kinds an .atree asset can carry (contract section 3).
KINDS = ("mesh", "voxel")

# Contract section 9.2: three independent toggles that the renderer must honour.
COLOR_MODES = ("raw", "semantic")
VOXEL_BACKENDS = ("hardware", "compute")
#: What one drawn voxel box stands for (contract 10.67): ``voxel`` is an occupied cell,
#: ``voxel_brick`` is one stored ``PackedBrick`` drawn at its own ``origin .. block_max``
#: range.  Mirrors ``atreeviewer.render.channels.VOXEL_GRANULARITY_NAMES``, which is where
#: the renderer reads it from.
VOXEL_GRANULARITIES = ("voxel", "voxel_brick")
#: The debug overlay layer ids the ``debug`` verb accepts.  ``representation_bounds`` is
#: NAMING B03: the layer bounds one drawn representation, and the retired spelling named the
#: storage row it used to be.  Mirrors ``atreeviewer.render.channels.debug_layers()`` and
#: ``atreeviewer.render.debug_overlay.REPRESENTATION_BOUNDS`` (contract 3.5 of NAMING.md),
#: which is where the overlay reads the key from; ``debug_layers_offered`` prefers that list
#: and this tuple is the grammar for a session with no render layer.
DEBUG_LAYERS = ("bvh_box", "lod_sphere", "representation_bounds", "mip_label", "selection_hull", "voxel_grid_hint")

#: The visualization channels, in the order the picker lists them: the vertex
#: attributes first, then what the material evaluates. Mirrors
#: ``atreeviewer.render.channels.CHANNEL_CODE`` and is pinned against it by
#: ``tests/test_cli_end_to_end.py``, because the CLI must stay importable on a
#: machine with no render layer at all.
CHANNELS = (
    "vertex_normal",
    "vertex_tangent",
    "vertex_color",
    "uv0",
    "uv1",
    "uv2",
    "uv3",
    "material_id",
    "base_color",
    "world_normal",
    "roughness",
    "metallic",
    "specular",
    "subsurface_color",
)

#: The vertex half of :data:`CHANNELS`: what the geometry attribute streams feed.
#: Stated here rather than copied into each caller so the split has one definition;
#: ``tests/test_cli_end_to_end.py`` pins that the two halves partition CHANNELS.
VERTEX_CHANNELS = (
    "vertex_normal",
    "vertex_tangent",
    "vertex_color",
    "uv0",
    "uv1",
    "uv2",
    "uv3",
    "material_id",
)

#: The material half: what the shading model evaluates. Derived, so a channel cannot
#: be added to :data:`CHANNELS` and end up in neither group.
MATERIAL_CHANNELS = tuple(name for name in CHANNELS if name not in VERTEX_CHANNELS)

#: The two channels every representation can answer, map or no map, tangent or not.
#: ``render/channels.py`` calls these unconditional; this is the same claim, and the
#: CLI's fallback for a session with no render layer is built from it.
UNCONDITIONAL_CHANNELS = ("vertex_normal", "material_id")

#: The uv set names in set order, derived so a fifth set cannot join :data:`CHANNELS`
#: and stay out of this list. Decision 11 gives all of them one formula, which is the
#: only reason a caller is ever allowed to expect two of them to agree.
UV_CHANNELS = tuple(name for name in VERTEX_CHANNELS if name.startswith("uv"))

#: The channel a session opens on (contract 9.2).
DEFAULT_CHANNEL = "vertex_normal"

ENVELOPE_KEYS = ("ok", "cmd", "data", "ms", "err")


class CommandError(Exception):
    """Raised for a malformed command line; reported through err, never a crash."""


def is_finite(value: Any) -> bool:
    """Whether one number has a form the JSON protocol is allowed to write."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number)


def finite_float(text: Any, what: str) -> float:
    """One command argument as a float, refusing what JSON cannot carry.

    ``what`` names the argument in the reply's words, so ``wait soon`` and
    ``material 0 alpha_clip inf`` each say which number they rejected.  A tail of
    numbers after an action word goes through :meth:`Command.tail_floats` instead,
    which refuses the same two failures in its own words.
    """
    try:
        number = float(text)
    except (TypeError, ValueError):
        raise CommandError("%s must be a number, got '%s'" % (what, text))
    if not math.isfinite(number):
        raise CommandError("%s must be a finite number, got '%s'" % (what, text))
    return number


#: Spelled out for the grammar, the contract and the tests: these are the words
#: ``float()`` would have accepted and the protocol does not.
NON_FINITE_SPELLINGS = ("nan", "inf", "-inf", "infinity")

#: How many offending fields one refusal names before it counts the rest.
NON_FINITE_FIELD_LIMIT = 6

#: The sentence the grammar summary ends with, and the one contract section 6 carries.
NUMBER_RULE = (
    "numbers are finite: nan, inf and -inf are refused at the argument, and every reply "
    "is strict JSON (no NaN, no Infinity)"
)


class Command(object):
    __slots__ = ("name", "args", "raw")

    def __init__(self, name: str, args: Sequence[str], raw: str) -> None:
        self.name = name
        self.args = list(args)
        self.raw = raw

    def __repr__(self) -> str:
        return "Command(%s, %r)" % (self.name, self.args)

    def int_at(self, index: int, what: str) -> int:
        try:
            return int(self.args[index])
        except (IndexError, ValueError):
            raise CommandError("%s needs an integer %s" % (self.name, what))

    def float_at(self, index: int, what: str) -> float:
        try:
            arg = self.args[index]
        except IndexError:
            raise CommandError("%s needs a number %s" % (self.name, what))
        return finite_float(arg, "%s %s" % (self.name, what))

    def tail_floats(self, start: int) -> List[float]:
        """Every argument from ``start`` on, as finite floats.

        ``camera`` takes its numbers after the action word and echoes them back in the
        same reply, so this is the one place that can say "got 'nan'" about the text the
        user actually sent.
        """
        values: List[float] = []
        for arg in self.args[start:]:
            try:
                number = float(arg)
            except ValueError:
                raise CommandError(
                    "%s arguments after the action must be numbers, got '%s'" % (self.name, arg)
                )
            if not math.isfinite(number):
                raise CommandError(
                    "%s arguments after the action must be finite, got '%s'" % (self.name, arg)
                )
            values.append(number)
        return values

    def require(self, count: int) -> None:
        if len(self.args) < count:
            raise CommandError("%s needs at least %d argument(s)" % (self.name, count))

    def rest(self, start: int) -> str:
        """Arguments from start on, joined back into one raw string."""
        return " ".join(self.args[start:])


def tokenize(text: str) -> List[str]:
    """Split one command into tokens.

    Only double quotes group, and they are literal-free: backslashes pass through
    untouched so a Windows path can be pasted without escaping. A quote character
    is not legal in the paths and labels this grammar accepts.
    """
    tokens: List[str] = []
    current: List[str] = []
    quoted = False
    started = False
    for ch in text:
        if ch == '"':
            quoted = not quoted
            started = True
            continue
        if ch.isspace() and not quoted:
            if started:
                tokens.append("".join(current))
                current = []
                started = False
            continue
        current.append(ch)
        started = True
    if quoted:
        raise CommandError("unbalanced quote in command line")
    if started:
        tokens.append("".join(current))
    return tokens


def split_lines(text: str) -> List[str]:
    """Split on unquoted semicolons so several commands fit on one input line."""
    chunks: List[str] = []
    current: List[str] = []
    quoted = False
    for ch in text:
        if ch == '"':
            quoted = not quoted
        if ch == ";" and not quoted:
            chunks.append("".join(current))
            current = []
            continue
        current.append(ch)
    chunks.append("".join(current))
    return [chunk for chunk in chunks if chunk.strip()]


def parse(text: str) -> List[Command]:
    """Parse one input line into zero or more commands."""
    commands: List[Command] = []
    for chunk in split_lines(text):
        tokens = tokenize(chunk)
        if not tokens:
            continue
        name = tokens[0]
        if name not in COMMAND_NAMES:
            raise CommandError("unknown command '%s'" % name)
        commands.append(Command(name, tokens[1:], chunk.strip()))
    return commands


def envelope(ok: bool, cmd: str, data: Optional[Dict[str, Any]] = None, ms: float = 0.0, err: str = "") -> str:
    """Serialize one reply as a single ASCII JSON line a strict reader accepts."""
    payload = {
        "ok": bool(ok),
        "cmd": cmd,
        "data": {} if data is None else data,
        "ms": round(float(ms), 4),
        "err": _ascii_line(err),
    }
    try:
        return _dumps(payload)
    except ValueError:
        return _dumps(_refuse_non_finite(payload))


def _dumps(payload: Dict[str, Any]) -> str:
    # ``allow_nan`` is the promise of section 6 in code: Python's default writes the
    # bare words NaN and Infinity, which every strict reader rejects, so a session that
    # held one of them would answer with lines its own documented consumers cannot parse.
    return json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(", ", ": "))


def _non_finite_fields(node: Any, path: str, found: List[str]) -> None:
    """Record where inside one payload a number has no JSON form."""
    if isinstance(node, dict):
        for key, value in node.items():
            _non_finite_fields(value, "%s.%s" % (path, key), found)
    elif isinstance(node, (list, tuple)):
        for index, value in enumerate(node):
            _non_finite_fields(value, "%s[%d]" % (path, index), found)
    elif isinstance(node, float) and not math.isfinite(node):
        found.append(path)


def _without_non_finite(node: Any) -> Any:
    if isinstance(node, dict):
        return dict((key, _without_non_finite(value)) for key, value in node.items())
    if isinstance(node, (list, tuple)):
        return [_without_non_finite(value) for value in node]
    if isinstance(node, float) and not math.isfinite(node):
        return None
    return node


def _refuse_non_finite(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a reply the protocol cannot carry into a refusal that says which field.

    The number is dropped to ``null`` and ``ok`` goes false, which is 10.71's rule
    applied to the envelope itself: a value that cannot be stated is reported as
    unstated, never quietly rounded into a value that can.  Dropping the number keeps
    the line parseable; naming the field keeps it from reading as an answer.
    """
    found: List[str] = []
    _non_finite_fields(payload.get("data"), "data", found)
    ms = payload.get("ms", 0.0)
    if not is_finite(ms):
        # The timing field is the envelope's other number, and it is the one this module never
        # gates: it arrives from a measured duration, so an unmeasured frame can hand it here.
        # ``null`` is what an unmeasured duration is, and a reader that needs a number says so
        # rather than reading a healed 0.0 as a fast command.
        found.append("ms")
    named = found[:NON_FINITE_FIELD_LIMIT]
    spare = "" if len(found) <= NON_FINITE_FIELD_LIMIT else ", and %d more" % (len(found) - NON_FINITE_FIELD_LIMIT)
    note = "reply carries %d number(s) JSON cannot represent: %s%s" % (len(found), ", ".join(named), spare)
    prior = payload.get("err") or ""
    return {
        "ok": False,
        "cmd": payload.get("cmd", ""),
        "data": _without_non_finite(payload.get("data")),
        "ms": _without_non_finite(ms),
        "err": _ascii_line(("%s; %s" % (prior, note)) if prior else note),
    }


def refuse_constant(name: str) -> Any:
    """``json.loads`` hook that rejects the two names JSON never defined."""
    raise AssertionError("a reply may not carry %s; the envelope holds finite numbers only" % name)


def strict_loads(line: str) -> Dict[str, Any]:
    """Decode one reply line the way a strict reader would, NaN and Infinity included."""
    return json.loads(line, parse_constant=refuse_constant)


def parse_envelope(line: str) -> Dict[str, Any]:
    """Decode and validate one reply line; used by the test harness."""
    if "\n" in line or "\r" in line:
        raise AssertionError("reply is not a single line")
    reply = strict_loads(line)
    if not isinstance(reply, dict):
        raise AssertionError("reply is not a JSON object")
    missing = [key for key in ENVELOPE_KEYS if key not in reply]
    if missing:
        raise AssertionError("reply is missing envelope keys %s" % missing)
    if not isinstance(reply["ok"], bool):
        raise AssertionError("ok must be a boolean")
    if not isinstance(reply["data"], dict):
        raise AssertionError("data must be an object")
    if not isinstance(reply["err"], str):
        raise AssertionError("err must be a string")
    if not isinstance(reply["ms"], (int, float)):
        raise AssertionError("ms must be a number")
    if reply["ok"] and reply["err"]:
        raise AssertionError("a successful reply must not carry an error string")
    if not reply["ok"] and not reply["err"]:
        raise AssertionError("a failed reply must carry an error string")
    for ch in line:
        if ord(ch) > 127:
            raise AssertionError("reply contains a non ASCII character")
    return reply


def _ascii_line(text: str) -> str:
    flat = str(text).replace("\r", " ").replace("\n", " ")
    return "".join(ch if ord(ch) < 128 else "?" for ch in flat)


def help_text(name: Optional[str] = None) -> str:
    if name:
        for cmd, usage, doc in COMMANDS:
            if cmd == name:
                return "%s %s - %s" % (cmd, usage, doc)
        return "unknown command '%s'" % name
    return "\n".join(
        ["%-15s %s" % (cmd + " " + usage, doc) for cmd, usage, doc in COMMANDS] + [NUMBER_RULE]
    )


class Timer(object):
    """Wall clock helper so every reply reports its own cost."""

    def __init__(self) -> None:
        self._start = time.perf_counter()

    def restart(self) -> None:
        self._start = time.perf_counter()

    def ms(self) -> float:
        return (time.perf_counter() - self._start) * 1000.0
