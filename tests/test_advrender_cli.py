"""The ``arp`` verb, end to end (owner dev8, SPEC.md 7.3).

SPEC 7.3 gives the CLI three shapes for one verb -- ``arp`` reads the whole table,
``arp <key>`` reads one declaration, ``arp <key> <value>`` moves one key -- plus one rule
that decides how a refusal has to look: a set is applied to the renderer *before* it is
recorded (ruling 10.73), so a value nobody took leaves the session's table exactly as it
was and the reply says so in one line of ASCII.

Nothing on the tree sent an ``arp`` line before this file. The five sibling suites prove
the owner table (``test_advrender_params.py``), the uniform layout
(``test_advrender_abi.py``), the stage sources (``test_advrender_sources.py``), the frame
order (``test_advrender_pipeline.py``) and the panel (``test_advrender_panel.py``);
``test_cli_empty_session.py`` proves that an untouched session's
``renderer_notes()["arp"]`` is ``None``. The verb itself -- its grammar, the coercion a
caller reads back, the refusal path, the reset, and the replay into a renderer that
appears after the request -- was the open gap
``tests/test_cli_end_to_end.py``'s ``UNMAPPED_COMMANDS["arp"]`` recorded.

Every case here runs on a CPU frame target: either a session whose renderer instance has
not been created yet (the ``pending`` half of the ruling), or a ``StubRenderer`` subclass
carrying dev8's two doors that writes down what it was handed. No case needs an adapter,
so the module sits in the default tier and costs milliseconds. The byte-for-byte parity of
the shipped path while ARP is inert is a different question and lives in
``tests/test_advrender_parity.py``.

One case is red on purpose:
:meth:`ArpSessionShapeTest.test_the_availability_block_names_only_real_gaps`. Its docstring
names the file and line at fault, what the spec asks for, and the one-line fix.
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for entry in (ROOT, HERE, os.path.join(ROOT, "tests", "fixtures")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from atreeviewer.cli import controller as controller_module  # noqa: E402
from atreeviewer.cli import protocol  # noqa: E402
from atreeviewer.cli._stub_renderer import StubRenderer  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402

#: The table the verb is supposed to read: 49 keys in nine groups, one owner.
KEY_COUNT = 49
GROUP_COUNT = 9

#: The table lane that is also the session switch, read off the controller instead of
#: restated as a literal, because the pairing of the two is the behaviour under test.
SWITCH = controller_module.HeadlessController.ARP_SWITCH_KEY

#: One write per kind the owner table knows (bool, float, count, mode, colour, direction),
#: chosen so that the value the reply reads back cannot be the string that was typed: a
#: bool spelt ``on``, a mode in the wrong case, a colour without spaces, a direction given
#: as integers where the table stores floats, an exponent, and a plain integer for a float.
#: The fourth field is the type the owner declares, which is the type the reply has to
#: carry: a mode is a string by contract, so its coercion is visible in the case fold.
COERCION_CASES = (
    ("taa.enable", "on", True, "true", "bool"),
    ("gtao.radius", "0.5", 0.5, "0.5", "float"),
    ("shadow.samples", "8", 8, "8", "int"),
    ("tone.operator", "FILMIC", "filmic", "filmic", "str"),
    ("ground.color", "0.4,0.5,0.6", [0.4, 0.5, 0.6], "0.4, 0.5, 0.6", "list"),
    ("light.dir", "0,0,1", [0.0, 0.0, 1.0], "0, 0, 1", "list"),
    ("contact.length", "1e-1", 0.1, "0.1", "float"),
    ("ground.size", "6", 6.0, "6", "float"),
)

#: Three keys moved off the defaults, and the names in the owner's declaration order,
#: which is the order ``params.changed`` reports them in.
MOVES = (("gtao.radius", "0.4"), ("shadow.mode", "PCSS"), ("tone.operator", "reinhard"))
_DECLARATION = list(arp_params.ARP_PARAM_NAMES)
MOVED_NAMES = tuple(sorted((name for name, _value in MOVES), key=_DECLARATION.index))


def _run(session, line: str) -> dict:
    """One CLI line through an in-process session, refusal folded into the reply."""
    replies = session.run_line(line)
    if not replies:
        return {"ok": False, "error": "the line named no command"}
    ok, _name, data, _ms, error = replies[-1]
    result = dict(data) if isinstance(data, dict) else {}
    result["ok"] = bool(ok)
    result["error"] = str(error)
    return result


def _plain(value):
    """The reply's own transport: what ``protocol.dumps`` would carry for this value."""
    return json.loads(json.dumps(value))


