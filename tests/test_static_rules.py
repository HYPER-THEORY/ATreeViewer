"""Static rules: the 10.21 requirement matrix and the CLI ownership boundary.

Owner: dev4, contract 10.21, phase 7 tasks 1 and 4. Nothing here starts a process,
needs a GPU or reads a shipped asset, so the suite runs in every tier (``--quick``
included). It stays under a second for everything dev4 wrote; dev6's 10.113 hygiene
gate adds the two cases that build a real ``AdvancedRenderTab`` offscreen, and those
are the only reason this file appears on contract 7's Qt whitelist at all -- both
sit behind a readiness probe, so a tree that has not landed the ARP restyle skips
without loading the binding.

Two families of checks and one posture gate live in this file.

``RequirementMatrixTest`` reads the matrix *data* out of ``test_cli_end_to_end.py``
(ruling 10.21 names that file as the map's home, so the rows stay there and the
enforcement lives here), the frame ids out of ``tools/visual_acceptance.py``, and the
published table out of ``README.md``. Every row of every one of those three views has to agree
with the data, a row that cannot cite a frame carries a human reason instead of silence, which is
exactly what 10.21 asks for. ``ManualVerbTableTest`` keeps the README commands table on the mirror.

``ReadmeArpTableTest`` is the same posture pointed at one page's ARP half: every parameter row the
manual publishes is checked against ``render/advrender/params.py`` -- key, order, kind, default and
value set -- and the counts the surrounding prose states in words are read back and compared, so a
parameter that lands in the table without a row, or a row whose default the table has left behind,
fails here by name. The two command rows this wave owns (``arp``, ``tab``) are pinned to
``cli/protocol.py``'s own usage strings.

``ArpPanelHygieneTest`` is dev6's, and it is CONTRACT.md 10.113 written as assertions: a parameter
panel stacks no prose paragraph in its layout, a tooltip is at most 80 characters, no sheet rounds a
corner or names a colour ``theme.PALETTE`` does not carry, every editable control the panel builds
hands the mouse wheel back, and a stored token stays separate from the text that displays it. Three
of those five read source text with the ``_source``/``_tree``/``_constants`` machinery the rest of
this file already runs; the two that describe the restyled panel build a live panel and walk it, and
skip with the measurement they are waiting on until ``advanced_render.py`` routes its text through
``ui/arp_strings.py``.

``OwnershipBoundaryTest`` is the second half of 10.21: it pins every universe the CLI
grammar repeats to the module that owns it, pins the material constants the CLI still
holds as a degraded fallback, freezes how many owner member names each CLI module may
mention so a second opinion cannot be added without editing this file, and runs
dev1's ``default_representation`` against the CLI's degraded copy node by node.

``EmptySessionFrameRuleTest`` is the phase 8 gate on top of them: it pins which verbs the
CLI refuses with nothing loaded and which answer with a frame, reads the first executable
statement of both frame doors so the guard cannot silently return to ``require_resource``,
and proves that neither the REPL entry modules nor ``HeadlessController.__init__`` can reach
a wgpu device before a frame has been asked for.

The data is read with ``ast`` rather than by importing, so a map row that stops being a
literal is a failure, and so this suite cannot be dragged into a sibling module's
import side effects.

``FrameEvidenceGateTest`` is phase 16's ruling 10.32 gate, and it is the one part of this file
that runs code instead of reading it: it drives ``HeadlessController`` through a frame source
that counts, on a machine with no GPU and no asset in hand, and asserts call counts -- zero frame
statistics on an unmeasured frame, at most one pixel download per drawn frame, none of the
full-frame numpy entry points without a request -- never milliseconds.  The same counters then
measure a frame that does ask for evidence, so a counter that could not have noticed is itself a
failure.  Its last rule pins ``_json_safe``'s branch order, which is the shape the single ASCII
reply line depends on.
"""

from __future__ import annotations

