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

The rename ruling is the reason this module owns a *reader* at all. A reply line is the
one session document the product can be handed back -- a captured transcript, a replay
under :func:`parse_envelope` -- so :func:`strict_loads` refuses a reply that still
spells a field with a retired word, on the same door that already refuses ``NaN``. The
old name is never accepted with a new meaning attached: it is named, answered with the
word that replaced it, and rejected. The same direction is given to a caller who types an
old noun where a verb belongs, through :func:`unknown_command_note`. See
:data:`RETIRED_WIRE_KEYS`.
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
    ("pick", "[<slot>|slot:<slot>|rep:<id>|<label>] | <node> <the same>", "choose the representation drawn: a lone argument is the representation of the selected node and a leading node picks on that node; a bare number is a slot, which is that node's position in the representations reply, and it reads as a representation id only when no slot of the node reaches it; slot:<n> and rep:<id> state which of the two channels is meant, and a row handed back from representations whose slot and id name different rows is refused rather than resolved against whichever is checked first; an exact label, or a kind naming exactly one row, resolves before either number; no argument restores that node's default"),
    ("channel", "[name]", "read or set the visualization channel"),
    ("vertex_color", "<raw|semantic>", "how the vertex color channel is interpreted"),
    ("voxel_backend", "<hardware|compute>", "how voxel representations are drawn"),
    ("voxel_granularity", "<voxel|voxel_brick>", "what a drawn voxel box stands for: one cell or one stored brick"),
    ("debug", "<layer|all|none> [on|off]", "toggle a debug overlay layer"),
    ("highlight", "[on|off]", "tint the selected nodes' representations through geometry"),
    ("arp", "[key] [value] | reset [key|all]", "the advanced render pipeline: no argument reads the whole table, one reads a key, two set it, and reset goes back to the declared default; a set is applied before it is recorded, so a refused value leaves the table as it was"),
    ("camera", "fit|focus <x0> <y0> <z0> <x1> <y1> <z1>|orbit <dx> <dy>|pan <dx> <dy>|zoom <delta>", "drive the orbit camera; focus frames one box, which is what the outliner's camera flight steps through, and a non-finite number is refused because the orbit adds what it is given"),
    ("render", "<width> <height> [png_path]", "draw one frame offscreen and measure the pixels; answers with nothing loaded, and the frame is the background gradient"),
    ("material", "list | show <i> | models | autoload [dir] | <i> load <t3d-path> | <i> model <name> | <i> param <name> <value...> | <i> reset | <i> map <bc|normal> <path> | <i> clear_map <bc|normal> | <i> alpha_clip <value> | <i> double_sided <on|off>", "material editing: load applies a .T3D material instance to the row; autoload scans the sidecar Material folder for .T3D instances, binds each to the row it matches and reports every match, miss and tie it decided"),
    ("tab", "new <hierarchy|viewport|material|advanced_render> [title] | list | hide <index> | show <index>", "tab model"),
    ("layout", "<tabs|split_h|split_v|grid>", "dock layout mode"),
    ("stats", "", "session counters, timings and active backends"),
    ("help", "[command]", "grammar summary"),
    ("quit", "", "leave the REPL"),
)

COMMAND_NAMES = tuple(name for name, _usage, _doc in COMMANDS)

#: The tab kinds the shell can open.  ``advanced_render`` is last because ``test_static_rules.py``
#: pins this tuple against ``ui/main_window.py``'s ``TAB_KINDS`` order, and the window lists the
#: three panels it mounts at startup before the one it builds on demand.  The verb's usage string
#: above and ``README.md``'s commands table both name all four, in this order, and are pinned here.
TABS = ("hierarchy", "viewport", "material", "advanced_render")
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