class _ArpSeam(StubRenderer):
    """A CPU frame target with dev8's two ARP doors, recording every call.

    ``atreeviewer/cli/_stub_renderer.py`` deliberately has no ARP members at all -- that
    absence is what ``arp_availability`` has to report -- so the seam is a subclass rather
    than an edit of a fixture three other suites depend on. ``arp_notes`` is what the note
    lane answers, ``None`` included, because ``None`` ("this lane does not exist") and
    ``[]`` ("this lane looked and found nothing") are different answers (10.71).
    """

    def __init__(self, device=None, sample_format="rgba8unorm", width=64, height=64):
        StubRenderer.__init__(self, device, sample_format, width, height)
        self.calls = []
        self.states = []
        self.switches = []
        self.arp_notes = None

    def set_arp_params(self, state):
        self.calls.append("params")
        self.states.append(dict(state))

    def set_arp_enabled(self, enabled):
        self.calls.append("enabled")
        self.switches.append(bool(enabled))

    def fidelity_notes(self):
        return {"arp": self.arp_notes, "frame": [], "material": [], "overlay": None,
                "runtime": [], "voxel_compute": None}


class _RefusingSeam(_ArpSeam):
    """The same seam with a state door that says no: the only way to watch 10.73 order."""

    def set_arp_params(self, state):
        self.calls.append("refused")
        raise RuntimeError("no gtao.radius here")


class _SwitchRefusingSeam(_ArpSeam):
    """The switch door refuses, which is the half of 10.73 that arms a branch for nothing."""

    def set_arp_enabled(self, enabled):
        self.calls.append("refused")
        raise RuntimeError("no side pipeline on this adapter")


class _ArpCase(unittest.TestCase):
    """Shared fixture: one session with no renderer instance, disposed whatever happened."""

    def setUp(self):
        self.session = controller_module.HeadlessController(stub_renderer=True)
        self.addCleanup(self.session.dispose)

    def run_line(self, line):
        return _run(self.session, line)


class ArpTableReadTest(_ArpCase):
    """``arp`` with no argument is the whole table, in the owner's order."""

    def test_a_bare_arp_answers_every_declared_key_in_declaration_order(self):
        reply = self.run_line("arp")
        self.assertTrue(reply["ok"], reply["error"])
        self.assertEqual(len(reply["keys"]), KEY_COUNT, reply["keys"])
        self.assertEqual(
            list(reply["keys"]),
            list(arp_params.ARP_PARAM_NAMES),
            "the verb listed the table in an order the owner module does not declare",
        )
        self.assertEqual(
            list(reply["state"]),
            list(arp_params.ARP_PARAM_NAMES),
            "the stored table lost the declaration order the reply promises",
        )
        self.assertEqual(
            list(reply["defaults"]),
            list(arp_params.ARP_PARAM_NAMES),
            "the default lane is ordered differently from the state beside it",
        )

    def test_the_bare_reply_carries_the_defaults_the_groups_and_the_switch(self):
        reply = self.run_line("arp")
        self.assertEqual(reply["defaults"], _plain(dict(arp_params.defaults())),
                         "the defaults the CLI answers are not the owner table's")
        self.assertEqual(
            reply["groups"],
            [str(group) for group in arp_params.ARP_GROUPS],
            "the group list stopped being the owner's",
        )
        self.assertEqual(len(reply["groups"]), GROUP_COUNT, reply["groups"])
        self.assertFalse(reply["enabled"], "a fresh session never asked for the side path")
        self.assertEqual(reply["value"], reply["state"],
                         "a bare read asks for the table and must answer the table")

    def test_the_canonical_text_of_every_key_is_the_owner_module_own_formatting(self):
        reply = self.run_line("arp")
        stored = self.session.arp_state()
        self.assertEqual(
            reply["values"],
            dict((name, arp_params.format_value(name, stored[name]))
                 for name in arp_params.ARP_PARAM_NAMES),
            "the text lane is no longer what the owner module formats",
        )
        self.assertEqual(sorted(reply["values"]), sorted(reply["state"]),
                         "the text lane and the table answer for different key sets")
        self.assertEqual(reply["values"]["light.dir"], "0.466, 0.744, 0.478", reply["values"])
        self.assertEqual(reply["values"]["taa.enable"], "true", reply["values"])

    def test_the_protocol_grammar_holds_the_same_keys_as_the_owner_table(self):
        """``protocol.ARP_KEYS`` has to stay the owner's tuple, item for item.

        ``controller.py`` introduces the collaborator row by stating this equality is
        pinned by ``test_static_rules.test_the_protocol_universals_equal_the_ui_and_core
        _owners``. It is not: that gate walks ``UNIVERSE_NAMES``, and ARP is not listed
        there, so this is the pin, and it goes red the day the table grows a key.
        """
        self.assertEqual(
            tuple(protocol.ARP_KEYS),
            tuple(arp_params.ARP_PARAM_NAMES),
            "protocol.ARP_KEYS drifted from the owner table it is a copy of",
        )
        self.assertEqual(len(set(protocol.ARP_KEYS)), KEY_COUNT, "a key is listed twice")
        self.assertTrue(all(isinstance(name, str) for name in protocol.ARP_KEYS))

    def test_one_key_reads_its_declaration_and_touches_nothing(self):
        before = self.session.arp_state()
        for name in ("gtao.radius", "shadow.mode", "light.dir", "taa.enable"):
            reply = self.run_line("arp %s" % name)
            self.assertTrue(reply["ok"], reply["error"])
            self.assertEqual(reply["key"], name, reply)
            spec = arp_params.spec(name)
            param = reply["param"]
            self.assertEqual(param["name"], name, param)
            self.assertTrue(param["known"], param)
            self.assertEqual(param["group"], spec.group, param)
            self.assertEqual(param["kind"], spec.kind, param)
            self.assertEqual(param["label"], spec.label, param)
            self.assertEqual(param["default"], _plain(spec.default), param)
            self.assertEqual(param["minimum"], spec.minimum, param)
            self.assertEqual(param["maximum"], spec.maximum, param)
            self.assertEqual(list(param["choices"]), list(spec.choices), param)
            self.assertEqual(param["value"], _plain(before[name]), param)
            self.assertEqual(param["text"], arp_params.format_value(name, before[name]), param)
            self.assertEqual(reply["text"], param["text"], "the reply and its entry disagree")
        self.assertEqual(self.session.arp_state(), before, "reading the table moved it")

    def test_one_read_answers_the_state_of_the_request_not_a_flat_not_applied(self):
        """A caller that asks what the table is is entitled to know if a frame draws it."""
        reply = self.run_line("arp gtao.radius")
        self.assertFalse(reply["applied"], "no renderer instance exists to have applied it")
        self.assertFalse(
            reply["pending"],
            "and the bound renderer class has no ARP doors, so nothing is queued either",
        )
        self.assertEqual(reply["renderer"], "StubRenderer", reply)
        self.assertTrue(reply["availability"]["table"], reply["availability"])
        self.assertEqual(reply["availability"]["keys"], KEY_COUNT, reply["availability"])
        self.assertFalse(reply["availability"]["switch"], reply["availability"])