import ast
import itertools
import os
import re
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for entry in (ROOT, HERE, os.path.join(ROOT, "tests", "fixtures")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import harness  # noqa: E402
from atreeviewer.cli import protocol  # noqa: E402

CLI_DIR = os.path.join(ROOT, "atreeviewer", "cli")
TOOL = os.path.join(ROOT, "tools", "visual_acceptance.py")
README = os.path.join(ROOT, "README.md")
MAP_FILE = os.path.join(HERE, "test_cli_end_to_end.py")
MATRIX_HEADING = "### Requirement coverage map"

#: The rows 10.21 allows to have no acceptance frame, and the reason each one is
#: frozen here as well as in the map: a new gap needs a sentence in this file, never a
#: silent empty cell. Remove an entry when the frame lands.
FROZEN_FRAME_GAPS = ("4.5", "6", "7.1", "8.1")

#: The rows 10.21 allows the CLI to answer only partly, for the same reason.
FROZEN_CLI_GAPS = ("1", "4.4", "7.1")

#: The tier column 10.21 ratifies. ``delivered`` means every case the row cites runs
#: inside ``python -m tests.selftest`` as delivered; ``delivered + full`` means the row
#: says out loud which of its cited cases only run under ``--full``. The claim is not
#: trusted: the row below is compared with the skip decorators read off the cited cases
#: themselves, because 10.23 rules that a gate nobody feeds is not evidence.
FROZEN_TIER_UNIVERSE = ("delivered", "delivered + full")
FROZEN_FULL_TIER_ROWS = ("4.2",)

#: How many distinct member names of each owner universe each CLI module may mention
#: today. protocol.py is the grammar authority and is exempt. A larger number, or a new
#: (file, universe) pair, fails: that is the "cannot grow" half of ruling 10.21. Lower
#: the number, or delete the row, when a copy is forwarded away.
FROZEN_MEMBER_COPIES = {
    ("_fallback.py", "DEBUG_LAYERS"): 1,
    ("_fallback.py", "KINDS"): 2,
    ("_stub_renderer.py", "CHANNELS"): 6,
    # Three, not six: ``shade`` left with requirement 3.3, and the material channels no
    # longer appear in the controller's own sentences now that availability is the render
    # layer's answer instead of a map gate it has to explain. What is left is the
    # ``vertex_color`` command verb, the degraded ``channel`` guard that names the missing
    # attribute, and the ``bc`` map slot spelling.
    ("controller.py", "CHANNELS"): 3,
    ("controller.py", "COLOR_MODES"): 1,
    ("controller.py", "DEBUG_LAYERS"): 1,
    ("controller.py", "KINDS"): 2,
    ("controller.py", "LAYOUTS"): 1,
    ("controller.py", "TABS"): 3,
    ("controller.py", "VOXEL_BACKENDS"): 2,
}

#: Universe names that must not be *defined* anywhere in the CLI except protocol.py.
UNIVERSE_NAMES = (
    "CHANNELS",
    "COLOR_MODES",
    "DEBUG_LAYERS",
    "KINDS",
    "LAYOUTS",
    "TABS",
    "VOXEL_BACKENDS",
    "VOXEL_GRANULARITIES",
    "ALL_CHANNELS",
    "DEBUG_LAYER_NAMES",
    "TAB_KINDS",
    "LAYOUT_MODES",
)

_TREES: dict = {}
_SOURCES: dict = {}


#: Phase 8, contract 10.20: the verbs that answer an empty session with a frame, and
#: the data verbs that keep refusing it.  Both lists are frozen here as well as in the
#: controller, because the whole point of the ruling is that the two sets may not be
#: traded against each other.
FROZEN_FRAME_VERBS = ("render", "render_to_target")
#: Which verbs refuse a session with no asset.  ``camera`` is absent on purpose: ruling
#: 10.39 gives the camera to the empty session, because the sky of 10.38 is a world ray and
#: dragging is the only way to see it before an asset arrives.  Only ``fit`` refuses inside
#: the verb, and it says so with its own reason.
FROZEN_DATA_REFUSALS = (
    "channel",
    "debug",
    "describe",
    "info",
    "material",
    "nodes",
    "node",
    "pick",
    "representations",
    "select",
    "unselect",
    "vertex_color",
    "voxel_backend",
    "voxel_granularity",
)

#: The refusal a data verb answers with, verbatim.
NO_ASSET_REFUSAL = "no asset loaded, run 'load <path>' first"

#: Calls that must not appear in the REPL entry modules: opening a session may not cost
#: a GPU device (phase 8 constraint 2).  The renderer asks lazily on the first frame.
FORBIDDEN_STARTUP_CALLS = ("get_device", "request_adapter_sync", "request_device_sync", "ViewerRenderer")


def _shared_checks():
    """``test_static_checks`` as a live module, or ``None`` when this run never loaded it.

    The delivered tier imports every test module once and then runs the suites in one process,
    and the static checks suite runs before this one. That suite already read and parsed every
    module in the checkout for its own rules and parked both in a module cache, so re-reading
    and re-parsing the same bytes here costs 10.8's guard twice for one fact. A filtered run
    (``--suite static_rules``) has no such module loaded, and every helper below then does what
    it always did: open the file and parse it here.
    """
    return sys.modules.get("atreeviewer_tests_test_static_checks")


def _relative(path: str) -> str:
    """The name the shared caches key on: repository relative, forward slashed."""
    return os.path.relpath(path, ROOT).replace("\\", "/")


def _source(path: str) -> str:
    """One file's text, read once per run.

    Every rule here reads the same handful of shipped files, and 10.8 bills this group 3 s of
    the delivered guard, so the read is shared the way ``_tree`` shares the parse. Nothing in
    this module writes a file it reads, so a cached string is the same bytes a second open
    would return. A borrowed string is only accepted when it carries no replacement marker,
    because the checks module decodes with ``errors="replace"`` and a strict read here must
    still see the error it used to see.
    """
    text = _SOURCES.get(path)
    if text is None:
        checks = _shared_checks()
        if checks is not None:
            borrowed = checks._SOURCE_CACHE.get(_relative(path))
            if borrowed is not None and "\ufffd" not in borrowed:
                _SOURCES[path] = borrowed
                return borrowed
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        _SOURCES[path] = text
    return text


def _tree(path: str):
    """One syntax tree per file, reused from the static checks suite when it is warm.

    The checks module parses at the contract 7 syntax level and reports a failure as ``(None,
    error)``, so a borrowed ``None`` is not an answer here: this rule falls back to its own
    parse and still raises the way it raised before.
    """
    tree = _TREES.get(path)
    if tree is None:
        checks = _shared_checks()
        if checks is not None:
            cached = checks._TREE_CACHE.get(_relative(path))
            if cached and cached[0] is not None:
                tree = cached[0]
        if tree is None:
            tree = ast.parse(_source(path), filename=path)
        _TREES[path] = tree
    return tree


def _value(node, symbols: dict):
    """Evaluate a literal expression, resolving names through ``symbols``."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Tuple):
        return tuple(_value(element, symbols) for element in node.elts)
    if isinstance(node, ast.List):
        return [_value(element, symbols) for element in node.elts]
    if isinstance(node, ast.Set):
        return {_value(element, symbols) for element in node.elts}
    if isinstance(node, ast.Dict):
        if any(key is None for key in node.keys):
            raise ValueError("dict unpacking is not a literal")
        return {_value(key, symbols): _value(value, symbols) for key, value in zip(node.keys, node.values)}
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        number = _value(node.operand, symbols)
        return -number if isinstance(node.op, ast.USub) else +number
    if isinstance(node, ast.BinOp):
        left = _value(node.left, symbols)
        right = _value(node.right, symbols)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.LShift):
            return int(left) << int(right)
        if isinstance(node.op, ast.RShift):
            return int(left) >> int(right)
        raise ValueError("unsupported operator")
    if isinstance(node, ast.Name):
        if node.id not in symbols:
            raise KeyError(node.id)
        return symbols[node.id]
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("keys", "values")
        and isinstance(node.func.value, ast.Name)
        and not node.args
        and not node.keywords
    ):
        mapping = symbols.get(node.func.value.id)
        if not isinstance(mapping, dict):
            raise KeyError(node.func.value.id)
        return list(mapping.keys()) if node.func.attr == "keys" else list(mapping.values())
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("list", "tuple", "set", "frozenset", "sorted")
        and len(node.args) == 1
        and not node.keywords
    ):
        inner = _value(node.args[0], symbols)
        if node.func.id == "set":
            return set(inner)
        if node.func.id == "frozenset":
            return frozenset(inner)
        if node.func.id == "sorted":
            return sorted(inner)
        return tuple(inner) if node.func.id == "tuple" else list(inner)
    raise ValueError("not a literal: %s" % type(node).__name__)


def _constants(path: str) -> dict:
    """{name: value} for every module level constant this file can resolve."""
    pending = []
    for node in _tree(path).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    pending.append((target.id, node.value))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.value is not None:
                pending.append((node.target.id, node.value))
    resolved: dict = {}
    while pending:
        progress = False
        remaining = []
        for name, node in pending:
            try:
                resolved[name] = _value(node, resolved)
                progress = True
            except (KeyError, ValueError):
                remaining.append((name, node))
        if not progress:
            break
        pending = remaining
    return resolved


def _constant(path: str, name: str):
    constants = _constants(path)
    if name not in constants:
        raise AssertionError("%s does not define a literal %s" % (os.path.basename(path), name))
    return constants[name]


def _string_constants(path: str) -> set:
    found = set()
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
    return found


def _heads_in(node) -> set:
    """Verbs that appear as the head of a command string inside this subtree."""
    heads = set()
    for child in ast.walk(node):
        if not isinstance(child, ast.Constant) or not isinstance(child.value, str):
            continue
        for chunk in child.value.split(";"):
            words = chunk.split()
            if words and words[0] in protocol.COMMAND_NAMES:
                heads.add(words[0])
    return heads


def _names_in(node) -> set:
    """Bare names and attribute names an expression mentions, for ``if x:`` style tests."""
    found = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            found.add(child.id)
        elif isinstance(child, ast.Attribute):
            found.add(child.attr)
    return found


def _scoped_commands(path: str) -> dict:
    """{Class.method: verbs that method, its class, its bases or the module can send}."""
    tree = _tree(path)
    source = _source(path)
    module_heads = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            module_heads |= _heads_in(node)
    helpers: dict = {}
    own: dict = {}
    parents: dict = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        helpers[node.name] = set()
        own[node.name] = {}
        parents[node.name] = [base.id for base in node.bases if isinstance(base, ast.Name)]
        for method in node.body:
            if not isinstance(method, ast.FunctionDef):
                continue
            heads = _heads_in(method)
            own[node.name][method.name] = heads
            if not method.name.startswith("test"):
                helpers[node.name] |= heads

    def scope(name, seen=None):
        seen = seen or set()
        if name in seen or name not in helpers:
            return set(module_heads)
        seen.add(name)
        out = set(module_heads) | helpers[name]
        for parent in parents[name]:
            out |= scope(parent, seen)
        return out

    scoped = {}
    for class_name, methods in own.items():
        base_scope = scope(class_name)
        for method_name, heads in methods.items():
            scoped["%s.%s" % (class_name, method_name)] = base_scope | heads
    del source
    return scoped


_SCOPE_CACHE: dict = {}


def _scoped(path: str) -> dict:
    cached = _SCOPE_CACHE.get(path)
    if cached is None:
        cached = _scoped_commands(path)
        _SCOPE_CACHE[path] = cached
    return cached


def _test_file(test_id: str) -> str:
    parts = test_id.split(".")
    if len(parts) == 2:
        return MAP_FILE
    if len(parts) == 3:
        return os.path.join(HERE, parts[0] + ".py")
    raise AssertionError("test id %r is not Class.method or module.Class.method" % test_id)


_CLASS_METHOD_CACHE: dict = {}


def _class_methods(path: str) -> dict:
    """Class name to method name set for one module, memoised per path.

    The rules below call this once per cited test id, and the tree itself is already
    cached in ``_tree``, so the only cost left is walking it.  Memoising the walk keeps
    the tier column free: 10.8 pays the static group 3 s and this suite is most of it.
    """
    if path not in _CLASS_METHOD_CACHE:
        tree = _tree(path)
        _CLASS_METHOD_CACHE[path] = {
            node.name: {child.name for child in node.body if isinstance(child, ast.FunctionDef)}
            for node in tree.body
            if isinstance(node, ast.ClassDef)
        }
    return _CLASS_METHOD_CACHE[path]


_GATE_CACHE: dict = {}


def _gate_labels(path: str, class_name: str, method: str) -> tuple:
    """Which tiers a cited case is gated out of, read off its own decorators.

    ``full`` means the case only runs under ``--full``, ``quick`` means ``--quick``
    drops it, ``skip`` means some other conditional skip the tier column does not
    claim.  Class level decorators count, because they gate every method in the class.
    """
    key = (path, class_name, method)
    if key in _GATE_CACHE:
        return _GATE_CACHE[key]
    decorators = []
    for node in _class_nodes(path, class_name):
        decorators.extend(node.decorator_list)
        for child in node.body:
            if isinstance(child, ast.FunctionDef) and child.name == method:
                decorators.extend(child.decorator_list)
    labels = []
    for decorator in decorators:
        dump = ast.dump(decorator)
        if "skipUnless" in dump and "FULL" in dump:
            labels.append("full")
        elif "skipIf" in dump and "SKIP_ASSETS" in dump:
            labels.append("quick")
        elif "skipIf" in dump or "skipUnless" in dump:
            labels.append("skip")
    found = tuple(sorted(set(labels)))
    _GATE_CACHE[key] = found
    return found


def _frame_universe():
    """(literal step ids, family prefixes, all tool strings) of the acceptance tool."""
    literals = set()
    families = set()
    for node in ast.walk(_tree(TOOL)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else None
        if name not in ("shot", "file_shot"):
            continue
        first = node.args[0] if node.args else None
        if first is None:
            continue
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            literals.add(first.value)
            continue
        if (
            isinstance(first, ast.BinOp)
            and isinstance(first.op, ast.Mod)
            and isinstance(first.left, ast.Constant)
            and isinstance(first.left.value, str)
        ):
            families.add(first.left.value.split("%")[0] + "*")
    for node in ast.walk(_tree(TOOL)):
        if isinstance(node, ast.keyword) and node.arg == "mid_shot_id":
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                literals.add(node.value.value)
    return literals, families, _string_constants(TOOL)


def _covering_families(frame, families):
    # type: (str, set) -> list
    """Every family whose stem prefixes ``frame``, the strongest witness first.

    One family is degenerate by construction: ``visual_acceptance.py:1552`` builds a shot id
    from a variable alone (``"%s_regrab"``), so its stem is the empty string and it prefixes
    every frame name in the tree. Ranking it last is what makes it usable at all, because a
    witness that covers everything testifies to nothing. Longest real stem first, so a narrow
    family cannot be masked by a broad one that also happens to prefix the frame.

    The order is total, which is the property the matrix test depends on: before this helper
    existed the candidates came out of a set in hash-seed order, so the same unchanged tree
    passed or failed depending on the interpreter's seed. Two distinct prefixes of one string
    have different lengths, so the real families can never tie, and the set holds one copy of
    the stemless entry. The name text is in the key anyway, so a future grammar that breaks
    the prefix argument still gets one answer. The case that names this helper in
    ``RequirementMatrixTest`` below pins all of it.
    """
    matched = [family for family in families if frame.startswith(family[:-1])]
    return sorted(matched, key=lambda family: (len(family) == 1, -len(family), family))


def _witnessing_families(frame, families):
    # type: (str, set) -> list
    """``_covering_families`` without the stemless family, which cannot witness a citation."""
    return [family for family in _covering_families(frame, families) if len(family) > 1]


def _short_id(test_id: str) -> str:
    """Keep the module on a cross file citation, drop it on a local one."""
    parts = test_id.split(".")
    return test_id if len(parts) == 3 else ".".join(parts[-2:])


def _verbs_cell(commands) -> str:
    return " ".join("`%s`" % command for command in commands)


def _tests_cell(tests) -> str:
    return ", ".join("`%s`" % _short_id(test_id) for test_id in tests)


def _frames_cell(frames) -> str:
    if frames and frames[0] == "gap":
        return "no frame (reason below)"
    return " ".join("`%s`" % frame for frame in frames)


def _status_cell(requirement: str, frames) -> str:
    if requirement in ACCEPTANCE_IN_FLIGHT:
        return "in flight"
    if frames and frames[0] == "gap":
        return "no frame"
    return "proven"


def _test_citations(text: str) -> list:
    """Test class (and optional method) names a prose note leans on."""
    return sorted(set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*Test(?:\.test_[A-Za-z0-9_]+)?", str(text))))


_TEST_PATHS = None


def _test_module_paths() -> tuple:
    """Every delivered test module, listed once per run instead of once per citation.

    ``_citation_is_live`` below answers a citation by looking in each module, and the matrix
    carries hundreds of them. The file set cannot change inside one run, and the class map is
    already memoised per path, so the directory read was the only part being repeated.
    """
    global _TEST_PATHS
    if _TEST_PATHS is None:
        _TEST_PATHS = tuple(
            os.path.join(HERE, entry)
            for entry in sorted(os.listdir(HERE))
            if entry.startswith("test_") and entry.endswith(".py")
        )
    return _TEST_PATHS


def _citation_is_live(citation: str) -> bool:
    parts = citation.split(".")
    for path in _test_module_paths():
        if parts[0] in _class_methods(path):
            return True
    return False


def _tier_cell(requirement: str) -> str:
    """The tier column 10.21 ratifies: which run this row's proof needs."""
    entry = REQUIREMENT_TIERS.get(requirement)
    if not entry:
        return "delivered"
    label, full_cases = str(entry[0]), tuple(entry[1])
    return "%s (%d cited %s)" % (
        label,
        len(full_cases),
        "case runs in --full only" if len(full_cases) == 1 else "cases run in --full only",
    )


def _matrix_row(requirement: str, statement: str, commands, tests, frames, status: str) -> str:
    return "| %s | %s | %s | %s | %s | %s | %s |" % (
        requirement,
        statement,
        _verbs_cell(commands),
        _tests_cell(tests),
        _tier_cell(requirement),
        _frames_cell(frames),
        status,
    )


def _readme_section() -> str:
    text = _source(README)
    if MATRIX_HEADING not in text:
        raise AssertionError("README.md no longer has a '%s' section" % MATRIX_HEADING)
    rest = text.split(MATRIX_HEADING, 1)[1]
    end = rest.find("\n### ")
    return rest[:end] if end != -1 else rest


_MAP = _constants(MAP_FILE)
REQUIREMENT_MAP = _MAP["REQUIREMENT_MAP"]
REQUIRED_REQUIREMENTS = _MAP["REQUIRED_REQUIREMENTS"]
UNMAPPED_COMMANDS = _MAP["UNMAPPED_COMMANDS"]
REQUIREMENT_GAPS = _MAP["REQUIREMENT_GAPS"]
REQUIREMENT_FRAMES = _MAP["REQUIREMENT_FRAMES"]
REQUIREMENT_TIERS = _MAP["REQUIREMENT_TIERS"]
ACCEPTANCE_IN_FLIGHT = _MAP["ACCEPTANCE_IN_FLIGHT"]


class RequirementMatrixTest(unittest.TestCase):
    """Ruling 10.21: every requirement maps to a verb, a test and a frame, or says why not."""

    @classmethod
    def setUpClass(cls):
        cls.rows = {str(row["req"]): row for row in REQUIREMENT_MAP}
        cls.literal_frames, cls.frame_families, cls.tool_strings = _frame_universe()

    def test_the_map_is_literal_data_in_the_file_ruling_10_21_names(self):
        """The map has to stay readable without importing the suite that owns it."""
        for name in (
            "REQUIREMENT_MAP",
            "REQUIRED_REQUIREMENTS",
            "UNMAPPED_COMMANDS",
            "REQUIREMENT_GAPS",
            "REQUIREMENT_FRAMES",
            "REQUIREMENT_TIERS",
            "ACCEPTANCE_IN_FLIGHT",
        ):
            self.assertIn(name, _MAP, "test_cli_end_to_end.py no longer defines %s as a literal" % name)
        self.assertEqual(len(REQUIREMENT_MAP), len(self.rows), "two rows carry the same requirement number")

    def test_the_map_carries_every_numbered_requirement(self):
        rows = [str(row["req"]) for row in REQUIREMENT_MAP]
        self.assertEqual(len(rows), len(set(rows)), "a requirement is listed twice: %s" % rows)
        self.assertEqual(tuple(rows), REQUIRED_REQUIREMENTS, "the map no longer matches the brief numbering")
        self.assertEqual(
            sorted(self.rows),
            sorted(REQUIREMENT_FRAMES),
            "REQUIREMENT_FRAMES and REQUIREMENT_MAP do not cover the same rows",
        )
        print("requirement map: %d rows for %s" % (len(rows), ", ".join(rows)))

    def test_every_mapped_verb_is_still_in_the_grammar(self):
        for row in REQUIREMENT_MAP:
            commands = tuple(row["commands"])
            self.assertTrue(commands, "row %s claims no command and states no reason" % row["req"])
            for command in commands:
                self.assertIn(
                    command,
                    protocol.COMMAND_NAMES,
                    "row %s maps %s, which the grammar does not have" % (row["req"], command),
                )

    def test_no_verb_is_left_outside_the_map(self):
        mapped = set()
        for row in REQUIREMENT_MAP:
            mapped |= set(row["commands"])
        unclaimed = sorted(set(protocol.COMMAND_NAMES) - mapped)
        stale = sorted(set(UNMAPPED_COMMANDS) - set(protocol.COMMAND_NAMES))
        self.assertEqual(stale, [], "UNMAPPED_COMMANDS explains verbs that no longer exist: %s" % stale)
        self.assertEqual(
            unclaimed,
            sorted(UNMAPPED_COMMANDS),
            "these verbs need a requirement row or an entry in UNMAPPED_COMMANDS: %s" % unclaimed,
        )

    def test_every_row_names_a_live_test(self):
        live = 0
        delivered_rows = 0
        full_rows = 0
        for row in REQUIREMENT_MAP:
            tests = tuple(row["tests"])
            self.assertTrue(tests, "row %s has no test, which is the gap 10.21 is about" % row["req"])
            entry = REQUIREMENT_TIERS.get(str(row["req"]))
            tier = str(entry[0]) if entry else "delivered"
            tier_full = tuple(entry[1]) if entry else ()
            self.assertIn(
                tier,
                FROZEN_TIER_UNIVERSE,
                "row %s claims tier %s, which is not one of %s"
                % (row["req"], tier, ", ".join(FROZEN_TIER_UNIVERSE)),
            )
            for test_id in tier_full:
                self.assertIn(
                    test_id,
                    tests,
                    "row %s names %s as --full evidence it does not cite" % (row["req"], test_id),
                )
            self.assertEqual(
                tier,
                "delivered + full" if tier_full else "delivered",
                "row %s lists %d --full only cases and still claims %s"
                % (row["req"], len(tier_full), tier),
            )
            in_delivered = 0
            for test_id in tests:
                path = _test_file(test_id)
                self.assertTrue(os.path.isfile(path), "row %s cites %s, whose file is not here" % (row["req"], test_id))
                parts = test_id.split(".")
                klass, method = parts[-2], parts[-1]
                methods = _class_methods(path).get(klass)
                self.assertIsNotNone(
                    methods, "row %s cites %s, which %s does not define" % (row["req"], test_id, os.path.basename(path))
                )
                self.assertIn(method, methods, "row %s cites %s, which has no such method" % (row["req"], test_id))
                self.assertTrue(method.startswith("test"), "%s is not a test method" % test_id)
                gates = _gate_labels(path, klass, method)
                self.assertEqual(
                    test_id in tier_full,
                    "full" in gates,
                    "row %s and the gate on %s disagree: the decorator says %s, the tier column says %s. "
                    "10.23: a claim about what runs is only evidence when the gate that decides it is read "
                    "from the code that carries it" % (row["req"], test_id, "/".join(gates) or "no gate", tier),
                )
                if "full" not in gates:
                    in_delivered += 1
                live += 1
            self.assertGreater(
                in_delivered,
                0,
                "row %s cites no case that runs in the delivered default tier, which is the row 10.21 "
                "refuses to call complete" % row["req"],
            )
            if tier_full:
                full_rows += 1
            else:
                delivered_rows += 1
        self.assertEqual(
            sorted(REQUIREMENT_TIERS),
            sorted(FROZEN_FULL_TIER_ROWS),
            "the rows that need --full changed: they are %s, this file pins %s"
            % (sorted(REQUIREMENT_TIERS), sorted(FROZEN_FULL_TIER_ROWS)),
        )
        print(
            "requirement map: %d cited tests resolve to live methods, %d rows are proven in the "
            "delivered default tier alone, %d row%s names its --full only cases (%s)"
            % (
                live,
                delivered_rows,
                full_rows,
                "" if full_rows == 1 else "s",
                ", ".join(sorted(FROZEN_FULL_TIER_ROWS)),
            )
        )

    def test_a_mapped_verb_is_actually_sent_where_the_row_points(self):
        """A row is only real if its own test sends the verb, not merely names it."""
        for row in REQUIREMENT_MAP:
            heads = set()
            for test_id in row["tests"]:
                path = _test_file(test_id)
                parts = test_id.split(".")
                key = ".".join(parts[-2:])
                scoped = _scoped(path)
                self.assertIn(
                    key, scoped, "the map cites %s, which this parse does not see as a test method" % test_id
                )
                heads |= scoped[key]
            silent = [command for command in row["commands"] if command not in heads]
            self.assertEqual(silent, [], "row %s maps %s but the cited tests never send them" % (row["req"], silent))

    def test_every_row_says_how_the_requirement_is_known(self):
        inferred = []
        for row in REQUIREMENT_MAP:
            basis = str(row.get("basis") or "")
            self.assertTrue(len(basis) > 12, "row %s has no basis for its reading of the brief" % row["req"])
            if basis.startswith("INFERRED"):
                inferred.append(row["req"])
        print(
            "requirement map: %d rows tied to a contract ruling, %d inferred from the API they exercise (%s)"
            % (len(REQUIREMENT_MAP) - len(inferred), len(inferred), ", ".join(inferred))
        )

    def test_a_stated_cli_gap_names_a_requirement_and_a_reason(self):
        stale = sorted(set(REQUIREMENT_GAPS) - set(self.rows))
        self.assertEqual(stale, [], "REQUIREMENT_GAPS describes rows the map no longer carries: %s" % stale)
        for requirement, note in sorted(REQUIREMENT_GAPS.items()):
            self.assertGreater(len(str(note)), 30, "the gap for %s is not an explanation" % requirement)
        self.assertEqual(
            sorted(REQUIREMENT_GAPS),
            sorted(FROZEN_CLI_GAPS),
            "the set of partly covered requirements changed: it is %s, this file pins %s"
            % (sorted(REQUIREMENT_GAPS), sorted(FROZEN_CLI_GAPS)),
        )
        print("stated partial CLI coverage: %s" % ", ".join(sorted(REQUIREMENT_GAPS)))

    def test_every_row_names_an_acceptance_frame_or_a_human_reason(self):
        gaps = []
        cited = 0
        for requirement in REQUIRED_REQUIREMENTS:
            frames = REQUIREMENT_FRAMES.get(requirement)
            self.assertTrue(frames, "row %s cites no frame and states no reason" % requirement)
            if frames[0] == "gap":
                gaps.append(requirement)
                self.assertGreater(
                    len(frames), 1, "row %s is a frame gap with no reason attached" % requirement
                )
                self.assertGreater(
                    len(str(frames[1])), 40, "the frame reason for %s is not an explanation" % requirement
                )
                continue
            for frame in frames:
                self.assertIsInstance(frame, str, "row %s cites a frame that is not a string" % requirement)
                self.assertTrue(frame, "row %s cites an empty frame id" % requirement)
            cited += len(frames)
        self.assertEqual(
            sorted(gaps),
            sorted(FROZEN_FRAME_GAPS),
            "the frameless rows changed: they are %s, this file pins %s" % (sorted(gaps), sorted(FROZEN_FRAME_GAPS)),
        )
        print(
            "acceptance frames: %d citations across %d rows, %d rows state a reason instead (%s)"
            % (cited, len(REQUIRED_REQUIREMENTS) - len(gaps), len(gaps), ", ".join(gaps))
        )

    def test_cited_frames_exist_in_the_acceptance_tool(self):
        for requirement, frames in sorted(REQUIREMENT_FRAMES.items()):
            if frames[0] == "gap":
                continue
            for frame in frames:
                if frame.endswith("*"):
                    self.assertIn(
                        frame,
                        self.frame_families,
                        "row %s cites the family %s, which the tool does not build" % (requirement, frame),
                    )
                    continue
                matched = _witnessing_families(frame, self.frame_families)
                known = frame in self.literal_frames or bool(matched)
                self.assertTrue(
                    known,
                    "row %s cites %s, which tools/visual_acceptance.py never writes (literals: %s)"
                    % (requirement, frame, ", ".join(sorted(self.literal_frames)[:3])),
                )
                if matched and frame not in self.literal_frames:
                    # The strongest witness is the one that has to explain the citation. The
                    # stemless family -- a shot id built entirely from a variable
                    # (visual_acceptance.py:1552, "%s_regrab") -- prefixes every frame and is
                    # dropped by the helper for exactly that reason; before it was dropped, an
                    # unknown frame still counted as known here, and before the ranking was a
                    # total order the set's hash-seed order decided which family answered, so
                    # this assertion passed at one seed and failed at the next on an unchanged
                    # tree. The case below pins the ranking itself.
                    stem = matched[0][:-1]
                    suffix = frame[len(stem) :]
                    self.assertTrue(
                        suffix in self.tool_strings or suffix in protocol.CHANNELS or suffix in protocol.LAYOUTS,
                        "row %s cites %s, whose family suffix %r the tool never offers"
                        % (requirement, frame, suffix),
                    )

    def test_the_family_that_covers_a_cited_frame_does_not_depend_on_order(self):
        """The determinism guarantee the citation gate needs to be worth anything.

        Three separate things, because the defect this round fixed was silent:

        * the ranking is a function of the candidate set, not of the order it was traversed
          in, so no hash seed can move the answer,
        * the stemless family never wins where a real stem covers the frame, which is the half
          that made the old ``known`` test vacuous: an empty stem prefixes everything, so a
          frame the tool never wrote still looked known,
        * a frame nothing real covers has no witness at all, so the row is reported instead of
          passing.
        """
        frames = sorted(
            {frame for group in REQUIREMENT_FRAMES.values() for frame in group if frame != "gap"})
        self.assertTrue(frames, "no cited frame left to rank against")
        tied = []
        for frame in frames:
            candidates = _covering_families(frame, self.frame_families)
            if len(candidates) < 2:
                continue
            tied.append(frame)
            for order in itertools.permutations(candidates):
                self.assertEqual(
                    candidates[0],
                    _covering_families(frame, set(order))[0],
                    "the covering family for %r moved with traversal order" % frame,
                )
        print("cited frames with more than one covering family: %d of %d (%s)"
              % (len(tied), len(frames), ", ".join(tied[:3]) or "none"))

        stemless = {"*", "aa_*", "ab_*"}
        self.assertEqual(_covering_families("aa_regrab", stemless), ["aa_*", "*"],
                         "the degenerate family outranked the real stem that names the frame")
        self.assertEqual(_covering_families("aa_aa_regrab", {"*", "aa_*", "aa_aa_*"}),
                         ["aa_aa_*", "aa_*", "*"],
                         "a family is not ranked by the length of its stem, longest first")

        self.assertEqual(_witnessing_families("aa_regrab", stemless), ["aa_*"],
                         "the stemless family still counted as a witness, so a citation to a "
                         "frame the tool never writes looks covered")
        self.assertEqual(_witnessing_families("no_family_starts_this", stemless), [],
                         "an uncovered frame found a witness anyway")
        # the reason the ranking is total: a family is a stem plus one star, so the families
        # that cover one frame are distinct prefixes of it and distinct prefixes have distinct
        # lengths. If that grammar ever changes, this is the assertion that says so.
        for frame in frames:
            candidates = _covering_families(frame, self.frame_families)
            lengths = [len(family) for family in candidates]
            self.assertEqual(len(lengths), len(set(lengths)),
                             "two families covering %r are equally strong witnesses: %s"
                             % (frame, candidates))
        narrow = {"*", "a*", "ab*"}
        self.assertEqual(_covering_families("abc", narrow)[:1], ["ab*"],
                         "a broad family masked the narrow one that names the frame")

    def test_no_gap_row_disowns_a_frame_the_tool_actually_writes(self):
        """The debug row is frameless because the tool never toggles an overlay.

        That is a claim about the tool, so it is checked here: if a debug or overlay
        step lands in ``tools/visual_acceptance.py``, row 4.5 has to cite it instead of
        stating a gap, and this rule says so.
        """
        frames = self.literal_frames | self.frame_families
        overlay = sorted(name for name in frames if "debug" in name or "overlay" in name)
        self.assertEqual(
            overlay,
            [],
            "row 4.5 states a frame gap because the acceptance tool has no overlay step; it now "
            "writes %s, so the row has to cite a frame instead" % overlay,
        )

    def test_the_matrix_has_more_frame_rows_than_gap_rows(self):
        """A guard against a map that stops asserting: gaps may not become the norm."""
        gaps = [requirement for requirement, frames in REQUIREMENT_FRAMES.items() if frames[0] == "gap"]
        self.assertLess(
            len(gaps) * 2,
            len(REQUIREMENT_FRAMES),
            "half the rows have no frame any more: %s" % ", ".join(sorted(gaps)),
        )

    def test_in_flight_rows_name_an_owner_a_ruling_and_a_live_proof(self):
        stale = sorted(set(ACCEPTANCE_IN_FLIGHT) - set(self.rows))
        self.assertEqual(stale, [], "ACCEPTANCE_IN_FLIGHT describes rows the map no longer carries: %s" % stale)
        for requirement, note in sorted(ACCEPTANCE_IN_FLIGHT.items()):
            self.assertRegex(str(note), r"dev\d", "row %s is in flight without naming who owes it" % requirement)
            self.assertRegex(str(note), r"10\.\d", "row %s is in flight without naming a ruling" % requirement)
            names = _test_citations(note)
            self.assertTrue(names, "row %s is in flight and cites no proof of the part that is done" % requirement)
            for citation in names:
                self.assertTrue(
                    _citation_is_live(citation),
                    "row %s cites %s, which is not a test class in tests/" % (requirement, citation),
                )
        print("acceptance in flight: %s" % ", ".join(sorted(ACCEPTANCE_IN_FLIGHT)) or "none")

    def test_a_prose_reason_only_cites_tests_that_exist(self):
        """Gap and in flight notes may name a proof, and that proof has to be real."""
        notes = []
        for requirement, note in sorted(REQUIREMENT_GAPS.items()):
            notes.append(("cli gap %s" % requirement, note))
        for requirement, frames in sorted(REQUIREMENT_FRAMES.items()):
            if frames[0] == "gap":
                notes.append(("frame gap %s" % requirement, frames[1]))
        for requirement, note in sorted(ACCEPTANCE_IN_FLIGHT.items()):
            notes.append(("in flight %s" % requirement, note))
        checked = 0
        for context, note in notes:
            for citation in _test_citations(note):
                self.assertTrue(
                    _citation_is_live(citation),
                    "the note for %s cites %s, which is not a test class in tests/" % (context, citation),
                )
                checked += 1
        self.assertGreaterEqual(checked, 4, "the prose reasons stopped citing any test at all")

    def test_the_readme_matrix_mirrors_the_map_row_for_row(self):
        section = _readme_section()
        lines = [line.strip() for line in section.splitlines() if line.strip().startswith("|")]
        body = [line for line in lines if not set(line) <= set("|-: ")]
        expected = []
        for row in REQUIREMENT_MAP:
            requirement = str(row["req"])
            frames = REQUIREMENT_FRAMES[requirement]
            expected.append(
                _matrix_row(requirement, str(row["statement"]), tuple(row["commands"]), tuple(row["tests"]), frames, _status_cell(requirement, frames))
            )
        published = [line for line in body if not line.startswith("| req ")]
        self.assertEqual(
            len(published),
            len(expected),
            "README publishes %d matrix rows, the map holds %d" % (len(published), len(expected)),
        )
        for published_row, expected_row in zip(published, expected):
            self.assertEqual(published_row, expected_row, "this README row drifted from the map:\n  have: %s\n  want: %s" % (published_row, expected_row))

    def test_the_readme_states_the_gaps_and_the_in_flight_rows_verbatim(self):
        section = _readme_section()
        for requirement, note in sorted(REQUIREMENT_GAPS.items()):
            self.assertIn(str(note), section, "README does not state the CLI gap for %s" % requirement)
        for requirement, frames in sorted(REQUIREMENT_FRAMES.items()):
            if frames[0] != "gap":
                continue
            self.assertIn(str(frames[1]), section, "README does not state the frame gap for %s" % requirement)
        for requirement, note in sorted(ACCEPTANCE_IN_FLIGHT.items()):
            self.assertIn(str(note), section, "README does not state what is in flight for %s" % requirement)
        self.assertIn("delivered run", section, "README must say which run is the delivered number")

    def test_the_readme_does_not_call_an_in_flight_row_proven(self):
        section = _readme_section()
        for line in section.splitlines():
            if not line.strip().startswith("|"):
                continue
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) < 7 or cells[0] not in ACCEPTANCE_IN_FLIGHT:
                continue
            self.assertEqual(cells[6], "in flight", "README row %s is labelled %s while it is in flight" % (cells[0], cells[6]))