#: The ``arp`` verb's key grammar, in the table's declaration order.  The owner is
#: ``atreeviewer.render.advrender.params.ARP_PARAM_NAMES`` and
#: ``tests/test_static_rules.py`` pins the two against each other; the tuple is spelled out
#: here on purpose, because the CLI has to answer ``arp`` and ``help arp`` on a machine whose
#: render layer is missing, and a grammar that disappears with an import is not a grammar.
#: Dotted spellings only: ``tokenize`` splits on whitespace, so a key is always one token and
#: the value is the rest of the line (which is what lets a colour travel as ``0.4, 0.5, 0.6``).
ARP_KEYS = (
    "enable",
    "ground.enable",
    "ground.color",
    "ground.size",
    "ground.offset",
    "ground.shadow",
    "ground.ao",
    "light.dir",
    "light.intensity",
    "light.color",
    "light.ambient",
    "light.ambient_intensity",
    "shadow.enable",
    "shadow.resolution",
    "shadow.mode",
    "shadow.samples",
    "shadow.radius",
    "shadow.bias",
    "shadow.normal_bias",
    "shadow.blocker",
    "shadow.vsm_min_variance",
    "shadow.vsm_max_variance",
    "shadow.vsm_blur",
    "shadow.extent",
    "contact.enable",
    "contact.steps",
    "contact.length",
    "contact.thickness",
    "contact.power",
    "contact.min_distance",
    "gtao.enable",
    "gtao.radius",
    "gtao.samples",
    "gtao.scale",
    "gtao.power",
    "dfao.enable",
    "dfao.resolution",
    "dfao.range",
    "dfao.steps",
    "dfao.power",
    "taa.enable",
    "taa.history",
    "taa.clamp",
    "taa.jitter",
    "smaa.threshold",
    "tone.exposure",
    "tone.operator",
    "tone.white",
    "tone.contrast",
    "vis.cells",
)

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


#: Every name a reply used to carry for the thing this build calls a representation,
#: mapped to the name it carries now.  This is NAMING.md 2.B read back off the tree, and
#: the reading was re-measured rather than trusted.  Thirteen of the fourteen names here
#: were reply keys at ``4d19774``, not the grammar's own spellings; the fourteenth is
#: ``cluster_count``, which the paragraph below says this table refuses on a rule and not a
#: recording.  The commit's ``protocol.py`` carries none of them as a key, so the side this door
#: refuses never
#: wrote them.  ``tools/_apply_naming.py`` applied 8 of the 14 as ``KEYS`` because it rewrote
#: source and reached only what appears in code; this table also refuses the six the rewriter
#: left alone: this table refuses ``builder_version``, ``cluster_bounds`` and
#: ``cluster_summary``, and it refuses ``published_cluster`` and ``voxel_cluster_indices``,
#: because the replay below saw each of those spellings as a key on a reply the old build
#: served.  A rewriter that only edits source had no reason to touch a wire name.  The refused
#: counts come off the same commit, on the two
#: key syntaxes only (``"name":`` and ``["name"]``).  This table refuses ``cluster`` for the 14
#: keys ``atreeviewer/cli/controller.py`` wrote there and the 19 it reaches with
#: ``atreeviewer/core/resource.py`` and ``atreeviewer/cli/_fallback.py``; it refuses ``part`` for
#: its 2 keys there and 3 across those three; and it refuses the ``voxel_cluster`` spelling on a
#: witness outside them, because its eight controller hits are the
#: ``voxel_clusters`` and ``voxel_cluster_indices`` spellings, which this table refuses under
#: their own names, while its one real reply-key witness is the channel row at
#: ``atreeviewer/render/channels.py:627``.
#: A ``None`` value is a key the rename deleted rather than moved: the value it carried has no
#: column in a format 5 container (B07, B14) or no field in the fixed header (B15), whose size
#: and per field offsets are dev6's single source (``atreeviewer.core.container.HEADER_SIZE``
#: and the derived ``HEADER_FIELD_OFFSETS``, cross-checked against ``DOCUMENTED_OFFSETS`` at
#: import), so no reply in this build can answer it.  This module carries no offset of its
#: own: it is the wire grammar, and a byte count written here would be a second table
#: nobody checks against the first.
#:
#: Thirteen of the fourteen have been seen on a real reply stream: replaying the
#: ``bf5df80^`` build over the commands its own ``help`` reply serves -- on the four archived
#: format 3 assets and on that build's synthetic fixture, 115 lines of which 105 are successful
#: replies -- through :func:`strict_loads` refused 51 and named 13 distinct retired keys, with no
#: line that carries a retired key accepted and no clean line refused.  Four commands carry the
#: thirteen, and the door refuses their keys: ``load``, ``info``, ``describe`` and ``channel``.  A
#: command list written against the *new* grammar earns ``unknown command`` replies instead and
#: reaches only 8 of the thirteen.
#: ``cluster_count`` is that exception, and this table refuses it on a rule rather than a
#: recording: the ``4d19774`` ``atreeviewer/core/resource.py`` and its fallback reader both
#: defined a ``cluster_count`` method, so this door refuses a key no reply ever carried.  The
#: number that method returned went out under two names instead, and this table refuses both:
#: it refuses ``clusters`` and ``mesh_clusters`` as the keys the old reply really carried.
#:
#: Only names that could actually be *keys* of a reply belong here, so this door refuses no
#: other old spelling.  It refuses neither ``part_index`` nor ``mesh_cluster_index``: those
#: are dtype field reads inside the controller (3 hits at ``4d19774``).  It refuses no
#: accessor either, and it refuses ``node_mesh_cluster`` because the resource exposed that
#: one as an accessor rather than as a key the wire carried.  Refusing any of the three
#: would claim a migration that does not exist.  The
#: bundle keys B28 are another door's business: this table refuses neither ``rep_cluster``,
#: ``clusters_own`` nor ``chosen_cluster``, and it refuses no ``cluster_space`` here either,
#: because B28 crosses the controller-to-UI seam rather than the wire and
#: :mod:`atreeviewer.ui.facade` is the door that refuses those four names.
RETIRED_WIRE_KEYS: Dict[str, Optional[str]] = {
    "cluster": "representation_index",                  # B06
    "clusters": "representations",                       # B05, B13
    "voxel_clusters": "voxel_representations",           # B09, B13
    "mesh_clusters": "mesh_representations",             # B13
    "voxel_cluster_indices": "voxel_representation_indices",   # B05, A44
    "mesh_cluster": "mesh_representation",               # B08
    "cluster_count": "representation_count",             # NAMING 1.4 canonical register
    "cluster_summary": "representation_summary",         # B16
    "published_cluster": "published_representation",     # B16
    "voxel_cluster": "voxel_representation",             # B19
    "cluster_bounds": "representation_bounds",           # B03
    "part": None,                                        # B07
    "parts": None,                                       # B14
    "builder_version": None,                             # B15
}