class ArpRoundTripTest(_ArpCase):
    """What a write reads back is the coerced value, never the typed string."""

    def test_every_kind_comes_back_in_the_owner_type_rather_than_as_its_spelling(self):
        for name, written, want, text, kind in COERCION_CASES:
            reply = self.run_line("arp %s %s" % (name, written))
            self.assertTrue(reply["ok"], "%s %s: %s" % (name, written, reply["error"]))
            self.assertEqual(
                reply["value"], want,
                "arp %s %s read back as %r, not the coerced %r"
                % (name, written, reply["value"], want),
            )
            self.assertEqual(
                type(reply["value"]).__name__, kind,
                "the reply carries %s for a key the owner declares %s: %r"
                % (type(reply["value"]).__name__, kind, reply["value"]),
            )
            self.assertNotEqual(
                reply["value"], written,
                "the reply answered the text that was typed, not the coerced value",
            )
            self.assertEqual(reply["text"], text, (name, written, reply))
            self.assertEqual(reply["state"][name], _plain(want),
                             "the stored table disagrees with the value the reply named")

    def test_a_stored_float_stays_a_float_when_the_number_was_typed_as_an_integer(self):
        reply = self.run_line("arp gtao.radius 1")
        self.assertEqual(reply["value"], 1.0, reply)
        self.assertIsInstance(reply["value"], float, reply)
        self.assertIsInstance(self.session.arp_state()["gtao.radius"], float,
                              "the table kept an int where the owner declares a float")
        self.assertEqual(reply["text"], "1", reply)

    def test_a_count_only_takes_the_steps_the_owner_lists(self):
        for written in ("4", "16", "32"):
            reply = self.run_line("arp shadow.samples %s" % written)
            self.assertTrue(reply["ok"], reply["error"])
            self.assertIsInstance(reply["value"], int, reply)
            self.assertEqual(reply["value"], int(written), reply)
        outside = self.run_line("arp shadow.samples 12")
        self.assertFalse(outside["ok"], "a count off the declared ladder was accepted")
        self.assertIn("wants one of: 4, 8, 16, 32", outside["error"], outside["error"])
        self.assertEqual(self.session.arp_state()["shadow.samples"], 32, outside["error"])

    def test_the_switch_key_moves_the_table_lane_and_the_session_flag_together(self):
        off = self.run_line("arp %s" % SWITCH)
        self.assertTrue(off["ok"], off["error"])
        self.assertEqual(off["value"], False, off)
        self.assertEqual(off["text"], "false", off)
        self.assertFalse(off["enabled"], off)
        on = self.run_line("arp %s on" % SWITCH)
        self.assertTrue(on["ok"], on["error"])
        self.assertEqual(on["value"], True, on)
        self.assertTrue(on["enabled"], "the table moved without arming the renderer branch")
        self.assertTrue(self.session.arp_enabled(), "the flag is what the branch reads")
        self.assertEqual(on["state"][SWITCH], True, on)
        again = self.run_line("arp %s" % SWITCH)
        self.assertEqual(again["value"], True, again)
        self.assertEqual(again["text"], "true", again)
        back = self.run_line("arp %s 0" % SWITCH)
        self.assertEqual(back["value"], False, back)
        self.assertFalse(back["enabled"], back)
        self.assertFalse(self.session.arp_enabled(), back)

    def test_three_moved_keys_are_answered_in_the_text_the_owner_would_accept(self):
        for name, value in MOVES:
            self.assertTrue(self.run_line("arp %s %s" % (name, value))["ok"], name)
        reply = self.run_line("arp")
        self.assertTrue(reply["ok"], reply["error"])
        for name, value in MOVES:
            self.assertEqual(
                reply["values"][name],
                arp_params.format_value(name, arp_params.coerce(name, value)),
                "the text lane did not follow the key that was moved",
            )
        self.assertEqual(
            reply["state"], _plain(self.session.arp_state()),
            "the reply's table and the session's table diverged",
        )
        self.assertEqual(
            arp_params.changed(arp_params.defaults(), self.session.arp_state()),
            MOVED_NAMES,
            "the owner's own change report disagrees with the keys this session moved",
        )