def _container_format_version(path):
    # type: (str) -> int
    """The ``format_version`` a written container declares, read from the header bytes.

    The offset and the width come from ``core.container``'s own header dtype rather than a
    literal, so the reader of a cached asset cannot drift away from the writer that made it.
    Only the first ``HEADER_SIZE`` bytes are touched; the payload is never decoded here.
    """
    from atreeviewer.core import container as core_container

    offset = int(core_container.HEADER_FIELD_OFFSETS["format_version"])
    width = int(core_container.HEADER_DTYPE.fields["format_version"][0].itemsize)
    with open(path, "rb") as handle:
        raw = handle.read(offset + width)
    if len(raw) < offset + width:
        raise AssertionError(
            "%s is %d bytes, shorter than the field at %d the header declares"
            % (os.path.basename(path), len(raw), offset)
        )
    return int.from_bytes(raw[offset : offset + width], "little")


def supported_synthetic_assets():
    # type: () -> dict
    """``harness.synthetic_assets``, guaranteed to hand back a container this build reads.

    ``harness.synthetic_assets`` rewrites only when the file is absent, and ``cache/`` is
    gitignored, so a checkout that ran the suite before this build's format was settled keeps a
    stale ``default_lz4.atree`` on disk and every case below dies inside ``load`` for a reason
    that has nothing to do with the rule under test.  Asking the cached header which format it
    declares and refreshing once through the harness's own ``refresh`` flag turns that into a
    regenerated asset.  A file that still declares an unsupported version after a rewrite is a
    fixture defect, so this refuses rather than skipping: the parity gate below has to stay red
    when the synthetic layer cannot answer.
    """
    from atreeviewer.core import container as core_container

    assets = harness.synthetic_assets()
    stale = [
        name
        for name, path in sorted(assets.items())
        if _container_format_version(path) not in core_container.SUPPORTED_FORMAT_VERSIONS
    ]
    if stale:
        assets = harness.synthetic_assets(refresh=True)
        still = [
            name
            for name, path in sorted(assets.items())
            if _container_format_version(path) not in core_container.SUPPORTED_FORMAT_VERSIONS
        ]
        if still:
            raise AssertionError(
                "the synthetic writer rebuilt %s and they still declare a format version this "
                "build refuses (%s supported); the fixture layer is not ported yet"
                % (
                    sorted(still),
                    ", ".join(str(v) for v in core_container.SUPPORTED_FORMAT_VERSIONS),
                )
            )
    return assets


class OwnershipBoundaryTest(unittest.TestCase):
    """Ruling 10.21, second half: the CLI forwards, and what it copies is pinned."""

    def test_the_protocol_universals_equal_the_render_owner(self):
        channels = _constants(os.path.join(ROOT, "atreeviewer", "render", "channels.py"))
        pairs = (
            ("CHANNELS", tuple(channels["ALL_CHANNELS"])),
            ("DEBUG_LAYERS", tuple(channels["DEBUG_LAYER_NAMES"])),
            ("COLOR_MODES", tuple(channels["COLOR_MODES"])),
            ("VOXEL_BACKENDS", tuple(channels["VOXEL_BACKEND_NAMES"])),
            ("VOXEL_GRANULARITIES", tuple(channels["VOXEL_GRANULARITY_NAMES"])),
        )
        for name, owner in pairs:
            self.assertEqual(
                tuple(getattr(protocol, name)),
                owner,
                "cli/protocol.py %s is no longer render/channels.py's universe" % name,
            )
        # Ruling 10.67 made the box unit a switch the CLI can name and the expander has to
        # honour, so the two lists are one set spelled twice.  Nothing checked that: a drift
        # answers "applied" for a unit ``voxel.py`` would raise on (ruling 10.73).
        voxel = _constants(os.path.join(ROOT, "atreeviewer", "render", "voxel.py"))
        self.assertEqual(
            tuple(voxel["VOXEL_UNITS"]),
            tuple(channels["VOXEL_GRANULARITY_NAMES"]),
            "render/voxel.py VOXEL_UNITS is no longer render/channels.py's box unit set",
        )
        self.assertEqual(
            str(voxel["UNIT_VOXEL"]),
            str(channels["DEFAULT_VOXEL_GRANULARITY"]),
            "render/voxel.py's default unit and channels.py's disagree, so a session can "
            "advertise a unit its first frame does not draw",
        )

    def test_the_box_unit_predicate_has_a_consumer(self):
        """Section 4 promises ``is_voxel_granularity`` as the public door to the unit names.

        A published predicate with no caller is a second authority nobody can see drift, and
        that was the state of the file: the CLI granularities were tested against a copy of
        the names.  Ruling 10.73 points the controller at the owner's predicate; this pins
        that the door stays used rather than re-listed.
        """
        source = _source(os.path.join(CLI_DIR, "controller.py"))
        self.assertIn(
            "is_voxel_granularity",
            source,
            "cli/controller.py validates a box unit against its own list again; ask "
            "render/channels.py's is_voxel_granularity instead of a second copy",
        )
        self.assertIn(
            "_granularity_is_known",
            source,
            "the single door the four render switches share is gone from the controller",
        )
        ui_source = _source(os.path.join(ROOT, "atreeviewer", "ui", "facade.py"))
        self.assertIn(
            "is_voxel_granularity",
            ui_source,
            "ui/facade.py validates a box unit on its own again; the stand-in has to accept "
            "what render/channels.py accepts, or a UI test watches a row that no CLI would move",
        )

    def test_the_protocol_universals_equal_the_ui_and_core_owners(self):
        docks = _constants(os.path.join(ROOT, "atreeviewer", "ui", "dock_manager.py"))
        window = _constants(os.path.join(ROOT, "atreeviewer", "ui", "main_window.py"))
        model = _constants(os.path.join(ROOT, "atreeviewer", "core", "model.py"))
        self.assertEqual(
            tuple(protocol.LAYOUTS),
            tuple(docks["LAYOUT_MODES"]),
            "cli/protocol.py LAYOUTS is no longer ui/dock_manager.py's set",
        )
        self.assertEqual(
            tuple(protocol.TABS),
            tuple(window["TAB_KINDS"]),
            "cli/protocol.py TABS is no longer ui/main_window.py's tab kinds",
        )
        self.assertEqual(
            tuple(protocol.KINDS),
            (model["KIND_MESH"], model["KIND_VOXEL"]),
            "cli/protocol.py KINDS is no longer core/model.py's representation kinds",
        )

    def test_the_protocol_arp_keys_equal_the_parameter_table(self):
        """The verb's spelled-out key list and the parameter table, pinned in one order.

        ``cli/protocol.py`` writes ``ARP_KEYS`` out by hand rather than importing it, because the
        CLI has to answer ``arp`` and ``help arp`` on a machine whose render layer is missing. That
        duplication is only honest while the two lists agree -- both comments already say the other
        file is the owner and this is the check that makes the sentence true.
        """
        from atreeviewer.render.advrender import params as arp_params
        spelled = _constant(os.path.join(CLI_DIR, "protocol.py"), "ARP_KEYS")
        self.assertEqual(
            tuple(spelled),
            tuple(arp_params.ARP_PARAM_NAMES),
            "cli/protocol.py ARP_KEYS is no longer render/advrender/params.py's declaration order",
        )
        self.assertEqual(
            len(set(spelled)),
            len(spelled),
            "cli/protocol.py ARP_KEYS declares one of its keys twice",
        )

    def test_the_cli_material_fallbacks_equal_the_owner_constants(self):
        materials = _constants(os.path.join(ROOT, "atreeviewer", "core", "materials.py"))
        fallbacks = _constant(os.path.join(CLI_DIR, "controller.py"), "_MATERIAL_FALLBACKS")
        self.assertEqual(
            sorted(fallbacks),
            sorted(("DEFAULT_ALPHA_CLIP", "ALPHA_CLIP_MIN", "ALPHA_CLIP_MAX")),
            "the CLI fallback table changed shape; forwarding is the fix, not a new key",
        )
        for name, value in sorted(fallbacks.items()):
            self.assertAlmostEqual(
                float(value),
                float(materials[name]),
                msg="the CLI fallback for %s disagrees with core/materials.py" % name,
            )

    def test_the_cli_material_defaults_are_read_from_the_owner_not_hardcoded(self):
        """The three call sites must ask ``_material_rule``, which is what keeps them honest."""
        source = _source(os.path.join(CLI_DIR, "controller.py"))
        self.assertIn('_material_rule("DEFAULT_ALPHA_CLIP")', source)
        self.assertIn('_material_rule("ALPHA_CLIP_MIN")', source)
        self.assertIn('_material_rule("ALPHA_CLIP_MAX")', source)
        for name, value in sorted(_constant(os.path.join(CLI_DIR, "controller.py"), "_MATERIAL_FALLBACKS").items()):
            literal = "%s = %s" % (name, value)
            self.assertNotIn(literal, source, "%s is stated as a live constant as well as a fallback" % name)

    def test_only_protocol_defines_a_requirement_universe(self):
        found = []
        for entry in sorted(os.listdir(CLI_DIR)):
            if not entry.endswith(".py"):
                continue
            for name, _value_ in _top_level_names(os.path.join(CLI_DIR, entry)):
                if name in UNIVERSE_NAMES:
                    found.append((entry, name))
        allowed = {("protocol.py", name) for name in UNIVERSE_NAMES}
        unexpected = sorted(set(found) - allowed)
        self.assertEqual(
            unexpected,
            [],
            "these CLI files define a copy of an owner universe: %s; forward instead of "
            "adding a second authority" % unexpected,
        )

    def test_owner_member_names_in_the_cli_cannot_grow(self):
        universes = {
            "CHANNELS": set(protocol.CHANNELS),
            "COLOR_MODES": set(protocol.COLOR_MODES),
            "DEBUG_LAYERS": set(protocol.DEBUG_LAYERS),
            "KINDS": set(protocol.KINDS),
            "LAYOUTS": set(protocol.LAYOUTS),
            "TABS": set(protocol.TABS),
            "VOXEL_BACKENDS": set(protocol.VOXEL_BACKENDS),
        }
        measured = {}
        for entry in sorted(os.listdir(CLI_DIR)):
            if not entry.endswith(".py") or entry == "protocol.py":
                continue
            strings = _string_constants(os.path.join(CLI_DIR, entry))
            for name, members in universes.items():
                hits = strings & members
                if hits:
                    measured[(entry, name)] = len(hits)
        grown = {
            key: value
            for key, value in measured.items()
            if value > FROZEN_MEMBER_COPIES.get(key, 0)
        }
        self.assertEqual(
            grown,
            {},
            "these CLI files mention more owner universe members than the frozen copy "
            "budget allows: %s. Forward to the owner, or lower a number here with a "
            "contract note." % grown,
        )
        tightened = {key: measured[key] for key in FROZEN_MEMBER_COPIES if key not in measured or measured[key] < FROZEN_MEMBER_COPIES[key]}
        self.assertEqual(
            tightened,
            {},
            "these copies shrank, so the budget has to shrink with them: %s" % tightened,
        )

    def test_the_degraded_lod_rule_matches_dev1s_answer_node_by_node(self):
        """The CLI's copy of the representation choice has to be the owner's choice.

        Both sides of the comparison are the CLI boundary, not a core internal:
        ``HeadlessController.default_representation`` returns ``_representation_row``, which
        ruling 10.1 froze as the dict the CLI and UI agree on (``controller.py:1387``), so the
        subscripts below are the contract's own shape.  Contract 9.1.1's "read by attribute"
        rule is about dev1's ``RepresentationId``, which never crosses this boundary.

        The degraded half used to be red here for a product reason, and it is green since the
        fix landed.  ``_fallback.py`` hands plain dicts, and the endpoints the degraded path
        takes -- ``_coarsest_voxel`` and ``_finest_voxel`` at ``controller.py:441`` and
        ``:451``, called from ``:1467`` and ``:1471`` -- hand every row to
        ``_representation_endpoint`` (``controller.py:337``), which normalizes it with
        ``_ladder_rows`` (``:320``) and picks by value in ``_voxel_endpoint`` (``:407``)
        through ``_rep_attr`` (``:215``) and ``_rep_lod_error`` (``:228``) instead of an
        attribute, so a ``dict`` and a ``RepresentationId`` get one answer from one function.
        The assertion stays unsoftened: this is the parity gate, and it goes red the moment
        either side stops agreeing node by node.
        """
        from atreeviewer.cli import controller as cli_controller

        assets = supported_synthetic_assets()
        checked = 0
        walked = 0
        for name in sorted(assets):
            if not name.endswith("lz4"):
                continue
            path = assets[name]
            real = cli_controller.HeadlessController()
            real.load(path)
            owner = {}
            for node in range(real.resource.node_count()):
                row = real.default_representation(node)
                owner[node] = None if row is None else (row["representation_index"], row["kind"])
            walked += len(owner)
            original = cli_controller._optional
            degraded = cli_controller.HeadlessController(fallback_reader=True)

            def hidden(role, _original=original):
                return None if role == "resource" else _original(role)

            cli_controller._optional = hidden
            try:
                degraded.load(path)
                self.assertIs(
                    getattr(degraded.resource, "default_representation", None),
                    None,
                    "the fallback reader grew the owner's method, so the degraded copy is dead code",
                )
                # Both halves have to walk the same tree.  Reading the degraded side's own
                # node_count below silently checked a subset whenever the fallback reader
                # parsed fewer rows than the owner, and the parity claim is worth nothing
                # unless it covers every node the owner answered for.
                self.assertEqual(
                    degraded.resource.node_count(),
                    len(owner),
                    "%s: the fallback reader counts %d nodes where dev1 counts %d, so the "
                    "node by node comparison below is not the whole tree"
                    % (name, degraded.resource.node_count(), len(owner)),
                )
                for node in range(degraded.resource.node_count()):
                    row = degraded.default_representation(node)
                    mine = None if row is None else (row["representation_index"], row["kind"])
                    self.assertEqual(
                        mine,
                        owner[node],
                        "%s node %d: the CLI's degraded choice %r is not dev1's choice %r"
                        % (name, node, mine, owner[node]),
                    )
                    checked += 1
            finally:
                cli_controller._optional = original
        self.assertEqual(
            checked,
            walked,
            "the parity loop answered %d nodes but the owner answered %d, so a node went "
            "uncompared" % (checked, walked),
        )
        self.assertGreaterEqual(checked, 8, "the parity check saw too few nodes to mean anything")
        print("ownership: %d nodes where the CLI's degraded LOD rule equals dev1's" % checked)

    def test_the_degraded_lod_rule_still_picks_the_finest_voxel_for_a_meshless_leaf(self):
        """Branch three of the rule, which no synthetic asset exercises on its own.

        The meshless leaf has no row carrying the ``default`` mark, so the controller reaches
        its last branch -- ``fallback = _finest_voxel(reps, int(node))`` at
        ``atreeviewer/cli/controller.py:1500`` -- which is the dict-tolerant endpoint described
        in the parity case above. Before that landed, this case never got to an assertion:
        the fallback reader's dicts went to the attribute-only helper and
        ``ladder_row_error`` (``atreeviewer/core/model.py:49``) refused them for having no
        ``is_voxel``. Nothing is relaxed for it here either: the case is the regression gate
        for the third branch, and it fails if a meshless leaf ever stops answering with the
        voxel row that carries the least ``lod_error``.
        """
        from atreeviewer.cli import controller as cli_controller

        path = supported_synthetic_assets()["default_lz4"]
        original = cli_controller._optional
        degraded = cli_controller.HeadlessController(fallback_reader=True)

        def hidden(role, _original=original):
            return None if role == "resource" else _original(role)

        class MeshlessLeaf:
            """The fallback resource with the mesh dropped from one leaf."""

            def __init__(self, inner, node):
                self._inner = inner
                self._node = node

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def representations(self, index):
                rows = list(self._inner.representations(index))
                if index == self._node:
                    rows = [row for row in rows if str(row.get("kind")) != "mesh"]
                return rows

        # Bound before the try.  The teardown below only has to undo a patch that happened,
        # and an unbound name there used to replace the load's own refusal with
        # ``UnboundLocalError: cannot access local variable 'resource'``, which hid the reason
        # the case failed while still failing for the right one.
        resource = None
        cli_controller._optional = hidden
        try:
            degraded.load(path)
            resource = degraded.resource
            node = next(
                index
                for index in range(resource.node_count())
                if bool(resource.is_leaf(index)) and len(resource.representations(index)) > 1
            )
            trimmed = [row for row in resource.representations(node) if str(row.get("kind")) != "mesh"]
            self.assertGreater(len(trimmed), 1, "the fixture no longer has a multi level leaf")
            # 10.81 names these two lines as the positional reads that had to move: the
            # finest level is now selected by value (least ``lod_error``, earliest in the
            # ladder on a tie, per 10.80) instead of by taking ``[-1]`` of a list whose
            # direction the ruling retires, and the order premise below reads the container
            # span rather than the mirror's sorted reply.
            errors = [rep["lod_error"] for rep in trimmed if rep.get("lod_error") is not None]
            self.assertEqual(len(errors), len(trimmed), "a voxel level stated no lod_error")
            least = min(float(value) for value in errors)
            finest = next(row for row in trimmed if float(row["lod_error"]) == least)
            degraded.resource = MeshlessLeaf(resource, node)
            row = degraded.default_representation(node)
            self.assertIsNotNone(row, "a leaf with only voxels has to get a representation")
            self.assertEqual(
                (row["representation_index"], row["kind"]),
                (finest["representation_index"], finest["kind"]),
                "a meshless leaf must get its finest voxel level, the owner's third rule",
            )
            stored = resource.node_voxel_representations(node)
            ladder = [float(resource.representation_rows[int(row)]["lod_error"])
                      for row in stored]
            self.assertEqual(len(ladder), len(trimmed), "the span and the reply disagree")
            self.assertTrue(
                all(a <= b for a, b in zip(ladder, ladder[1:])),
                "a stored span that is not fine to coarse is corrupt (10.82): %s" % ladder,
            )
            self.assertAlmostEqual(float(row["lod_error"]), least, places=6)
        finally:
            if resource is not None:
                degraded.resource = resource
            cli_controller._optional = original


def _top_level_names(path: str):
    tree = _tree(path)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    yield target.id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            yield node.target.id, node.value


