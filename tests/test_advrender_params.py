"""Lock the ARP parameter model (owner dev1).

Run it directly, no pytest needed::

    py -X utf8 -m unittest tests.test_advrender_params

``atreeviewer/render/advrender/params.py`` is the single source of truth for the 50
ARP parameters: the panel builds its widgets from it, the CLI validates against it, the
controller stores its ``defaults()`` as session state, and ``abi.py`` packs it into the
``ArpParams`` uniform.  That is four consumers on one table, so this suite pins the
properties all four rely on rather than any individual value.

Seven families of assertion, one class each:

``TableModelTest``
    The table is well formed: unique names, every group used, kinds from the declared
    set, a label narrow enough for the panel's name column, a one-line hint of at most
    ``HINT_LIMIT`` characters for the tooltip, a description nobody can mistake for a
    placeholder, defaults inside their own range, count choices ascending, mode tokens
    exactly the code map's keys.

``RoundTripTest``
    The CLI promise: ``format_value`` writes a token ``parse`` reads back to the same
    stored value, exactly for every default and for every float bound, and within
    ``VECTOR_EPSILON`` for a slider position or a triple.  A panel spin box and an
    ``arp`` command have to agree, or a saved session re-reads as a different picture.

``RefusalTest``
    Out of range is a refusal, not a clamp, and the sentence says so on one ASCII line
    naming the parameter.  This is the behaviour ``arp`` replies with, and the only place
    the contract's single-line-ASCII rule for refusals is checked for this module.

``NormalizeChangedTest``
    ``normalize`` completes a partial state without touching the caller's dict, and
    ``changed`` reports exactly the names that moved, in declaration order, treating a
    vector inside ``VECTOR_EPSILON`` as still and an illegal value as a change.  The
    renderer's cache policy hangs off this: a frame whose shadow resolution did not move
    must not repaint the shadow map.

``LaneTableTest``
    Every parameter owns lanes in ``ArpParams`` exactly once: the three tables are
    disjoint, dense over ``0..ARPPARAMS_LANES - 1``, word aligned where a vector needs it,
    and the block size follows from the lane count.  ``tests/test_advrender_abi.py``
    compares the same tables against ``shaders/arp_abi.wgsl``; this class only needs the
    table to be internally sound, which is the half that a missing lane would break.

``GateTableTest``
    ``ARP_GATES`` covers all 50 keys, every gate names a switch or a mode that can hold the
    value it asks for, and each reason is one clause for the nearest gate: one ASCII line under
    the tooltip's ``SENTENCE_LIMIT`` that names the switch it blames by its label and never by its
    key.  The families themselves are asserted by their exact sentence -- the ground behind
    ``ground.enable``, eleven shadow rows behind ``shadow.enable``, the filter lanes behind
    ``shadow.mode``, the resolve rows one way and the SMAA threshold the other -- and every claim
    is checked in both directions: inert while the parent holds, silent once it flips.

``GateSentenceTest``
    The same sentences counted from the other side: every combination of the eight keys a gate
    asks about, times all 50 rows, and the twelve distinct lines that come out pinned as a table
    with their measured widths.  No key, no backtick, no full stop, one ASCII line each, each one
    a fixed point of ``arp_strings.tip`` -- and the dot ban shown to stop at the sentence, since
    all 50 hints end in a period on purpose.

``PurityTest``
    ``params.py`` imports nothing but ``__future__``, ``abi.py`` and ``ids.py`` add only
    ``struct``, ``math`` and each other, and none of the three opens a file.  The scan is
    an ``ast`` walk of the imports rather than a substring search, because ``params.py``
    says the words "Qt, wgpu or numpy" in its own docstring to explain the rule.

Nothing here starts a process, needs a GPU or reads an asset, so the suite stays in every
tier and runs in well under a second.
"""

from __future__ import annotations

import ast
import os
import re
import unittest

from atreeviewer.render.advrender import params

PACKAGE_DIR = os.path.dirname(os.path.abspath(params.__file__))

#: What each module may import.  ``__future__`` is always allowed; a leading dot is a
#: sibling inside ``advrender``, which is itself under the same purity rule.  ``loader`` is
#: the one ARP module that touches the filesystem, so it also owns ``os``.
ALLOWED_IMPORTS = {
    "params.py": set(),
    "abi.py": {"struct"},
    "ids.py": {"math", "struct"},
    "loader.py": {"os", "typing"},
}

FORBIDDEN_ROOTS = ("wgpu", "PySide6", "PySide2", "PySide", "numpy", "tensorflow")

#: What a relative import may name.  One dot is a sibling of this package; two dots leave
#: it, and the only module outside ``advrender`` any of these files may import is
#: ``renderer``, for its shader error types.  ``ui`` is unreachable by construction, which
#: is contract rule 7's layering statement.
SIBLING_MODULES = ("params", "abi", "ids", "loader", "pipeline", "sources")
OUTSIDE_MODULES = ("..renderer",)


def _imports(path):
    # type: (str) -> tuple
    """``(absolute, relative)`` import roots a source file mentions, via ``ast``.

    A relative entry keeps its dot count, because one dot is a sibling inside
    ``advrender`` and two is ``atreeviewer.render`` -- only the latter can reach a module
    that owns a device.
    """
    with open(path, "rb") as handle:
        tree = ast.parse(handle.read().decode("ascii"), filename=path)
    absolute = set()
    relative = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                absolute.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                stem = node.module or ",".join(sorted(alias.name for alias in node.names))
                relative.add("." * node.level + stem)
            else:
                absolute.add((node.module or "").split(".")[0])
    return frozenset(absolute), frozenset(relative)


def _calls_named(path, name):
    # type: (str, str) -> list
    """Lines where ``path`` calls a function written as ``name``."""
    with open(path, "rb") as handle:
        tree = ast.parse(handle.read().decode("ascii"), filename=path)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == name:
            found.append(node.lineno)
        elif isinstance(func, ast.Attribute) and func.attr == name:
            found.append(node.lineno)
    return found


def _refusal(case, call, contains, what):
    # type: (unittest.TestCase, object, str, str) -> str
    """Run ``call``, require a ``ValueError`` naming ``contains``, return the message."""
    with case.assertRaises(ValueError) as caught:
        call()
    message = str(caught.exception)
    case.assertTrue(message, "refusal for %s came back empty" % what)
    case.assertNotIn("\n", message, "refusal for %s spans lines" % what)
    case.assertNotIn("\r", message, "refusal for %s carries a carriage return" % what)
    case.assertTrue(message.isascii(), "refusal for %s is not pure ASCII: %r" % (what, message))
    case.assertIn(contains, message, "refusal for %s does not name it: %s" % (what, message))
    return message


#: Capitals a ``hint`` has to use for a token, derived rather than listed so the guard
#: cannot go stale: both stored token maps, every group id and every key prefix the table
#: declares reach it the day they land, and the plain-English ones are taken back out because
#: a hint is free to say "none of them" without naming the tone operator.  The named acronyms
#: are not tokens today, which is the point of adding them by hand -- an abbreviation can reach
#: a tooltip in prose long before it reaches ``SHADOW_MODE_CODE``, and the copy audit found
#: exactly that in ``pcf fixed, pcss adaptive``.
def _hint_caps_tokens():
    # type: () -> set
    tokens = set(params.SHADOW_MODE_CODE) | set(params.TONE_OPERATOR_CODE)
    tokens |= set(params.GROUP_TITLES)
    tokens |= set(name.partition(".")[0] for name in params.ARP_PARAM_NAMES)
    words = {"none", "master", "post", "vis", "ground", "light", "shadow", "contact",
             "tone", "enable"}
    acronyms = {"hdr", "rgb", "uv", "lod", "abi"}
    return (tokens - words) | acronyms


HINT_CAPS_TOKENS = _hint_caps_tokens()

#: Words a ``hint`` may not need a manual for.  A tooltip is read by someone who has never
#: opened the shader source, and every one of these names the mechanism rather than the picture
#: the control moves; the table says the same fact in the reader's terms instead.  ``occlusion``
#: itself is not banned -- it is what the two AO headings already print, and a hint that avoided
#: it would have to invent a worse word for it.
HINT_JARGON = (
    "texel", "uniform", "shader", "albedo", "z-fight", "hemisphere", "barycentric",
    "encode", "variance map", "moment map", "voxel", "exponent", "multiplier",
    "radiance", "buffer", "screen-space", "depth-buffer", "march", "lookup", "taps",
    "world space", "scene radii", "analytic", "falloff", "projection", "occludes",
)

#: Rows whose label still repeats a word of the section title printed directly above it, and
#: what the row loses by dropping it.  The heading is free and the name column is not, so an
#: echo is the first width to reclaim -- but a bare ``Enable`` on six different rows, or a bare
#: ``Shadow`` where cast and receive are two different switches, is a shorter label that stopped
#: being true.  Anything outside this table has to be an echo the panel can genuinely afford.
#:
#: The three colour/curve rows below were echoed away by the shortening pass and came back,
#: with the spacing measured on the real panel (``tools/arp_ui_shot.py``, secondary screen
#: DELL U2412M at DPR 1.0, tab 420x780, unmapped, row pitch 42 px, scroll viewport 384x756 px
#: over a 614x2560 px body).  Each entry says which row it would collide with and how far away
#: that row actually is, because "far enough to be off screen" is exactly the claim a reviewer
#: has to be able to falsify.
LABEL_ECHOES = {
    "enable": ("advanced", "render"),
    "ground.enable": ("ground",),
    # "Colour" alone repeats light.color, 329 px of body below (this row's label sits at body
    # y 154, that one at 483) -- inside the 756 px one screenful shows -- so the two rows read
    # as one control twice.  The section word costs 7 characters and 39 of the column's 150
    # pixels -- "Ground Colour" measures 79 px, "Light Colour" 65 px -- and it is the only thing
    # that tells the rows apart.
    "ground.color": ("ground",),
    "ground.offset": ("ground",),
    "ground.shadow": ("ground",),
    "ground.ao": ("ground",),
    "shadow.enable": ("shadow",),
    "contact.enable": ("contact",),
    "gtao.enable": ("gtao",),
    "dfao.enable": ("dfao",),
    "taa.enable": ("taa",),
    # The other half of that pair: 329 px and one heading above it, co-visible at every dock
    # height the panel ships at.  "Light Colour" is 12 characters, under the 150 px column.
    "light.color": ("light",),
    # The section here is "Anti-Aliasing and Tone Mapping", and the row that has to say which
    # curve it picks is the one under a heading that also names an anti-aliaser.  "Curve"
    # alone is a shape, not a control; "Tone Curve" is 10 characters.
    "tone.operator": ("tone",),
}


def _echoing_words(label, title):
    # type: (str, str) -> tuple
    """Words ``label`` shares with the heading ``title``, matched on the stem.

    The stem, not the word: "Light Colour" under "Lighting" repeats the heading exactly as
    loudly as "Enable DFAO" under "DFAO", and a whole-word comparison would let the first one
    through.  Two-letter fragments are left alone because "AO" is the name of the effect and no
    heading is spelled that short.
    """
    head = set(re.findall(r"[a-z]+", title.lower()))
    out = set()
    for word in re.findall(r"[a-z]+", label.lower()):
        if len(word) < 3:
            continue
        for top in head:
            if len(top) >= 3 and (word == top or word.startswith(top) or top.startswith(word)):
                out.add(word)
    return tuple(sorted(out))


#: Where the panel keeps its geometry.  ``tests/test_static_checks.py`` keeps Qt out of the
#: self test path and this suite runs headless inside contract 10.8's budget, so the two modules
#: below are read as source rather than imported.  The pixel distance a repeated label has to
#: clear is a property of the file that lays the rows out; writing it here is how a guard ends up
#: measuring a panel that no longer exists.
REPO_DIR = os.path.dirname(os.path.dirname(os.path.dirname(PACKAGE_DIR)))
PANEL_SOURCE = os.path.join(REPO_DIR, "atreeviewer", "ui", "advanced_render.py")
MATERIAL_SOURCE = os.path.join(REPO_DIR, "atreeviewer", "ui", "material_editor.py")
THEME_SOURCE = os.path.join(REPO_DIR, "atreeviewer", "ui", "theme.py")

#: The name column the owner pinned ``params.LABEL_LIMIT`` against, and the width
#: ``advanced_render.ROW_LABEL_W`` now ships.  It is pinned to the material editor's own
#: ``ROW_LABEL_W`` rather than to a number this file likes: two parameter panels that put a row's
#: name in columns of different widths are one design with two measures, and the guard below
#: reads both files so a drift in either one is caught here rather than in a screenshot.  The
#: literal stays a literal on purpose: the asserts below compare the files' live ``ROW_LABEL_W``
#: against this owner's pin, and reading the pin out of either file would make them read themselves.
LABEL_COLUMN_DESIGN_PX = 150


def _source_assignments(path, names):
    # type: (str, tuple) -> dict
    """Module-level ``name = value`` nodes from ``path``, for the ``names`` asked for."""
    with open(path, "rb") as handle:
        tree = ast.parse(handle.read().decode("ascii"), filename=path)
    found = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name) and target.id in names:
            found[target.id] = node.value
    missing = sorted(set(names) - set(found))
    if missing:
        raise AssertionError("%s assigns none of %s" % (
            os.path.basename(path).replace("\\", "/"), ", ".join(missing)))
    return found


def _string_literals(path):
    # type: (str) -> set
    """Every ``str`` literal ``path`` carries, as the parser saw it.

    The AST, not the file text: a comment that quotes a label to explain why the label is not
    copied there must not fail a guard whose whole subject is copied labels.
    """
    with open(path, "rb") as handle:
        tree = ast.parse(handle.read().decode("ascii"), filename=path)
    return set(node.value for node in ast.walk(tree)
               if isinstance(node, ast.Constant) and isinstance(node.value, str))