class ArpRefusalTest(_ArpCase):
    """A refused value leaves the table as it was and says so in one line."""

    def assert_refused(self, line, contains, snapshot):
        reply = self.run_line(line)
        self.assertFalse(reply["ok"], "%s was accepted: %r" % (line, reply))
        self.assertIn(contains, reply["error"], line)
        self.assertEqual(reply.get("state"), None,
                         "a refusal answered with a table anyway")
        self.assertEqual(
            self.session.arp_state(), snapshot,
            "%s changed the stored table while refusing it" % line,
        )
        self.assertTrue(reply["error"].isascii(), reply["error"])
        self.assertNotIn("\n", reply["error"], reply["error"])
        self.assertEqual(reply["error"], " ".join(reply["error"].split()), reply["error"])
        return reply

    def test_a_value_that_does_not_parse_is_refused_naming_the_grammar_it_failed(self):
        snapshot = self.session.arp_state()
        self.assert_refused("arp gtao.radius abc",
                            "arp gtao.radius wants a number in 0..1, got 'abc'", snapshot)
        self.assert_refused("arp ground.color 0.4,0.5",
                            "arp ground.color wants three numbers, got '0.4,0.5'", snapshot)
        self.assert_refused("arp tone.operator nowhere",
                            "arp tone.operator wants one of: aces, filmic, reinhard", snapshot)

    def test_a_number_outside_the_declared_interval_is_refused_rather_than_clamped(self):
        snapshot = self.session.arp_state()
        for name, line in (("gtao.radius", "arp gtao.radius 40"),
                           ("gtao.radius", "arp gtao.radius -3"),
                           ("taa.jitter", "arp taa.jitter 9")):
            reply = self.assert_refused(line, "wants a number in", snapshot)
            spec = arp_params.spec(name)
            self.assertNotEqual(
                self.session.arp_state()[name], spec.maximum,
                "%s was clamped to the ceiling instead of refused: %s" % (name, reply["error"]),
            )
            self.assertNotEqual(self.session.arp_state()[name], spec.minimum,
                                "%s was clamped to the floor" % name)

    def test_an_unknown_key_is_refused_and_points_at_the_table(self):
        snapshot = self.session.arp_state()
        reply = self.assert_refused("arp nope 1", "unknown arp parameter 'nope'", snapshot)
        self.assertIn("%d keys" % KEY_COUNT, reply["error"], reply["error"])
        self.assertIn("'arp' lists them", reply["error"], reply["error"])
        self.assert_refused("arp Gtao.Radius 0.5", "unknown arp parameter 'Gtao.Radius'",
                            snapshot)
        self.assertEqual(self.session.arp_state(), snapshot)

    def test_the_wrong_number_of_arguments_is_refused_as_the_key_it_was_asked_of(self):
        """``arp <key> <value>`` takes one value: a tail of tokens is not a bool."""
        snapshot = self.session.arp_state()
        self.assert_refused("arp taa.enable on extra",
                            "arp taa.enable wants true or false, got 'on extra'", snapshot)
        self.assert_refused("arp gtao.radius 0.1 0.2",
                            "arp gtao.radius wants a number in 0..1, got '0.1 0.2'", snapshot)

    def test_a_renderer_that_refuses_the_state_leaves_the_old_value_in_the_table(self):
        """Ruling 10.73 at the door: apply first, record only once the renderer took it."""
        seam = _RefusingSeam()
        session = controller_module.HeadlessController(renderer=seam)
        self.addCleanup(session.dispose)
        before = session.arp_state()
        refused = _run(session, "arp gtao.radius 0.7")
        self.assertFalse(refused["ok"], refused)
        self.assertIn("the renderer refused set_arp_params", refused["error"], refused["error"])
        self.assertIn("no gtao.radius here", refused["error"], refused["error"])
        self.assertTrue(refused["error"].isascii(), refused["error"])
        self.assertEqual(
            session.arp_state(), before,
            "the session recorded a table the renderer said no to, so the next replay "
            "would push the picture the reply calls a failure",
        )
        self.assertEqual(seam.calls, ["refused"], seam.calls)
        read_back = _run(session, "arp gtao.radius")
        self.assertEqual(read_back["value"], arp_params.default("gtao.radius"), read_back)
        self.assertEqual(read_back["text"], "0.12", read_back)

    def test_a_renderer_that_refuses_the_switch_does_not_arm_the_branch(self):
        seam = _SwitchRefusingSeam()
        session = controller_module.HeadlessController(renderer=seam)
        self.addCleanup(session.dispose)
        reply = _run(session, "arp %s on" % SWITCH)
        self.assertFalse(reply["ok"], reply)
        self.assertIn("the renderer refused set_arp_enabled", reply["error"], reply["error"])
        self.assertFalse(session.arp_enabled(), "a refused switch became the session's")
        self.assertFalse(session._arp_enabled, reply["error"])
        self.assertEqual(seam.switches, [], seam.switches)
        read = _run(session, "arp %s" % SWITCH)
        self.assertTrue(read["ok"], read["error"])
        self.assertEqual(read["value"], False, read)
        self.assertFalse(read["enabled"], read)