class EmptySessionFrameRuleTest(unittest.TestCase):
    """Phase 8 ruling 10.20/requirement 1: which verbs refuse an empty session.

    ``tests/test_cli_end_to_end.py`` used to refuse ``render`` before a load, and a
    reviewer restoring that line would break the startup gradient the user sees.  These
    rules read the controller's own literals and statement order, so the posture is a
    checked fact rather than a comment: the data verbs keep the asset gate, the frame
    verbs do not, and neither reaches for a device before a frame is asked for.
    """

    CONTROLLER = os.path.join(CLI_DIR, "controller.py")
    CLASS = "HeadlessController"
    VIEWPORT = os.path.join(ROOT, "atreeviewer", "ui", "viewport_tab.py")
    EVIDENCE = os.path.join(HERE, "test_cli_empty_session.py")

    def test_the_asset_gate_holds_exactly_the_data_verbs(self):
        """The posture lists are this file's copy of the controller's, verb for verb.

        The set equality below is the gate a new verb trips, so the classification gets
        made here as well as in ``atreeviewer/cli/controller.py``.  ``highlight`` joins
        neither list: it draws no frame of its own -- it only makes the next frame mark the
        selection -- and it does not refuse an empty session.  Record which precedent that
        is *not*, because the obvious one goes the other way: every render switch the
        grammar already has (``channel``, ``vertex_color``, ``voxel_backend``,
        ``voxel_granularity``, ``debug``, ``material``) sits inside the refusing set, so
        ``debug`` -- the overlay the tint is deliberately not -- refuses today.  The tint
        keeps the switch anyway, because the reply ``_apply_render_option`` gives with no
        renderer instance is already honest (``applied`` false, ``pending`` true), so an
        empty session holds the choice and says what it cannot yet show.  If the refusing
        precedent is chosen instead, three places move in one commit: that controller
        attribute, ``FROZEN_DATA_REFUSALS`` above, and the README sentence that counts
        those verbs and names them.
        """
        gate = tuple(_class_attribute(self.CONTROLLER, self.CLASS, "REQUIRES_ASSET"))
        self.assertEqual(
            sorted(gate),
            sorted(FROZEN_DATA_REFUSALS),
            "the set of verbs that refuse an empty session changed; phase 8 keeps this list "
            "for data verbs only and moves a change here with it",
        )
        frames = tuple(_class_attribute(self.CONTROLLER, self.CLASS, "FRAME_VERBS"))
        self.assertEqual(
            sorted(frames),
            sorted(FROZEN_FRAME_VERBS),
            "the verbs that answer an empty session with a frame changed: %s" % (frames,),
        )
        self.assertEqual(
            sorted(set(gate) & set(frames)),
            [],
            "a frame verb is back inside REQUIRES_ASSET, which is the phase 8 refusal",
        )
        members = set(_class_method_names(self.CONTROLLER, self.CLASS))
        for verb in frames:
            self.assertTrue(
                verb in protocol.COMMAND_NAMES or verb in members,
                "%s is neither a grammar verb nor a controller method, so nothing answers it" % verb,
            )

    def test_the_camera_door_takes_the_frame_guard_as_ruling_10_39_orders(self):
        """10.39, checked on the CLI wire rather than only on the Qt route.

        The ruling was written because a drag on an empty viewport moved nothing, and the
        method it fixed -- ``drive_camera`` -- opens with ``require_frame_session``.  That fix
        only reached the GUI: the facade calls the method directly, while every command that
        arrives through section 6 still passed ``execute``, and ``execute`` asked for a
        resource before dispatch.  So ``camera orbit`` on an empty session answered "no asset
        loaded" in the very same session that had just drawn the gradient, and ``camera
        focus`` -- which 10.39 says keeps working -- was refused with it.
        """
        gate = tuple(_class_attribute(self.CONTROLLER, self.CLASS, "REQUIRES_ASSET"))
        self.assertNotIn(
            "camera",
            gate,
            "camera is back inside the asset gate, which refuses the 10.39 camera before "
            "drive_camera ever sees the request",
        )
        mover = _class_method(self.CONTROLLER, self.CLASS, "drive_camera")
        first = _first_executable_statement(mover)
        self.assertIsNotNone(
            _call_named(first, "require_frame_session"),
            "drive_camera no longer opens with require_frame_session(), so the empty "
            "viewport stops answering the mouse again",
        )
        self.assertIsNone(
            _first_call_named(mover, "require_resource"),
            "drive_camera asks for a resource again; only the geometry placement verbs may "
            "refuse, and they say so themselves",
        )
        fit = _class_method(self.CONTROLLER, self.CLASS, "_fit_camera")
        self.assertTrue(
            _calls_any(fit, "fit"),
            "the framing verb no longer hands the bounds block to the camera",
        )

    def test_one_door_counts_a_failed_command(self):
        """``stats.errors`` is one per refused command, not one or two.

        ``load``, ``wait``, ``run_line`` and ``repl.preload`` all used to bump the counter on
        the way out as well, so a session that failed to read a file reported two errors for
        one refusal while a bad node index reported one.  The number is published, so it has
        to be countable: only ``execute`` charges a command, and the single door that bypasses
        ``execute`` -- ``--load`` in the REPL -- asks for the tally by name.  ``run_line`` keeps
        one charge of its own, for a line that never became a command at all.
        """
        owners = set()
        for node in _class_nodes(self.CONTROLLER, self.CLASS):
            for child in node.body:
                if not isinstance(child, ast.FunctionDef):
                    continue
                for statement in ast.walk(child):
                    if not isinstance(statement, ast.AugAssign):
                        continue
                    target = statement.target
                    if isinstance(target, ast.Attribute) and target.attr == "_errors":
                        owners.add(child.name)
        self.assertEqual(
            sorted(owners),
            ["execute", "note_error", "run_line"],
            "a new door now charges the error counter; stats.errors stopped being one "
            "per refused command",
        )
        method = _class_method(self.CONTROLLER, self.CLASS, "run_line")
        charges = [node.lineno for node in ast.walk(method)
                   if isinstance(node, ast.AugAssign) and getattr(node.target, "attr", "") == "_errors"]
        loops = [node.lineno for node in ast.walk(method)
                 if isinstance(node, ast.For) and getattr(node.iter, "id", "") == "commands"]
        self.assertTrue(loops, "run_line no longer loops over the parsed commands")
        self.assertTrue(
            all(charge < min(loops) for charge in charges),
            "run_line charges a command it handed to execute, so a refusal counts twice",
        )
        repl = _source(os.path.join(CLI_DIR, "repl.py"))
        self.assertNotIn(
            "controller._errors",
            repl,
            "the REPL writes the controller's private counter again; ask it to note the error",
        )

    def test_the_frame_verbs_guard_on_the_frame_session_not_a_resource(self):
        for verb in FROZEN_FRAME_VERBS:
            method = _class_method(self.CONTROLLER, self.CLASS, verb)
            first = _first_executable_statement(method)
            self.assertIsNotNone(
                _call_named(first, "require_frame_session"),
                "%s no longer opens with require_frame_session(), so an empty session is "
                "refused again" % verb,
            )
            self.assertIsNone(
                _first_call_named(method, "require_resource"),
                "%s asks for a resource again; contract 10.20 makes the empty session drawable" % verb,
            )

    def test_the_data_refusal_text_is_still_the_honest_one(self):
        method = _class_method(self.CONTROLLER, self.CLASS, "require_resource")
        literals = {
            node.value
            for node in ast.walk(method)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        self.assertIn(NO_ASSET_REFUSAL, literals, "the data verb refusal text changed")
        message = _class_method(self.CONTROLLER, self.CLASS, "_running_load_message")
        joined = " ".join(
            sorted(
                node.value
                for node in ast.walk(message)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            )
        )
        self.assertIn("still running", joined, "the in-flight load refusal disappeared")
        self.assertIn("run 'wait' first", joined, "the in-flight refusal stopped pointing at wait")
        guard = _class_method(self.CONTROLLER, self.CLASS, "require_frame_session")
        self.assertIsNotNone(
            _first_call_named(guard, "_running_load_message"),
            "the frame guard no longer reuses the single in-flight refusal message",
        )
        self.assertIsNone(
            _first_call_named(guard, "require_resource"),
            "require_frame_session asks for a resource, which is the phase 8 refusal",
        )

    def test_no_device_is_reached_for_before_the_first_frame(self):
        """Constraint 2, checked structurally: construction and the REPL entry create no device."""
        for path in (os.path.join(CLI_DIR, "repl.py"), os.path.join(CLI_DIR, "__main__.py")):
            for name in FORBIDDEN_STARTUP_CALLS:
                self.assertIsNone(
                    _first_call_named(_tree(path), name),
                    "%s calls %s before a frame is asked for" % (os.path.basename(path), name),
                )
        init = _class_method(self.CONTROLLER, self.CLASS, "__init__")
        for name in ("_ensure_renderer", "_create_renderer", "get_device"):
            self.assertIsNone(
                _first_call_named(init, name),
                "HeadlessController.__init__ reaches for a renderer, so opening a session costs a device",
            )
        creator = _class_method(self.CONTROLLER, self.CLASS, "_create_renderer")
        self.assertIsNotNone(
            _first_call_named(creator, "get_device"),
            "the renderer stopped asking the single availability entry point (contract 10.17)",
        )
        literals = {
            node.value
            for node in ast.walk(creator)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        self.assertTrue(
            any("a missing driver or adapter is a failure" in text for text in literals),
            "device creation must still refuse with one line naming the cause (contract 9.4)",
        )

    def test_the_gui_and_the_cli_share_one_frame_door(self):
        """Requirement 1 plus 4.3: the startup gradient the user sees is this code path."""
        source = _source(self.VIEWPORT)
        self.assertIn('("render_to_target",)', source, "the viewport tab no longer asks the facade for render_to_target")
        self.assertIn('("render",)', source, "the viewport tab no longer falls back to the render verb")
        facade = _class_method(self.CONTROLLER, self.CLASS, "render_to_target")
        self.assertIsNotNone(
            _first_call_named(facade, "render"),
            "render_to_target no longer draws through render(), so headless and GUI would diverge",
        )

    def test_the_empty_session_evidence_lives_in_the_suite_the_ruling_names(self):
        self.assertTrue(os.path.isfile(self.EVIDENCE), "tests/test_cli_empty_session.py disappeared")
        methods = _class_methods(self.EVIDENCE)
        for name in ("EmptySessionPostureTest", "EmptySessionFrameTest", "EmptySessionWireTest"):
            self.assertIn(name, methods, "%s no longer defines %s" % (os.path.basename(self.EVIDENCE), name))
        scoped = _scoped(self.EVIDENCE)
        pixel = scoped.get("EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row")
        self.assertIsNotNone(pixel, "the png gradient case disappeared from the frame class")
        evidence = _source(self.EVIDENCE)
        for token in ("assert_frame_gradient", "load_png", "gpu_adapter_present", "GRADIENT_LSB_TOLERANCE"):
            self.assertIn(token, evidence, "the pixel evidence stopped leaning on harness.%s" % token)
        self.assertIn("unittest.SkipTest", evidence, "the GPU gate must skip with a reason, not fail")

    def test_the_frame_surface_still_reports_the_empty_state(self):
        """The payload has to say why ``items`` is zero instead of leaving it ambiguous."""
        render = _class_method(self.CONTROLLER, self.CLASS, "render")
        keys = {
            node.value
            for node in ast.walk(render)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        for key in ("asset", "items", "pixels", "width", "height"):
            self.assertIn(key, keys, "the frame payload lost %r, which requirement 1's evidence reads" % key)


class LoadWitnessWiringTest(unittest.TestCase):
    """Phase 14 ruling 10.30: the tier record has to carry the machine condition it measured.

    Contract 10.30 asks that one run of the delivered tier say, in its own output and in the
    tier ledger, what the machine was doing while it timed itself, so that 41 s and 45.8 s are
    distinguishable as tree-versus-machine without re-running anything.  The witness is worth
    nothing if a later edit drops the call, records a tier without one, or prints a friendly
    1.0 instead of a missing reading, so the path is checked statement by statement here: the
    measurement, the keyword that carries it, the refusal that guards it, the print next to the
    seconds, and the two guards it must never touch.
    """

    SELFTEST = os.path.join(HERE, "selftest.py")
    HARNESS = os.path.join(HERE, "harness.py")

    def test_the_run_measures_the_witness_before_it_reports_anything(self):
        main = _module_function(self.SELFTEST, "main")
        taken = _first_call_any(main, "load_witness")
        self.assertIsNotNone(taken, "main() no longer samples the machine, so a tier second has no condition")
        reported = _first_call_any(main, "describe_witness")
        self.assertIsNotNone(reported, "the run reads the witness but never prints it")
        self.assertLess(
            taken.lineno, reported.lineno, "the description has to describe the sample this run took"
        )
        assets = _first_call_any(main, "step_assets")
        #: --list-only discovers suites early and exits without running one, so the ordering
        #: that matters is against the discovery the run actually reports on (the last call).
        suites = max(_calls_any(main, "discover"), key=lambda call: call.lineno)
        self.assertIsNotNone(assets, "main() no longer generates the assets it times")
        self.assertLess(
            taken.lineno, assets.lineno,
            "the witness is taken before this run starts a child, or it measures its own load "
            "instead of the desktop's (taken line %s, assets line %s)" % (taken.lineno, assets.lineno),
        )
        self.assertLess(taken.lineno, suites.lineno, "the sample must precede the suites, not follow them")

    def test_the_record_carries_the_witness_and_refuses_without_one(self):
        main = _module_function(self.SELFTEST, "main")
        recorded = _first_call_any(main, "record_tier")
        self.assertIsNotNone(recorded, "main() no longer records a tier")
        keywords = {arg.arg for arg in recorded.keywords}
        self.assertIn("witness", keywords, "record_tier is called without the witness keyword: %s" % sorted(keywords))
        self.assertIn("budget_s", keywords, "the guard a run finished under is part of the record: %s" % sorted(keywords))
        body = _module_function(self.SELFTEST, "record_tier")
        guard = None
        for node in ast.walk(body):
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                tested = node.operand
                if (
                    isinstance(tested, ast.Call)
                    and isinstance(tested.func, ast.Name)
                    and tested.func.id == "isinstance"
                    and isinstance(tested.args[0], ast.Name)
                    and tested.args[0].id == "witness"
                ):
                    guard = node
        self.assertIsNotNone(
            guard,
            "record_tier no longer refuses a run that measured no witness (the not-isinstance gate is gone)",
        )
        returned = [node for node in ast.walk(body) if isinstance(node, ast.Return) and isinstance(node.value, ast.Constant)]
        self.assertTrue(any(node.value.value is False for node in returned),
                        "the refusal has to report itself to main(), which is what keeps the ledger clean")
        writes_witness = any(
            isinstance(node, ast.Constant) and node.value == "witness" for node in ast.walk(body)
        )
        self.assertTrue(writes_witness, "the ledger entry no longer stores the witness beside total_s")
        invented = [
            node.value
            for node in ast.walk(body)
            if isinstance(node, ast.Constant) and isinstance(node.value, float) and node.value == 1.0
        ]
        self.assertEqual(invented, [], "a missing witness must never be defaulted to 1.0: %s" % invented)
        source = _source(self.SELFTEST)
        for pattern in ('witness or 1', 'get("stall", 1', "get('stall', 1"):
            self.assertNotIn(pattern, source, "the source quietly invents a clean reading: %r" % pattern)

    def test_the_printed_tier_line_names_the_witness_and_the_guard(self):
        report = _module_function(self.SELFTEST, "tier_report")
        self.assertIsNotNone(_first_call_any(report, "witness_note"), "the tier line no longer prints the witness")
        self.assertIsNotNone(_first_call_any(report, "guard_note"), "the tier line no longer names a raised guard")
        note = _module_function(self.SELFTEST, "witness_note")
        text = {
            node.value
            for node in ast.walk(note)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        self.assertTrue(any("load witness" in chunk for chunk in text), sorted(text))
        self.assertTrue(
            any("not recorded" in chunk for chunk in text),
            "an entry with no witness has to be stated as absent, not printed as a number",
        )

    def test_the_witness_itself_is_bounded_and_reads_no_environment(self):
        witness = _module_function(self.HARNESS, "load_witness")
        for forbidden in ("environ", "popen", "cpu_count", "getloadavg", "listdir", "uname"):
            hits = [
                node.attr
                for node in ast.walk(witness)
                if isinstance(node, ast.Attribute) and node.attr == forbidden
            ]
            self.assertEqual(hits, [], "the witness must measure contention, not guess the machine: %s" % hits)
        cost = _constant(self.HARNESS, "WITNESS_COST_LIMIT_S")
        self.assertLessEqual(float(cost), 0.30, "the witness has to stay under 0.3 s of cost: %s" % cost)
        self.assertGreaterEqual(int(_constant(self.HARNESS, "WITNESS_MIN_BURSTS")), 8,
                                "below eight bursts a single stall is the whole reading")
        for name in ("WITNESS_BURSTS", "WITNESS_BURST_ITERS", "WITNESS_QUIET_STALL"):
            self.assertIsInstance(_constant(self.HARNESS, name), float | int, "%s has to stay numeric" % name)

    def test_the_guard_and_the_exit_codes_are_untouched(self):
        """10.30 fixes the interpretability of the clock; the clock moves by contract re-cut only."""
        self.assertEqual(float(_constant(self.HARNESS, "DEFAULT_BUDGET_S")), 50.0,
                         "the delivered guard moved off the 50 s that contract 10.8 allocates")
        #: The re-cut is only honest while the gate still bites: the guard stays inside the
        #: 60 s ceiling the user set, the --full tier keeps its own number, a run that trips
        #: the guard still exits 3, and it still refuses to record a tier it did not finish.
        self.assertEqual(float(_constant(self.HARNESS, "HARD_BUDGET_S")), 60.0,
                         "the 60 s ceiling the user set moved; 10.8 owns that number")
        self.assertLess(float(_constant(self.HARNESS, "DEFAULT_BUDGET_S")),
                        float(_constant(self.HARNESS, "HARD_BUDGET_S")),
                        "a guard at or above the 60 s ceiling cannot be exceeded, so it stops being a gate")
        selftest_source = _source(self.SELFTEST)
        self.assertIn("FULL_BUDGET_S = 120.0", selftest_source, "the --full guard moved as well")
        for name, value in (("EXIT_OK", 0), ("EXIT_FAILURES", 1), ("EXIT_HARNESS", 2), ("EXIT_BUDGET", 3), ("EXIT_ASSETS", 4)):
            self.assertEqual(int(_constant(self.SELFTEST, name)), value, "%s changed: 10.30 keeps the exit codes" % name)
        self.assertIn("budget.exceeded()", selftest_source.replace("exceeded()", "exceeded()"),
                      "the budget stop has to keep refusing the tier exactly as before")

    #: ---- contract 10.31: one sample is no longer a record, the pair is ----
    def test_the_run_samples_the_machine_at_both_ends(self):
        """Three sampling sites, and the guard-trip one has to stay reachable.

        The start sample is the machine the run began on; the trip sample is the machine that
        stopped it; the finish sample is the machine its seconds describe.  Dropping any one of
        them is not a wording change, it is a run that records a tier it cannot explain, so the
        rule here is about the calls themselves rather than about the text they print.
        """
        main = _module_function(self.SELFTEST, "main")
        samples = _calls_any(main, "load_witness")
        self.assertGreaterEqual(
            len(samples), 3,
            "the run takes %d load_witness() samples; 10.31 needs a start sample, one on the "
            "guard-trip path and one on the normal finish: lines %s"
            % (len(samples), sorted(call.lineno for call in samples)),
        )
        tripped = [
            (node, handler)
            for node in ast.walk(main)
            if isinstance(node, ast.Try) and _calls_any(node, "run_suites")
            for handler in node.handlers
            if "BudgetExceeded" in _names_in(handler.type) and _calls_any(handler, "load_witness")
        ]
        self.assertEqual(
            len(tripped), 1,
            "the guard-trip path no longer takes its own sample around the suite loop, so a "
            "stopped run would print only the machine it started on (matches: %s)"
            % sorted(handler.lineno for _node, handler in tripped),
        )
        recorded = _first_call_any(main, "record_tier")
        self.assertIsNotNone(recorded, "main() no longer records a tier, so no sample reaches the ledger")
        self.assertTrue(
            all(sample.lineno < recorded.lineno for sample in samples),
            "every sample has to be taken before the record is written: samples %s, record %s"
            % (sorted(sample.lineno for sample in samples), recorded.lineno),
        )
        start = min(samples, key=lambda call: call.lineno)
        first_case = _first_call_any(main, "run_suites")
        self.assertIsNotNone(first_case, "main() no longer runs the suites")
        self.assertLess(start.lineno, first_case.lineno, "the start sample must precede the cases it describes")
        self.assertGreater(
            tripped[0][1].lineno, first_case.lineno,
            "the trip sample follows the suites it describes, it is not the start sample renamed",
        )

    def test_the_end_sample_never_buys_the_run_more_time(self):
        """The pair explains a stopped run; it may not decide whether the run stopped.

        ``total_ms`` and the guard verdict are read into ``over_guard`` before the finish sample
        is taken, so the extra ~0.07 s of the second reading cannot turn a green run into a trip
        or move the printed seconds.  Reordering those two statements is the way this guarantee
        quietly disappears, so the order is pinned here.
        """
        main = _module_function(self.SELFTEST, "main")
        total = None
        guard = None
        for node in ast.walk(main):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "total_ms":
                        total = node.lineno
                    if isinstance(target, ast.Name) and target.id == "over_guard":
                        guard = node.lineno
        self.assertIsNotNone(total, "main() no longer snapshots its own seconds before reporting")
        self.assertIsNotNone(guard, "the guard verdict is no longer snapshotted in over_guard")
        finish = [call for call in _calls_any(main, "load_witness") if call.lineno > guard]
        self.assertTrue(finish, "the finish sample is gone; the ledger would record no end reading")
        self.assertLess(
            guard, min(call.lineno for call in finish),
            "the guard verdict has to be taken before the end sample runs, not after it: "
            "over_guard line %s, end sample line %s" % (guard, min(call.lineno for call in finish)),
        )
        self.assertTrue(
            any(isinstance(node, ast.If) and _names_in(node.test) == {"witness_end"} and _calls_any(node, "load_witness")
                for node in ast.walk(main)),
            "the finish sample is no longer guarded by ``if witness_end is None``, so a stopped run "
            "would overwrite the sample the guard took",
        )

    def test_the_record_call_site_and_the_refusal_both_state_the_pair(self):
        """Every place a record is written or refused has to name both samples, not one."""
        main = _module_function(self.SELFTEST, "main")
        recorded = _first_call_any(main, "record_tier")
        keywords = {arg.arg for arg in recorded.keywords}
        self.assertIn("witness_end", keywords, "record_tier is called without the end sample: %s" % sorted(keywords))
        printed = _calls_any(main, "witness_pair_note")
        described = _calls_any(main, "describe_witness")
        self.assertTrue(described, "the run prints no witness line at all, so there is no pair to check")
        ended = max(described, key=lambda call: call.lineno)
        self.assertTrue(
            [call for call in printed if call.lineno > ended.lineno],
            "the finished-run pair line no longer follows the end sample it summarises: pair %s, end print %s"
            % (sorted(call.lineno for call in printed), ended.lineno),
        )
        stopped = [
            node
            for node in ast.walk(main)
            if isinstance(node, ast.If) and _names_in(node.test) == {"exceeded"} and _calls_any(node, "witness_pair_note")
        ]
        self.assertEqual(
            len(stopped), 1,
            "the guard-trip branch no longer prints the pair, so a stopped run states the machine "
            "once instead of twice (branches: %s)" % sorted(node.lineno for node in stopped),
        )
        self.assertGreaterEqual(
            len(_calls_any(main, "witness_pair_note")), 2,
            "the refusal line and the finished-run line are two separate prints of the pair",
        )
        body = _module_function(self.SELFTEST, "record_tier")
        gated = {
            node.operand.args[0].id
            for node in ast.walk(body)
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)
            and isinstance(node.operand, ast.Call)
            and isinstance(node.operand.func, ast.Name) and node.operand.func.id == "isinstance"
            and node.operand.args and isinstance(node.operand.args[0], ast.Name)
        }
        self.assertEqual(
            gated, {"witness", "witness_end"},
            "record_tier refuses on %s; 10.31 requires it to refuse on both samples" % sorted(gated),
        )
        stored = {
            node.value
            for node in ast.walk(body)
            if isinstance(node, ast.Constant) and node.value in ("witness", "witness_end")
        }
        self.assertEqual(stored, {"witness", "witness_end"}, "the ledger entry stores %s" % sorted(stored))
        invented = [
            node.value
            for node in ast.walk(body)
            if isinstance(node, ast.Constant) and isinstance(node.value, float) and node.value == 1.0
        ]
        self.assertEqual(invented, [], "a missing end sample must never be defaulted to 1.0: %s" % invented)
        payload_keys = {
            node.value
            for node in ast.walk(main)
            if isinstance(node, ast.Constant) and node.value in ("witness", "witness_end")
        }
        self.assertEqual(
            payload_keys, {"witness", "witness_end"},
            "the machine-readable record lost one side of the pair: %s" % sorted(payload_keys),
        )

    def test_the_pair_wording_names_both_moments(self):
        """A number with no moment attached is the contract 10.30 sentence, not the 10.31 one."""
        note = _module_function(self.SELFTEST, "witness_note")
        text = {
            node.value
            for node in ast.walk(note)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        self.assertTrue(any("when the run ended" in chunk for chunk in text), sorted(text))
        self.assertTrue(
            any("end sample unmeasured" in chunk for chunk in text),
            "a pre-10.31 entry has to be printed as a half-record, not repaired: %s" % sorted(text),
        )
        self.assertTrue(any("not recorded" in chunk for chunk in text), sorted(text))
        pair = _module_function(self.HARNESS, "witness_pair_note")
        params = [arg.arg for arg in pair.args.args]
        self.assertEqual(params, ["start", "end"], "the pair note takes the two readings in run order: %s" % params)
        pair_text = {
            node.value
            for node in ast.walk(pair)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        self.assertTrue(any("unmeasured" in chunk for chunk in pair_text), sorted(pair_text))
        self.assertTrue(any(chunk.startswith("load witness pair") for chunk in pair_text), sorted(pair_text))
        described = _module_function(self.HARNESS, "describe_witness")
        described_params = [arg.arg for arg in described.args.args]
        self.assertEqual(
            described_params, ["witness", "label"],
            "describe_witness keeps its contract 10.30 first argument and gains only a label: %s" % described_params,
        )
        witness_fn = _module_function(self.HARNESS, "load_witness")
        self.assertEqual(
            [arg.arg for arg in witness_fn.args.args],
            ["bursts"],
            "10.31 keeps load_witness() importable with a compatible signature: it takes bursts and nothing else",
        )
        self.assertEqual(
            len(witness_fn.args.defaults), 1,
            "bursts keeps its default, so a bare harness.load_witness() is still the whole train",
        )
        self.assertEqual(
            len(described.args.defaults), 1,
            "describe_witness gained label as an optional second argument, not a required one",
        )

    def test_a_missing_end_sample_has_a_case_and_a_number_of_its_own(self):
        """The refusal for one half of the pair needs a test, or the next edit deletes the branch."""
        cli = os.path.join(HERE, "test_cli_end_to_end.py")
        methods = _class_methods(cli)
        self.assertIn("LoadWitnessTest", methods, "the witness class disappeared")
        cases = set(methods["LoadWitnessTest"])
        for name in (
            "test_a_record_missing_only_the_end_sample_is_refused",
            "test_the_two_samples_are_one_workload_read_twice",
            "test_a_run_without_a_witness_is_refused_and_not_defaulted",
            "test_the_ledger_entry_stores_the_witness_beside_the_seconds",
        ):
            self.assertIn(name, cases, "the pair lost the case that pins %s" % name)
        source = _source(cli)
        self.assertIn("witness_end=None", source, "no case any longer hands record_tier a missing end sample")
        self.assertIn("witness_pair_note", source, "no case any longer checks the sentence the run prints")


class Phase15CostRuleTest(unittest.TestCase):
    """Ruling 10.31 item 2: the cli trio comes back inside its slice by spending less, not less truth.

    Every trim in the delivered tier has to be a *repeated measurement*, never a removed one, and
    it has to stay trimmed.  Without a rule here the next edit can put the duplicate work back and
    nobody names the seconds again, so each of the three trims gets a sentence:

    * ``LoadWitnessTest`` samples the machine twice in ``setUpClass`` instead of once per case
      (seven samples, 485.7 ms of the cli slice in ``cache/tmp/p15_rows.txt``, 67.5 to 75.4 ms a
      sample in ``cache/tmp/p14_q2.txt``);
    * ``harness.gpu_adapter_present()`` remembers a positive answer (383.6 ms and 391.1 ms for the
      two calls the delivered trio made, both inside ``test_cli_empty_session``, in
      ``cache/tmp/p15_cost_probe.txt``);
    * the package entry case asks the child for the cli suites only, instead of importing all
      fourteen test modules to print a table of names (598.7 ms in ``cache/tmp/p14_q2.txt``).

    None of the three touches a case count, an assertion, a guard or a sleep interval, which is
    what the rules below check.
    """

    CLI = os.path.join(HERE, "test_cli_end_to_end.py")
    HARNESS = os.path.join(HERE, "harness.py")

    def test_the_witness_class_shares_two_samples_instead_of_seven(self):
        setup = _class_method(self.CLI, "LoadWitnessTest", "setUpClass")
        self.assertIsNotNone(setup, "LoadWitnessTest no longer takes its samples once for the class")
        self.assertEqual(
            len(_calls_any(setup, "load_witness")), 2,
            "the class fixture takes the pair, not one sample and not a re-sample per case",
        )
        cases = [
            name
            for name in _class_methods(self.CLI)["LoadWitnessTest"]
            if name.startswith("test_")
        ]
        retaken = []
        tree = _tree(self.CLI)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in cases:
                hits = _calls_any(node, "load_witness")
                if len(hits) > 2:
                    retaken.append("%s takes %d samples" % (node.name, len(hits)))
        self.assertEqual(
            retaken, [],
            "a case that re-samples the machine per run is the cost this ruling removed: %s" % retaken,
        )

    def test_the_adapter_probe_remembers_only_a_positive_answer(self):
        probe = _module_function(self.HARNESS, "gpu_adapter_present")
        params = [arg.arg for arg in probe.args.args]
        self.assertEqual(params, ["force"], "the adapter probe keeps a force for the suites that owe evidence")
        short = [
            node
            for node in probe.body
            if isinstance(node, ast.If)
            and "_ADAPTER_STATE" in _names_in(node.test)
            and any(isinstance(child, ast.Return) for child in ast.walk(node))
        ]
        self.assertTrue(
            short,
            "gpu_adapter_present() no longer answers from the remembered probe, so every class "
            "setup pays 388 to 743 ms again",
        )
        writes = [
            node
            for node in ast.walk(probe)
            if isinstance(node, ast.Assign) and "_ADAPTER_STATE" in _names_in(node)
        ]
        self.assertTrue(writes, "nothing writes the adapter cache, so the short circuit can never be reached")
        cached_negatives = [
            node
            for node in ast.walk(probe)
            if isinstance(node, ast.Assign)
            and "_ADAPTER_STATE" in _names_in(node)
            and any(isinstance(child, ast.Constant) and child.value is False for child in ast.walk(node))
        ]
        self.assertEqual(
            cached_negatives, [],
            "a machine with no adapter must keep being re-probed: an absent driver may answer the "
            "next time, and a remembered no is how a skipped suite outlives its reason",
        )
        self.assertTrue(
            any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict"
                for node in ast.walk(probe)),
            "the remembered dict is handed out as a copy, or a caller could rewrite the machine",
        )

    def test_the_entry_case_forwards_a_suite_filter_rather_than_a_full_listing(self):
        methods = _class_methods(self.CLI)
        self.assertIn("PackageEntryTest", methods, "the package entry class disappeared")
        body = _class_method(self.CLI, "PackageEntryTest", "test_selftest_flag_forwards_arguments")
        self.assertIsNotNone(body, "the argument-forwarding case is gone, so --selftest is unpinned")
        literals = [
            node.value
            for node in ast.walk(body)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        self.assertIn("--suite", literals, "the forwarding case no longer sends --suite: %s" % literals)
        self.assertIn("cli", literals, "the forwarding case no longer narrows to the cli suites: %s" % literals)
        self.assertIn("--list", literals, "the forwarding case no longer sends --list: %s" % literals)
        self.assertTrue(
            any("test_core_format" in text for text in literals),
            "narrowing without naming what must be absent stops proving the filter arrived",
        )

    def test_the_trims_removed_no_case_and_nothing_was_weakened(self):
        """10.31 buys seconds from repeated measurement, so the case count may only grow."""
        cli = _source(self.CLI)
        self.assertGreaterEqual(
            cli.count("def test_"), 100,
            "test_cli_end_to_end delivered 98 cases in phase 14 and the pair added two; a lower "
            "count means a case was bought back as seconds",
        )
        self.assertLessEqual(
            cli.count("@unittest.skipIf"), 2,
            "the suite never had more than the two shipped-asset conditional skips it was trimmed "
            "against; a third is a conditional skip, which 10.30 and 10.31 forbid as a way to buy "
            "time. The count may fall, because a retired case retires its skip with it",
        )
        self.assertNotIn("@unittest.skip(", cli, "an unconditional skip in the cli suite is not a trim, it is a removed promise")
        self.assertNotIn("@unittest.expectedFailure", cli, "a silenced failure is not a trim")
        self.assertEqual(
            int(_constant(self.HARNESS, "WITNESS_BURSTS")), 40,
            "the witness train itself is not shrunk to buy seconds",
        )
        self.assertEqual(
            int(_constant(self.HARNESS, "WITNESS_BURST_ITERS")), 20000,
            "the witness workload itself is not shrunk to buy seconds",
        )




class FrameEvidenceGateTest(unittest.TestCase):
    """Ruling 10.32 interface 3: pixel evidence is on demand, and the gates are counts.

    The window paints through :meth:`HeadlessController.render_to_target`, and measuring that
    door is most of a frame.  A warm 1280x800 empty-session frame on a quiet machine (load
    witness 1.03x) reported ``ms 55.85`` out of ``submit_ms 0.28`` plus ``readback_ms 1.295``
    plus ``stats_ms 53.85``, and the same frame asked for with ``pixel_evidence=False`` reported
    ``ms 0.344`` (``cache/tmp/p16_probe.txt``; the loaded asset's version of the same pair is
    ``cache/tmp/p16_probe2.txt``).  Re-measuring every interactive frame is what the user
    counted as under ten frames a second, so the measurement became a per-frame request.

    What keeps that request honest is a count and never a millisecond, because a millisecond on
    this machine only evidences what the machine was doing at the time:

    * an unmeasured frame calls the frame statistics zero times;
    * no drawn frame submits more than one pixel download;
    * an unmeasured frame reaches none of the numpy operations the full-frame ramp math is built
      from, not even through an inlined copy of it.

    Every gate drives the real door against a counting frame source and then drives it again
    asking for evidence, with the same counters, so a counter that could never have noticed is
    itself a failure.  No GPU, no Qt and no shipped asset is needed, which is what keeps the
    suite runnable in the quick tier.
    """

    CONTROLLER = os.path.join(CLI_DIR, "controller.py")
    CLASS = "HeadlessController"
    SIZE = 64
    #: The numpy entry points the frame statistics reach for, measured on an evidenced 64x64
    #: frame in ``cache/tmp/p16_probe.txt``: one ``abs``, one ``unique``, two ``median``, one
    #: ``argsort``, one ``arange``, two ``empty``, one ``stack``, and zero of every one of them
    #: for the same frame drawn without evidence.  ``asarray`` is deliberately absent: the
    #: camera path uses it on an evidenced and an unevidenced frame alike, so it discriminates
    #: nothing and would only add a way for the gate to lie.
    STATISTICS_CALLS = ("abs", "unique", "median", "argsort", "arange", "empty", "stack",
                        "repeat", "linspace")
    #: The subset the ramp deviation and the colour histogram always use, which is what the
    #: positive control has to see fire.
    CORE_STATISTICS_CALLS = ("abs", "unique", "median", "argsort", "arange", "empty", "stack")
    MEASURED_SITES = ("_frame_stats", "_frame_pixels", "_read_frame", "_validated_frame")
    DIGEST_SITES = ("_digest", "_unique_row_counts")

    def _door(self, view=None, method="render", png_path=None, **kwargs):
        """One frame through the real door, with every counter armed, as a measured triple."""
        from atreeviewer.cli import controller as controller_module

        import numpy as np

        renderer = _CountingRenderer(self.SIZE)
        session = controller_module.HeadlessController(renderer=renderer)
        tally = _Tally()
        tally.watch(controller_module.HeadlessController, self.MEASURED_SITES, "cls.")
        tally.watch(controller_module, self.DIGEST_SITES, "mod.")
        tally.watch(np, self.STATISTICS_CALLS, "np.")
        try:
            if method == "render":
                payload = session.render(self.SIZE, self.SIZE, png_path, **kwargs)
            else:
                payload = session.render_to_target(self.SIZE, self.SIZE, view, **kwargs)
        finally:
            tally.release()
            session.dispose()
        return payload, renderer, tally

    def test_an_unmeasured_frame_never_runs_the_frame_statistics(self):
        """The pump's cost has to be zero calls, not a smaller number of them."""
        payload, renderer, tally = self._door(method="render_to_target", pixel_evidence=False)
        # The counted calls come first so a break names the call that moved, not the reply
        # shape that followed from it (cache/tmp/p16_negprobe.txt, n12).
        for name in self.MEASURED_SITES + self.DIGEST_SITES:
            self.assertEqual(
                tally.counts.get("cls." + name, 0) + tally.counts.get("mod." + name, 0), 0,
                "an evidence-free frame still calls %s, which is the cost ruling 10.32 takes "
                "off the interactive path" % name,
            )
        self.assertIs(
            payload.get("pixel_evidence"), False,
            "the reply does not say it skipped the measurement, so a reader cannot tell a frame "
            "that was never measured from a measurement that went missing",
        )
        self.assertNotIn(
            "pixels", payload,
            "a frame reporting pixel_evidence false still carries a pixels block",
        )
        self.assertEqual(renderer.reads, 0, "an evidence-free frame still submitted a pixel readback")
        self.assertEqual(
            renderer.renders, 1,
            "the frame still has to be drawn, or the window shows a picture nobody produced",
        )
        # The positive control: the same door, asked for evidence, has to light the same
        # counters up, or every zero above is an empty assertion.
        evidenced, _second, control = self._door(method="render_to_target")
        self.assertIs(evidenced.get("pixel_evidence"), True, "the door's default stopped measuring")
        for name in self.MEASURED_SITES + self.DIGEST_SITES:
            self.assertGreater(
                control.counts.get("cls." + name, 0) + control.counts.get("mod." + name, 0), 0,
                "the counter for %s never fires even on a measured frame, so the zero above "
                "proves nothing" % name,
            )

    def test_no_drawn_frame_submits_more_than_one_pixel_download(self):
        """Dev2's renderer memo as a count: one download per frame this door presents.

        The four routes the door can take, measured rather than asserted: offscreen with
        evidence draws once and downloads once; offscreen without evidence draws once and
        downloads zero times, which leaves the viewport tab's own blit readback the single
        download of that frame; attached with evidence draws the canvas frame and the offscreen
        copy but downloads once, because the attached draw's numbers are overwritten by the
        offscreen reply; attached without evidence draws once and downloads zero times.
        """
        for label, view, kwargs, draws, reads in (
            ("offscreen, evidence", None, {}, 1, 1),
            ("offscreen, no evidence", None, {"pixel_evidence": False}, 1, 0),
            ("attached, evidence", object(), {}, 2, 1),
            ("attached, no evidence", object(), {"pixel_evidence": False}, 1, 0),
        ):
            payload, renderer, _tally = self._door(method="render_to_target", view=view, **kwargs)
            self.assertEqual(
                payload["draws"], draws,
                "%s: the door counted %d draws, expected %d" % (label, payload["draws"], draws),
            )
            self.assertLessEqual(
                renderer.reads, 1,
                "%s: %d readback submits for %d drawn frames, so the interactive path pays for a "
                "download whose numbers nobody reads" % (label, renderer.reads, payload["draws"]),
            )
            self.assertEqual(
                renderer.reads, reads,
                "%s: the readback count moved off the measured one, so the evidence route "
                "changed shape without saying so" % label,
            )
            self.assertEqual(
                renderer.renders, payload["draws"],
                "%s: the door's draw count is not the number of frames that were rendered" % label,
            )
            self.assertLessEqual(
                renderer.reads, payload["draws"],
                "%s: more downloads than drawn frames is not one per presented frame" % label,
            )
            self.assertEqual(
                renderer.attachments, renderer.detaching,
                "%s: a target was attached and never released, so a swapchain the caller "
                "destroys could be submitted to a second time" % label,
            )

    def test_an_unmeasured_frame_does_no_full_frame_numpy_work(self):
        """No int32 upcast, float64 ramp, deviation, hash or histogram without a request."""
        _payload, _renderer, tally = self._door(method="render_to_target", pixel_evidence=False)
        silent = {
            name: tally.counts["np." + name]
            for name in self.STATISTICS_CALLS
            if tally.counts["np." + name]
        }
        self.assertEqual(
            silent, {},
            "an evidence-free frame ran full-frame numpy: %s. Ruling 10.32 keeps the statistics "
            "off the interactive path, and an inlined copy of the math counts as on it" % silent,
        )
        _evidenced, _second, control = self._door(method="render_to_target")
        blind = [name for name in self.CORE_STATISTICS_CALLS if not control.counts["np." + name]]
        self.assertEqual(
            blind, [],
            "these numpy entry points never fire even on a measured frame, so the zero above "
            "proves nothing: %s" % blind,
        )

    def test_the_reply_names_the_evidence_it_owes(self):
        """The key is always there, never a stand-in, and the stages account for the frame time."""
        measured, _renderer, _tally = self._door(method="render_to_target")
        unmeasured, _second, _control = self._door(method="render_to_target", pixel_evidence=False)
        for label, payload, present in (("measured", measured, True), ("unmeasured", unmeasured, False)):
            self.assertIn("pixel_evidence", payload, "%s: the reply omits the evidence key" % label)
            self.assertIsInstance(payload["pixel_evidence"], bool, "%s: the evidence key is not a bool" % label)
            self.assertIs(payload["pixel_evidence"], present, "%s: the evidence key and the frame disagree" % label)
            self.assertIs("pixels" in payload, present, "%s: the pixels block and the key disagree" % label)
            self.assertIs(payload["readback_ms"] is None, not present, "%s: a readback was reported that did not happen" % label)
            self.assertIs(payload["stats_ms"] is None, not present, "%s: a statistics time was reported that did not happen" % label)
            self.assertIsInstance(payload["ms"], float, "%s: the frame left the reply without a time" % label)
            self.assertGreaterEqual(payload["ms"], payload["submit_ms"], "%s: ms no longer contains the submit" % label)
        # The reported stages are the frame, within the reply's own 3 decimal rounding: three
        # stages rounded up can overrun their sum by less than a microsecond each.
        stages = measured["submit_ms"] + measured["readback_ms"] + measured["stats_ms"]
        self.assertLessEqual(stages, measured["ms"] + 0.002, "the measured stages overrun the frame time")
        self.assertGreaterEqual(measured["ms"] + 0.002, stages, "ms contains work the reply never names")
        self.assertEqual(
            unmeasured["readback_ms"], None,
            "an unmeasured frame reports a zero readback instead of no reading (contract 9.5)",
        )
        self.assertIs(unmeasured["attached"], False, "no view was handed in, so nothing was attached")
        self.assertEqual(unmeasured["items"], 0, "a session with no asset draws no geometry")

    def test_a_png_still_downloads_the_frame_it_writes(self):
        """A frame that has to be saved reads its pixels, and still skips the statistics."""
        path = os.path.join(ROOT, "cache", "tmp", "p16_gate_frame.png").replace("\\", "/")
        payload, renderer, tally = self._door(png_path=path, pixel_evidence=False)
        self.assertIs(payload["pixel_evidence"], False, "a png request silently turned evidence on")
        self.assertEqual(renderer.reads, 1, "the png was written without downloading a frame")
        self.assertNotIn("pixels", payload, "the png request also invented a statistics block")
        self.assertEqual(
            tally.counts["cls._frame_stats"] + tally.counts["mod._digest"], 0,
            "saving a png ran the full-frame statistics, which is the cost 10.32 takes off the "
            "interactive path",
        )
        self.assertTrue(os.path.isfile(path), "the reply names a png that was not written: %s" % payload.get("png"))
        try:
            os.remove(path)
        except OSError:
            pass

    def test_the_cli_render_verb_still_always_measures(self):
        """Contract 10.2 and both acceptance doors: the wire's frame keeps its pixels.

        The default is pinned twice over, because either half can be moved alone: the keyword
        default on both frame doors, and the ``render`` verb's own call site, which must not
        start passing an evidence argument.  A flipped default would turn every pixel assertion
        in the CLI suites into a refusal that looks like a missing feature rather than a
        withdrawn request.
        """
        for name in ("render", "render_to_target"):
            method = _class_method(self.CONTROLLER, self.CLASS, name)
            labels = [arg.arg for arg in method.args.args]
            self.assertIn("pixel_evidence", labels, "%s lost the on-demand evidence keyword" % name)
            tail = len(labels) - len(method.args.defaults)
            index = labels.index("pixel_evidence") - tail
            default = method.args.defaults[index] if 0 <= index < len(method.args.defaults) else None
            self.assertTrue(
                isinstance(default, ast.Constant) and default.value is True,
                "%s no longer defaults to measuring pixels, so contract 10.2's pixels.coverage "
                "disappears for every caller that does not name the keyword" % name,
            )
        dispatch = _class_method(self.CONTROLLER, self.CLASS, "_dispatch")
        calls = [
            call
            for call in _calls_any(dispatch, "render")
            if isinstance(call.func, ast.Attribute) and call.func.attr == "render"
        ]
        self.assertTrue(calls, "the render verb no longer calls the frame door")
        for call in calls:
            self.assertEqual(
                [keyword.arg for keyword in call.keywords], [],
                "the wire's render verb now passes %s, so a CLI frame could stop measuring "
                "pixels without saying so" % [keyword.arg for keyword in call.keywords],
            )

    def test_json_safe_keeps_the_branch_order_the_reply_line_depends_on(self):
        """Ruling 10.32 wave A pins the shape of ``_json_safe``, and pins no behaviour.

        The gate is the narrowing *order*, because that is the part a reader cannot see kept: a
        numpy integer, float or bool wrapper is not a Python ``int``/``float``/``bool`` and
        ``bytes`` is not ``str``, so either group of branches moved below the JSON passthrough
        prints ``np.int64(3)`` or ``b'x'`` on the one ASCII line instead of the value.  Dropping
        the bytes branch, stopping a container branch from recursing, or decoding without
        ``replace`` all read as a change here, and the comment above the function is what names
        the order load bearing.
        """
        function = _module_function(self.CONTROLLER, "_json_safe")
        branches = _sanitizer_branches(function)
        self.assertEqual(
            [label for label, _node in branches],
            list(_SANITIZER_ORDER),
            "_json_safe no longer narrows in the order the reply line depends on: %s"
            % ([label for label, _node in branches],),
        )
        flat = [
            label
            for label, node in branches
            if label in ("dict", "list", "ndarray") and not _calls_any(node, "_json_safe")
        ]
        self.assertEqual(
            flat, [],
            "these container branches stopped sanitizing what they hold: %s" % flat,
        )
        literals = {
            node.value
            for node in ast.walk(function)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        self.assertIn("ascii", literals, "_json_safe no longer decodes bytes as ascii")
        self.assertIn("replace", literals, "_json_safe no longer replaces an undecodable byte instead of losing the reply")
        doc = ast.get_docstring(function) or ""
        for token in ("_fallback", "order", "10.32"):
            self.assertIn(token, doc, "the comment that makes the branch order load bearing lost %r" % token)
        self.assertEqual(
            _source(self.CONTROLLER).count("def _json_safe("), 1,
            "a second _json_safe means one of them is not the reply sanitizer this rule pins",
        )


_CLASS_INDEX: dict = {}
_FUNCTION_CACHE: dict = {}


def _module_function(path: str, name: str) -> ast.FunctionDef:
    """A top level function of that file, parsed once per (file, name)."""
    key = (path, name)
    if key not in _FUNCTION_CACHE:
        _FUNCTION_CACHE[key] = next(
            (node for node in _tree(path).body if isinstance(node, ast.FunctionDef) and node.name == name),
            None,
        )
    found = _FUNCTION_CACHE[key]
    if found is None:
        raise AssertionError("%s no longer defines %s()" % (os.path.basename(path), name))
    return found


def _classes_of(path: str) -> dict:
    """Every class node of one file grouped by its own name, walked once.

    ``_class_nodes`` below was asked 56 times over the handful of files this suite reads, and
    each ask walked the whole tree of a 5900 line module: 1.1 million walk steps. One walk per
    file builds the whole index, and the answer for a name is the same list of the same nodes
    in the same order; nested classes stay in it, because the walk is the one the old lookup
    did. Measured on this box, the four rules that ask went 1355 ms to 746 ms cold.
    """
    index = _CLASS_INDEX.get(path)
    if index is None:
        index = {}
        for node in ast.walk(_tree(path)):
            if isinstance(node, ast.ClassDef):
                index.setdefault(node.name, []).append(node)
        _CLASS_INDEX[path] = index
    return index


def _class_nodes(path: str, class_name: str) -> list:
    """Every class node of that name in the file, memoised; callers only read."""
    return _classes_of(path).get(class_name, [])


def _class_attribute(path: str, class_name: str, name: str):
    """The literal value of a class level assignment, resolved like a module constant."""
    symbols = _constants(path)
    for node in _class_nodes(path, class_name):
        for child in node.body:
            targets = []
            if isinstance(child, ast.Assign):
                targets = child.targets
            elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                targets = [child.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id == name and child.value is not None:
                    return _value(child.value, symbols)
    raise AssertionError("%s.%s does not define a literal %s" % (os.path.basename(path), class_name, name))


def _class_method_names(path: str, class_name: str) -> list:
    names = []
    for node in _class_nodes(path, class_name):
        names.extend(child.name for child in node.body if isinstance(child, ast.FunctionDef))
    return names


def _class_method(path: str, class_name: str, method: str) -> ast.FunctionDef:
    for node in _class_nodes(path, class_name):
        for child in node.body:
            if isinstance(child, ast.FunctionDef) and child.name == method:
                return child
    raise AssertionError("%s no longer defines %s.%s" % (os.path.basename(path), class_name, method))


def _first_executable_statement(method: ast.FunctionDef):
    """The first statement that is not the docstring."""
    for statement in method.body:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
            continue
        return statement
    return None


def _call_named(node, name: str):
    """The ``self.name()`` call this node opens with, or None."""
    if (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and node.value.func.attr == name
    ):
        return node.value
    return None


def _first_call_named(node, name: str):
    """The first call to ``.name(...)`` anywhere inside this subtree, or None."""
    for child in ast.walk(node):
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and child.func.attr == name:
            return child
    return None


def _calls_any(node, name: str) -> list:
    """Every call to ``name(...)`` in this subtree, bare or attribute form."""
    found = []
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        func = child.func
        if isinstance(func, ast.Attribute) and func.attr == name:
            found.append(child)
        elif isinstance(func, ast.Name) and func.id == name:
            found.append(child)
    return found


def _first_call_any(node, name: str):
    """The earliest such call by source line, which is the order the rules compare."""
    found = _calls_any(node, name)
    return min(found, key=lambda call: call.lineno) if found else None


#: The shape each branch of ``_json_safe`` narrows, keyed by the type its test names.  Ordered
#: by the source, because the order is the rule: the numpy wrappers are not Python scalars and
#: ``bytes`` is not ``str``, so a branch that falls past the passthrough prints a repr.
_SANITIZER_SHAPES = (
    ("dict", ("dict",)),
    ("list", ("list", "tuple")),
    ("ndarray", ("ndarray",)),
    ("integer", ("integer",)),
    ("floating", ("floating",)),
    ("np_bool", ("bool_",)),
    ("bytes", ("bytes",)),
    ("plain", ("bool", "int", "float", "str")),
)
_SANITIZER_ORDER = ("dict", "list", "ndarray", "integer", "floating", "np_bool", "bytes", "plain", "str")


def _sanitizer_branches(function) -> list:
    """``_json_safe`` as ``(shape, statement)`` pairs, in the order the function tries them.

    A chain of ifs that each return, plus the last-resort ``return str(value)``.  Read off the
    type each test mentions rather than off the line numbers, so a deleted or reordered branch
    fails the rule instead of shifting it.
    """
    branches = []
    for statement in function.body:
        if isinstance(statement, ast.If):
            names = _names_in(statement.test)
            for label, members in _SANITIZER_SHAPES:
                if names.intersection(members):
                    branches.append((label, statement))
                    break
            continue
        if isinstance(statement, ast.Return) and "str" in _names_in(statement.value):
            branches.append(("str", statement))
    return branches


class _Tally(object):
    """Count the calls that reach a name, then put the original back.

    A structural gate has to be able to notice, so it watches the call instead of the source:
    the only honest statement that an unmeasured frame does no statistics is that nothing was
    called.  Only calls made on the thread that armed the counter are counted, so a decode still
    running in a loader thread from another suite cannot be mistaken for frame work.  ``release``
    restores whatever was there, staticmethod object included, whether the body passed or not.
    """

    def __init__(self):
        self.counts = {}
        self._saved = []
        self._ident = threading.get_ident()

    def watch(self, owner, names, prefix=""):
        for name in names:
            original = owner.__dict__.get(name)
            if original is None:
                raise AssertionError("%s has no %s to count" % (getattr(owner, "__name__", owner), name))
            bare = original.__func__ if isinstance(original, staticmethod) else original
            key = prefix + name
            self.counts[key] = 0
            self._saved.append((owner, name, original))

            def wrap(bare=bare, key=key):
                def counter(*args, **kwargs):
                    if threading.get_ident() == self._ident:
                        self.counts[key] += 1
                    return bare(*args, **kwargs)
                return counter

            replacement = wrap()
            setattr(owner, name, staticmethod(replacement) if isinstance(original, staticmethod) else replacement)

    def release(self):
        for owner, name, original in reversed(self._saved):
            setattr(owner, name, original)
        del self._saved[:]


class _CountingRenderer(object):
    """A frame source that only counts, so the evidence gates need no GPU, no Qt and no asset.

    It answers the contract section 4 surface the controller uses, hands back a fixed uint8
    buffer of the size it was last given, and records every download and every draw.  Nothing in
    it is a second opinion about pixels: the gate counts calls, and the buffer exists only so the
    evidenced path has something to measure.
    """

    def __init__(self, size: int = 64) -> None:
        self.size = (int(size), int(size))
        self.reads = 0
        self.renders = 0
        self.attachments = 0
        self.detaching = 0
        self.buffer = None

    def set_camera(self, view, proj, eye):
        pass

    def set_items(self, items):
        pass

    def resize(self, width, height):
        self.size = (int(height), int(width))
        self.buffer = None

    def render(self):
        self.renders += 1
        return 0.5

    def read_pixels(self):
        self.reads += 1
        if self.buffer is None:
            import numpy as np

            height, width = self.size
            array = np.zeros((height, width, 4), np.uint8)
            array[..., 3] = 255
            self.buffer = array
        return self.buffer

    def attach_target(self, view, width, height, pixel_format):
        self.attachments += 1

    def detach_target(self):
        self.detaching += 1

    def stats(self):
        return {"frames": self.renders}

    def dispose(self):
        pass


class TestDockStoreIsolation(unittest.TestCase):
    """A window the suite builds may not archive itself into the store a person launches from.

    Ruling 10.78.  Since 10.68 let :meth:`DockManager.restore` read the archive instead of
    stamping its own defaults on the way in, whatever sits under ``PerLeafLab``/``ATreeViewer``
    *is* the arrangement the next real launch applies -- and three startup cases and one smoke
    driver were building shells without a ``settings=``, so the last of them left a
    viewport-only window in a person's store and their next launch opened as a vertical chain
    while ``layout_mode()`` said ``tabs``.

    The scan reads the AST rather than the text so a call whose arguments sit on their own
    lines still counts; :data:`BUILDERS` names only the constructors whose ``settings=`` picks
    which store is written, because a bare ``QMainWindow()`` in a dock test has no
    :class:`DockManager` behind it and cannot persist anything.  What this gate cannot see is a
    child driver carried as a source string -- ``GUI_SMOKE_DRIVER`` in
    ``test_cli_end_to_end.py`` is one, and it is the site that shipped the widest miss -- so
    that call is scoped by hand and reviewed rather than pinned here.  Cost, measured: 0.65 s
    to parse and walk all 15 ``test_*.py`` files, 0.37 s once the three files that name a
    builder are the only ones parsed -- against the 3 s CONTRACT.md 10.8 pays this group, and
    every file that could carry an offender is still read and scanned.
    """

    #: Constructors whose ``settings=`` keyword decides which dock store the window writes.
    BUILDERS = ("MainWindow", "make_window", "launch_once")

    def test_every_window_the_suite_builds_is_given_a_scratch_store(self):
        here = os.path.dirname(os.path.abspath(__file__))
        offenders = []
        for name in sorted(os.listdir(here)):
            if not (name.startswith("test_") and name.endswith(".py")):
                continue
            path = os.path.join(here, name)
            source = _source(path)
            if not any(name in source for name in self.BUILDERS):
                continue
            try:
                tree = _tree(path)
            except SyntaxError:  # pragma: no cover - a test file that will not import
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                callee = getattr(func, "attr", None) or getattr(func, "id", None)
                if callee not in self.BUILDERS:
                    continue
                segment = ast.get_source_segment(source, node) or ""
                if "settings=" in segment:
                    continue
                offenders.append("%s:%d %s()" % (name, node.lineno, callee))
        self.assertEqual(
            offenders, [],
            "these windows default to the product's own dock store, so the suite archives a "
            "window nobody opened over the arrangement a person left: %s" % (offenders,))


#: The heading the manual's own verb table sits under. ``README.md`` publishes one row per
#: grammar verb, so the table has a home in this file the way the coverage map has one in
#: ``MATRIX_HEADING``.
_COMMANDS_HEADING = "### Commands"


def _readme_commands_section() -> str:
    """The text under README's ``### Commands`` heading -- the manual's own verb table."""
    text = _source(README)
    if _COMMANDS_HEADING not in text:
        raise AssertionError("README.md no longer has a '%s' section" % _COMMANDS_HEADING)
    rest = text.split(_COMMANDS_HEADING, 1)[1]
    end = rest.find("\n### ")
    return rest[:end] if end != -1 else rest


def _readme_verbs() -> list:
    """The verbs the README commands table publishes, in the order it publishes them."""
    return [
        match
        for line in _readme_commands_section().splitlines()
        for match in re.findall(r"^\| `([A-Za-z_][A-Za-z0-9_]*)`", line)
    ]


#: A stand-in for an escaped table pipe while a row is split, so ``true \\| false`` inside a cell
#: stays inside that cell.
_PIPE_MARK = "<<pipe>>"


def _readme_cell(verb: str) -> str:
    """One verb row's usage cell, with its backticks and pipe escapes undone."""
    for line in _readme_commands_section().splitlines():
        if line.startswith("| `%s` |" % verb):
            cells = line.replace("\\|", _PIPE_MARK).strip().strip("|").split("|")
            if len(cells) > 1:
                return cells[1].replace(_PIPE_MARK, "|").strip().strip("`")
    raise AssertionError("README.md's commands table has no '%s' row" % verb)


class ManualVerbTableTest(unittest.TestCase):
    """The manual half of 10.21: README's verb table is the grammar, row for row.

    ``RequirementMatrixTest.test_no_verb_is_left_outside_the_map`` proves a verb is covered
    by a requirement, and the map's rows live in ``tests/test_cli_end_to_end.py``. Neither
    view is the page a person reads when they ask what the REPL answers, and until now
    nothing bound that page to anything: a verb could join the grammar, collect its map row
    and its frames, and never appear in ``README.md``. This rule holds the table to the same
    posture ``test_the_readme_matrix_mirrors_the_map_row_for_row`` holds the coverage map to
    -- the published rows mirror the data in both directions and in order -- because the
    reason a verb is added at all is that a user is meant to be able to read it somewhere.

    The usage and description columns stay prose this file does not parse. The README table
    condenses ``pick``'s whole usage paragraph into one cell, so pinning the text would
    fail a manual that reads better than the grammar does. Only the names are claimed.
    """

    def test_the_readme_verb_table_matches_the_grammar(self):
        published = _readme_verbs()
        grammar = list(protocol.COMMAND_NAMES)
        missing = [name for name in grammar if name not in published]
        self.assertEqual(
            missing,
            [],
            "the grammar answers %s and README.md's commands table never publishes it"
            % ", ".join(missing),
        )
        unanswering = [name for name in published if name not in grammar]
        self.assertEqual(
            unanswering,
            [],
            "README.md publishes %s, which atreeviewer/cli/protocol.py does not answer; the "
            "table follows the grammar, so either the verb lands in the grammar or the row "
            "comes back out of the manual" % ", ".join(unanswering),
        )
        self.assertEqual(
            published,
            grammar,
            "README.md lists the verbs in an order the grammar does not: have %s, want %s"
            % (", ".join(published), ", ".join(grammar)),
        )
        print("manual verb table: %d rows mirror %d grammar verbs" % (len(published), len(grammar)))


# ---------------------------------------------------------------------------
# README's ARP half: the published parameter table, and the counts the prose claims
# ---------------------------------------------------------------------------

#: One row of the manual's ARP parameter table: a key, one of ``params.KINDS``, its default and its
#: legal values.  The table is located by row shape instead of by heading because its heading is
#: Chinese -- ``README.md`` is one of ``tools/check_ascii.py``'s translated paths, this file is not --
#: and because a table row whose second cell is one of the six kind words is this table and nothing
#: else.  The same scan found 49 rows and no other on the page when the rule was written, which is
#: what lets a new parameter be reported as an absent row rather than as a parsing surprise.
_ARP_ROW = re.compile(
    r"^\| `([A-Za-z0-9_.]+)` \| (bool|float|count|mode|color|direction) \| (.*?) \| (.*?) \|$")

#: The separator a float row puts between its range and its step: the full-width comma plus the two
#: characters for "step length", spelled out because this file may not hold non-ASCII bytes.
_ARP_STEP_WORD = "\uff0c\u6b65\u957f"

#: The manual's claims, each pattern a sentence's own punctuation plus its digits and names, so the
#: rule reads the page the way a person does.  A Chinese sentence is quoted here as the escapes it
#: is written with; ``tools/check_ascii.py`` keeps this file ASCII and ``README.md`` translated.
#:
#: "the parameter table is N keys"
_ARP_KEYS_CLAIM = re.compile(r"\u53c2\u6570\u8868\u662f (\d+) \u4e2a\u952e")
#: "those N groups of ``params.ARP_GROUPS``"
_ARP_GROUPS_CLAIM = re.compile(r"`params\.ARP_GROUPS` \u90a3 (\d+) \u4e2a\u5206\u7ec4")
#: "of N keys, M have an upstream, and only `x` waits for nobody"
_ARP_GATE_CLAIM = re.compile(
    r"(\d+) \u4e2a\u952e\u91cc (\d+) \u4e2a\u6709\u4e0a\u6e38\uff0c\u53ea\u6709 "
    r"`([A-Za-z0-9_.]+)`")
#: "of the <nine> bools, N default to true" -- the first count is a Chinese numeral, read below
_ARP_TRUE_CLAIM = re.compile(
    r"([\u4e00-\u5341])\u4e2a\u5e03\u5c14\u91cc (\d+) \u4e2a\u9ed8\u8ba4\u4e3a\u771f")
#: "N of them are `*.enable` (named, named, ...)" -- the manual's own line length may wrap the
#: parenthesised list onto the next line, hence the ``\s*``
_ARP_ENABLE_CLAIM = re.compile(
    r"\u5176\u4e2d (\d+) \u4e2a\u662f `\*\.enable`\s*\uff08([^\uff09]+)\uff09")
#: "the <N> that ship off are `x` and `y`" -- the numeral and the names are both read, so the count
#: is checked against the list the same sentence gives rather than against a digit of its own
_ARP_OFF_CLAIM = re.compile(
    r"\u9ed8\u8ba4\u5173\u7740\u7684([\u4e00-\u5341])\u4e2a\u662f([^\u3002]+)\u3002")
#: "N rows are marked: a, b, c", up to the full-width semicolon that ends the sentence
_ARP_INERT_CLAIM = re.compile(r"\u6807\u51fa\u6765\u7684\u6709 (\d+) \u884c\uff1a([^\uff1b]+)")
#: "then it is N rows" -- the count claimed for the state the master switch is off in
_ARP_INERT_OFF_CLAIM = re.compile(r"\u5219\u662f (\d+) \u884c")

#: Chinese numerals to ten, for the two counts the manual writes as words, plus the colloquial "two"
#: the ship-off sentence uses.  A rule that could not read "nine" would have to forbid the word, and
#: the page reads better with it than with a digit.
_CN_NUMERALS = {
    "\u4e00": 1, "\u4e8c": 2, "\u4e24": 2, "\u4e09": 3, "\u56db": 4, "\u4e94": 5,
    "\u516d": 6, "\u4e03": 7, "\u516b": 8, "\u4e5d": 9, "\u5341": 10,
}


def _readme_arp_rows() -> list:
    """Every ARP parameter row ``README.md`` publishes, as ``(name, kind, default, values)``."""
    return [
        match.groups()
        for line in _source(README).splitlines()
        for match in [_ARP_ROW.match(line)] if match
    ]


def _arp_cell_numbers(text: str) -> list:
    """The plain decimal numbers a cell holds, in order."""
    return [float(t) for t in re.findall(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text)]


def _arp_prose_names(text: str) -> list:
    """The backticked ARP-style names inside a run of prose, in order."""
    return re.findall(r"`([A-Za-z0-9_.]+)`", text)


class ReadmeArpTableTest(unittest.TestCase):
    """The manual's ARP half is the parameter table, row for row, count for count.

    SPEC 8 makes ``render/advrender/params.py`` the single authority, and
    ``test_the_protocol_arp_keys_equal_the_parameter_table`` already holds ``cli/protocol.py``'s
    spelled-out key list to it.  The page a person actually reads was outside both pins: a key could
    join the table, gain a panel row, gain a verb, and be missing from the manual, or be in the
    manual with a default the table no longer ships.  Both directions are failures here, and each
    names the key and the cell, because "the docs drifted" is not a message that says what to edit.

    The prose claims are pinned with the rows rather than apart from them.  The manual counts keys,
    groups, switches and gated rows in sentences, and a number in a sentence is the kind of claim
    that stays true for months and then does not.
    """

    @classmethod
    def setUpClass(cls):
        from atreeviewer.render.advrender import params as arp_params
        cls.params = arp_params
        cls.rows = _readme_arp_rows()
        cls.prose = _source(README)

    def test_the_published_rows_are_the_parameter_table(self):
        params = self.params
        published = [row[0] for row in self.rows]
        declared = list(params.ARP_PARAM_NAMES)
        missing = [name for name in declared if name not in published]
        self.assertEqual(
            missing, [],
            "render/advrender/params.py declares %s and README.md's ARP table has no row for it -- "
            "a key the panel shows and `arp` accepts must be in the manual" % ", ".join(missing))
        extra = [name for name in published if name not in declared]
        self.assertEqual(
            extra, [],
            "README.md's ARP table publishes %s, which the parameter table does not answer"
            % ", ".join(extra))
        self.assertEqual(
            published, declared,
            "README.md lists the ARP keys in an order the table does not: have %s, want %s -- the "
            "manual says its order is the declaration order, which is the panel's group order"
            % (", ".join(published), ", ".join(declared)))

        problems = []
        for name, kind, default, values in self.rows:
            spec = params.spec(name)
            if kind != spec.kind:
                problems.append("%s: published kind %s, table kind %s" % (name, kind, spec.kind))
                continue
            if spec.kind == params.BOOL:
                want = "true" if spec.default else "false"
                if default != want:
                    problems.append("%s: published default %s, table default %s"
                                    % (name, default, want))
                if values != "true \\| false":
                    problems.append("%s: a bool row publishes its two spellings, got %s"
                                    % (name, values))
            elif spec.kind == params.FLOAT:
                shown = _arp_cell_numbers(default)
                if len(shown) != 1 or abs(shown[0] - float(spec.default)) > 1e-9:
                    problems.append("%s: published default %s, table default %s"
                                    % (name, default, params.format_value(name, spec.default)))
                halves = values.split(_ARP_STEP_WORD)
                if len(halves) != 2:
                    problems.append("%s: a float row reads a range, the step separator and a step, "
                                    "got %s" % (name, values))
                    continue
                bounds, step = _arp_cell_numbers(halves[0]), _arp_cell_numbers(halves[1])
                if len(step) != 1 or abs(step[0] - float(spec.step)) > 1e-9:
                    problems.append("%s: published step %s, table step %s"
                                    % (name, halves[1], params.format_value(name, spec.step)))
                want = [float(spec.minimum), float(spec.maximum)]
                if len(bounds) != 2 or any(abs(a - b) > 1e-9 for a, b in zip(bounds, want)):
                    problems.append("%s: published range %s, table range %s..%s"
                                    % (name, halves[0],
                                       params.format_value(name, spec.minimum),
                                       params.format_value(name, spec.maximum)))
                if ".." not in halves[0]:
                    problems.append("%s: the range cell lost its '..': %s" % (name, halves[0]))
            elif spec.kind in (params.COUNT, params.MODE):
                spelled = [t.strip() for t in values.split("/")]
                want = [params.format_value(name, choice) for choice in spec.choices]
                if spelled != want:
                    problems.append("%s: published choices %s, table choices %s"
                                    % (name, "/".join(spelled), "/".join(want)))
                if default not in want:
                    problems.append("%s: published default %s is not one of the table's choices"
                                    % (name, default))
            else:  # color, direction: three components, compared as numbers.
                shown = _arp_cell_numbers(default)
                want = [float(c) for c in spec.default]
                if len(want) != 3 or len(shown) != 3 or any(
                        abs(a - b) > params.VECTOR_EPSILON for a, b in zip(shown, want)):
                    problems.append("%s: published default %s, table default %s"
                                    % (name, default, params.format_value(name, spec.default)))
                if spec.kind == params.COLOR and "0..1" not in values:
                    problems.append("%s: a colour row states its 0..1 bound, got %s" % (name, values))
                if spec.kind == params.DIRECTION and _arp_cell_numbers(values):
                    problems.append("%s: a direction row states no bound, got %s" % (name, values))
        self.assertEqual(
            problems, [],
            "README.md's ARP table no longer matches render/advrender/params.py:\n  "
            + "\n  ".join(problems))

    def test_the_prose_counts_match_the_table(self):
        params = self.params
        bools = [name for name in params.ARP_PARAM_NAMES
                 if params.spec(name).kind == params.BOOL]
        gated = list(params.gated_names())
        on = [name for name in bools if params.spec(name).default]
        enable_switches = [name for name in on if name.endswith(".enable")]
        off = [name for name in bools if not params.spec(name).default]

        claim = _ARP_KEYS_CLAIM.search(self.prose)
        self.assertIsNotNone(
            claim, "README.md no longer states how many keys the ARP parameter table holds")
        self.assertEqual(
            int(claim.group(1)), len(params.ARP_PARAM_NAMES),
            "README.md's key count is %s and the table declares %d"
            % (claim.group(1), len(params.ARP_PARAM_NAMES)))

        claim = _ARP_GROUPS_CLAIM.search(self.prose)
        self.assertIsNotNone(
            claim, "README.md no longer states how many groups ``params.ARP_GROUPS`` has")
        self.assertEqual(
            int(claim.group(1)), len(tuple(params.ARP_GROUPS)),
            "README.md's group count is %s and the table declares %d"
            % (claim.group(1), len(tuple(params.ARP_GROUPS))))

        claim = _ARP_GATE_CLAIM.search(self.prose)
        self.assertIsNotNone(
            claim, "README.md no longer states which rows have an upstream switch")
        self.assertEqual(
            (int(claim.group(1)), int(claim.group(2)), claim.group(3)),
            (len(params.ARP_PARAM_NAMES), len(gated), params.MASTER_KEY),
            "README.md's gate sentence is out of date: it claims %s keys and %s with an upstream "
            "besides `%s`, and params.ARP_GATES has %d keys of %d with upstreams"
            % (claim.group(1), claim.group(2), claim.group(3), len(gated),
               len(params.ARP_PARAM_NAMES)))

        claim = _ARP_TRUE_CLAIM.search(self.prose)
        self.assertIsNotNone(claim, "README.md no longer counts the switches that ship on")
        self.assertEqual(
            (_CN_NUMERALS.get(claim.group(1)), int(claim.group(2))), (len(bools), len(on)),
            "README.md's bool sentence counts its switches and its true defaults as %s and %s "
            "while the table has %d bool keys of which %d default to true"
            % (claim.group(1), claim.group(2), len(bools), len(on)))

        claim = _ARP_ENABLE_CLAIM.search(self.prose)
        self.assertIsNotNone(claim, "README.md no longer names the `*.enable` rows that ship on")
        self.assertEqual(
            (int(claim.group(1)), _arp_prose_names(claim.group(2))),
            (len(enable_switches), [name.split(".")[0] for name in enable_switches]),
            "README.md's `*.enable` list is %s and the table ships on %s"
            % (", ".join(_arp_prose_names(claim.group(2))),
               ", ".join(name.split(".")[0] for name in enable_switches)))

        claim = _ARP_OFF_CLAIM.search(self.prose)
        self.assertIsNotNone(claim, "README.md no longer names the switches that ship off")
        self.assertEqual(
            (_CN_NUMERALS.get(claim.group(1)), _arp_prose_names(claim.group(2))), (len(off), off),
            "README.md's ship-off sentence lists %s and the table's false bool defaults are %s"
            % (", ".join(_arp_prose_names(claim.group(2))), ", ".join(off)))

    def test_the_claimed_inert_rows_are_the_marked_rows(self):
        """The gated rows the manual enumerates, in the state it says it enumerated them in.

        The sentence used to claim the list was what the shipped state marks, and the shipped state
        is ``enable`` off -- where 48 of 49 rows are dim and the ten named rows are not among them as
        a distinct set.  Both counts are pinned now, so the sentence has to say which state it means.
        """
        params = self.params
        claim = _ARP_INERT_CLAIM.search(self.prose)
        self.assertIsNotNone(
            claim, "README.md no longer enumerates the rows ``arp enable`` alone leaves inert")
        named = _arp_prose_names(claim.group(2))
        want = list(params.inert_names({**params.defaults(), params.MASTER_KEY: True}))
        self.assertEqual(
            (int(claim.group(1)), named), (len(want), want),
            "README.md marks %d rows (%s) with `enable` up and the table holds back %d (%s)"
            % (int(claim.group(1)), ", ".join(named), len(want), ", ".join(want)))

        claim = _ARP_INERT_OFF_CLAIM.search(self.prose)
        self.assertIsNotNone(
            claim, "README.md no longer states how many rows the shipping default holds back")
        want = list(params.inert_names(params.defaults()))
        self.assertEqual(
            int(claim.group(1)), len(want),
            "README.md claims %s rows are inert at the shipped default and the table holds back %d"
            % (claim.group(1), len(want)))
        self.assertNotIn(
            params.MASTER_KEY, want,
            "the master switch is counted as inert, so the manual's exception sentence is wrong")

    def test_the_command_rows_publish_the_grammar_they_answer(self):
        """The two rows this wave owns say what ``protocol.py`` says, and list the same universe.

        ``ManualVerbTableTest`` pins the verb names; the usage cells were left to prose because the
        manual condenses ``pick``.  ``arp`` and ``tab`` are not condensed -- their cells are the
        grammar string -- so the keys and the tab kinds a person reads are the ones the parser
        answers, with no fourth list to keep in step.
        """
        for verb in ("arp", "tab"):
            usage = dict((name, u) for name, u, _doc in protocol.COMMANDS)[verb]
            self.assertEqual(
                _readme_cell(verb), usage,
                "README.md's `%s` row and atreeviewer/cli/protocol.py's usage string drifted:\n"
                "  have: %s\n  want: %s" % (verb, _readme_cell(verb), usage))
        window = _constants(os.path.join(ROOT, "atreeviewer", "ui", "main_window.py"))
        kinds = re.search(r"new <([a-z_|]+)>", _readme_cell("tab"))
        self.assertIsNotNone(
            kinds, "README.md's `tab` row no longer lists the kinds inside new <...>")
        self.assertEqual(
            kinds.group(1).split("|"), list(window["TAB_KINDS"]),
            "README.md offers the tab kinds %s and ui/main_window.py registers %s"
            % (kinds.group(1), ", ".join(window["TAB_KINDS"])))
        arp_cell = _readme_cell("arp")
        for spelling in ("reset", "[key]", "[value]"):
            self.assertIn(
                spelling, arp_cell,
                "README.md's `arp` row stopped publishing the `%s` form the verb answers" % spelling)


# ---------------------------------------------------------------------------
# 10.113 -- what a parameter panel may print, and what its controls may look like
# ---------------------------------------------------------------------------

#: The Qt classes 10.113's wheel clause names: the two editable number controls a parameter row
#: builds.  A combo already has its sweep, 10.53's, in ``tests/test_ui_docks.py``.
_EDITABLE_SPINNERS = ("QSlider", "QDoubleSpinBox")

#: A property name whose presence makes a string a sheet rather than prose that quotes one.
_QSS_PROPERTIES = (
    "border", "color", "background", "padding", "margin", "font", "width", "height",
    "subcontrol", "image", "outline", "spacing", "qline", "selection", "position",
)


def _docstring_nodes(tree):
    """Every docstring literal node in a module, by identity.

    The sheet sweep reads string constants, and the ``ui`` package's docstrings quote CSS at
    length -- :mod:`atreeviewer.ui.icons` opens with a paragraph about ``::down-arrow`` and
    ``theme.py``'s own blocks are written as docstring-shaped examples -- so a document that
    merely describes a rounded corner would otherwise read as one being set.
    """
    found = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if body and isinstance(body[0], ast.Expr):
            value = body[0].value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                found.add(id(value))
    return found


def _stylesheet_strings(path):
    """``[(lineno, text)]`` for every sheet this source file hands to Qt.

    Built on ``_tree``, so the parse is shared with every other rule in this file rather than
    paid for again.  Only a string constant with a rule block and a real property counts: a
    sheet assembled by ``.format`` still shows its literal braces, which is why the sweep reads
    the source instead of asking a live widget what it was finally styled with.
    """
    tree = _tree(path)
    skip = _docstring_nodes(tree)
    found = []
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        text = node.value
        if "{" in text and "}" in text and any(p in text for p in _QSS_PROPERTIES):
            found.append((node.lineno, text))
    return found


def _normalise_hex(spelling):
    """A hex colour the way ``theme._parse_hex`` reads one, so the sweep is not stricter or
    looser than the palette it is checked against: three digits expand, the alpha pair of an
    eight digit form is dropped, everything lowercases."""
    value = str(spelling).lstrip("#").lower()
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) == 8:
        value = value[:6]
    return value


def _palette_hexes():
    from atreeviewer.ui import theme
    allowed = {_normalise_hex(value) for value in theme.PALETTE.values()}
    assert allowed, "theme.PALETTE answered with no colour at all"
    return allowed


def _base_names(node):
    """The class names ``node`` inherits, as written."""
    return [_callee_reference(base) for base in node.bases if _callee_reference(base)]


def _callee_reference(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _ignores_wheel(path, name, seen=None):
    """Whether ``name`` overrides ``wheelEvent`` to hand the event back, itself or via a base.

    The 10.53 mechanism, read off the tree: one method whose body calls ``ignore()`` on the
    event.  Bases are followed only inside the same file, because a Qt class outside it is what
    the sweep is looking for.
    """
    if seen is None:
        seen = set()
    if name in seen:
        return False
    seen.add(name)
    for node in _class_nodes(path, name):
        for item in node.body:
            if isinstance(item, ast.FunctionDef) and item.name == "wheelEvent":
                if _first_call_named(item, "ignore") is not None:
                    return True
        for base in _base_names(node):
            if _ignores_wheel(path, base, seen):
                return True
    return False


def _spinner_sites(path):
    """Every construction of an editable number control: ``(lineno, called, qt_base, owner)``.

    Both the plain Qt classes and the file's own subclasses of them count as sites.  That is
    what keeps the sweep alive after the restyle rather than only before it: a panel that has
    moved every row onto a themed control leaves this list with the same number of entries, each
    naming the class it now builds, so an empty list means the sweep found no controls -- which
    for a parameter panel with float rows is a finding, never a pass.

    The Qt base is carried alongside the called name because the two answer different questions:
    "does this site hand the notch back" is about the class it builds, and "did the file have a
    lane to build with" is about the class it descends from.  The enclosing method is reported
    too, since a panel builds its controls one factory per kind and "``_build_row`` line 864" is
    the sentence that says where to look.
    """
    tree = _tree(path)
    classes = _classes_of(path)
    lanes = _number_lane_names(path)
    sites = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        name = node.func.id
        if name in _EDITABLE_SPINNERS:
            sites.append((node.lineno, name, name, _enclosing_callable_name(tree, node)))
        elif name in classes and name in lanes:
            sites.append((node.lineno, name, lanes[name],
                          _enclosing_callable_name(tree, node)))
    return sorted(sites)


def _number_lane_names(path):
    """``{in-file class: the Qt number class it descends from}``, transitively.

    A panel is allowed to build a subclass of its own themed control; what it is not allowed to
    build is the Qt class the wheel clause is about.  Resolving the descent is how the sweep
    tells a lane that exists from a site that skipped it.
    """
    lanes = {}
    classes = _classes_of(path)

    def resolve(name, seen):
        if name in lanes or name in _EDITABLE_SPINNERS or name in seen:
            return lanes.get(name) if name in _EDITABLE_SPINNERS else None
        seen.add(name)
        for node in classes.get(name, []):
            for base in _base_names(node):
                if base in _EDITABLE_SPINNERS:
                    lanes[name] = base
                    return base
                parent = resolve(base, seen)
                if parent:
                    lanes[name] = parent
                    return parent
        return None

    for name in classes:
        resolve(name, set())
    return lanes


def _themed_lane_for(path, qt_base):
    """In-file classes that descend from ``qt_base`` and hand the wheel back."""
    return sorted(name for name, base in _number_lane_names(path).items()
                  if base == qt_base and _ignores_wheel(path, name))


def _enclosing_callable_name(tree, target):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for child in ast.walk(node):
                if child is target:
                    return node.name
    return "<module>"


def _qt_live():
    """Import Qt for the two live sweeps, or report that this tree has no GUI."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication  # noqa: F401
    except Exception:
        return False
    return True


def _build_arp_panel():
    """A real :class:`AdvancedRenderTab` with no session behind it.

    The constructor takes the bridge as an optional plain reference and probes every door with
    ``getattr``, so a panel with nothing behind it still lays out all fifty rows -- which is the
    point: a tooltip ceiling is a property of the rows, not of the session they report on.
    """
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from atreeviewer.ui.advanced_render import AdvancedRenderTab
    return AdvancedRenderTab()


def _widget_texts(widget):
    """``[(objectName, className, toolTip, labels)]`` for a widget and everything under it.

    ``findChildren`` is the walk :meth:`test_ui_docks` uses for the same reason: it reaches the
    controls a factory built three frames down, and it reaches them whether or not the panel
    kept a Python reference to them.
    """
    from PySide6.QtWidgets import QLabel, QWidget
    rows = []
    for item in [widget] + list(widget.findChildren(QWidget)):
        try:
            tip = item.toolTip()
            name = item.objectName()
        except RuntimeError:  # pragma: no cover - a wrapper deleted during the walk
            continue
        labels = []
        if isinstance(item, QLabel):
            labels.append(item.text())
        rows.append((name or type(item).__name__, type(item).__name__, tip or "", labels))
    return rows


def _dispose_panel(widget):
    try:
        if hasattr(widget, "dispose"):
            widget.dispose()
    except Exception:  # pragma: no cover - teardown of a half built panel
        pass
    try:
        widget.setParent(None)
        widget.deleteLater()
    except Exception:  # pragma: no cover - wrapper already delivered
        pass


class ArpPanelHygieneTest(unittest.TestCase):
    """CONTRACT.md 10.113: the shape rules every parameter panel in this app is built to.

    Five clauses, and each has an assertion here rather than a comment.  Three of them read
    source text through the machinery this file already runs -- ``_source``, ``_tree``,
    ``_constants``, ``_class_nodes`` and a plain ``ast`` walk -- so no second scanner exists for
    the ARP panel alone, and two walk a live :class:`AdvancedRenderTab`, because a tooltip is a
    property Qt computes per control and a source line cannot say what the panel's three mark
    lanes will each write into it.

    The panel, the theme and the icon lane belong to other worktrees in this wave, so the two
    assertions that describe the *restyled* panel skip rather than fail while that merge is in
    the air.  ``_restyle_landed`` is the readiness probe, and it is a fact about the panel
    rather than this file's opinion of it: the restyle is the change that makes
    :mod:`atreeviewer.ui.arp_strings` the only door through which the panel prints a parameter's
    text, so a panel that does not name the module has not been restyled yet.  A skip is a gate
    that has not been fed, not one that passed -- 10.23 -- and each note here says what to look
    for and what the unlanded state measured.

    The sheet sweep and the wheel sweep are the two clauses that are already enforceable across
    the shipped tree, and the sheet sweep is not a preference: it reads back what
    ``theme.UNIVERSAL`` at ``atreeviewer/ui/theme.py:65`` already promises and no test had ever
    checked.
    """

    PANEL = os.path.join(ROOT, "atreeviewer", "ui", "advanced_render.py")
    STRINGS = os.path.join(ROOT, "atreeviewer", "ui", "arp_strings.py")
    UI_DIR = os.path.join(ROOT, "atreeviewer", "ui")

    #: Terminal punctuation, which is what separates one sentence from the next on a label.
    _SENTENCE = re.compile(r"[.!?](?:\s|$)")

    # ------------------------------------------------------------ readiness
    def _restyle_landed(self):
        """Whether the panel imports :mod:`.arp_strings` for real, as an import statement.

        This used to be ``"arp_strings" in _source(self.PANEL)``.  A substring test on a file
        whose comments name the modules it is waiting for is not a readiness probe: measured on
        ``arp-ui-sentences``, one docstring that merely mentioned the module flipped four skipped
        gates into live failures, because the sentence and tooltip ceilings then ran against a
        panel that still routed nothing through the module.  An AST scan asks the one question the
        clause actually makes a promise about -- does the panel import it -- and cannot be moved
        by prose.
        """
        if not os.path.isfile(self.STRINGS):
            return False
        try:
            tree = ast.parse(_source(self.PANEL))
        except SyntaxError:
            return False
        for node in ast.walk(tree):
            if isinstance(node, (ast.ImportFrom, ast.Import)):
                # ``from . import arp_strings`` carries no module string at all -- the package
                # is implicit and the name lives in the alias list.  Reading only node.module
                # made the panel's real import invisible and put the gates back to skipping.
                base = str(node.module or "") if isinstance(node, ast.ImportFrom) else ""
                if base.split(".")[-1] == "arp_strings":
                    return True
                if any(str(a.name).split(".")[-1] == "arp_strings" for a in node.names):
                    return True
        return False

    def _await_restyle(self, clause, evidence):
        self.skipTest(
            "10.113's %s waits on the ARP restyle: advanced_render.py does not yet import "
            "atreeviewer.ui.arp_strings, so the panel still prints params.py's prose verbatim. "
            "Measured on 966f441: %s. This assertion runs the day that import lands."
            % (clause, evidence))

    @staticmethod
    def _sentence_count(text):
        return len(ArpPanelHygieneTest._SENTENCE.findall(" ".join((text or "").split())))

    # ------------------------------------------------------ no prose, one line
    def test_the_panel_stacks_no_prose_paragraph_in_its_layout(self):
        """A panel is controls plus headings; an explanation goes elsewhere.

        Three probes of the same clause, because prose leaves three different footprints: the
        constants that hold it, the labels that print it, and the wrap that lets it reflow.
        ``setWordWrap(True)`` on a label is the decisive one -- a heading never needs to reflow,
        and a note does only because it is a paragraph.
        """
        if not self._restyle_landed():
            self._await_restyle(
                "no-prose-in-a-panel clause",
                "advanced_render.py:210 declares INERT_NOTES (two entries, 137 and 120 "
                "characters) and :273 declares MASTER_OFF_NOTE (246 characters, two "
                "sentences), and the built panel's four note labels hold 137+120+246+0 "
                "characters of prose")
        constants = _constants(self.PANEL)
        leftover = sorted(name for name in ("INERT_NOTES", "MASTER_OFF_NOTE")
                          if name in constants)
        self.assertEqual(leftover, [],
                         "advanced_render.py still declares the prose lanes %s" % leftover)
        source = _source(self.PANEL)
        self.assertNotIn(
            "_note_labels", source,
            "the panel still keeps a list of its own note labels, which is the bookkeeping "
            "a panel with no prose has no reason to carry")
        wrapped = []
        for node in ast.walk(_tree(self.PANEL)):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr != "setWordWrap":
                continue
            owner = node.func.value
            if isinstance(owner, ast.Name) and "note" in owner.id.lower():
                wrapped.append("line %d: %s.setWordWrap(...)" % (node.lineno, owner.id))
        self.assertEqual(wrapped, [],
                         "a note label is still built to reflow a paragraph: "
                         + "; ".join(wrapped))

    def test_no_label_in_the_panel_carries_more_than_one_sentence(self):
        if not self._restyle_landed():
            self._await_restyle(
                "one-sentence-per-label clause",
                "the gate note answers a shipped default with MASTER_OFF_NOTE, 246 characters "
                "and two sentences, stacked in the layout under the rows")
        if not _qt_live():
            self.skipTest("PySide6 is not importable on this tree")
        tab = _build_arp_panel()
        try:
            offenders = []
            for name, kind, _tip, labels in _widget_texts(tab):
                for text in labels:
                    count = self._sentence_count(text)
                    if count > 1:
                        offenders.append("%s: %d sentences, %r"
                                         % (name, count, " ".join(text.split())[:70]))
            self.assertEqual(offenders, [],
                             "multi-sentence labels stacked in the ARP panel's layout:\n  "
                             + "\n  ".join(offenders))
        finally:
            _dispose_panel(tab)

    # --------------------------------------------------------- the 80 ceiling
    def test_every_tooltip_the_panel_sets_is_within_the_ceiling(self):
        if not self._restyle_landed():
            self._await_restyle(
                "80 character tooltip ceiling",
                "118 of the 189 tooltips a built panel carries are longer than 80 characters, "
                "the longest 318, because :843 copies params.py's description through "
                "_single_line's own 200 character default and :564 then prepends a gate "
                "sentence to it")
        if not _qt_live():
            self.skipTest("PySide6 is not importable on this tree")
        from atreeviewer.ui import arp_strings
        self.assertEqual(arp_strings.TIP_LIMIT, 80, "10.113 fixes the ceiling at 80")
        tab = _build_arp_panel()
        try:
            over, seen = [], 0
            for name, kind, tip, _labels in _widget_texts(tab):
                if not tip:
                    continue
                seen += 1
                if len(tip) > arp_strings.TIP_LIMIT:
                    over.append("%s: %d chars, %r" % (name, len(tip), tip[:60]))
                elif arp_strings.tip(tip) != tip:
                    # A tooltip inside the ceiling must be its own fixed point, because the
                    # panel recomputes every mark on every write (10.113's idempotence clause).
                    over.append("%s: does not survive its own ceiling, %r" % (name, tip[:60]))
            # A walk that found nothing proves nothing.  The shipped panel carries hundreds of
            # tooltips, so a small count means the panel stopped explaining its rows, which is
            # its own finding rather than a pass.
            self.assertGreater(seen, 50,
                               "the walk found %d tooltips on a 50 parameter panel" % seen)
            self.assertEqual(over, [],
                             "tooltips the ceiling does not allow:\n  " + "\n  ".join(over))
        finally:
            _dispose_panel(tab)

    # ------------------------------------------------------------- the sheet
    def test_no_ui_sheet_rounds_a_corner_or_names_an_off_palette_colour(self):
        # ``theme.UNIVERSAL`` is "* { border-radius: 0; }" and ``theme.py``'s docstring states
        # "every control is a rectangle, no rounded corners anywhere".  Both have been true of
        # the shipped tree all along and nothing had ever read them back, which is how a single
        # rounded widget would have arrived: not as a decision, as an edit.
        allowed = _palette_hexes()
        problems = []
        files = [n for n in sorted(os.listdir(self.UI_DIR)) if n.endswith(".py")]
        self.assertGreater(len(files), 5, "the ui package listing came back as %s" % files)
        swept = 0
        for name in files:
            for lineno, text in _stylesheet_strings(os.path.join(self.UI_DIR, name)):
                swept += 1
                for match in re.finditer(r"border-radius\s*:\s*([^;}]+)", text):
                    value = match.group(1).strip()
                    if not re.match(r"^0(px)?$", value):
                        problems.append("%s:%d: border-radius %s" % (name, lineno, value))
                for match in re.finditer(r"#[0-9a-fA-F]{3,8}\b", text):
                    if _normalise_hex(match.group(0)) not in allowed:
                        problems.append("%s:%d: colour %s is not a theme.PALETTE value"
                                        % (name, lineno, match.group(0)))
        # Measured on this tree (arp-ui-truth): 31 sheet strings across 7 modules, of which 5
        # carry a border-radius -- all 62 declarations read 0.  The older 966f441 note said 35/9/8;
        # the sweep reads source literals, so it moves as files are added and restyled.  A sweep
        # that saw none of those is a sweep whose detector broke, and silence is how a shape rule
        # dies.
        self.assertGreaterEqual(swept, 20,
                                "the sheet detector found only %d strings in the ui package"
                                % swept)
        self.assertEqual(problems, [],
                         "sheets in atreeviewer/ui/ that break 10.113:\n  "
                         + "\n  ".join(problems))

    # ---------------------------------------------------------------- wheel
    def test_every_editable_control_the_panel_builds_ignores_the_wheel(self):
        # 10.53 ruled this for the material editor and named the mechanism -- hand the notch
        # back with ``ignore()`` so the list under the control still scrolls, and drop
        # ``Qt.WheelFocus`` so the caret does not arrive either.  10.113 extends the wording to
        # parameter panels; this is the source half of that, and it is why the panel may not
        # build a bare ``QSlider``: a slider answers a notch by moving the value it stands for,
        # which is the exact complaint 10.53 opened with, on the one row that has both a slider
        # and a field for the same parameter.
        sites = _spinner_sites(self.PANEL)
        if not sites:
            self.skipTest(
                "advanced_render.py builds no QSlider or QDoubleSpinBox through a name this "
                "sweep resolves, so it has nothing to assert yet. A parameter panel with float "
                "rows has to build both somewhere; when that door moves, this sweep moves with "
                "it -- extending it is the job, not leaving it green on an empty walk.")
        missed, unlanded = [], []
        for lineno, called, base, owner in sites:
            if _ignores_wheel(self.PANEL, called):
                continue
            if _themed_lane_for(self.PANEL, base):
                missed.append("%s@%d in %s" % (called, lineno, owner))
            else:
                unlanded.append("%s@%d in %s" % (called, lineno, owner))
        if unlanded and not missed:
            # No themed class descends from that Qt control anywhere in the file, so there is no
            # lane to be uniform about yet: this is the pre-restyle tree, not a restyle that
            # reached for the lane and missed a site.
            self.skipTest(
                "10.113's wheel clause waits on the panel's themed controls: no in-file class "
                "descending from the exposed Qt controls hands the wheel back. Measured on "
                "966f441: _ARPSpinBox at advanced_render.py:1896 already overrides wheelEvent "
                "with ignore() and every float row builds its field through _make_double_spin "
                "at :952, so the spin lane is settled; the plain QSlider at :864 is the site "
                "still exposed (%s)." % ", ".join(unlanded))
        self.assertEqual(
            missed, [],
            "editable controls on the ARP panel that still take the wheel: " + ", ".join(missed)
            + " -- a themed class already descends from the same Qt control in this file, so the "
              "lane exists and a site that does not use it is a missed site, not an unlanded merge")

    # ------------------------------------------------- the two lanes stay apart
    def test_a_stored_token_is_not_its_display_text(self):
        # The last clause, and the one with the most ways to be quietly undone: the token is the
        # CLI grammar and the ABI encoding, so params keeps answering lower case and only the
        # text on screen moves.  README's choice cells are compared against format_value by
        # ReadmeArpTableTest above, and that pin survives only while this holds.
        from atreeviewer.render.advrender import params
        table = _constant(self.STRINGS, "DISPLAY_TOKENS")
        encoded = set(params.SHADOW_MODE_CODE) | set(params.TONE_OPERATOR_CODE)
        self.assertTrue(encoded.issubset(set(table)),
                        "params encodes %s and the display table covers %s"
                        % (sorted(encoded), sorted(table)))
        for token in sorted(encoded):
            self.assertEqual(token, token.lower(), "%s is not the stored spelling" % token)
            name = "shadow.mode" if token in params.SHADOW_MODE_CODE else "tone.operator"
            self.assertEqual(params.format_value(name, token), token,
                             "format_value stopped answering the raw token for %s" % token)
            shown = table[token]
            self.assertNotEqual(shown, token,
                                "%s displays as its own value, so the combo cannot tell the "
                                "two apart and the read-back pin has nothing to catch it" % token)
            self.assertEqual(params.coerce(name, shown), token,
                             "%r handed back to params is not %r" % (shown, token))

    def test_the_strings_door_keeps_the_section_7_boundary(self):
        # 10.113 puts the ceiling in one file so the next panel adopts it instead of restating
        # it.  That only holds while the file stays importable on a tree with no GUI and no GPU
        # and while ``render`` stays out of it at import time.
        self.assertTrue(os.path.isfile(self.STRINGS),
                        "atreeviewer/ui/arp_strings.py is where 10.113's rules live")
        tree = _tree(self.STRINGS)
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                self.assertIn(node.module, ("__future__", "typing"),
                              "arp_strings imports %s at module scope" % node.module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertEqual(alias.name, "typing",
                                     "arp_strings imports %s at module scope" % alias.name)
        self.assertEqual(_constant(self.STRINGS, "TIP_LIMIT"), 80)
        self.assertEqual(_constant(self.STRINGS, "ELLIPSIS"), "...")
        with open(self.STRINGS, "rb") as handle:
            data = handle.read()
        self.assertTrue(all(byte < 0x80 for byte in data),
                        "arp_strings.py holds a byte above 0x7F")


class SuiteIsolationTest(unittest.TestCase):
    """One suite may not hand the next suite a different process.

    The delivered self test collects every suite into one interpreter, so a suite that edits
    ``os.environ`` -- or the working directory -- rewrites assertions in files it has never seen.
    That is not hypothetical: ``tools/window_frame_time.py`` advertised the gitignored
    ``<worktree>/assets/yoshino_cherry_01`` as ``ATREEVIEWER_ASSETS`` while
    ``tests/test_advrender_viewport_pump.py`` was loading it, and two asset cases in
    ``tests/test_core_format.py`` failed inside the run (``False is not true``, ``0 != 4``) while
    the same 186 cases passed alone.  ``tests/harness.py:run_suite`` now snapshots the environment
    and the directory around every suite and restores them, so the tool's own fix is belt and the
    harness is braces.  A guard nobody feeds is not evidence (10.23), so this leaks on purpose and
    reads the repair back.
    """

    PROBE = "ATREEVIEWER_SUITE_ISOLATION_PROBE"

    def _leaking_suite(self):
        probe = self.PROBE

        class Leaks(unittest.TestCase):
            def test_it_edits_the_shared_process(self):
                os.environ[probe] = "added"
                os.environ["QT_QPA_PLATFORM"] = "not-what-this-run-started-with"
                os.chdir(HERE)

        return unittest.defaultTestLoader.loadTestsFromTestCase(Leaks)

    def test_a_suite_that_edits_the_process_leaves_nothing_behind(self):
        self.assertNotIn(self.PROBE, os.environ, "the probe name must be free to poison with")
        started = dict(os.environ)
        started_cwd = os.getcwd()
        outcome = harness.run_suite("suite-isolation-probe", self._leaking_suite())
        self.assertTrue(outcome.ok, "the probe itself has to pass for its leak to be the subject: %s"
                        % outcome.notes)
        self.assertNotIn(self.PROBE, os.environ, "the probe variable survived the suite")
        self.assertEqual(os.environ.get("QT_QPA_PLATFORM"), started.get("QT_QPA_PLATFORM"),
                         "a suite overwrote a Qt platform this process did not choose")
        self.assertEqual(os.getcwd(), started_cwd, "a suite moved the working directory for the rest")
        self.assertIn(self.PROBE, outcome.leaks, "the repair is silent, so the leak goes unfixed")
        self.assertIn("<cwd>", outcome.leaks, outcome.leaks)

    def test_a_suite_that_edits_nothing_reports_no_leak(self):
        """The guard must not invent a sentence for an honest suite, or the line means nothing."""
        class Honest(unittest.TestCase):
            def test_it_only_reads(self):
                self.assertTrue(True)

        clean = harness.run_suite("suite-isolation-clean", unittest.defaultTestLoader.loadTestsFromTestCase(Honest))
        self.assertTrue(clean.ok, clean.notes)
        self.assertEqual([], clean.leaks, clean.leaks)

    def test_the_helpers_round_trip_a_single_name(self):
        state = harness.process_state()
        try:
            os.environ[self.PROBE] = "one"
            leaked = harness.restore_process_state(state)
            self.assertEqual([self.PROBE], leaked, leaked)
            self.assertNotIn(self.PROBE, os.environ)
            os.environ[self.PROBE] = "two"
            self.assertEqual([self.PROBE], harness.restore_process_state(state), "a re-add is a leak too")
        finally:
            harness.restore_process_state(state)


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