def _source_int(node, constants):
    # type: (object, dict) -> int
    """An integer literal, a name in ``constants``, or arithmetic over those.

    Deliberately narrow.  ``ROW_H`` is ``theme.CONTROL_H + 2 * theme.SPACING + 2`` and
    ``ROW_LABEL_W`` is a literal, and anything richer means the number this guard divides by
    has stopped being a layout constant.  ``eval`` is not used: a source file is data here.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return int(node.value)
    if isinstance(node, ast.Name) and node.id in constants:
        return int(constants[node.id])
    if isinstance(node, ast.Attribute) and node.attr in constants:
        return int(constants[node.attr])
    if isinstance(node, ast.BinOp):
        left = _source_int(node.left, constants)
        right = _source_int(node.right, constants)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
    raise AssertionError("UI geometry is not arithmetic on constants (%s)"
                         % type(node).__name__)


def _first_call_args(path, callee):
    # type: (str, str) -> set
    """What ``path`` hands the first argument of every ``.<callee>(...)`` call."""
    with open(path, "rb") as handle:
        tree = ast.parse(handle.read().decode("ascii"), filename=path)
    out = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != callee or not node.args:
            continue
        arg = node.args[0]
        if isinstance(arg, ast.Name):
            out.add(arg.id)
        elif isinstance(arg, ast.Attribute):
            owner = arg.value.id if isinstance(arg.value, ast.Name) else "?"
            out.add("%s.%s" % (owner, arg.attr))
        elif isinstance(arg, ast.Constant):
            out.add(repr(arg.value))
        else:
            out.add(type(arg).__name__)
    return out


def _panel_geometry():
    # type: () -> tuple
    """``(row pitch px, name column px)`` as the shipped panel lays its rows out.

    Three facts read out of ``atreeviewer/ui/advanced_render.py``: a row host is
    ``setFixedHeight(ROW_H)``, the scroll body is ``setSpacing(theme.SPACING)`` and the name
    label is ``setFixedWidth(ROW_LABEL_W)``.  Built live on the secondary screen those give
    36 + 6 = 42 px of pitch, which is what consecutive row tops measured (shadow.samples at
    body y 798, shadow.radius at 840), plus 28 px for every section heading a pair straddles
    and 7 px for every rule under a heading.  Ignoring the heading is deliberate: it makes the
    number the guard divides by the conservative half of the real distance.
    """
    theme_values = {name: _source_int(node, {}) for name, node in
                    _source_assignments(THEME_SOURCE, ("CONTROL_H", "SPACING")).items()}
    panel = _source_assignments(PANEL_SOURCE, ("ROW_H", "ROW_LABEL_W"))
    heights = _first_call_args(PANEL_SOURCE, "setFixedHeight")
    widths = _first_call_args(PANEL_SOURCE, "setFixedWidth")
    spacings = _first_call_args(PANEL_SOURCE, "setSpacing")
    if "ROW_H" not in heights:
        raise AssertionError("the panel no longer fixes a row to ROW_H (it passes %s), so the "
                             "pitch below is a guess" % sorted(heights))
    if "ROW_LABEL_W" not in widths:
        raise AssertionError("the panel no longer fixes the name column to ROW_LABEL_W "
                             "(it passes %s), so the label budget has no column" % sorted(widths))
    if "theme.SPACING" not in spacings:
        raise AssertionError("the panel no longer spaces its body by theme.SPACING (it passes "
                             "%s), so rows are not ROW_H + SPACING apart" % sorted(spacings))
    row_h = _source_int(panel["ROW_H"], theme_values)
    column = _source_int(panel["ROW_LABEL_W"], theme_values)
    return row_h + int(theme_values["SPACING"]), column


#: One screenful of the panel's body, measured live: the capture harness's default tab
#: (``tools/arp_ui_shot.py`` DEFAULT_HEIGHT 780, secondary DELL U2412M at DPR 1.0, the window
#: armed ``WA_DontShowOnScreen`` so it maps on no screen) hands the scroll area a 384x756 px
#: viewport over a 614x2560 px body.  About a third of the panel is on screen at once, which is
#: what a row pair has to beat to be safely identical.  The height is 756 and not the 781 a
#: run before CONTRACT.md 10.114's rewrite reported: a mapped top-level carries a Windows frame
#: and a title bar, so the old capture measured a viewport the product never has.  No product
#: constant stands behind this number to import or derive: it is the capture harness's own
#: viewport, kept as a measurement because deriving it would need the mapped window the rewrite
#: above removed.
PANEL_SCREEN_PX = 756

#: The widest a float row's own field ever wants to be, measured across all 28 float rows on the
#: merged tree with the pin lifted and the row laid out in a shown tab: the natural ``sizeHint``
#: histogram is 105 px (2 rows), 111 (15), 118 (9) and 124 (2 -- ``ground.offset`` and
#: ``shadow.vsm_min_variance``, both four places).  Pin a row's field narrower than this and the
#: panel is pinning it below what the table asks for.  The literal is the measurement, not a copy
#: of the product: no source constant answers for a Qt ``sizeHint``, so the number is kept here
#: for the assert below to catch ``NUM_FIELD_W`` drifting off it.
FLOAT_FIELD_FLOOR_PX = 124

#: Labels the table ships more than once that the screen rule does NOT clear, carrying the
#: pitch-derived distance recorded when the pair was argued.  The reviewer's pass accepted
#: these five bare nouns on the strength of the heading each row sits under; measured, they are
#: all inside one screenful and the screen rule alone would not have saved them -- the live
#: body gaps were Power 238 and 280 px, Radius 686, Samples 770, Steps 602, against the 329 px
#: that sank the two "Colour" rows.  They are not the same case: ``Colour`` is the heading's own
#: noun read twice (a colour of ground, a colour of light), so the pair names one control twice,
#: while ``Power`` is a strength scalar three algorithms each legitimately own and no section
#: carries two of them.  The recorded distance is a floor, not a note: bring two of these rows
#: closer together and the guard fails instead of quietly agreeing.
LABEL_REPEATS = {
    "Power": 210,
    "Steps": 546,
    "Radius": 630,
    "Samples": 714,
}


class TableModelTest(unittest.TestCase):
    """The table itself: one row per parameter, every row complete."""

    def test_expected_parameter_count(self):
        self.assertEqual(len(params.ARP_PARAMS), 50,
                         "the contract names 50 ARP parameters; a fifth consumer reads "
                         "this table, so a change here is a spec change")
        self.assertEqual(len(params.ARP_PARAM_NAMES), len(params.ARP_PARAMS))

    def test_names_are_unique_and_ordered(self):
        names = [item.name for item in params.ARP_PARAMS]
        self.assertEqual(len(set(names)), len(names),
                         "duplicate parameter name in %s" % sorted(
                             name for name in names if names.count(name) > 1))
        self.assertEqual(tuple(names), params.ARP_PARAM_NAMES,
                         "ARP_PARAM_NAMES is not the declaration order of ARP_PARAMS")

    def test_every_name_is_known_and_resolves(self):
        for item in params.ARP_PARAMS:
            self.assertTrue(params.is_known(item.name), item.name + " is not is_known")
            self.assertIs(params.spec(item.name), item,
                          item.name + " does not resolve to its own row")
        self.assertFalse(params.is_known("no.such.param"))
        _refusal(self, lambda: params.spec("no.such.param"), "no.such.param",
                 "unknown name")

    def test_groups_are_declared_and_all_used(self):
        self.assertEqual(len(params.ARP_GROUPS), 10)
        used = set()
        for item in params.ARP_PARAMS:
            self.assertIn(item.group, params.ARP_GROUPS,
                          item.name + " sits in undeclared group " + item.group)
            self.assertIn(item.group, params.GROUP_TITLES,
                          item.group + " has no panel title")
            self.assertTrue(params.GROUP_TITLES[item.group].strip())
            used.add(item.group)
        self.assertEqual(used, set(params.ARP_GROUPS),
                         "declared but unused group(s): %s" % sorted(
                             set(params.ARP_GROUPS) - used))

    def test_group_views_partition_the_table(self):
        for group in params.ARP_GROUPS:
            members = params.names_in_group(group)
            self.assertTrue(members, group + " has no parameters")
            self.assertEqual(params.names(group), members)
            self.assertEqual(params.group_of(members[0]), group)
        joined = []
        for group in params.ARP_GROUPS:
            joined.extend(params.names_in_group(group))
        self.assertEqual(sorted(joined), sorted(params.ARP_PARAM_NAMES),
                         "the group views do not cover the table exactly once")
        for group in params.ARP_GROUPS:
            members = params.names_in_group(group)
            positions = [params.ARP_PARAM_NAMES.index(name) for name in members]
            self.assertEqual(positions, sorted(positions),
                             group + " is not a contiguous slice of the declaration order")

    def test_kinds_come_from_the_declared_set(self):
        for item in params.ARP_PARAMS:
            self.assertIn(item.kind, params.KINDS,
                          item.name + " has kind " + item.kind)
            self.assertEqual(item.is_vector(), item.kind in (params.COLOR, params.DIRECTION),
                             item.name + " disagrees with itself about being a vector")
        tally = {}
        for item in params.ARP_PARAMS:
            tally[item.kind] = tally.get(item.kind, 0) + 1
        self.assertEqual(tally, {"bool": 10, "float": 28, "count": 6, "mode": 2,
                                 "color": 3, "direction": 1},
                         "the parameter mix moved; the lane tables and the panel sections "
                         "are sized by this")

    def test_labels_and_descriptions_are_real_sentences(self):
        """Each row carries a name the column fits, a blurb the tooltip fits, and a record.

        Three sentences per row, three different jobs: ``label`` is the control's name in the
        column the owner pinned at 150 pixels wide, ``hint`` is what the tooltip says while a
        person drags, and ``description`` is the measurement record the CLI answers with and no
        widget prints.
        """
        by_group = {}
        for item in params.ARP_PARAMS:
            self.assertTrue(item.label, item.name + " has no label")
            self.assertTrue(item.label[0].isupper(),
                            item.name + " label is not capitalised: " + item.label)
            self.assertTrue(item.label.isascii(), item.name + " label is not ASCII")
            self.assertNotIn("\n", item.label)
            # The name column is the width of a short phrase, so a row that needs more words
            # says them in its hint rather than truncating here.  22 is what the master switch
            # costs, and every other row has to live inside the same measure.
            self.assertLessEqual(len(item.label), params.LABEL_LIMIT,
                                 item.name + " label is too wide for the name column: "
                                 + item.label)
            # Uniqueness inside one section, which is the half a heading can settle.  Two rows
            # in different sections can still carry one word -- that half is the panel-wide
            # guard below, and it is the half that let "Colour" land twice.
            seen = by_group.setdefault(item.group, {})
            self.assertNotIn(item.label, seen,
                             "%s and %s share the label %r inside the %s section"
                             % (seen.get(item.label), item.name, item.label, item.group))
            seen[item.label] = item.name
            # A hint is the tooltip, so it is one readable line, not the description's history.
            self.assertTrue(item.hint, item.name + " has no hint for the tooltip")
            self.assertTrue(item.hint.isascii(), item.name + " hint is not ASCII")
            self.assertNotIn("\n", item.hint, item.name + " hint is not one line")
            self.assertNotIn("\r", item.hint, item.name + " hint is not one line")
            self.assertEqual(item.hint[-1], ".", item.name + " hint is not a sentence")
            self.assertLessEqual(len(item.hint), params.HINT_LIMIT,
                                 item.name + " hint will not fit a tooltip: " + item.hint)
            self.assertNotEqual(item.hint, item.description,
                                item.name + " ships its whole record as its blurb")
            self.assertGreaterEqual(len(item.description), 30,
                                    item.name + " description is a placeholder")
            self.assertTrue(item.description.isascii(),
                            item.name + " description is not ASCII")
            self.assertNotIn("\n", item.description,
                             item.name + " description is a tooltip and stays on one line")
            self.assertEqual(item.description[-1], ".",
                             item.name + " description is not a sentence")
            self.assertEqual(params.label(item.name), item.label)
            self.assertEqual(params.description(item.name), item.description)
            self.assertEqual(params.hint(item.name), item.hint)
        self.assertEqual(len(by_group), len(params.ARP_GROUPS),
                         "a declared group has no row to name")

    def test_a_hint_caps_every_token_the_panel_prints_in_caps(self):
        """A tooltip that says "pcf fixed" sits under a combo that says PCF.

        10.113 put the capitalisation of a stored token in ``ui.arp_strings.display_token``,
        which is display only: ``SHADOW_MODE_CODE`` and ``format_value`` still answer ``pcf``,
        and README's published choice cells stay lower case with them.  The prose was left
        behind by that change, so the same row read the filter one way in the menu and another
        way in the tooltip above it.  This asks the question of every hint against the tokens
        the table actually stores, so a parameter added tomorrow arrives capped or fails here.
        """
        self.assertIn("pcf", HINT_CAPS_TOKENS, "the derivation stopped reading the token maps")
        self.assertIn("gtao", HINT_CAPS_TOKENS, "the derivation stopped reading the group ids")
        for item in params.ARP_PARAMS:
            for token in sorted(HINT_CAPS_TOKENS):
                lower = "(?<![0-9A-Za-z])" + re.escape(token) + "(?![0-9A-Za-z])"
                self.assertIsNone(
                    re.search(lower, item.hint),
                    "%s hint spells the token %r in lower case, which is not how the panel "
                    "prints it: %s" % (item.name, token, item.hint))

    def test_a_hint_needs_no_manual_for_the_picture_it_moves(self):
        """The tooltip is the only sentence a first-time reader gets, so it speaks in results.

        Fourteen of them named the mechanism instead -- "depth map edge in texels", "exponent
        on the hit falloff", "colour of the sky hemisphere" -- each of which is true and none of
        which tells a person who has never read a shader what the slider does to the frame.  The
        replacements stay inside ``HINT_LIMIT``, which is the same ceiling, so nothing here is
        traded for length.
        """
        for item in params.ARP_PARAMS:
            lowered = item.hint.lower()
            for word in HINT_JARGON:
                self.assertNotIn(word, lowered,
                                 "%s hint still says %r, which is the mechanism and not the "
                                 "picture: %s" % (item.name, word, item.hint))

    def test_a_hint_never_names_a_row_by_its_storage_key(self):
        """``ground.enable`` is what ``arp`` types; a tooltip that prints it is a log line.

        A hint is read while the pointer hovers a slider, and a dotted key in that sentence is
        the table talking to itself.  The panel prints the key somewhere else on purpose, next to
        the label, precisely so the hint does not have to.
        """
        for item in params.ARP_PARAMS:
            for key in params.ARP_PARAM_NAMES:
                self.assertNotIn(key, item.hint,
                                 "%s hint quotes the key %r instead of the name"
                                 % (item.name, key))
            match = re.search(r"[A-Za-z]+\.[A-Za-z]+", item.hint)
            self.assertIsNone(match, "%s hint carries a dotted key: %s"
                              % (item.name, item.hint))

    def test_a_label_does_not_repeat_the_heading_printed_above_it(self):
        """The section title sits on the row's top edge, so a label that restates it buys nothing.

        Twenty-six of the fifty did -- "Lighting Intensity" under Lighting, "GTAO Radius" under
        GTAO, "Contact Length" under Contact Shadow -- and the name column is the 150 pixels the
        owner pinned (``advanced_render.ROW_LABEL_W``, the same width the material editor ships),
        which is the whole cost of the repetition.  An echo has to be argued for in
        ``LABEL_ECHOES`` rather than shipped, and the argument is checked to still be true, so a
        label that stops echoing cannot leave a dead allowance behind.  Two of the cut rows came
        straight back: shortened to a bare "Colour" they read as one control twice on a single
        screen, which is what the table's measured spacing entry for ``ground.color`` is there to
        keep from happening again.
        """
        dead = sorted(set(LABEL_ECHOES) - set(params.ARP_PARAM_NAMES))
        self.assertEqual([], dead, "an echo allowance names a row the table no longer has")
        for item in params.ARP_PARAMS:
            title = params.GROUP_TITLES[item.group]
            echo = _echoing_words(item.label, title)
            allowed = LABEL_ECHOES.get(item.name, ())
            self.assertEqual((), tuple(word for word in echo if word not in allowed),
                             "%s label %r repeats its heading %r; drop the echoed word or "
                             "say in LABEL_ECHOES what the row would lose"
                             % (item.name, item.label, title))
            if allowed:
                self.assertTrue(echo, "the allowance for %s hides no echo any more" % item.name)

    def test_a_repeated_label_sits_out_of_sight_of_its_twin(self):
        """The name column reads as one control, so a repeated label has to be unreachable.

        Labels were only compared inside a section, which is exactly how the shortening pass
        put "Colour" on ``ground.color`` and ``light.color``: two headings, one word, 329 px of
        body apart inside the 756 px one screenful shows.  This guard walks the whole panel.

        The pitch comes from :func:`_panel_geometry` -- ``ROW_H`` 36 plus ``theme.SPACING`` 6,
        which is 42 px and is what consecutive row tops measured on the built panel -- and a
        pair counts as unreachable when the rows that carry it sit more than ``PANEL_SCREEN_PX``
        apart.  Anything nearer needs its label listed in ``LABEL_REPEATS`` at the distance it
        was argued at, and that listing is a floor rather than a note.  The nearest pairs today,
        measured in body pixels between the rows themselves: Power 238 and 280, Steps 602,
        Radius 686, Samples 770, Resolution 1050.  Only ``Resolution`` clears the screen rule on
        its own, so the other four are the tolerances this test carries, and each of them is
        saved by its heading rather than by distance -- an argument about the copy, which is why
        it is written down instead of being derived.
        """
        pitch, column = _panel_geometry()
        self.assertEqual(LABEL_COLUMN_DESIGN_PX, column,
                         "the name column is %d px, not the %d px the label budget and "
                         "params.LABEL_LIMIT were written against"
                         % (column, LABEL_COLUMN_DESIGN_PX))
        carriers = {}
        for index, item in enumerate(params.ARP_PARAMS):
            carriers.setdefault(item.label, []).append((index, item.name, item.group))
        repeated = dict((label, rows) for label, rows in carriers.items() if len(rows) > 1)
        stale = sorted(set(LABEL_REPEATS) - set(repeated))
        self.assertEqual([], stale,
                         "LABEL_REPEATS argues for %s, which no two rows share any more"
                         % ", ".join(stale))
        for label, rows in sorted(repeated.items()):
            names = ", ".join(name for _, name, _ in rows)
            nearest = min(pitch * (rows[i + 1][0] - rows[i][0])
                          for i in range(len(rows) - 1))
            groups = [group for _, _, group in rows]
            self.assertEqual(len(set(groups)), len(groups),
                             "%r is carried by %s inside one section, where the heading cannot "
                             "tell the rows apart" % (label, names))
            self.assertTrue(nearest > PANEL_SCREEN_PX or label in LABEL_REPEATS,
                            "%r is carried by %s, whose nearest two rows are %d px apart -- "
                            "inside one %d px screenful of body. Give one of them its section "
                            "word, or say in LABEL_REPEATS what keeps the pair readable"
                            % (label, names, nearest, PANEL_SCREEN_PX))
            if label not in LABEL_REPEATS:
                continue
            self.assertLessEqual(
                nearest, PANEL_SCREEN_PX,
                "%r is %d px apart, past one screenful of body: the screen rule clears the pair, "
                "so LABEL_REPEATS is an allowance nobody is using" % (label, nearest))
            self.assertGreaterEqual(
                nearest, LABEL_REPEATS[label],
                "%r was argued %d px apart between %s; the table now puts the nearest two of "
                "them %d px apart" % (label, LABEL_REPEATS[label], names, nearest))

    def test_the_name_column_and_the_number_field_are_one_pinned_measure(self):
        """The two widths every label was written against, read out of the files that ship them.

        The name column is 150 px, and the number is not this suite's taste: it is what
        ``atreeviewer/ui/material_editor.py`` already ships as its own ``ROW_LABEL_W``, and the
        owner pinned the two parameter panels to one measure so a row's name lands at the same x
        whichever panel a person is in.  A panel that quietly narrows its column to 148 leaves
        every label written for 150 in place and starts clipping the longest one -- measured,
        ``enable`` at "Enable Advanced Render" is 131 px of Segoe UI 12 px, so 2 px of column is
        19 px of slack and the third wheel notch of a resize is where it goes.

        The number field is the other half of the same complaint.  A float row used to take its
        field's width from that field's own ``sizeHint``, which is a function of the decimals
        ``_spin_places`` gives it: measured on the built panel the 28 float rows shipped boxes of
        110, 116, 123 and 129 px, all right-aligned on the same edge but opening at four
        different left edges.  The panel fixes them to ``NUM_FIELD_W`` instead.  The band asserted
        here is what that pin has to stay inside: at least ``FLOAT_FIELD_FLOOR_PX`` or a row is
        pinned below the width the table's own decimal counts ask for, and at most the whole
        colour row's box -- :class:`_VectorField`'s ``minimumSizeHint``, derived below from the
        panel's own cell constants -- or the field eats its slider.  The
        pin is NOT copied from the colour row's component box any more; see that constant's note
        for the measurement that killed the claim.  What defect 7 asks for is one width and one
        right edge, and the right edge is a property of the row, not of this number: the field is
        right aligned against the reset mark, so it ends where the colour and direction frames
        end however wide it is.  Measured at the 420 px panel, where every row is given 432 px:
        the float frame, :class:`_VectorField` and :class:`arp_vector.VectorTriple` all span
        row-local 283..406, 222..406 and 222..406, and the Z cell of both vector rows ends at 390.
        ``test_advrender_panel.test_the_vector_rows_share_one_column_grid`` is the live gate for
        that edge; this one only pins the measure the box is fixed to.
        """
        pitch, column = _panel_geometry()
        self.assertEqual(pitch, 42,
                         "the row pitch is %d px, which is what every spacing claim in "
                         "LABEL_REPEATS and PANEL_SCREEN_PX divides by" % pitch)
        material = _source_assignments(MATERIAL_SOURCE, ("ROW_LABEL_W",))
        sibling = _source_int(material["ROW_LABEL_W"], {})
        self.assertEqual(sibling, column,
                         "the ARP panel names a row in %d px and the material editor names one "
                         "in %d px; two parameter panels with two name columns is one design "
                         "measured twice" % (column, sibling))
        self.assertEqual(LABEL_COLUMN_DESIGN_PX, column,
                         "the name column drifted off the pinned %d px" % LABEL_COLUMN_DESIGN_PX)
        widths = _first_call_args(PANEL_SOURCE, "setFixedWidth")
        self.assertIn("NUM_FIELD_W", widths,
                      "the panel no longer fixes a number field to NUM_FIELD_W (it passes "
                      "%s), so the boxes are back to taking their width from each field's own "
                      "sizeHint" % sorted(widths))
        number = _source_int(_source_assignments(PANEL_SOURCE, ("NUM_FIELD_W",))
                             ["NUM_FIELD_W"], {})
        # The ceiling is the colour row's whole box, derived from the panel source rather than
        # copied: three AXIS_FIELD_W cells, one SPIN_STRIP_W arrow column and two _FRAME_W
        # borders -- the arithmetic _VectorField.minimumSizeHint itself performs.  A panel that
        # widens a cell widens this ceiling with it instead of leaving the band stale.
        boxes = _source_assignments(PANEL_SOURCE,
                                    ("AXIS_FIELD_W", "SPIN_STRIP_W", "_FRAME_W"))
        vector_box_px = (3 * _source_int(boxes["AXIS_FIELD_W"], {})
                         + _source_int(boxes["SPIN_STRIP_W"], {})
                         + 2 * _source_int(boxes["_FRAME_W"], {}))
        self.assertTrue(FLOAT_FIELD_FLOOR_PX <= number <= vector_box_px,
                        "the shared number field is %d px, outside the %d..%d px band: below the "
                        "floor a row is pinned under the width its own decimal count wants, "
                        "above the colour row's whole box it stops leaving its slider any room"
                        % (number, FLOAT_FIELD_FLOOR_PX, vector_box_px))
        self.assertEqual(FLOAT_FIELD_FLOOR_PX, number,
                         "the shared number field is %d px but the widest float row on the "
                         "merged table wants %d px; the pin is supposed to BE that measure, so "
                         "either a row gained decimals or the pin drifted" % (number,
                                                                              FLOAT_FIELD_FLOOR_PX))

    def test_the_panel_names_the_master_switch_by_the_label_the_row_wears(self):
        """A sentence that sends a person to a row has to use the name that row carries.

        ``MASTER_OFF_NOTE`` -- the line the panel prints under its rows while the pipeline is
        off -- read "Enable Advanced Render Pipeline (enable), the first row here".  No row is
        called that: "Advanced Render Pipeline" is the heading of the section the row sits under
        (``params.GROUP_TITLES``), and the row itself says "Enable Advanced Render".  That is the
        same failure the label pass was convened for, in the one sentence long enough that nobody
        reads it next to the control it describes.

        The note that started this is gone -- ruling 10.113 deleted the panel's prose lanes, so
        there is no master-off sentence left to drift -- and the half of this case that outlives it
        is the stronger one: the panel may not hold a literal copy of a table name anywhere at all.
        A lane that quoted the label wrongly is the same lane the ruling removed; pinning that no
        string in the view repeats a name the table owns covers every lane, including ones written
        later, and needs no Qt and no note to exist.
        """
        master = params.label(params.MASTER_KEY)
        heading = params.GROUP_TITLES[params.GROUP_MASTER]
        literals = _string_literals(PANEL_SOURCE)
        copies = sorted(text for text in literals
                        if master in text or heading in text)
        self.assertEqual([], copies,
                         "advanced_render.py copies the master's label %r or its section heading "
                         "%r into a string literal; the panel is a view of params.ARP_PARAMS and "
                         "a second copy of a name is the copy that goes stale -- the master-off "
                         "note did exactly that, pointing at a row called \"Enable Advanced Render "
                         "Pipeline\" that the table never shipped" % (master, heading))

    def test_a_renamed_label_still_names_the_thing_the_row_moves(self):
        """Four labels are pinned to the fact that makes their row findable.

        ``History Clamp`` sat beside ``History Weight`` in the same section and described the
        wrong half of its own row -- the control clamps the candidate colour, not the history --
        and ``Contact Steps`` next to ``Contact Start`` is two rows a reader takes for one knob
        asked twice.  ``Ground Offset`` read as a shift when it is a height.  The master switch is
        pinned here too because it is the row that sets ``LABEL_LIMIT``: a label narrowed to the
        word "Pipeline" says nothing a person who has not read the contract can use.

        ``Colour Clamp`` was that pass's fix and got fixed again: cs_taa builds its acceptance
        box as ``extent + extent * max(par.taa_clamp, 0.05)``, so turning the row up *widens*
        the box and keeps more history.  A reader who takes "clamp" as the verb reaches for it
        to stop ghosting and gets the looser setting instead.  ``Tone Curve`` is pinned over the
        word "Operator" for the same reason in the other direction: the row picks a curve
        (Reinhard, ACES, Filmic, none) and "Operator" is a job title to anyone who has not read
        ``TONE_OPERATOR_CODE``.
        """
        self.assertEqual("Colour Tolerance", params.label("taa.clamp"))
        self.assertEqual("Tone Curve", params.label("tone.operator"))
        # The two colour rows keep the word their heading already prints, because the bare
        # version of it is the one word the whole panel cannot carry twice.
        self.assertEqual("Ground Colour", params.label("ground.color"))
        self.assertEqual("Light Colour", params.label("light.color"))
        self.assertEqual("Ground Height", params.label("ground.offset"))
        self.assertEqual("Start Distance", params.label("contact.min_distance"))
        self.assertEqual("Enable Advanced Render", params.label(params.MASTER_KEY))
        self.assertEqual(params.LABEL_LIMIT, len(params.label(params.MASTER_KEY)),
                         "the master switch sets the label ceiling; a wider name is a heading, "
                         "and the heading is already printed above the row")
        self.assertNotEqual(params.label("taa.history").split()[0],
                            params.label("taa.clamp").split()[0],
                            "two TAA rows opening on the same word read as one knob twice")
        self.assertNotEqual(params.label("contact.steps").split()[-1],
                            params.label("contact.min_distance").split()[-1],
                            "two contact rows ending on the same word differ by a letter or two")
        for key in ("taa.clamp", "ground.offset", "contact.min_distance"):
            self.assertNotIn("history clamp", params.hint(key).lower())
            self.assertNotIn("contact start", params.hint(key).lower())
            self.assertNotIn("ground offset", params.hint(key).lower())


    def test_defaults_are_legal_for_their_own_range(self):
        for item in params.ARP_PARAMS:
            if item.kind == params.FLOAT:
                self.assertLess(item.minimum, item.maximum, item.name + " has an empty range")
                self.assertLessEqual(item.minimum, item.default,
                                     item.name + " default is below its minimum")
                self.assertGreaterEqual(item.maximum, item.default,
                                        item.name + " default is above its maximum")
                self.assertGreater(item.step, 0.0, item.name + " has no slider step")
                self.assertLessEqual(item.step, item.maximum - item.minimum,
                                     item.name + " steps past its own range")
            elif item.kind == params.COUNT:
                self.assertIn(item.default, item.choices,
                              item.name + " default is not one of its choices")
                self.assertEqual(list(item.choices), sorted(set(item.choices)),
                                 item.name + " choices are not ascending and distinct")
                for value in item.choices:
                    self.assertGreater(value, 0, item.name + " offers a non positive count")
            elif item.kind == params.MODE:
                self.assertIn(item.default, item.choices,
                              item.name + " default is not one of its choices")
                self.assertEqual(list(item.choices), sorted(set(item.choices)),
                                 item.name + " choices are not sorted and distinct")
            elif item.kind == params.BOOL:
                self.assertIsInstance(item.default, bool, item.name + " default is not a bool")
            else:
                self.assertEqual(len(item.default), 3,
                                 item.name + " vector default is not three numbers")
                self.assertEqual(params.coerce(item.name, item.default), tuple(item.default))

    def test_algorithm_switches_ship_on(self):
        """Contract section 6.1: an ARP frame is the full picture by default."""
        for item in params.ARP_PARAMS:
            if item.kind != params.BOOL or not item.name.endswith(".enable"):
                continue
            if item.name in ("enable", "ground.enable"):
                self.assertFalse(item.default,
                                 item.name + " is the opt-in switch and must default off")
                continue
            self.assertTrue(item.default,
                            item.name + " is an algorithm and must ship switched on")

    def test_mode_code_maps_cover_their_choices_exactly(self):
        pairs = (("shadow.mode", params.SHADOW_MODE_CODE),
                 ("tone.operator", params.TONE_OPERATOR_CODE))
        for name, table in pairs:
            choices = params.spec(name).choices
            self.assertEqual(set(table), set(choices),
                             name + " code map and choices disagree")
            self.assertEqual(sorted(table.values()), list(range(len(table))),
                             name + " codes are not 0..n-1")
            for token, code in table.items():
                self.assertIsInstance(code, int)
                self.assertGreaterEqual(code, 0)

    def test_as_dict_is_the_panel_view(self):
        for item in params.ARP_PARAMS[:3]:
            row = item.as_dict()
            self.assertEqual(sorted(row), sorted(
                ["choices", "default", "description", "group", "hint", "kind", "label",
                 "maximum", "minimum", "name", "step"]))
            self.assertEqual(row["name"], item.name)
            self.assertIsInstance(row["choices"], list)
        self.assertEqual(params.defaults()[params.ARP_PARAM_NAMES[0]],
                         params.ARP_PARAMS[0].default)


class RoundTripTest(unittest.TestCase):
    """``format_value`` -> ``parse`` is the CLI's storage round trip."""

    def test_defaults_round_trip_exactly(self):
        for item in params.ARP_PARAMS:
            token = params.format_value(item.name, item.default)
            back = params.parse(item.name, token)
            if item.kind == params.FLOAT:
                self.assertEqual(back, item.default,
                                 "%s default %r survives the CLI as %r" % (
                                     item.name, item.default, back))
            elif item.kind in (params.COLOR, params.DIRECTION):
                self.assertEqual(len(back), 3)
                for got, want in zip(back, item.default):
                    self.assertLessEqual(abs(got - want), params.VECTOR_EPSILON,
                                         "%s default %r re-reads as %r" % (
                                             item.name, item.default, back))
            else:
                self.assertEqual(back, params.coerce(item.name, item.default),
                                 "%s default re-reads as %r" % (item.name, back))

    def test_bounds_and_midpoint_round_trip_exactly(self):
        for item in params.ARP_PARAMS:
            if item.kind != params.FLOAT:
                continue
            for value in (item.minimum, item.maximum,
                          (item.minimum + item.maximum) * 0.5):
                back = params.parse(item.name, params.format_value(item.name, value))
                self.assertEqual(back, value,
                                 "%s bound %g re-reads as %r through %r" % (
                                     item.name, value, back,
                                     params.format_value(item.name, value)))

    def test_slider_positions_round_trip_within_epsilon(self):
        for item in params.ARP_PARAMS:
            if item.kind != params.FLOAT:
                continue
            steps = int((item.maximum - item.minimum) / item.step)
            for index in (0, 1, max(1, steps // 2), steps):
                value = item.minimum + index * item.step
                if value > item.maximum:
                    continue
                back = params.parse(item.name, params.format_value(item.name, value))
                self.assertLessEqual(abs(back - value), 1e-6,
                                     "%s slider position %d (%r) re-reads as %r" % (
                                         item.name, index, value, back))

    def test_every_choice_round_trips(self):
        for item in params.ARP_PARAMS:
            if item.kind not in (params.COUNT, params.MODE):
                continue
            for value in item.choices:
                back = params.parse(item.name, params.format_value(item.name, value))
                self.assertEqual(back, value,
                                 "%s choice %r re-reads as %r" % (item.name, value, back))

    def test_tokens_are_single_ascii_values(self):
        for item in params.ARP_PARAMS:
            for value in ([item.default] if item.kind != params.FLOAT
                          else [item.default, item.minimum, item.maximum]):
                token = params.format_value(item.name, value)
                self.assertTrue(token, item.name + " formatted to nothing")
                self.assertTrue(token.isascii(),
                                item.name + " formatted to non ASCII: " + token)
                self.assertNotIn("\n", token)
                self.assertNotIn("\r", token)
                if item.kind in (params.COLOR, params.DIRECTION):
                    self.assertEqual(len(token.split(",")), 3,
                                     item.name + " triple is not three numbers: " + token)
                else:
                    self.assertNotIn(" ", token,
                                     item.name + " is not one token: " + token)

    def test_vector_text_forms_are_accepted(self):
        name = "ground.color"
        want = params.coerce(name, (0.2, 0.4, 0.6))
        for raw in ((0.2, 0.4, 0.6), [0.2, 0.4, 0.6], "0.2,0.4,0.6",
                    "0.2; 0.4; 0.6", " 0.2 , 0.4 , 0.6 "):
            self.assertEqual(params.coerce(name, raw), want,
                             "ground.color does not accept %r" % (raw,))
        direction = params.coerce("light.dir", "0, 0, 1")
        self.assertEqual(direction, (0.0, 0.0, 1.0))

    def test_boolean_text_forms_are_accepted(self):
        for token in ("true", "TRUE", " 1 ", "on", "Yes"):
            self.assertIs(params.coerce("enable", token), True, token)
        for token in ("false", "0", "OFF", "no", "No "):
            self.assertIs(params.coerce("enable", token), False, token)
        # An integer is not a boolean here: a panel that sends 1 for a switch has lost the
        # distinction between "on" and "one", and a silent True would hide it.
        for bad in (1, 0, 2, "maybe", ""):
            _refusal(self, lambda v=bad: params.coerce("enable", v), "enable",
                     "non boolean switch value %r" % (bad,))

    def test_numeric_text_is_read_for_floats_and_counts(self):
        self.assertEqual(params.coerce("ground.size", " 12 "), 12.0)
        self.assertEqual(params.coerce("ground.size", 12), 12.0)
        self.assertEqual(params.coerce("shadow.samples", "16"), 16)
        self.assertEqual(params.coerce("shadow.resolution", 1024.0), 1024)


class RefusalTest(unittest.TestCase):
    """Out of range refuses, and the refusal is a usable sentence."""

    def test_float_bounds_are_refused_not_clamped(self):
        for item in params.ARP_PARAMS:
            if item.kind != params.FLOAT:
                continue
            for value in (item.minimum - 1.0, item.maximum + 1.0):
                _refusal(self, lambda v=value, n=item.name: params.coerce(n, v),
                         item.name, item.name + " below/above range")
            for bad in (float("nan"), float("inf"), float("-inf"), "abc", "", None,
                        True, (0.1, 0.2), object()):
                _refusal(self, lambda v=bad, n=item.name: params.coerce(n, v),
                         item.name, item.name + " non numeric")

    def test_counts_refuse_anything_off_the_list(self):
        for item in params.ARP_PARAMS:
            if item.kind != params.COUNT:
                continue
            for bad in (0, -4, item.choices[-1] * 2, 1.5, "1.5", True, "", None,
                        "sixteen"):
                _refusal(self, lambda v=bad, n=item.name: params.coerce(n, v),
                         item.name, item.name + " illegal count")

    def test_modes_refuse_anything_off_the_list(self):
        for item in params.ARP_PARAMS:
            if item.kind != params.MODE:
                continue
            for bad in ("", "nope", None, 0, "PCSS-ish", "pcf vsm"):
                _refusal(self, lambda v=bad, n=item.name: params.coerce(n, v),
                         item.name, item.name + " illegal mode")
            self.assertEqual(params.coerce(item.name, item.default.upper()),
                             item.default,
                             item.name + " is not case folded on the way in")

    def test_vectors_refuse_bad_shapes_and_values(self):
        for name in ("ground.color", "light.color", "light.ambient"):
            for bad in ((0.1, 0.2), (0.1, 0.2, 0.3, 0.4), (), "0.1,0.2",
                        (0.1, 0.2, "x"), (0.1, 0.2, float("nan")),
                        (0.1, 0.2, float("inf")), (-0.1, 0.5, 0.5), (0.5, 1.5, 0.5),
                        (True, 0.5, 0.5), None, 5):
                _refusal(self, lambda v=bad, n=name: params.coerce(n, v),
                         name, name + " illegal vector")
        for bad in ((0.0, 0.0, 0.0), "0,0,0", (1e-9, 0.0, 0.0), (0.1, 0.2)):
            _refusal(self, lambda v=bad: params.coerce("light.dir", v),
                     "light.dir", "zero direction")

    def test_unknown_names_are_refused_everywhere(self):
        # ``wgsl_field`` is a name mapping, not a lookup: it folds dots and applies the one
        # documented override, so it answers for a key the table does not hold.  What keeps
        # it honest is the ABI test, which only ever calls it for a shader field that the
        # lane table must also name.
        for call in (lambda: params.spec("nope.nope"),
                     lambda: params.coerce("nope.nope", 1),
                     lambda: params.parse("nope.nope", "1"),
                     lambda: params.format_value("nope.nope", 1),
                     lambda: params.default("nope.nope"),
                     lambda: params.label("nope.nope"),
                     lambda: params.description("nope.nope"),
                     lambda: params.hint("nope.nope"),
                     lambda: params.group_of("nope.nope")):
            _refusal(self, call, "nope.nope", "unknown name")
        with self.assertRaises(ValueError) as caught:
            params.spec("nope.nope")
        self.assertIn("unknown arp parameter", str(caught.exception))
        self.assertEqual(params.wgsl_field("nope.nope"), "nope_nope",
                         "wgsl_field stopped being a pure name mapping")

    def test_refusal_messages_stay_readable(self):
        with self.assertRaises(ValueError) as caught:
            params.coerce("ground.size", 999.0)
        message = str(caught.exception)
        self.assertIn("1", message, "the range is not quoted: " + message)
        self.assertIn("999", message, "the offending value is not quoted: " + message)
        ugly = "\u4e2d\u6587" * 40
        with self.assertRaises(ValueError) as caught:
            params.coerce("ground.size", ugly)
        text = str(caught.exception)
        self.assertTrue(text.isascii(), "a non ASCII value escaped into the message: " + text)
        self.assertNotIn("\u4e2d", text)
        self.assertIn("<str>", text, "a long non ASCII value should be named by type: " + text)

    def test_a_non_sequence_value_does_not_iterate_characterwise(self):
        _refusal(self, lambda: params.coerce("ground.color", "abcdef"),
                 "ground.color", "bare string vector")


class NormalizeChangedTest(unittest.TestCase):
    """Session state: complete it, then tell whether anything moved."""

    def test_defaults_is_fresh_and_complete(self):
        first = params.defaults()
        self.assertEqual(sorted(first), sorted(params.ARP_PARAM_NAMES))
        first["enable"] = True
        first["ground.size"] = 99.0
        second = params.defaults()
        self.assertIs(second["enable"], False, "defaults() handed out a shared dict")
        self.assertEqual(second["ground.size"], params.default("ground.size"))
        self.assertIsInstance(second["ground.color"], tuple)

    def test_normalize_completes_and_coerces(self):
        state = params.normalize({"enable": "on", "ground.size": "12"})
        self.assertIs(state["enable"], True)
        self.assertEqual(state["ground.size"], 12.0)
        self.assertEqual(sorted(state), sorted(params.ARP_PARAM_NAMES))
        self.assertEqual(state["tone.operator"], params.default("tone.operator"))
        self.assertEqual(params.normalize({}), params.defaults())

    def test_normalize_does_not_mutate_the_caller(self):
        raw = {"ground.size": "12", "enable": "on"}
        snapshot = dict(raw)
        params.normalize(raw)
        self.assertEqual(raw, snapshot, "normalize rewrote the state it was handed")

    def test_normalize_refuses_unknown_keys_and_non_dicts(self):
        _refusal(self, lambda: params.normalize({"nope": 1}), "nope", "unknown key")
        _refusal(self, lambda: params.normalize([("enable", True)]), "dict",
                 "list state")
        _refusal(self, lambda: params.normalize(None), "dict", "None state")
        _refusal(self, lambda: params.normalize("enable"), "dict", "string state")

    def test_known_only_reads_an_older_state(self):
        stale = {"enable": True, "gone.since": 3, "ground.size": 8.0}
        state = params.normalize(stale, known_only=True)
        self.assertNotIn("gone.since", state)
        self.assertIs(state["enable"], True)
        self.assertEqual(state["ground.size"], 8.0)
        self.assertEqual(sorted(state), sorted(params.ARP_PARAM_NAMES))

    def test_changed_of_identical_states_is_empty(self):
        self.assertEqual(params.changed(params.defaults(), params.defaults()), ())
        moved = params.defaults()
        moved["gtao.radius"] = params.coerce("gtao.radius", moved["gtao.radius"])
        self.assertEqual(params.changed(params.defaults(), moved), ())

    def test_changed_reports_moved_names_in_declaration_order(self):
        before = params.defaults()
        after = params.defaults()
        after["tone.operator"] = "filmic"
        after["ground.size"] = 12.0
        after["enable"] = True
        expect = [name for name in params.ARP_PARAM_NAMES
                  if name in ("enable", "ground.size", "tone.operator")]
        self.assertEqual(list(params.changed(before, after)), expect,
                         "changed must walk the declaration order, not the caller's")

    def test_changed_catches_a_last_bit_float_move(self):
        after = params.defaults()
        after["gtao.radius"] = params.default("gtao.radius") + 1e-9
        self.assertIn("gtao.radius", params.changed(params.defaults(), after),
                      "a moved float must repaint, per the cache policy in params.changed")

    def test_changed_treats_a_vector_inside_epsilon_as_still(self):
        after = params.defaults()
        base = params.default("ground.color")
        after["ground.color"] = (base[0] + params.VECTOR_EPSILON * 0.1, base[1], base[2])
        self.assertEqual(params.changed(params.defaults(), after), (),
                         "a colour inside VECTOR_EPSILON is the same colour")
        after["ground.color"] = (base[0], base[1] + 1e-3, base[2])
        self.assertEqual(params.changed(params.defaults(), after), ("ground.color",))
        list_form = params.defaults()
        list_form["light.dir"] = list(params.default("light.dir"))
        self.assertEqual(params.changed(params.defaults(), list_form), (),
                         "a vector in a list is not a move")

    def test_changed_reports_an_illegal_value_as_a_move(self):
        after = params.defaults()
        after["ground.size"] = 999.0
        self.assertEqual(params.changed(params.defaults(), after), ("ground.size",))
        left = params.defaults()
        right = params.defaults()
        left["ground.size"] = 999.0
        right["ground.size"] = 1234.0
        self.assertEqual(params.changed(left, right), (),
                         "two unreadable values are both the default, so neither moved")

    def test_partial_states_compare_by_default(self):
        self.assertEqual(params.changed({"ground.size": 6.0}, {"ground.size": 6.0}), ())
        self.assertEqual(params.changed({}, {}), ())
        self.assertEqual(params.changed({"enable": True}, {}), ("enable",))


class LaneTableTest(unittest.TestCase):
    """Every parameter owns its lanes in ``ArpParams``, exactly once."""

    def test_lane_tables_are_disjoint_and_dense(self):
        claimed = {}
        for label, table, width in (("flag", params.ARPPARAMS_FLAG_LANES, 1),
                                    ("vector", params.ARPPARAMS_VECTOR_LANES, 4),
                                    ("float", params.ARPPARAMS_FLOAT_LANES, 1)):
            for name, lane in table:
                for offset in range(width):
                    word = lane + offset
                    self.assertLess(word, params.ARPPARAMS_LANES,
                                    "%s lane %d for %s overflows the block"
                                    % (label, word, name))
                    self.assertGreaterEqual(word, 0,
                                           "%s lane %d for %s is negative"
                                           % (label, word, name))
                    if word in claimed:
                        self.fail("lane %d claimed by both %s and %s"
                                  % (word, claimed[word], name))
                    claimed[word] = name
        self.assertEqual(sorted(claimed), list(range(params.ARPPARAMS_LANES)),
                         "lanes %s are unclaimed in the table"
                         % sorted(set(range(params.ARPPARAMS_LANES)) - set(claimed)))

    def test_table_sizes_match_their_widths(self):
        self.assertEqual(len(params.ARPPARAMS_FLAG_LANES), 20)
        self.assertEqual(len(params.ARPPARAMS_VECTOR_LANES), 4)
        self.assertEqual(len(params.ARPPARAMS_FLOAT_LANES), 28)
        total = (len(params.ARPPARAMS_FLAG_LANES)
                 + 4 * len(params.ARPPARAMS_VECTOR_LANES)
                 + len(params.ARPPARAMS_FLOAT_LANES))
        self.assertEqual(total, params.ARPPARAMS_LANES)
        self.assertEqual(params.ARPPARAMS_SIZE, params.ARPPARAMS_LANES * 4)
        self.assertEqual(params.ARPPARAMS_SIZE % 16, 0,
                         "a uniform block has to be a multiple of 16 bytes")
        self.assertEqual(params.ARPPARAMS_LANES % 4, 0)

    def test_lane_blocks_are_in_declared_order(self):
        flags = [lane for _name, lane in params.ARPPARAMS_FLAG_LANES]
        vectors = [lane for _name, lane in params.ARPPARAMS_VECTOR_LANES]
        floats = [lane for _name, lane in params.ARPPARAMS_FLOAT_LANES]
        self.assertEqual(flags, sorted(flags))
        self.assertEqual(vectors, sorted(vectors))
        self.assertEqual(floats, sorted(floats))
        self.assertEqual(max(flags), min(vectors) - 1)
        self.assertEqual(max(vectors) + 3, min(floats) - 1)
        self.assertEqual(min(flags), 0)
        self.assertEqual(max(floats), params.ARPPARAMS_LANES - 1)

    def test_vector_lanes_are_word_aligned(self):
        for name, lane in params.ARPPARAMS_VECTOR_LANES:
            self.assertEqual(lane % 4, 0,
                             name + " starts a vec4 word at lane %d" % lane)
            self.assertIn(params.spec(name).kind, (params.COLOR, params.DIRECTION),
                          name + " holds lanes but is not a vector parameter")

    def test_lane_map_covers_every_parameter_once(self):
        lanes = params.lane_map()
        self.assertEqual(sorted(lanes), sorted(params.ARP_PARAM_NAMES),
                         "lane_map and ARP_PARAMS are not the same set of names")
        self.assertEqual(len(set(lanes.values())), len(lanes),
                         "two parameters share a lane")
        from_table = {}
        for name, lane in (list(params.ARPPARAMS_FLAG_LANES)
                           + list(params.ARPPARAMS_VECTOR_LANES)
                           + list(params.ARPPARAMS_FLOAT_LANES)):
            if params.is_known(name):
                from_table[name] = lane
        self.assertEqual(lanes, from_table,
                         "lane_map() is not what the three lane tables say")

    def test_scalar_lanes_hold_their_own_kind(self):
        for name, _lane in params.ARPPARAMS_FLAG_LANES:
            if not params.is_known(name):
                continue
            self.assertIn(params.spec(name).kind, (params.BOOL, params.COUNT, params.MODE),
                          "%s sits in the u32 table but is %s"
                          % (name, params.spec(name).kind))
        for name, _lane in params.ARPPARAMS_FLOAT_LANES:
            self.assertEqual(params.spec(name).kind, params.FLOAT,
                             "%s sits in the f32 table but is %s"
                             % (name, params.spec(name).kind))

    def test_reserved_lanes_are_named_and_zero_defaulted(self):
        reserved = [name for name, _lane in params.ARPPARAMS_FLAG_LANES
                    if name.startswith("reserved_")]
        self.assertEqual(len(reserved), 2,
                         "section 14 handed reserved_17 to ``vis.cells``, so the table shows "
                         "two claimed-but-unused lanes where it showed three")
        for name in reserved:
            self.assertFalse(params.is_known(name),
                             name + " is reserved and must not be a parameter yet")

    def test_ground_plane_id_is_a_reserved_u32(self):
        self.assertEqual(params.GROUND_PLANE_ID, 0xFFFFFFFF)
        self.assertGreaterEqual(params.GROUND_PLANE_ID, 0)
        self.assertLessEqual(params.GROUND_PLANE_ID, 2 ** 32 - 1)

    def test_wgsl_field_names_are_valid_identifiers(self):
        for name in params.ARP_PARAM_NAMES:
            field = params.wgsl_field(name)
            self.assertTrue(field.replace("_", "a").isidentifier(),
                            name + " maps to the WGSL field %r" % field)
            self.assertNotIn(".", field)
            self.assertTrue(field.isascii())
        self.assertEqual(params.wgsl_field("enable"), "arp_enable",
                         "WGSL reserves `enable`, so the master switch is the one exception")
        self.assertEqual(params.wgsl_field("gtao.radius"), "gtao_radius")
        for key in params.WGSL_FIELD_OVERRIDES:
            self.assertTrue(params.is_known(key),
                            "override for the unknown parameter " + key)


class GateTableTest(unittest.TestCase):
    """Which switch decides whether a parameter is read at all, and what that costs a sentence.

    ``ARP_GATES`` is the model's copy of the pipeline's control flow: a key is inert in a state
    when the pass that would read it asks a question first and the answer comes out the other way.
    The route itself belongs to the passes and is pinned where it lives --
    ``tests/test_advrender_visibility.py``, ``tests/test_advrender_shadow.py``,
    ``tests/test_advrender_post.py`` -- and a pixel sweep on the mesh arm measured each of the
    claims below as "0 texels moved".  What this class pins is the four things only the table has
    to get right: that all 50 keys are answered for, that every gate names a switch or a mode that
    exists and can hold the value, that the sentences are fit for a tooltip, and that a parent
    flipping is what clears its children.
    """

    def _state(self, **overrides):
        # type: (object) -> dict
        state = params.defaults()
        state.update(overrides)
        return state

    # -------------------------------------------------------------------
    # The sentences, composed rather than copied
    # -------------------------------------------------------------------
    # Every expectation below is built from ``params.label`` and the table's own prefix.  A
    # rename of a row is then a rename in one place -- the table -- and these cases follow it,
    # which is the whole reason the shipped wording was never "Ground is off".  The literal
    # forms survive in :class:`GateSentenceTest`, where pinning the text against drift is the
    # point rather than a nuisance.

    @staticmethod
    def _list(names):
        # type: (list) -> str
        """"A", "A or B", "A, B or C" -- the list grammar a disjunction reads with."""
        if len(names) == 1:
            return names[0]
        return ", ".join(names[:-1]) + " or " + names[-1]

    def _needs_on(self, *keys):
        # type: (str) -> str
        """The full reason for a row the switch ``keys`` has to see up."""
        listed = self._list([params.label(key) for key in keys])
        joined = listed if len(keys) == 1 else "one of " + listed
        return params.GATE_PREFIX + joined + " is turned on"

    def _needs_off(self, key):
        # type: (str) -> str
        """The full reason for a row that only runs while ``key`` is down."""
        return params.GATE_PREFIX + params.label(key) + " is turned off"

    def _needs_set(self, key, *tokens):
        # type: (str, str) -> str
        """The full reason for a row that waits on ``key`` holding one of ``tokens``."""
        return params.GATE_PREFIX + params.label(key) + " is set to " + " or ".join(tokens)

    def _bare(self, sentence):
        # type: (str) -> str
        """The same reason with its prefix trimmed off, which is what a clause is."""
        self.assertTrue(sentence.startswith(params.GATE_PREFIX), sentence)
        return sentence[len(params.GATE_PREFIX):]

    #: The five rows that describe a plane no pass draws while ``ground.enable`` is off.
    GROUND_ROWS = ("ground.color", "ground.size", "ground.offset", "ground.shadow", "ground.ao")

    #: The shadow group: the switch itself plus the eleven rows that hang off it.
    SHADOW_ROWS = tuple(params.names("shadow"))

    def test_every_key_is_answered_for(self):
        """The table is complete, so "no gate" is a finding and not an omission."""
        self.assertEqual(set(params.ARP_PARAM_NAMES), set(params.ARP_GATES))
        self.assertEqual((), params.gates(params.MASTER_KEY))
        self.assertEqual(49, len(params.gated_names()))
        self.assertFalse(params.is_inert("enable", params.defaults()))
        for name in params.gated_names():
            keys = [key for gate in params.gates(name) for key in gate.keys]
            self.assertIn(params.MASTER_KEY, keys, name + " is not behind the master switch")

    def test_a_gate_names_a_switch_or_a_mode_it_can_actually_hold(self):
        """No gate asks a float row for a value, and none asks a mode for a token it refuses."""
        self.assertEqual(50, len(params.ARP_PARAM_NAMES))
        for name, entry in params.ARP_GATES.items():
            self.assertIsInstance(entry, tuple)
            for gate in entry:
                self.assertTrue(gate.keys, name + " carries a gate that asks nothing")
                self.assertTrue(gate.values, name + " carries a gate with no acceptable value")
                self.assertNotIn(name, gate.keys, name + " gates itself")
                for key in gate.keys:
                    self.assertTrue(params.is_known(key), name + " gates the unknown key " + key)
                    kind = params.spec(key).kind
                    if kind == params.BOOL:
                        self.assertTrue(gate.is_switch(),
                                        name + " asks a non boolean value of " + key)
                        continue
                    self.assertIn(kind, (params.MODE, params.COUNT),
                                  name + " gates the range row " + key)
                    self.assertFalse(gate.is_switch(), key + " is not a switch")
                    choices = [str(choice) for choice in params.spec(key).choices]
                    for value in gate.values:
                        self.assertIn(str(value), choices,
                                      name + " asks " + key + " for a value it refuses")

    def test_the_master_switch_holds_back_every_other_row(self):
        """With ARP off the shipped pipeline draws the viewport, so 49 rows say so.

        Thirty nine of them are told about the master, because every algorithm ships switched on
        and nothing nearer is down.  The other ten sit behind a switch the shipped state does
        leave down -- five ground rows and the filter lanes -- and they hear about that one first,
        which is what the nearest-gate rule is for.
        """
        off = params.defaults()
        self.assertEqual(49, len(params.inert_names(off)))
        for name in params.ARP_PARAM_NAMES:
            self.assertEqual(name != params.MASTER_KEY, params.is_inert(name, off), name)
            reason = params.gate_reason(name, off)
            if name == params.MASTER_KEY:
                self.assertEqual("", reason, "the row that is asked for explains itself to nobody")
                continue
            gate = params.primary_gate(name, off)
            self.assertEqual(params.GATE_PREFIX + params.gate_clause(gate, off), reason, name)
            for key in gate.keys:
                self.assertIn(params.label(key), reason, name + " blames a switch it never names")
                self.assertNotIn(key, reason, name + " prints the key " + key)
        named = [name for name in params.gated_names()
                 if params.primary_gate(name, off).keys == (params.MASTER_KEY,)]
        self.assertEqual(39, len(named))
        for name in named:
            self.assertEqual(self._needs_on(params.MASTER_KEY),
                             params.gate_reason(name, off), name)
        self.assertIn("ground.enable", named)
        self.assertIn("vis.cells", named)
        live = self._state(enable=True)
        self.assertNotIn(params.MASTER_KEY, params.inert_names(live))
        self.assertFalse(any(params.label(params.MASTER_KEY) in params.gate_reason(name, live)
                             for name in params.ARP_PARAM_NAMES),
                         "the master gate still shows once the pipeline is on")

    def test_the_gate_families_have_the_sizes_the_panel_assumes(self):
        """Sixteen rows wait on the master alone; thirty three sit behind a nearer switch.

        The split is what makes the summary line worth writing: only sixteen of the forty nine
        dim rows are dim for the reason "nothing is running yet", and the panel has to tell the
        other thirty three apart from them.
        """
        master_only = [name for name in params.gated_names() if len(params.gates(name)) == 1]
        self.assertEqual(16, len(master_only))
        self.assertEqual(
            set(("ground.enable", "shadow.enable", "contact.enable", "gtao.enable",
                 "dfao.enable", "taa.enable", "light.dir", "light.intensity", "light.color",
                 "light.ambient", "light.ambient_intensity", "tone.exposure", "tone.operator",
                 "tone.white", "tone.contrast",
                 "vis.cells")),
            set(master_only))
        nearer = [name for name in params.gated_names() if len(params.gates(name)) > 1]
        self.assertEqual(33, len(nearer))
        for name in nearer:
            entry = params.gates(name)
            self.assertGreater(len(entry), 1, name + " is listed as gated by a nearer switch")
            self.assertEqual(params.MASTER_KEY, entry[-1].keys[0],
                             name + " does not end on the master gate")
            self.assertNotEqual(params.MASTER_KEY, entry[0].keys[0],
                                name + " opens on the master gate instead of the nearest switch")

    def test_the_ground_rows_wait_for_the_ground_switch(self):
        """Five rows describe a plane that no pass draws: the reason names that switch."""
        state = self._state(enable=True)
        for name in self.GROUND_ROWS:
            self.assertEqual(self._needs_on("ground.enable"),
                             params.gate_reason(name, state), name)
            self.assertEqual("ground.enable", params.primary_gate(name, state).keys[0], name)
        state["ground.enable"] = True
        for name in self.GROUND_ROWS:
            self.assertFalse(params.is_inert(name, state), name)
            self.assertEqual("", params.gate_reason(name, state), name)
            self.assertIsNone(params.primary_gate(name, state), name)

    def test_the_shadow_rows_wait_for_the_map_that_would_be_read(self):
        """``shadow_enable`` answers 1.0 before a texel coordinate is computed, so its eleven
        rows are inert together, and one flip frees all of them at once."""
        self.assertEqual(12, len(self.SHADOW_ROWS))
        state = self._state(enable=True, **{"shadow.enable": False})
        # Seven of the eleven only ever wait on the map; four also wait on the filter, which sits
        # nearer, so those four name the filter alone and the map comes up on the next flip.
        single = ("shadow.resolution", "shadow.mode", "shadow.samples", "shadow.normal_bias",
                  "shadow.extent", "shadow.radius", "shadow.bias")
        both = ("shadow.blocker", "shadow.vsm_min_variance", "shadow.vsm_max_variance",
                "shadow.vsm_blur")
        self.assertEqual(11, len(single) + len(both))
        for name in single + both:
            blocking = params.blocking_gates(name, state)
            self.assertEqual(1 if name in single else 2, len(blocking), name)
            reason = params.gate_reason(name, state)
            self.assertEqual(params.GATE_PREFIX + params.gate_clause(blocking[0], state),
                             reason, name + " is one clause for the nearest gate")
            self.assertNotIn(" and ", reason, name + " conjoined gates it no longer has to")
        for name in single:
            self.assertEqual(self._needs_on("shadow.enable"),
                             params.gate_reason(name, state), name)
        for name in both:
            self.assertEqual(
                self._needs_set("shadow.mode",
                                "vsm" if name.startswith("shadow.vsm") else "pcss"),
                params.gate_reason(name, state), name + " names the nearer filter, not the map")
        self.assertIn("shadow.enable",
                      [gate.keys[0] for gate in params.blocking_gates("shadow.vsm_blur", state)],
                      "the map still blocks the row, it is just not the sentence's business yet")
        state["shadow.enable"] = True
        for name in single:
            self.assertFalse(params.is_inert(name, state), name)
            self.assertEqual("", params.gate_reason(name, state), name)
        for name in both:
            self.assertEqual(
                self._needs_set("shadow.mode",
                                "vsm" if name.startswith("shadow.vsm") else "pcss"),
                params.gate_reason(name, state), name)

    def test_the_filter_mode_gates_the_lanes_only_it_reads(self):
        """Each mode's own set, and the one sentence a row reads in each direction.

        The VSM lanes are the obvious half.  The half an audit of the switch list misses is
        ``shadow.radius`` and ``shadow.bias``: ``arp_shadow_visibility`` builds ``receiver`` as
        the raw window depth, spends the bias window only on the pcf and pcss routes, and hands
        ``arp_shadow_vsm`` no radius at all -- so those two rows go inert when vsm is chosen,
        which the sweep measured as 0 texels moved against a control that moved 16915.
        """
        base = self._state(enable=True, **{"shadow.enable": True})
        expected = {
            "pcf": ("shadow.blocker", "shadow.vsm_min_variance", "shadow.vsm_max_variance",
                    "shadow.vsm_blur"),
            "pcss": ("shadow.vsm_min_variance", "shadow.vsm_max_variance", "shadow.vsm_blur"),
            "vsm": ("shadow.radius", "shadow.bias", "shadow.blocker"),
        }
        for mode, blocked in expected.items():
            state = dict(base)
            state["shadow.mode"] = mode
            shadow = set(name for name in params.inert_names(state) if name.startswith("shadow."))
            self.assertEqual(set(blocked), shadow, mode)
        self.assertEqual(self._needs_set("shadow.mode", "vsm"),
                         params.gate_reason("shadow.vsm_blur", base))
        self.assertEqual(self._needs_set("shadow.mode", "pcss"),
                         params.gate_reason("shadow.blocker", base))
        vsm = dict(base)
        vsm["shadow.mode"] = "vsm"
        self.assertEqual(self._needs_set("shadow.mode", "pcf", "pcss"),
                         params.gate_reason("shadow.bias", vsm))
        # Two rows survive every filter: the tap count because the blur is compiled per count,
        # the normal offset because it moves the receiver before the modes part company.
        for name in ("shadow.samples", "shadow.normal_bias"):
            for mode in params.spec("shadow.mode").choices:
                state = dict(base)
                state["shadow.mode"] = mode
                self.assertFalse(params.is_inert(name, state), name + " under " + mode)

    def test_the_three_ao_groups_gate_their_own_rows_and_nobody_elses(self):
        """The composite multiplies the terms, so a term never silences its neighbours."""
        families = {
            "contact.enable": ("contact.steps", "contact.length", "contact.thickness",
                               "contact.power", "contact.min_distance"),
            "gtao.enable": ("gtao.radius", "gtao.samples", "gtao.scale", "gtao.power"),
            "dfao.enable": ("dfao.resolution", "dfao.range", "dfao.steps", "dfao.power"),
        }
        for switch, rows in families.items():
            state = self._state(enable=True, **{switch: False})
            for name in rows:
                self.assertEqual(self._needs_on(switch),
                                 params.gate_reason(name, state), name)
            state[switch] = True
            for name in rows:
                self.assertFalse(params.is_inert(name, state), name)
            # And the neighbouring terms keep their own switches: the composite multiplies
            # ``min(gtao, dfao) * contact``, so no term can silence another.
            off = self._state(enable=True, **{switch: False})
            for other, other_rows in families.items():
                if other == switch:
                    continue
                for name in other_rows:
                    self.assertFalse(params.is_inert(name, off),
                                     name + " should not wait on " + switch)

    def test_the_resolve_rows_wait_while_taa_is_off(self):
        state = self._state(enable=True, **{"taa.enable": False})
        for name in ("taa.history", "taa.clamp", "taa.jitter"):
            self.assertEqual(self._needs_on("taa.enable"),
                             params.gate_reason(name, state), name)
        state["taa.enable"] = True
        for name in ("taa.history", "taa.clamp", "taa.jitter"):
            self.assertFalse(params.is_inert(name, state), name)

    def test_smaa_waits_for_the_switch_that_would_have_handled_it(self):
        """The one gate that runs the other way, and it ships closed.

        ``post.py`` encodes the three SMAA passes on the degrade path only -- the path a frame
        takes when there is no resolve to average.  With the table's own default of
        ``taa.enable`` on, the edge threshold is inert in the shipped state, which is the opposite
        direction from every other row here and the reason the gate is a value and not a phrase.
        """
        state = params.defaults()
        self.assertTrue(self._state(enable=True)["taa.enable"], "the table ships TAA on")
        self.assertEqual(self._needs_off("taa.enable"),
                         params.gate_reason("smaa.threshold", self._state(enable=True)))
        live = self._state(enable=True, **{"taa.enable": False})
        self.assertFalse(params.is_inert("smaa.threshold", live))
        self.assertEqual("", params.gate_reason("smaa.threshold", live))
        self.assertEqual((False,), params.gates("smaa.threshold")[0].values)

    def test_the_ground_needs_two_switches_for_a_shadow_and_any_term_for_ao(self):
        """Two compound gates the switch list cannot express, because they are AND and OR."""
        no_map = self._state(enable=True, **{"ground.enable": True, "shadow.enable": False})
        self.assertEqual(self._needs_on("shadow.enable"),
                         params.gate_reason("ground.shadow", no_map))
        self.assertEqual("shadow.enable", params.primary_gate("ground.shadow", no_map).keys[0])
        # The plane's own colour never needed the map, and saying so is as useful as the gate.
        self.assertFalse(params.is_inert("ground.color", no_map))
        no_terms = self._state(enable=True, **{"ground.enable": True, "gtao.enable": False,
                                               "dfao.enable": False, "contact.enable": False})
        self.assertEqual(self._needs_on(*params.GROUND_AO_TERMS),
                         params.gate_reason("ground.ao", no_terms))
        self.assertEqual(params.GROUND_AO_TERMS, params.primary_gate("ground.ao", no_terms).keys)
        for term in params.GROUND_AO_TERMS:
            self.assertIn(params.label(term), params.gate_reason("ground.ao", no_terms), term)
            self.assertNotIn(term, params.gate_reason("ground.ao", no_terms),
                             term + " reaches the sentence as a key")
        for term in params.GROUND_AO_TERMS:
            state = dict(no_terms)
            state[term] = True
            self.assertFalse(params.is_inert("ground.ao", state), term + " alone should free it")

    def test_the_lighting_and_tone_rows_are_gated_by_the_master_only(self):
        """Nine rows have no nearer switch, and the table must not invent one.

        The operator selects which curve the three tone numbers travel through; ``arp_post.wgsl``
        reads exposure, white point and contrast before it branches, so no tone row gates another
        and ``tone.operator`` gates none of them.
        """
        for name in list(params.names("light")) + ["tone.exposure", "tone.operator",
                                                   "tone.white", "tone.contrast"]:
            self.assertEqual((params.MASTER_KEY,),
                             tuple(gate.keys[0] for gate in params.gates(name)), name)
            self.assertEqual("", params.gate_reason(name, self._state(enable=True)), name)
            self.assertTrue(params.is_inert(name, params.defaults()), name)

    def test_reasons_are_one_plain_line_and_name_only_the_nearest_switch(self):
        """The shape contract, read over the states the panel can actually be opened in.

        A reason is one clause for ``blocking_gates(...)[0]``, in labels and with no keys, so
        half of these assertions run the opposite way from the ones they replaced: the labels of
        the gate being blamed have to appear, every key of every gate in the chain has to stay
        out, and the whole line has to fit the tooltip rather than merely stay on one line.
        """
        states = (
            params.defaults(),
            self._state(enable=True),
            self._state(enable=True, **{"ground.enable": True, "shadow.enable": False}),
            self._state(enable=True, **{"shadow.mode": "vsm", "taa.enable": False}),
            self._state(enable=True, **{"gtao.enable": False, "dfao.enable": False,
                                         "contact.enable": False}),
            {},
        )
        for state in states:
            for name in params.ARP_PARAM_NAMES:
                reason = params.gate_reason(name, state)
                blocking = params.blocking_gates(name, state)
                self.assertEqual(bool(blocking), bool(reason), name)
                self.assertEqual(reason.startswith(params.GATE_PREFIX), bool(reason), name)
                self.assertTrue(reason.isascii(), repr(reason))
                self.assertNotIn("\n", reason, name)
                self.assertNotIn("\r", reason, name)
                self.assertLessEqual(len(reason), params.SENTENCE_LIMIT,
                                     name + " will not fit one tooltip line")
                primary = params.primary_gate(name, state)
                self.assertIs(blocking[0] if blocking else None, primary, name)
                if not blocking:
                    continue
                self.assertEqual(params.GATE_PREFIX + params.gate_clause(primary, state),
                                 reason, name + " is its nearest gate and nothing else")
                self.assertNotIn(" and ", reason, name + " still conjoins its gates")
                self.assertNotIn("params", reason.lower(), name + " names the uniform block")
                self.assertFalse(reason.endswith("."), name + " stops mid tooltip")
                for key in primary.keys:
                    self.assertIn(params.label(key), reason,
                                  name + " blames a switch it never names")
                for gate in blocking:
                    for key in gate.keys:
                        self.assertNotIn(key, reason,
                                         name + " prints the key " + key + " for a person to read")
                    self.assertNotIn("(", reason, name + " brackets a key")

    def test_the_marks_are_never_all_clear_because_two_switches_are_the_choice(self):
        """No state frees every row, and that is the pipeline's shape rather than the table's.

        ``shadow.mode`` can only answer one filter at a time while three lanes want vsm, two want
        a radius and one wants pcss, and ``taa.enable`` gates its own rows one way and the SMAA
        threshold the other.  So the summary line is never empty, which is why the per row reason
        is the part a person actually reads.
        """
        for mode in params.spec("shadow.mode").choices:
            for taa in (True, False):
                state = self._state(enable=True, **{"ground.enable": True, "shadow.enable": True,
                                                    "shadow.mode": mode, "taa.enable": taa})
                blocked = set(params.inert_names(state))
                self.assertTrue(blocked, mode)
                shadow = set(name for name in blocked if name.startswith("shadow."))
                self.assertTrue(shadow, mode + " leaves no shadow row gated")
                self.assertLess(len(shadow), len(self.SHADOW_ROWS),
                                mode + " gates the whole shadow group")
                self.assertEqual("smaa.threshold" in blocked, taa, mode)
                self.assertEqual(bool(set(blocked) & set(params.names("taa"))), not taa, mode)
        per_mode = {}
        for mode in params.spec("shadow.mode").choices:
            state = self._state(enable=True, **{"shadow.enable": True, "shadow.mode": mode})
            per_mode[mode] = set(name for name in params.inert_names(state)
                                 if name.startswith("shadow."))
        self.assertEqual(set(), set.intersection(*[per_mode[m] for m in per_mode]))

    def test_a_partial_state_is_answered_from_the_table(self):
        """A session that replies with one key still gets a complete, honest sentence.

        ``gate_reason`` is called on states nobody completed: a controller reply that carries one
        key, a test that names one, a panel row that cannot yet say a legal value.  A key the
        state omits is the table default -- the same reading ``changed`` uses -- and an unreadable
        object falls back the same way rather than reporting "live" for a state it never saw.
        """
        self.assertEqual(self._needs_on("ground.enable"),
                         params.gate_reason("ground.size", {"enable": True}))
        self.assertTrue(params.is_inert("ground.color", {}))
        self.assertEqual(49, len(params.inert_names({})))
        self.assertEqual(49, len(params.inert_names(None)))
        self.assertEqual(params.default("shadow.mode"),
                         params.gate_value("shadow.mode", {"shadow.mode": "not-a-mode"}))
        self.assertEqual(params.gate_value("taa.enable", params.defaults()), True)
        self.assertEqual(params.gate_value("enable", {"enable": "off"}), False)
        self.assertRaises(ValueError, params.gates, "shadow.not_a_key")
        self.assertRaises(ValueError, params.gate_value, "shadow.not_a_key", {})

    def test_a_gate_clause_is_the_sentence_without_the_prefix(self):
        """A caller that has its own subject needs the bare clause, and never needs a key.

        Three shapes and one rule between them: the clause says what to move, in the words the
        row itself is called, and it never says what the row holds today -- which is why the
        master switch's clause reads "is turned on" in the shipped state where it is off.
        """
        state = self._state(enable=True)
        gate = params.primary_gate("ground.color", state)
        self.assertEqual(self._bare(self._needs_on("ground.enable")),
                         params.gate_clause(gate, state))
        self.assertFalse(params.gate_clause(gate, state).startswith(params.GATE_PREFIX),
                         "the clause is the tail, not a second whole sentence")
        self.assertTrue(params.gate_reason("ground.color", state).endswith(
            params.gate_clause(gate, state)), "the reason is the prefix and this clause")
        vsm = params.gates("shadow.vsm_blur")[0]
        self.assertEqual(self._bare(self._needs_set("shadow.mode", "vsm")),
                         params.gate_clause(vsm, state))
        no_terms = self._state(enable=True, **{"gtao.enable": False, "dfao.enable": False,
                                               "contact.enable": False})
        ao_gate = params.gates("ground.ao")[1]
        self.assertEqual(params.GROUND_AO_TERMS, ao_gate.keys)
        self.assertEqual(
            self._bare(self._needs_on(*params.GROUND_AO_TERMS)),
            params.gate_clause(ao_gate, no_terms))
        self.assertIn(", ", params.gate_clause(ao_gate, no_terms),
                      "three alternatives read as a list, not as a pair")
        # The inverted gate is the one clause that asks for a switch to go the other way.
        inverted = params.gates("smaa.threshold")[0]
        self.assertEqual(self._bare(self._needs_off("taa.enable")),
                         params.gate_clause(inverted, self._state(enable=True)))
        for clause in (params.gate_clause(gate, state), params.gate_clause(vsm, state),
                       params.gate_clause(ao_gate, no_terms),
                       params.gate_clause(inverted, self._state(enable=True))):
            for key in ("enable", "ground.enable", "shadow.mode", "taa.enable", "gtao.enable"):
                self.assertNotIn(key, clause, clause)
            self.assertNotIn("(", clause, clause)


class GateSentenceTest(unittest.TestCase):
    """The whole reachable sentence set, pinned as a table, so a thirteenth is a decision.

    :class:`GateTableTest` checks each family's sentence where the family is the subject.  This
    class asks the question nobody can answer from one family: how many sentences does the panel
    ever show, all told?  Enumerating the real state product answers it -- every combination of the
    eight keys the gate table asks about, times all 50 rows -- and the number is small enough to
    read, which is the point.  A gate that only ever produced a sentence nobody had looked at is
    how a 302-character tooltip reaches a panel, and twelve lines cannot hide one.

    The literals here are the only place the shipped wording is copied on purpose.  Everything in
    :class:`GateTableTest` is composed from ``params.label`` so that a rename moves the table and
    the cases with it; this table exists to refuse a rename that changes the *sentences* silently.
    """

    #: Every sentence :func:`params.gate_reason` can print, with the length each one measures at
    #: the time of writing.  Twelve gates in ``ARP_GATES``, twelve sentences, one per gate: a
    #: clause is a function of the gate rather than of the state, which
    #: :meth:`test_a_gate_writes_one_sentence_whatever_the_state` is what holds.  Sorted short to
    #: long so the widest is the last thing a reader sees, and the widest is the disjunction --
    #: the one sentence with three row labels in it, and the only one that has to be watched when
    #: a label grows.
    SENTENCES = (
        (36, "Works only when Filter is set to vsm"),
        (37, "Works only when Filter is set to pcss"),
        (39, "Works only when Enable TAA is turned on"),
        (40, "Works only when Enable DFAO is turned on"),
        (40, "Works only when Enable GTAO is turned on"),
        (40, "Works only when Enable TAA is turned off"),
        (42, "Works only when Enable Ground is turned on"),
        (42, "Works only when Enable Shadow is turned on"),
        (43, "Works only when Enable Contact is turned on"),
        (44, "Works only when Filter is set to pcf or pcss"),
        (51, "Works only when Enable Advanced Render is turned on"),
        (78, "Works only when one of Enable GTAO, Enable DFAO or Enable Contact is turned on"),
    )

    @classmethod
    def _gate_keys(cls):
        # type: () -> tuple
        """The keys ``ARP_GATES`` asks about, in first-declaration order."""
        keys = []
        for name in params.ARP_PARAM_NAMES:
            for gate in params.ARP_GATES[name]:
                for key in gate.keys:
                    if key not in keys:
                        keys.append(key)
        return tuple(keys)

    @classmethod
    def _states(cls):
        # type: () -> tuple
        """The full product of every gate key's answers -- every state, not a sample of them.

        An odometer, because ``itertools`` is a reasonable thing for a test to import and an
        unreasonable one for a module that measures what ``params.py`` may need.  Only these keys
        vary: no other row can move a sentence, so a state is decided by them alone.
        """
        base = params.defaults()
        rows = [{}]
        for key in cls._gate_keys():
            item = params.spec(key)
            if item.kind in (params.MODE, params.COUNT):
                domain = [str(choice) for choice in item.choices]
            else:
                domain = [False, True]
            grown = []
            for row in rows:
                for value in domain:
                    step = dict(row)
                    step[key] = value
                    grown.append(step)
            rows = grown
        return tuple(dict(list(base.items()) + sorted(step.items())) for step in rows)

    @classmethod
    def _reachable(cls):
        # type: () -> set
        """Every non-empty reason over the full state product and all 50 rows."""
        found = set()
        for state in cls._states():
            for name in params.ARP_PARAM_NAMES:
                text = params.gate_reason(name, state)
                if text:
                    found.add(text)
        return found

    def test_the_state_product_is_the_size_the_set_was_measured_over(self):
        """384 states, 50 rows, 19200 readings -- and the table is what those readings came from.

        Pinning the denominator is what makes the twelve mean anything: a ``_states`` that quietly
        stopped covering a switch would shrink the product and still print a tidy set.
        """
        keys = self._gate_keys()
        self.assertEqual({"contact.enable", "dfao.enable", "enable", "ground.enable",
                          "gtao.enable", "shadow.enable", "shadow.mode", "taa.enable"}, set(keys))
        self.assertEqual(8, len(keys), keys)
        self.assertEqual(384, len(self._states()))
        self.assertEqual(len(self.SENTENCES), len(set(text for _n, text in self.SENTENCES)),
                         "the pinned table holds a duplicate")

    def test_the_reachable_set_is_exactly_the_pinned_table(self):
        """No new sentence, and none of the twelve left unreachable."""
        reachable = self._reachable()
        self.assertEqual(set(text for _number, text in self.SENTENCES), reachable)
        self.assertEqual(12, len(reachable), sorted(reachable))
        for number, text in self.SENTENCES:
            self.assertIn(text, reachable, text + " is pinned but no row ever prints it")
        self.assertNotIn("", reachable)
        for text in reachable:
            self.assertTrue(text.startswith(params.GATE_PREFIX), text)

    def test_a_gate_writes_one_sentence_whatever_the_state(self):
        """The reason twelve gates give twelve sentences rather than twelve times 384.

        A clause names what the gate wants, never what the row holds today, so it cannot drift
        with the state.  That is what lets a tooltip stay short: a clause that also reported the
        current answer had to be joined per gate to be useful, and the join is what overflowed.

        Walked through :func:`params.blocking_gates` rather than handed a gate cold, because a
        disjunction only reaches a person's tooltip when all of its alternatives are down -- asked
        about a gate the state already satisfies, :func:`params.gate_clause` is describing an
        instruction nobody needs and is free to name a subset.
        """
        shapes = params._gate_shapes()
        self.assertEqual(12, len(shapes), [gate.keys for gate in shapes])
        by_shape = {}
        for state in self._states():
            for name in params.ARP_PARAM_NAMES:
                blocking = params.blocking_gates(name, state)
                if not blocking:
                    continue
                gate = blocking[0]
                by_shape.setdefault((gate.keys, gate.values), set()).add(
                    params.gate_clause(gate, state))
        self.assertEqual(12, len(by_shape), sorted(by_shape))
        for keys, texts in by_shape.items():
            self.assertEqual(1, len(texts),
                             "%s reads as %s" % (keys, sorted(texts)))
        self.assertEqual(len(by_shape), len(self._reachable()),
                         "two gates read alike, so a row cannot say which one to move")

    def test_the_widest_sentence_fits_one_tooltip_line(self):
        """The disjunction is the ceiling, and it is the row a label rename can push over."""
        widest = max(len(text) for _number, text in self.SENTENCES)
        self.assertEqual(widest, max(len(text) for text in self._reachable()))
        self.assertLessEqual(widest, params.SENTENCE_LIMIT)
        self.assertEqual(3, len(params.GROUND_AO_TERMS),
                         "the disjunction gained an alternative; re-measure it here")
        for number, text in self.SENTENCES:
            self.assertEqual(number, len(text),
                             "%s measures %d, not the pinned %d" % (text, len(text), number))

    def test_no_sentence_carries_a_key_a_backtick_or_the_word_params(self):
        """A tooltip is read by somebody looking at a row, not at a terminal."""
        for text in self._reachable():
            self.assertNotIn("`", text, text)
            self.assertNotIn("params", text.lower(), text)
            self.assertNotIn(" (", text, text + " still brackets a key the way the old one did")
            for key in params.ARP_PARAM_NAMES:
                if "." in key:
                    self.assertNotIn(key, text, text + " prints " + key)

    def test_no_sentence_ends_in_a_full_stop(self):
        """The dot is banned because it is how a key arrives, and a gate clause is not prose.

        This is the rule that must not reach a ``hint`` -- see
        :meth:`test_the_period_rule_never_reaches_a_hint` -- and it holds on its own terms here
        because a clause is joined to the row's own words by ``arp_strings.TIP_JOIN``, where a
        period in the middle claims two endings for one line.
        """
        for text in self._reachable():
            self.assertNotIn(".", text, text)
            self.assertFalse(text.endswith("."), text)

    def test_every_sentence_is_one_ascii_line(self):
        for text in self._reachable():
            self.assertTrue(text.isascii(), repr(text))
            self.assertNotIn("\n", text, text)
            self.assertNotIn("\r", text, text)

    def test_every_sentence_survives_the_panel_tip_helper_untouched(self):
        """``arp_strings.tip`` is the shipped ceiling, so a sentence has to pass it whole.

        The panel's helper folds, escapes, capitalises an abbreviation and then cuts at the last
        whole word that fits 80.  A sentence it cuts is a sentence whose instruction arrived in
        pieces, so the claim is that no *word* is lost -- not that no character changed.  The case
        is the display lane's own business (10.113, defect 9), so the comparison runs through the
        same door: ``tip(tip(x)) == tip(x)``, and the raw table sentence keeps answering with its
        lower-case token, which is what the two lines below pin.
        """
        from atreeviewer.ui import arp_strings
        for text in self._reachable():
            shown = arp_strings.tip(text)
            self.assertEqual(shown, arp_strings.compose_tip(text, ""),
                             "the tooltip helper's join loses the sentence on its own")
            self.assertEqual(shown, arp_strings.tip(shown),
                             "the tooltip helper is not idempotent on this sentence")
            # No word lost: the shown form is the raw sentence with words only ever capitalised.
            self.assertEqual(text.lower(), shown.lower(),
                             "the tooltip helper changed or dropped a word: %r" % text)
            self.assertLessEqual(len(shown), arp_strings.TIP_LIMIT, text)

    def test_the_period_rule_never_reaches_a_hint(self):
        """The landmine, pinned: the dot ban is scoped to gate sentences, not to prose.

        Every one of the 50 shipped hints ends in a full stop -- the convention the copy pass
        settled and ``TableModelTest`` pins -- and :func:`params._check_gate_sentence` would
        refuse each of them.  That is the correct answer for a clause and a wrong one for a hint,
        so the import runs the ban over the sentences and not over the table's prose.  Asserting
        the refusal here is the proof: were the check ever pointed at a hint, this import would
        already have raised and no line of this file would run.
        """
        params._check_gate_sentence("gate", "Works only when nowhere is turned on")
        self.assertRaises(ValueError, params._check_gate_sentence, "gate",
                          "Works only when ground.enable is turned on")
        for name in params.ARP_PARAM_NAMES:
            hint = params.hint(name)
            self.assertTrue(hint.endswith("."), name + " hint lost its full stop: " + hint)
            self.assertLessEqual(len(hint), params.HINT_LIMIT, name)
            self.assertRaises(ValueError, params._check_gate_sentence, name, hint)
        self.assertGreaterEqual(len(params.ARP_PARAM_NAMES), 50)

    def test_the_old_key_naming_words_are_gone(self):
        """A silent revert would re-press the prefix the shipped panels were retargeted off."""
        for text in self._reachable():
            self.assertNotIn("no effect", text, text)
            self.assertNotIn("none of", text, text)
            self.assertNotIn(", not ", text, text)
            self.assertTrue(text.startswith("Works only when "), text)


class PurityTest(unittest.TestCase):
    """The three pure modules import nothing that could tie them to a GPU or a GUI."""

    def test_modules_exist(self):
        for name in ("params.py", "abi.py", "ids.py", "loader.py"):
            self.assertTrue(os.path.isfile(os.path.join(PACKAGE_DIR, name)),
                            "advrender is missing " + name)

    def test_imports_stay_inside_the_allowed_set(self):
        for name, allowed in ALLOWED_IMPORTS.items():
            absolute, relative = _imports(os.path.join(PACKAGE_DIR, name))
            banned = sorted(root for root in absolute if root in FORBIDDEN_ROOTS)
            self.assertEqual(banned, [], name + " imports " + ", ".join(banned))
            extra = sorted(absolute - allowed - {"__future__"})
            self.assertEqual(extra, [],
                             name + " imports %s, which this module is not allowed to need"
                             % ", ".join(extra))
            for holder in sorted(relative):
                if holder.startswith(".."):
                    self.assertIn(holder, OUTSIDE_MODULES,
                                  name + " leaves the package with " + holder
                                  + "; only renderer is allowed, and never for a device")
                else:
                    self.assertIn(holder[1:], SIBLING_MODULES,
                                  name + " imports the unknown sibling " + holder)

    def test_params_imports_nothing_at_all(self):
        absolute, relative = _imports(os.path.join(PACKAGE_DIR, "params.py"))
        self.assertEqual(absolute, {"__future__"},
                         "params.py must stay a data table with no runtime dependency")
        self.assertEqual(relative, set())

    def test_abi_and_ids_do_not_read_files(self):
        for name in ("abi.py", "ids.py"):
            found = _calls_named(os.path.join(PACKAGE_DIR, name), "open")
            self.assertEqual(found, [],
                             "%s opens a file at line(s) %s; only loader.py reads sources"
                             % (name, found))

    def test_sources_are_pure_ascii(self):
        for name in ("params.py", "abi.py", "ids.py", "loader.py"):
            path = os.path.join(PACKAGE_DIR, name)
            with open(path, "rb") as handle:
                raw = handle.read()
            try:
                raw.decode("ascii")
            except UnicodeDecodeError as exc:
                self.fail("%s is not pure ASCII at byte %d" % (name, exc.start))

    def test_the_pure_modules_import_without_a_device(self):
        """Importing them is a data read, not a device hand-shake."""
        for name in ("params", "abi", "ids"):
            module = __import__("atreeviewer.render.advrender." + name,
                                fromlist=["atreeviewer"])
            self.assertEqual(os.path.dirname(os.path.abspath(module.__file__)),
                             PACKAGE_DIR, name + " did not come from this package")
        from atreeviewer.render.advrender import abi
        from atreeviewer.render.advrender import ids
        self.assertEqual(abi.PARAMS_BYTES, params.ARPPARAMS_SIZE)
        self.assertEqual(ids.ARP_GROUND_ID, params.GROUND_PLANE_ID)
        self.assertIs(abi.params, params, "abi.py reads a different params module")

    def test_no_machine_specific_path_in_the_pure_modules(self):
        for name in ("params.py", "abi.py", "ids.py"):
            with open(os.path.join(PACKAGE_DIR, name), "rb") as handle:
                text = handle.read().decode("ascii")
            for marker in ("C:/", "D:/", "F:/", "/home/", "/Users/"):
                self.assertNotIn(marker, text,
                                 name + " carries the machine path " + marker)



class ReadmeTableTest(unittest.TestCase):
    """README's ARP table is a published contract that nothing was holding to.

    ``taa.clamp`` shipped a row reading ``0.0..2.0`` after its reachable floor moved to
    0.05, and the suite stayed green, because to the suite the table is prose. This reads
    the real rows out of README.md and compares them against the module that generates the
    panel, so a range, a default or a kind that drifts on either side fails here.
    """

    README = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "README.md")

    def _rows(self):
        import re

        with open(self.README, "rb") as handle:
            text = handle.read().decode("utf-8").replace("\r\n", "\n")
        rows = {}
        for match in re.finditer(r"^\|\s*`([a-z0-9_.]+)`\s*\|(.*)$", text, re.M):
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", match.group(2)) if c.strip()]
            rows[match.group(1)] = cells
        return rows

    def test_the_table_exists_and_covers_every_parameter(self):
        rows = self._rows()
        self.assertGreater(len(rows), 0, "no ARP parameter rows were found in README.md")
        missing = sorted(r.name for r in params.ARP_PARAMS if r.name not in rows)
        self.assertEqual([], missing, "README.md documents no row for these parameters")
        unknown = sorted(n for n in rows if n not in
                         {r.name for r in params.ARP_PARAMS} and "." in n)
        self.assertEqual([], unknown,
                         "README.md carries ARP-looking rows no parameter answers to")

    def test_each_row_agrees_with_the_module(self):
        rows = self._rows()
        for row in params.ARP_PARAMS:
            cells = rows.get(row.name)
            if cells is None or len(cells) < 3:
                self.fail("%s has no three-cell row in README.md: %r" % (row.name, cells))
            kind, shown_default, shown_range = cells[0], cells[1], cells[2]
            self.assertEqual(row.kind, kind, "%s kind" % row.name)
            if isinstance(row.default, bool):
                expected = "true" if row.default else "false"
            elif isinstance(row.default, tuple):
                expected = ", ".join(str(v) for v in row.default)
            else:
                expected = str(row.default)
            self.assertEqual(expected, shown_default, "%s default" % row.name)
            if row.choices:
                expected = " / ".join(str(v) for v in row.choices)
                self.assertEqual(expected, shown_range, "%s choices" % row.name)
            elif row.kind == "bool":
                self.assertEqual("true \\| false", shown_range, "%s bool range" % row.name)
            elif row.kind in ("color", "direction"):
                # The table describes these with prose, so the tie to the module is the
                # component clamp inside that prose plus the default it publishes.
                self.assertEqual(3, len(row.default), "%s component count" % row.name)
                for value in row.default:
                    self.assertTrue(row.minimum <= value <= row.maximum,
                                    "%s default %s outside %s..%s"
                                    % (row.name, value, row.minimum, row.maximum))
                bound = "%g..%g" % (row.minimum, row.maximum)
                if row.kind == "color":
                    self.assertIn(bound, shown_range, "%s component clamp" % row.name)
                self.assertNotIn("%s..%s" % (row.minimum, row.maximum), shown_default,
                                 "%s default is a range, not a vector" % row.name)
            else:
                self.assertEqual("%s..%s" % (row.minimum, row.maximum),
                                 shown_range.split("\uff0c")[0].strip(),
                                 "%s range" % row.name)



class DeclaredRangeReachesTheShaderTest(unittest.TestCase):
    """A published bound has to be a bound the shader honours.

    ``taa.clamp`` shipped ``minimum=0.0`` while ``cs_taa`` packs the neighbourhood width through
    ``max(par.taa_clamp, 0.05)``: the bottom stop and the stop above it painted the same frame, and
    nothing between the panel and the WGSL compared the two numbers. The row was then narrowed to
    the reachable floor, so the invariant worth keeping is not any particular value but the relation
    -- the declared minimum is never below the floor the shader applies, and a value under the floor
    is refused with the bounds named instead of rewritten on its way into a lane.

    Device-free: the floor is read out of ``arp_post.wgsl`` through the same loader the renderer
    uses, the lane is packed by ``abi.pack_params``, and no device is asked for.
    """

    def shader_floors(self, module):
        """``{wgsl field: floor}`` for every ``max(par.field, K)`` in a shader's live text."""
        import re

        from atreeviewer.render.advrender import loader

        pattern = re.compile(r"max\(par\.([a-z0-9_]+),\s*([0-9.eE+-]+)\)")
        text = loader.read_arp_file(module)
        body = loader._without_comments(text)
        found = {}
        for field, value in pattern.findall(body):
            floor = float(value)
            if field in found and found[field] != floor:
                self.fail("%s.%s is floored twice, at %g and %g"
                          % (module, field, found[field], floor))
            found[field] = floor
        return found

    def test_taa_clamp_declares_the_floor_the_shader_applies(self):
        floors = self.shader_floors("arp_post")
        self.assertIn("taa_clamp", floors,
                      "cs_taa stopped flooring the clamp, so the row's minimum is a free number "
                      "and this tie has to be retired with the floor")
        row = params.spec("taa.clamp")
        self.assertLessEqual(floors["taa_clamp"], row.minimum,
                             "arp_post.wgsl floors par.taa_clamp at %g while the row publishes a "
                             "minimum of %g: the stops between them are one picture"
                             % (floors["taa_clamp"], row.minimum))

    def test_every_slider_stop_is_one_the_shader_honours(self):
        floors = self.shader_floors("arp_post")
        floor = floors["taa_clamp"]
        row = params.spec("taa.clamp")
        stop = row.minimum
        seen = 0
        while stop <= row.maximum + 1.0e-9:
            self.assertGreaterEqual(round(stop, 6), floor,
                                    "the stop %g is floored to %g by the shader" % (stop, floor))
            stop = round(stop + row.step, 6)
            seen += 1
        self.assertGreaterEqual(seen, 3, "the sweep walked no stops")

    def test_a_value_below_the_floor_is_refused_with_the_bounds_named(self):
        """An input of 0 does not reach the shader at all, floored or otherwise."""
        for raw in ("0", 0, 0.0, "0.04", -1):
            with self.assertRaises(ValueError) as caught:
                params.coerce("taa.clamp", raw)
            message = str(caught.exception)
            self.assertTrue(message.isascii(), message)
            self.assertNotIn("\n", message, message)
            self.assertIn("taa.clamp", message)
            self.assertIn("0.05", message, "the refusal does not name the reachable minimum")
            self.assertIn("2", message, "the refusal does not name the ceiling")

    def test_the_lane_a_reachable_floor_packs_as_the_value_asked(self):
        """0.05 arrives as 0.05: the floor is inside the range, so ``max()`` is a pass-through."""
        import struct

        from atreeviewer.render.advrender import abi

        row = params.spec("taa.clamp")
        lane = params.lane_map()["taa.clamp"]
        for value in (row.minimum, row.default, row.maximum):
            state = dict(params.defaults())
            state["taa.clamp"] = value
            data = abi.pack_params(state)
            packed = struct.unpack_from("<f", data, lane * 4)[0]
            self.assertAlmostEqual(value, packed, places=6,
                                   msg="the lane disagrees with the state for %g" % value)

    def test_the_floor_guard_is_the_epsilon_and_not_the_max(self):
        """Why 0.05 was never a crash guard: the degenerate box is what ``+ 1.0e-4`` is for.

        With the multiplier at zero ``half`` is the flat 1.0e-4 tail -- a box no history sample
        survives, not a divide by nothing -- so the floor was a tightness choice. It stays because
        the row now names it as its minimum, and this case is here so the next reader checks the
        arithmetic instead of assuming the floor is load bearing.
        """
        from atreeviewer.render.advrender import loader

        body = loader._without_comments(loader.read_arp_file("arp_post"))
        self.assertIn("* max(par.taa_clamp, 0.05)", " ".join(body.split()))
        self.assertIn("+ vec3<f32>(1.0e-4)", " ".join(body.split()))
        self.assertNotIn("/ max(par.taa_clamp", body,
                         "taa.clamp became a divisor; a floor of 0.05 would then be load bearing")



if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