class ArpResetTest(_ArpCase):
    """``arp reset`` walks back to the default the owner module declares."""

    def move(self):
        for name, value in (("gtao.radius", "0.4"), ("shadow.mode", "vsm"),
                            ("taa.enable", "off"), ("tone.operator", "reinhard")):
            self.assertTrue(self.run_line("arp %s %s" % (name, value))["ok"], name)
        return self.session.arp_state()

    def test_reset_one_key_returns_that_key_and_moves_no_other(self):
        self.move()
        reply = self.run_line("arp reset gtao.radius")
        self.assertTrue(reply["ok"], reply["error"])
        self.assertEqual(reply["reason"], "reset gtao.radius to the table default", reply)
        self.assertEqual(reply["key"], "gtao.radius", reply)
        self.assertEqual(reply["value"], arp_params.default("gtao.radius"), reply)
        self.assertEqual(
            reply["text"],
            arp_params.format_value("gtao.radius", arp_params.default("gtao.radius")),
            reply,
        )
        state = self.session.arp_state()
        self.assertEqual(state["gtao.radius"], arp_params.default("gtao.radius"), state)
        self.assertEqual(
            arp_params.changed(arp_params.defaults(), state),
            ("shadow.mode", "taa.enable", "tone.operator"),
            "reset took other keys with it, or left the named one where it was",
        )
        self.assertFalse(reply["enabled"], "a key reset is not a switch change")

    def test_reset_all_returns_the_whole_table_and_disarms_the_switch(self):
        self.run_line("arp %s on" % SWITCH)
        self.move()
        reply = self.run_line("arp reset all")
        self.assertTrue(reply["ok"], reply["error"])
        self.assertEqual(reply["reason"], "reset all to the table default", reply)
        self.assertEqual(reply["state"], _plain(dict(arp_params.defaults())),
                         "reset all did not answer the owner's default table")
        self.assertFalse(reply["enabled"], "the switch stayed armed on a table nobody asked for")
        self.assertFalse(self.session.arp_enabled(), reply)
        self.assertEqual(self.session.arp_state(), dict(arp_params.defaults()), reply["reason"])

    def test_the_star_spelling_and_a_bare_reset_answer_the_same_as_all(self):
        self.move()
        by_star = self.run_line("arp reset *")
        self.assertTrue(by_star["ok"], by_star["error"])
        self.assertEqual(by_star["reason"], "reset * to the table default", by_star)
        bare = self.run_line("arp reset")
        self.assertTrue(bare["ok"], bare["error"])
        self.assertEqual(bare["reason"], "reset all to the table default", bare)
        table = self.run_line("arp")
        self.assertEqual(table["state"], by_star["state"], table)
        self.assertEqual(table["state"], bare["state"], bare)
        self.assertEqual(table["state"], _plain(dict(arp_params.defaults())),
                         "neither spelling cleared every key")

    def test_resetting_the_switch_key_takes_the_session_flag_with_it(self):
        self.run_line("arp %s on" % SWITCH)
        self.assertTrue(self.session.arp_enabled())
        reply = self.run_line("arp reset %s" % SWITCH)
        self.assertTrue(reply["ok"], reply["error"])
        self.assertFalse(reply["enabled"], reply)
        self.assertFalse(self.session.arp_enabled(),
                         "the branch stayed armed on a table the panel just reset")

    def test_reset_refuses_a_key_the_table_does_not_declare(self):
        snapshot = self.session.arp_state()
        reply = self.run_line("arp reset nope")
        self.assertFalse(reply["ok"], reply)
        self.assertIn("unknown arp parameter 'nope'", reply["error"], reply["error"])
        self.assertIn("arp reset takes a key, all or *", reply["error"], reply["error"])
        self.assertEqual(self.session.arp_state(), snapshot, reply["error"])

    def test_reset_moves_the_bound_renderer_as_well_as_the_table(self):
        seam = _ArpSeam()
        session = controller_module.HeadlessController(renderer=seam)
        self.addCleanup(session.dispose)
        self.assertTrue(_run(session, "arp gtao.radius 0.6")["applied"], seam.calls)
        self.assertTrue(_run(session, "arp reset gtao.radius")["applied"], seam.calls)
        self.assertEqual(
            [state["gtao.radius"] for state in seam.states], [0.6, 0.12], seam.states
        )
        self.assertEqual(seam.calls, ["params", "params"], seam.calls)


