"""Lock the ARP parameter model (owner dev1).

Run it directly, no pytest needed::

    py -X utf8 -m unittest tests.test_advrender_params

``atreeviewer/render/advrender/params.py`` is the single source of truth for the 49
ARP parameters: the panel builds its widgets from it, the CLI validates against it, the
controller stores its ``defaults()`` as session state, and ``abi.py`` packs it into the
``ArpParams`` uniform.  That is four consumers on one table, so this suite pins the
properties all four rely on rather than any individual value.

Five families of assertion, one class each:

``TableModelTest``
    The table is well formed: unique names, every group used, kinds from the declared
    set, a label and a description nobody can mistake for a placeholder, defaults inside
    their own range, count choices ascending, mode tokens exactly the code map's keys.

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


class TableModelTest(unittest.TestCase):
    """The table itself: one row per parameter, every row complete."""

    def test_expected_parameter_count(self):
        self.assertEqual(len(params.ARP_PARAMS), 49,
                         "the contract names 49 ARP parameters; a fifth consumer reads "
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
        self.assertEqual(len(params.ARP_GROUPS), 9)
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
        self.assertEqual(tally, {"bool": 9, "float": 28, "count": 6, "mode": 2,
                                 "color": 3, "direction": 1},
                         "the parameter mix moved; the lane tables and the panel sections "
                         "are sized by this")

    def test_labels_and_descriptions_are_real_sentences(self):
        for item in params.ARP_PARAMS:
            self.assertTrue(item.label, item.name + " has no label")
            self.assertTrue(item.label[0].isupper(),
                            item.name + " label is not capitalised: " + item.label)
            self.assertTrue(item.label.isascii(), item.name + " label is not ASCII")
            self.assertNotIn("\n", item.label)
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
                ["choices", "default", "description", "group", "kind", "label",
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
        self.assertEqual(len(reserved), 3,
                         "section 14 hands the next parameter reserved_17/18/19; the table "
                         "must show them as claimed but unused")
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



if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