class RetiredWireNameError(AssertionError):
    """A reply document names a field with a word this build retired.

    It subclasses :class:`AssertionError` on purpose.  Every other refusal this module
    raises on a reply line -- :func:`refuse_constant` for ``NaN``, every shape check in
    :func:`parse_envelope` -- is an ``AssertionError``, so a caller that holds the reply
    door keeps holding it, while a caller that cares *why* the line was refused can name
    this type and read the old and new spellings out of the message.
    """


def retired_key_note(key: str) -> str:
    """The one sentence that refuses a retired reply name and says what replaced it.

    Kept apart from the raise so the protocol, the tests and any caller that wants to
    quote the rule all say it the same way.
    """
    current = RETIRED_WIRE_KEYS.get(key)
    if current is None:
        return (
            "a reply may not carry the retired key '%s'; the column or header field that "
            "answered it is gone from the format this build reads, so no reply in this build "
            "carries that value under any name" % key
        )
    return (
        "a reply may not carry the retired key '%s'; this build names it '%s' and reads "
        "no other spelling" % (key, current)
    )


def refuse_retired_key(pairs: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
    """``json.loads`` hook that rejects a session document written before the rename.

    ``dict(pairs)`` is what the default hook does, so an accepted document is unchanged:
    the door adds a refusal, not a translation.  Rewriting an old key into a new one here
    would be the alias NAMING.md 5 rule 7 forbids, and it would let a stale transcript
    read as an answer from the running build.
    """
    for key, _value in pairs:
        if key in RETIRED_WIRE_KEYS:
            raise RetiredWireNameError(retired_key_note(key))
    return dict(pairs)


class CommandError(Exception):
    """Raised for a malformed command line; reported through err, never a crash."""


#: Retired nouns a person who learned the old field names types where a verb belongs, and the
#: command line that answers the question instead.  The measured record here is re-read off
#: the commit, not assumed: the pre-rename grammar
#: (``git show 4d19774:atreeviewer/cli/protocol.py``) lists 25 command names and this build
#: answers exactly those 25 plus ``highlight``, the two older sets otherwise being equal and
#: neither intersecting the eight words this
#: table refuses -- so this is a direction, not a rename table.  It refuses a lone
#: ``cluster`` where a verb belongs, and it refuses to leave the caller with only "unknown
#: command" after a reading that used to look like "the rows of node 1".  Naming the verb is
#: the half of a refusal the rename ruling is supposed to carry.
RETIRED_COMMAND_WORDS: Dict[str, Optional[str]] = {
    "cluster": "representations <node>",
    "clusters": "representations <node>",
    "mesh_cluster": "describe <node> <representation>",
    "voxel_cluster": "representations <node>",
    "voxel_clusters": "representations <node>",
    "cluster_bounds": "debug representation_bounds on",
    "part": None,
    "parts": None,
}


def unknown_command_note(name: str) -> str:
    """Refuse a word that is not a verb in this grammar, and say what is.

    A name in :data:`RETIRED_COMMAND_WORDS` gets the retired spelling, its current field name and
    the verb that reads it.  Anything else gets the plain sentence: pointing a typo at a verb the
    caller never meant would send the reader somewhere arbitrary, which is worse than saying the
    word is unknown.
    """
    if name not in RETIRED_COMMAND_WORDS:
        return "unknown command '%s'" % name
    retired = retired_key_note(name)
    replacement = RETIRED_COMMAND_WORDS[name]
    if replacement is None:
        return ("unknown command '%s'; %s, and no verb answers it either: 'nodes' lists what the "
                "tree holds" % (name, retired))
    return "unknown command '%s'; %s, and the verb that reads it is '%s'" % (
        name, retired, replacement)


#: The three boundaries of the :data:`COMMANDS` ``pick`` row, and the sentence each one answers.
#: ``atreeviewer.cli.controller`` owns those sentences (rulings 10.83 and the two-channel door
#: :func:`atreeviewer.cli.controller._explicit_reference` reached with ``c7add9a``); this table
#: exists so the *grammar* file states, in the words a caller hears, what its own line promises,
#: and so a change to one of the three can be caught by re-asking the session rather than by
#: reading a diff.  It is not a second authority: nothing in the product builds a refusal from it,
#: and :func:`pick_grammar_replay` below compares it against what a live session says.
#:
#: The literals are a measured capture, not a paraphrase: tier C of the shipped asset set
#: (``Tree_Yoshino_Cherry_01_C.atree``, 637 representations, node 8 whose ladder is slots 0..6
#: carrying ids ``1 2 3 4 5 6 0``), so id 1 and slot 1 are two rows and the conflict case is
#: reachable without inventing a shape.  Each ``fragment`` is the tail of the sentence, because the
#: head names the node and the door, and a ruling may reword that head without changing which
#: boundary refuses what.
PICK_GRAMMAR_REPLAY: Tuple[Tuple[str, Any, str], ...] = (
    # The id channel, asked past the end of the table: the reply states the asset's own count and
    # the inclusive range, so the caller learns the bound and not merely the refusal.
    ("rep_past_the_table", "rep:9999",
     "names representation 9999, the loaded asset has 637 of them (0..636)"),
    # The absent marker is not a row.  A structured array reads -1 as the last row of the table,
    # which is the whole reason the door refuses the number instead of clamping it.
    ("rep_absent_marker", "rep:-1",
     "-1 is the absent marker, not a row of the table"),
    # Both channels stated, disagreeing.  Only reachable through a mapping (the row
    # ``representations`` hands out), never from the command line, so the ref is the dict.
    ("slot_and_id_disagree", {"index": 1, "representation_index": 1},
     "states slot 1 and representation 1, which are two different rows"),
)


def pick_grammar_replay(session: Any, node: int = 8) -> List[Tuple[str, str, bool]]:
    """Ask ``session`` each :data:`PICK_GRAMMAR_REPLAY` question and report what it answered.

    ``session`` is anything with ``choose(node, ref)`` -- the controller's
    :class:`~atreeviewer.cli.controller.HeadlessController`, or a bridge over it -- because the
    sentences belong to that door and this module must not rehearse them from its own copy.  Returns
    ``(name, answer, refused)`` in table order; a caller that wants the pin asserts ``refused`` and
    that the table's ``fragment`` is in ``answer``.  No import of the controller happens here, so the
    CLI stays loadable on a machine with no render or model layer, which is the same constraint
    :data:`CHANNELS` documents.
    """
    out: List[Tuple[str, str, bool]] = []
    for name, ref, _fragment in PICK_GRAMMAR_REPLAY:
        try:
            result = session.choose(int(node), ref)
        except Exception as exc:  # the refusal is the answer being looked for
            out.append((name, "%s" % exc, True))
            continue
        out.append((name, "%s" % (result.get("representation_index") if isinstance(result, dict)
                                  else result), False))
    return out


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
            raise CommandError(unknown_command_note(name))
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
    """Decode one reply line the way a strict reader would.

    Two refusals ride this one door: the two number names JSON never defined
    (:func:`refuse_constant`) and every field name this build retired
    (:func:`refuse_retired_key`).  A saved session or a transcript from an older build is
    therefore a refusal that names the key it stumbled on, not a reply that quietly reads
    as an answer with a retired field behind a new one.
    """
    return json.loads(line, parse_constant=refuse_constant,
                      object_pairs_hook=refuse_retired_key)


def parse_envelope(line: str) -> Dict[str, Any]:
    """Decode and validate one reply line; used by the test harness.

    The retired-name refusal runs inside :func:`strict_loads`, so it fires before a single
    envelope key is looked at: a document that spells its fields with retired words is not
    a malformed reply to be diagnosed field by field, it is a reply from a build this
    protocol no longer talks to.
    """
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
        return unknown_command_note(name)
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