class ArpGrammarTest(_ArpCase):
    """The verb sits where the published grammar says it sits and answers its own help."""

    def test_the_verb_is_between_highlight_and_camera_in_the_published_order(self):
        names = list(protocol.COMMAND_NAMES)
        self.assertEqual(names.index("arp"), 18, names)
        self.assertEqual(names[names.index("arp") - 1], "highlight", names)
        self.assertEqual(names[names.index("arp") + 1], "camera", names)
        rows = dict((str(row[0]), row) for row in protocol.COMMANDS)
        self.assertIn("arp", rows, "the grammar table lost the verb")
        self.assertEqual(rows["arp"][1], "[key] [value] | reset [key|all]", rows["arp"])

    def test_help_arp_publishes_the_grammar_the_reply_follows(self):
        published = protocol.help_text("arp")
        reply = self.run_line("help arp")
        self.assertTrue(reply["ok"], reply["error"])
        self.assertEqual(reply["text"], published, reply)
        for phrase in ("arp [key] [value]", "reset [key|all]",
                       "a refused value leaves the table as it was"):
            self.assertIn(phrase, published, published)
        answered = self.run_line("arp nope 1")
        self.assertFalse(answered["ok"], answered)
        self.assertIn("arp", answered["error"], answered["error"])

    def test_the_verb_needs_no_asset_and_no_device(self):
        """SPEC 7.3 puts ``arp`` beside ``highlight``: an empty session answers it."""
        self.assertNotIn("arp", controller_module.HeadlessController.REQUIRES_ASSET)
        self.assertIsNone(self.session.resource, "this case must not need an asset")
        self.assertIsNone(self.session.renderer, "and must not reach for a device")
        for line in ("arp", "arp gtao.radius", "arp gtao.radius 0.3",
                     "arp reset gtao.radius", "arp enable on", "arp enable off",
                     "arp reset all", "help arp"):
            reply = self.run_line(line)
            self.assertTrue(reply["ok"], "%s refused an empty session: %s"
                            % (line, reply["error"]))
        self.assertEqual(self.session.stats()["renders"], 0, "reading the table drew a frame")


class ArpSessionShapeTest(_ArpCase):
    """Where a reader finds out what the session asked a renderer to do."""

    def test_the_measured_lanes_are_null_until_a_renderer_answers_them(self):
        metrics = self.session.metrics()
        self.assertFalse(metrics["arp_enabled"], metrics)
        self.assertFalse(metrics["arp_asked"], metrics)
        for lane in ("arp_active", "arp_reason", "arp_frames", "arp_convergence",
                     "arp_samples"):
            self.assertIsNone(
                metrics[lane],
                "%s reported a number for a renderer that never answered" % lane,
            )
        taken = self.run_line("arp gtao.radius 0.5")
        self.assertTrue(taken["ok"], taken["error"])
        self.assertFalse(taken["applied"], taken)
        self.assertFalse(taken["pending"], taken)
        self.assertEqual(self.session.metrics()["arp_enabled"], False,
                         "a table write is not a switch")
        self.assertEqual(self.session.metrics()["arp_asked"], False, self.session.metrics())

    def test_a_renderer_without_the_doors_says_the_request_cannot_reach_a_frame(self):
        reply = self.run_line("arp enable on")
        self.assertTrue(reply["ok"], reply["error"])
        gaps = reply["availability"]["gaps"]
        self.assertEqual(
            gaps,
            ["StubRenderer has no set_arp_enabled, so an arp request cannot reach a frame"],
            reply["availability"],
        )
        self.assertEqual(reply["availability"]["reason"], gaps[0], reply["availability"])
        self.assertFalse(reply["availability"]["switch"], reply["availability"])
        self.assertFalse(reply["applied"], reply)
        self.assertFalse(reply["pending"],
                         "nothing in this build can take the request, so it is not queued")
        self.assertTrue(reply["enabled"], "the session still records its own request")

    def test_the_frame_reply_carries_the_arp_note_lane_exactly_as_the_renderer_answers(self):
        """``None`` is a lane that does not exist and ``[]`` is a lane that found nothing."""
        seam = _ArpSeam()
        session = controller_module.HeadlessController(renderer=seam)
        self.addCleanup(session.dispose)
        first = _run(session, "render 64 48")
        self.assertTrue(first["ok"], first["error"])
        notes = first["renderer_notes"]
        self.assertEqual(
            sorted(notes),
            ["arp", "frame", "material", "overlay", "runtime", "voxel_compute"],
            notes,
        )
        self.assertIsNone(notes["arp"], "a renderer answering None was dressed up as empty")
        seam.arp_notes = []
        self.assertEqual(_run(session, "render 64 48")["renderer_notes"]["arp"], [], notes)
        seam.arp_notes = ["the debug overlay does not run on an arp frame"]
        moved = _run(session, "render 64 48")["renderer_notes"]["arp"]
        self.assertEqual(moved, ["the debug overlay does not run on an arp frame"], moved)
        for line in moved:
            self.assertTrue(line.isascii(), line)
            self.assertNotIn("\n", line, line)

    def test_the_session_snapshot_reports_the_switch_under_the_measured_lanes(self):
        """The verb owns the table; the snapshot carries only what a renderer answered.

        ``state()`` has no arp lane: the reply of the verb is the door a panel reads, and
        the snapshot keeps the measured half. Both sides are pinned so a rename on either
        one is a red test rather than a silent gap.
        """
        self.assertEqual(
            [name for name in self.session.state() if "arp" in name], [],
            "the snapshot grew an arp lane the verb already answers",
        )
        seam = _ArpSeam()
        session = controller_module.HeadlessController(renderer=seam)
        self.addCleanup(session.dispose)
        _run(session, "arp enable on")
        lanes = dict((key, value) for key, value in session.stats()["metrics"].items()
                     if key.startswith("arp"))
        self.assertEqual(lanes["arp_enabled"], True, lanes)
        self.assertEqual(lanes["arp_asked"], True, lanes)
        self.assertIsNone(lanes["arp_active"],
                          "a frame target that reports no arp block measured nothing")
        self.assertEqual(session.arp_enabled(), lanes["arp_enabled"], lanes)

    def test_the_availability_block_names_only_real_gaps(self):
        """KNOWN FAILURE -- the landed wiring invents a gap called ``str``.

        ``atreeviewer/render/renderer.py:3263`` (``_arp_section``) documents that an ARP off
        session gets ``stats()["arp"]`` with both flags false and an *empty* reason, and
        SPEC.md 10 accepts exactly that shape for "this lane did not run". The controller
        turns that empty sentence into a gap: ``_arp_renderer_reason`` ends with
        ``self._one_line(str(section.get("reason") or ""))`` (controller.py:2857), and
        ``_one_line`` (controller.py:889) answers an empty text with ``type(exc).__name__``
        -- the name of the argument's class, which here is ``str``. So every session whose
        bound renderer reports statistics, which is every session that ever drew a frame,
        is told the pipeline has a gap named "str", and ``availability["reason"]`` is the
        word. Expected: no gap. The one line fix is to let an empty reason stay empty,
        e.g. ``text = str(section.get("reason") or "").strip(); return self._one_line(text)
        if text else ""``.

        Not an artefact of this stub: measured on a real ``ViewerRenderer`` with an adapter,
        never armed, ``stats()["arp"]["reason"]`` is ``""`` and the bare ``arp`` reply
        answers ``availability == {"gaps": ["str"], "reason": "str", "table": true,
        "switch": true, "keys": 49, ...}``. The stand-in below only makes the same shape
        cheap enough to run in the delivered tier.
        """
        seam = _ArpSeam()
        session = controller_module.HeadlessController(renderer=seam)
        self.addCleanup(session.dispose)
        inert = session.arp_availability()
        self.assertEqual(
            [gap for gap in inert["gaps"] if gap], [],
            "a renderer whose arp lane reported no reason was reported as having one",
        )
        self.assertEqual(inert["reason"], "", inert)
        self.assertTrue(inert["switch"], inert)
        self.assertEqual(inert["renderer"], "_ArpSeam", inert)
        self.assertFalse(inert["pending"], inert)
        self.assertEqual(inert["keys"], KEY_COUNT, inert)


class ArpSwitchReplayTest(unittest.TestCase):
    """``_RENDER_SWITCHES`` and the renderer that arrives after the request (10.73)."""

    def test_a_switch_recorded_with_no_instance_is_replayed_when_the_renderer_arrives(self):
        session = controller_module.HeadlessController()
        self.addCleanup(session.dispose)
        self.assertIsNone(session.renderer, "warm-up has to be asked for, not implied")
        taken = _run(session, "arp enable on")
        self.assertTrue(taken["ok"], taken["error"])
        self.assertFalse(taken["applied"], "no instance exists to have taken it")
        self.assertTrue(taken["pending"], "the queued switch has to say it is queued")
        self.assertEqual(taken["renderer"], "ViewerRenderer", taken)
        self.assertTrue(session.arp_enabled(), "a pending request is still the session's")
        self.assertEqual(taken["availability"]["gaps"], [], taken["availability"])
        seam = _ArpSeam()
        session.renderer = seam
        frame = _run(session, "render 64 48")
        self.assertTrue(frame["ok"], frame["error"])
        self.assertEqual(
            seam.calls, ["params", "enabled"],
            "the table has to be in the renderer's hands before the branch is armed",
        )
        self.assertEqual(seam.switches, [True], seam.switches)
        self.assertEqual(seam.states, [session.arp_state()], seam.states)
        self.assertEqual(
            list(seam.states[0]), list(arp_params.ARP_PARAM_NAMES),
            "the replayed table lost the declaration order",
        )
        after = _run(session, "arp")
        self.assertTrue(after["applied"], "the renderer is there now, so it is applied")
        self.assertFalse(after["pending"], after)

    def test_a_moved_table_is_replayed_even_while_the_switch_stays_off(self):
        session = controller_module.HeadlessController()
        self.addCleanup(session.dispose)
        pending = _run(session, "arp gtao.radius 0.4")
        self.assertTrue(pending["pending"], pending)
        self.assertFalse(pending["enabled"], pending)
        seam = _ArpSeam()
        session.renderer = seam
        frame = _run(session, "render 64 48")
        self.assertTrue(frame["ok"], frame["error"])
        self.assertEqual(seam.calls, ["params", "enabled"], seam.calls)
        self.assertEqual(seam.switches, [False], seam.switches)
        self.assertEqual(seam.states[0]["gtao.radius"], 0.4, seam.states)

    def test_an_untouched_session_pushes_no_table_at_a_renderer_at_all(self):
        """The parity promise on the controller side: no ARP door is opened unasked."""
        seam = _ArpSeam()
        session = controller_module.HeadlessController(renderer=seam)
        self.addCleanup(session.dispose)
        for _round in range(3):
            frame = _run(session, "render 64 48")
            self.assertTrue(frame["ok"], frame["error"])
        self.assertEqual(seam.calls, ["enabled", "enabled", "enabled"], seam.calls)
        self.assertEqual(seam.states, [], "a session that never asked still handed a table over")
        self.assertEqual(seam.switches, [False, False, False], seam.switches)
        self.assertEqual(seam.arp_notes, None, "nothing was asked, so nothing can be noted")

    def test_switching_back_off_returns_the_viewport_to_the_shipped_path(self):
        seam = _ArpSeam()
        session = controller_module.HeadlessController(renderer=seam)
        self.addCleanup(session.dispose)
        _run(session, "arp enable on")
        _run(session, "render 64 48")
        off = _run(session, "arp enable off")
        self.assertTrue(off["ok"], off["error"])
        self.assertFalse(off["enabled"], off)
        self.assertFalse(session.arp_enabled(), off)
        _run(session, "render 64 48")
        self.assertEqual(
            seam.switches, [True, True, False, False],
            "the frame target was never told to stop drawing the side path",
        )
        self.assertEqual(session.metrics()["arp_enabled"], False, session.metrics())
        self.assertEqual(_run(session, "arp")["availability"]["pending"], False)

    def test_a_live_write_reaches_the_bound_renderer_in_the_same_reply(self):
        seam = _ArpSeam()
        session = controller_module.HeadlessController(renderer=seam)
        self.addCleanup(session.dispose)
        taken = _run(session, "arp gtao.radius 0.3")
        self.assertTrue(taken["applied"], taken)
        self.assertFalse(taken["pending"], taken)
        self.assertEqual(seam.calls, ["params"], seam.calls)
        self.assertEqual(seam.states[0]["gtao.radius"], 0.3, seam.states)
        switch = _run(session, "arp enable on")
        self.assertTrue(switch["applied"], switch)
        self.assertEqual(
            seam.calls, ["params", "enabled", "params"],
            "the switch and the table are two doors and one write takes both",
        )
        self.assertEqual(seam.switches, [True], seam.switches)
        self.assertEqual(session.arp_state()["gtao.radius"], 0.3, seam.states)


class ArpMissingTableTest(unittest.TestCase):
    """With no owner module in the tree the verb reports a gap instead of guessing one."""

    def test_a_bare_read_answers_the_gap_and_every_write_refuses_it(self):
        """SPEC 7.3: the table is the owner's, and its absence is stated, not invented."""
        swapped = tuple(
            (name, "atreeviewer.render.advrender.absent_table", member, owner)
            if name == "arp_params" else (name, dotted, member, owner)
            for (name, dotted, member, owner) in controller_module._COLLABORATORS
        )
        original = controller_module._COLLABORATORS
        controller_module._COLLABORATORS = swapped
        session = controller_module.HeadlessController(stub_renderer=True)
        try:
            reply = _run(session, "arp")
            self.assertTrue(reply["ok"], reply["error"])
            self.assertFalse(reply["availability"]["table"], reply["availability"])
            self.assertIn("arp_params is not available", reply["reason"], reply)
            self.assertIn("has no defaults", reply["reason"], reply)
            self.assertEqual(reply["state"], {}, "a session with no table invented one")
            self.assertNotIn("defaults", reply, "the reply answered a table it cannot read")
            self.assertNotIn("groups", reply, reply)
            self.assertEqual(
                list(reply["keys"]), list(protocol.ARP_KEYS),
                "with no owner the grammar is still the answer, and only the grammar",
            )
            self.assertEqual(reply["availability"]["gaps"][0], reply["reason"], reply)
            self.assertEqual(session.arp_state(), {}, "the session kept a guessed table")
            self.assertFalse(session.arp_enabled(), reply)
            for line in ("arp gtao.radius 0.5", "arp gtao.radius", "arp enable on",
                         "arp reset all", "arp reset gtao.radius"):
                refused = _run(session, line)
                self.assertFalse(refused["ok"], "%s was answered without a table" % line)
                self.assertEqual(refused["error"], reply["reason"], line)
            self.assertEqual(session.arp_state(), {}, "a refused write stored something")
        finally:
            session.dispose()
            controller_module._COLLABORATORS = original


if __name__ == "__main__":
    unittest.main()
